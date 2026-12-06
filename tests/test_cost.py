"""Agents at API prices (ADR-0010): pricing, dedup by message id, unpriced models, attribution, weekly-limit share."""

from __future__ import annotations

import csv
import io
import json
import os
import time
from datetime import UTC, datetime, timedelta

import pytest

from tests.conftest import ACME_CWD, NOW, ORCH_CWD, PROJECTS, SUMMIT_CWD, T0, assistant, slug_of, user, write_session
from tests.helpers import run
from worktime import cost, engine, report, usage_sources
from worktime.attribution import Span
from worktime.config import ConfigError, project_from_dict

PRICING = {
    "schema_version": 1, "source": "test", "as_of": "2026-11-23",
    "models": {"claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_read": 0.2, "cache_write_5m": 5.0,
                                   "cache_write_1h": 8.0},
               "claude-haiku-4-5": {"input": 1.0, "output": 5.0, "cache_read": 0.1, "cache_write_5m": 1.25,
                                    "cache_write_1h": 2.0}},
    "weekly_limit": {"usd_per_weekly_pct": 30.0, "source": "test", "reset_weekday": 4, "reset_hour_utc": 3},
}
PR = cost.pricing_from_dict(PRICING)


def msg(t: datetime, mid: str, model: str = "claude-opus-5-5", cwd: str = SUMMIT_CWD, inp: int = 0, out: int = 0,
        read: int = 0, w5: int = 0, w1: int = 0, speed: str = "standard", split: bool = True) -> dict:
    a = assistant(t, cwd=cwd)
    usage = {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": read,
             "cache_creation_input_tokens": w5 + w1, "speed": speed}
    if split:
        usage["cache_creation"] = {"ephemeral_5m_input_tokens": w5, "ephemeral_1h_input_tokens": w1}
    a["message"].update(id=mid, model=model, usage=usage)
    return a


def u(mid="m", model="claude-opus-5-5", **kw) -> cost.Usage:
    base = {"session": "s", "ts": T0.timestamp(), "input": 0, "output": 0, "cache_read": 0, "cache_write_5m": 0,
            "cache_write_1h": 0}
    return cost.Usage(mid, model=model, **(base | kw))


# ----------------------------------------------------------------------------- pricing

def test_usd_uses_every_token_class():
    one_m = 1_000_000
    x = u(input=one_m, output=one_m, cache_read=one_m, cache_write_5m=one_m, cache_write_1h=one_m)
    assert cost.priced(PR, x) == pytest.approx(4 + 20 + 0.2 + 5 + 8)
    assert cost.priced(PR, u(model="claude-haiku-4-5-20251001", output=2 * one_m)) == pytest.approx(10.0)


def test_unknown_synthetic_and_fast_are_not_priced():
    assert cost.priced(PR, u(model="<synthetic>", output=5)) is None
    assert cost.priced(PR, u(model="claude-new-9", output=5)) is None
    assert cost.priced(PR, u(output=5, speed="fast")) is None  # fast mode has other prices


def test_repo_pricing_file_is_valid_and_matches_skill_prices():
    pr = cost.load_pricing()
    assert pr.models["claude-opus-5-5"] == cost.Price(4.0, 20.0, 0.2, 5.0, 8.0)
    assert pr.models["claude-sonnet-5-5"] == cost.Price(2.0, 10.0, 0.1, 2.5, 4.0)
    assert pr.models["claude-haiku-4-5"] == cost.Price(1.0, 5.0, 0.1, 1.25, 2.0)
    for p in pr.models.values():  # cache writes: 1.25x input (5 min), 2x input (1 h)
        assert p.cache_write_5m == pytest.approx(1.25 * p.input) and p.cache_write_1h == pytest.approx(2 * p.input)
    assert pr.usd_per_weekly_pct == 30.0 and pr.as_of and pr.source


@pytest.mark.parametrize("mutate", [
    lambda d: d["models"]["claude-opus-5-5"].pop("output"),
    lambda d: d["models"]["claude-opus-5-5"].update(output=-1),
    lambda d: d["models"]["claude-opus-5-5"].update(output=True),
    lambda d: d["models"]["claude-opus-5-5"].update(outptu=1),
    lambda d: d["weekly_limit"].update(usd_per_weekly_pct=0),
    lambda d: d["weekly_limit"].update(reset_weekday=7),
    lambda d: d.update(schema_version=2),
    lambda d: d.update(models={}),
])
def test_bad_pricing_fails_loudly(mutate):
    d = json.loads(json.dumps(PRICING))
    mutate(d)
    with pytest.raises(ConfigError):
        cost.pricing_from_dict(d)


def test_weekly_pct_and_week_start():
    assert cost.weekly_pct(PR, 270.0) == pytest.approx(9.0)
    assert cost.pct_label(PR, 45.0) == "~1.5% tyg. limitu (szac.)"
    fri = datetime(2026, 11, 20, 3, 0, tzinfo=UTC)  # Friday
    assert cost.week_start(PR, fri.timestamp()) == fri.timestamp()
    assert cost.week_start(PR, (fri - timedelta(seconds=1)).timestamp()) == (fri - timedelta(days=7)).timestamp()
    assert cost.week_start(PR, (fri + timedelta(days=6, hours=23)).timestamp()) == fri.timestamp()


# ----------------------------------------------------------------------------- reader

def test_reader_dedupes_message_id_across_lines_and_resumed_files(tmp_path):
    root = tmp_path / "projects"
    slug = slug_of(SUMMIT_CWD)
    a = msg(T0, "msg_1", out=100)
    write_session(root, slug, "a.jsonl", [user(T0, "go"), a, a, msg(T0 + timedelta(minutes=1), "msg_2", out=50)])
    write_session(root, slug, "b.jsonl", [a, msg(T0 + timedelta(minutes=2), "msg_3", out=7)])  # resume copy
    us, st = usage_sources.collect((root,), 0, tmp_path / "cache.json")
    # one record per (file, id): the resumed copy of msg_1 stays, attribute() counts the id once
    assert st.status == "ok" and st.count == 3
    assert sorted((x.msg_id, x.session.rsplit("/", 1)[1]) for x in us) == [
        ("msg_1", "a.jsonl"), ("msg_1", "b.jsonl"), ("msg_2", "a.jsonl"), ("msg_3", "b.jsonl")]
    again, _ = usage_sources.collect((root,), 0, tmp_path / "cache.json")  # from cache: same answer
    assert sorted((x.msg_id, x.session) for x in again) == sorted((x.msg_id, x.session) for x in us)


def test_reader_ttl_split_and_missing_split_is_1h(tmp_path):
    ev = msg(T0, "x", w5=10, w1=30)
    assert usage_sources.usage_of(ev, "k") == cost.Usage("x", "k", T0.timestamp(), "claude-opus-5-5", 0, 0, 0, 10, 30)
    nosplit = usage_sources.usage_of(msg(T0, "y", w5=10, w1=30, split=False), "k")
    assert nosplit is not None and (nosplit.cache_write_5m, nosplit.cache_write_1h) == (0, 40)
    assert usage_sources.usage_of({"type": "user", "message": {"usage": {}}}, "k") is None
    assert usage_sources.usage_of(assistant(T0), "k") is None  # no usage


def test_reader_skips_old_files_and_broken_lines(tmp_path):
    root = tmp_path / "projects"
    write_session(root, "s", "a.jsonl", ['{"type":"assistant","usage" broken', json.dumps(msg(T0, "ok", out=1))],
                  raw=True)
    us, _ = usage_sources.collect((root,), 0, tmp_path / "c.json")
    assert [x.msg_id for x in us] == ["ok"]
    assert usage_sources.collect((root,), 4e9, tmp_path / "c.json")[0] == []  # every file older than lo


def test_reader_reports_missing_roots_and_unreadable_files(tmp_path):
    us, st = usage_sources.collect((tmp_path / "nope",), 0, tmp_path / "c.json")
    assert (us, st.status) == ([], "unavailable")  # no transcripts: not shown as $0
    root = tmp_path / "projects"
    write_session(root, "s", "a.jsonl", [msg(T0, "ok", out=1)])
    (root / "s" / "dir.jsonl").mkdir()  # matches the glob, cannot be read as a file (any OS)
    us, st = usage_sources.collect((root,), 0, tmp_path / "c.json")
    assert [x.msg_id for x in us] == ["ok"] and st.status == "ok"
    assert "1 nieczytelnych pominięto" in st.detail


# ----------------------------------------------------------------------------- attribution

def _spans(*spans: Span) -> list[Span]:
    return list(spans)


def load_projects_stub():
    return {k: project_from_dict(d) for k, d in PROJECTS.items()}


def test_split_between_two_certain_projects_never_double_counts():
    projects = load_projects_stub()
    t = T0.timestamp()
    sp = _spans(Span("s", "summit", "certain", t - 10, t + 10), Span("s", "acme", "certain", t - 10, t + 10))
    res = cost.attribute([u(output=1_000_000, ts=t)], sp, projects, PR, NOW.timestamp())
    assert res.projects["summit"].usd == pytest.approx(10.0) and res.projects["acme"].usd == pytest.approx(10.0)


@pytest.mark.parametrize("order", [("orig", "copy"), ("copy", "orig")])
def test_copied_message_counts_once_on_the_copy_spans_hold(order):
    """A resumed session copies an old message into its own file; its spans start later. The id counts once, on
    the copy a span holds, whatever order the copies come in (file mtimes used to decide it)."""
    projects = load_projects_stub()
    t = T0.timestamp()
    sp = _spans(Span("orig", "summit", "certain", t - 10, t + 10), Span("copy", "acme", "certain", t + 50, t + 90))
    cp = {k: u("m", session=k, ts=t, output=1_000_000) for k in ("orig", "copy")}
    res = cost.attribute([cp[k] for k in order], sp, projects, PR, NOW.timestamp())
    assert res.projects["summit"].usd == pytest.approx(20.0) and res.projects["summit"].messages == 1
    assert res.projects["acme"].usd == 0


def test_copied_message_certain_beats_probable_and_never_counts_twice():
    projects = load_projects_stub()
    t = T0.timestamp()
    sp = _spans(Span("p", "acme", "probable", t - 10, t + 10), Span("c", "summit", "certain", t - 10, t + 10),
                Span("c2", "summit", "certain", t - 10, t + 10))
    res = cost.attribute([u("m", session=s, ts=t, output=1_000_000) for s in ("p", "c", "c2")], sp, projects, PR,
                         NOW.timestamp())
    assert res.projects["summit"].usd == pytest.approx(20.0) and res.projects["summit"].messages == 1
    assert res.projects["acme"].probable_usd == 0


def test_cost_does_not_move_when_an_old_transcript_gets_a_new_line(env):
    """Regression 2026-11-28: appending to the original transcript made the resumed copy win and $139.76 vanished."""
    a = msg(T0, "old", out=1_000_000)
    write_session(env.root, slug_of(SUMMIT_CWD), "a.jsonl", [user(T0, "go"), a])
    copy = msg(T0, "old", out=1_000_000, cwd=ORCH_CWD)  # resumed in another folder: no summit span holds it
    write_session(env.root, slug_of(ORCH_CWD), "b.jsonl", [user(T0 + timedelta(hours=1), "go on", cwd=ORCH_CWD), copy])
    totals = []
    for first, second in (("a.jsonl", "b.jsonl"), ("b.jsonl", "a.jsonl")):
        base = time.time()
        os.utime(env.root / slug_of(SUMMIT_CWD if first == "a.jsonl" else ORCH_CWD) / first, (base, base))
        os.utime(env.root / slug_of(ORCH_CWD if first == "a.jsonl" else SUMMIT_CWD) / second, (base + 5, base + 5))
        snap = engine.run(now=NOW.timestamp(), freeze=False)
        res, _ = usage_sources.cost_for(snap)
        assert res is not None
        totals.append(res.projects["summit"].usd)
    assert totals[0] == pytest.approx(totals[1]) and totals[0] == pytest.approx(20.0)


def test_probable_kept_apart_and_internal_wins_nothing():
    projects = load_projects_stub()
    t = T0.timestamp()
    sp = _spans(Span("p", "summit", "probable", t - 10, t + 10), Span("i", "@internal", "internal", t - 10, t + 10),
                Span("i", "summit", "probable", t - 10, t + 10))
    res = cost.attribute([u("a", session="p", ts=t, output=1_000_000), u("b", session="i", ts=t, output=1_000_000),
                          u("c", session="none", ts=t, output=1_000_000)], sp, projects, PR, NOW.timestamp())
    pc = res.projects["summit"]
    assert pc.usd == 0 and pc.probable_usd == pytest.approx(20.0) and pc.messages == 0


def test_cost_follows_the_same_spans_as_time(env):
    """End to end: summit cwd -> summit billed; app-proto -> prototype period; acme -> acme; generic session that
    does not name a project -> nobody; unknown model counted, not priced."""
    proto = "/home/u/work/app-proto"
    write_session(env.root, slug_of(SUMMIT_CWD), "s.jsonl", [
        user(T0, "go"), msg(T0 + timedelta(minutes=1), "s1", out=1_000_000),
        msg(T0 + timedelta(minutes=2), "s2", model="<synthetic>"),
        msg(T0 + timedelta(minutes=3), "s3", model="claude-haiku-4-5", inp=1_000_000)])
    p0 = datetime(2026, 11, 10, 10, 0, tzinfo=UTC)
    write_session(env.root, slug_of(proto), "p.jsonl", [user(p0, "go", cwd=proto),
                                                        msg(p0 + timedelta(minutes=1), "p1", cwd=proto, out=500_000)])
    write_session(env.root, slug_of(ACME_CWD), "a.jsonl", [user(T0, "go", cwd=ACME_CWD),
                                                           msg(T0 + timedelta(minutes=1), "a1", cwd=ACME_CWD,
                                                               read=1_000_000)])
    write_session(env.root, slug_of(ORCH_CWD), "o.jsonl", [user(T0, "hello", cwd=ORCH_CWD),
                                                           msg(T0 + timedelta(minutes=1), "o1", cwd=ORCH_CWD,
                                                               out=1_000_000)])
    snap = run()
    us, st = usage_sources.collect((env.root,), 0)
    assert st.status == "ok" and len(us) == 6
    res = cost.attribute(us, snap.spans, snap.projects, PR, NOW.timestamp())
    s = res.projects["summit"]
    assert s.billed_usd == pytest.approx(20.0 + 1.0)  # opus output 1M + haiku input 1M
    assert s.usd == pytest.approx(21.0 + 10.0)  # + prototype period
    assert s.unpriced == 1 and s.unpriced_models == {"<synthetic>": 1} and s.messages == 4
    assert res.days[("summit", "prototype", "2026-11-10")].usd == pytest.approx(10.0)
    assert res.days[("summit", "billed", "2026-11-20")].unpriced == 1
    assert res.projects["acme"].usd == pytest.approx(0.2)
    assert s.week_usd == pytest.approx(21.0)  # week since Fri 2026-11-20 03:00 UTC; prototype is older


def test_report_columns_and_section(env):
    write_session(env.root, slug_of(SUMMIT_CWD), "s.jsonl", [
        user(T0, "go"), msg(T0 + timedelta(minutes=1), "s1", out=3_000_000), msg(T0 + timedelta(minutes=2), "s2",
                                                                                model="claude-x")])
    snap = run()
    res, st = usage_sources.cost_for(snap)
    assert res is not None and st[0].status == "ok"
    p = snap.projects["summit"]
    text = report.to_billed_csv(report.billed_rows(snap.rows, "summit"), res)
    rows = list(csv.reader(io.StringIO(text)))
    head = rows[0]
    day = next(r for r in rows if r[0] == "2026-11-20")
    total = rows[-1]
    i = head.index("api_usd")  # CI columns (ADR-0011) follow; the cost pair is located by name
    assert head[i:i + 2] == ["api_usd", "weekly_limit_pct_est"]
    assert day[i:i + 2] == ["60.00", "2.00"] and total[0] == "TOTAL" and total[i:i + 2] == ["60.00", "2.00"]
    plain = list(csv.reader(io.StringIO(report.to_billed_csv(report.billed_rows(snap.rows, "summit")))))
    assert plain[1][i:i + 2] == ["", ""]  # no cost data -> empty, never a made-up 0
    md = report.to_markdown(p, snap.rows, snap.generated_at, {"cost": res})
    assert "Koszt agentów w cenach API" in md and "$60.00" in md and "~2.0% tyg. limitu (szac.)" in md
    assert "Bez ceny: 1 wiadomości (claude-x: 1)" in md


def test_bad_pricing_drops_only_cost(env, monkeypatch, tmp_path):
    bad = tmp_path / "pricing.json"
    bad.write_text("{", encoding="utf-8")
    monkeypatch.setattr(cost, "pricing_path", lambda: bad)
    write_session(env.root, slug_of(SUMMIT_CWD), "s.jsonl", [user(T0, "go"), msg(T0, "s1", out=1)])
    res, st = usage_sources.cost_for(run())
    assert res is None and st[0].status == "error" and "pricing.json" in st[0].detail


def test_cli_report_writes_cost(env, tmp_path):
    from worktime import cli

    write_session(env.root, slug_of(SUMMIT_CWD), "s.jsonl", [user(T0, "go"), msg(T0, "s1", out=1_000_000)])
    out = tmp_path / "out"
    cli.main(["report", "--project", "summit", "--no-freeze", "--out", str(out)])
    assert "api_usd" in (out / "summit-daily.csv").read_text(encoding="utf-8")
    assert "$20.00" in (out / "summit-report.md").read_text(encoding="utf-8")


def test_prior_period_target_outside_its_window_counts_nowhere():
    """Same rule as time: a `summit~prototype` span before the prototype's `since` is not that period's work."""
    projects = load_projects_stub()
    early = datetime(2026, 10, 20, 12, 0, tzinfo=UTC).timestamp()  # prototype runs 2026-11-01..15
    inside = datetime(2026, 11, 5, 12, 0, tzinfo=UTC).timestamp()
    sp = _spans(Span("s", "summit~prototype", "certain", early - 10, inside + 10),
                Span("s", "acme", "certain", early - 10, early + 10))
    res = cost.attribute([u("a", ts=early, output=1_000_000), u("b", ts=inside, output=1_000_000)], sp, projects, PR,
                         NOW.timestamp())
    assert res.projects["summit"].usd == pytest.approx(20.0)  # only the message inside the window
    assert res.projects["acme"].usd == pytest.approx(20.0)  # the early one is acme's alone, not half
    assert ("summit", "prototype", "2026-11-05") in res.days and not any(k[2] == "2026-10-20" and k[0] == "summit"
                                                                          for k in res.days)


def test_csv_total_is_sum_of_rows_not_of_hidden_days(env):
    write_session(env.root, slug_of(SUMMIT_CWD), "s.jsonl", [user(T0, "go"), msg(T0, "s1", out=1_000_000)])
    snap = run()
    res, _ = usage_sources.cost_for(snap)
    assert res is not None
    res.days[("summit", "billed", "2026-11-21")] = cost.DayCost(usd=99.0)  # billed cost on a day without a row
    rows = list(csv.reader(io.StringIO(report.to_billed_csv(report.billed_rows(snap.rows, "summit"), res))))
    i = rows[0].index("api_usd")
    assert sum(float(r[i]) for r in rows[1:-1]) == pytest.approx(float(rows[-1][i])) == pytest.approx(20.0)
