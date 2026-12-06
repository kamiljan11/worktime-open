"""Multi-project rules (brief 15), freezing (FIXLIST 2), proposals (brief 13), report totals (FIXLIST 10)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from tests.conftest import ACME_CWD, NOW, ORCH_CWD, SUMMIT_CWD, T0, assistant, bash, slug_of, user, write_session
from tests.helpers import billed, run
from worktime import config as cfg
from worktime import engine, manual, report, store
from worktime.assemble import split_human

ST, AC = slug_of(SUMMIT_CWD), slug_of(ACME_CWD)


def test_two_projects_in_parallel_human_split_by_last_touch(env):
    # summit prompts at 10:00 and 10:10, acme prompt at 10:06 -> intervals overlap; minutes go to last touch
    write_session(env.root, ST, "s.jsonl", [user(T0, "a"), user(T0 + timedelta(minutes=10), "b")])
    write_session(env.root, AC, "a.jsonl", [user(T0 + timedelta(minutes=6), "c", cwd=ACME_CWD)])
    snap = run()
    s, a = billed(snap, "summit"), billed(snap, "acme")
    wall = 15 * 60  # person's real human time: [09:55, 10:10]
    assert s["human_s"] + a["human_s"] == wall
    assert s["switching_s"] + a["switching_s"] > 0


def test_agents_parallel_across_projects_not_deduplicated(env):
    for slug, cwd, name in ((ST, SUMMIT_CWD, "s"), (AC, ACME_CWD, "a")):
        write_session(env.root, slug, f"{name}.jsonl", [assistant(T0, cwd=cwd), assistant(T0 + timedelta(minutes=20),
                                                                                         cwd=cwd)])
    snap = run()
    assert billed(snap, "summit")["agent_s"] == 0  # 20 min > gap: two points
    write_session(env.root, ST, "s2.jsonl", [assistant(T0 + timedelta(minutes=m)) for m in range(0, 21, 5)])
    write_session(env.root, AC, "a2.jsonl",
                  [assistant(T0 + timedelta(minutes=m), cwd=ACME_CWD) for m in range(0, 21, 5)])
    snap = run()
    assert billed(snap, "summit")["agent_s"] == billed(snap, "acme")["agent_s"] == 1200


def test_manual_overlapping_other_project_is_flagged_and_wins_only_confirmed(env):
    write_session(env.root, AC, "a.jsonl", [user(T0 + timedelta(minutes=30), "x", cwd=ACME_CWD)])
    led = engine.ledger_for(cfg.load_machine())
    manual.append_entry(led, "summit", T0, T0 + timedelta(hours=1), "spotkanie", now=NOW)
    snap = run()
    s, a = billed(snap, "summit"), billed(snap, "acme")
    assert s["human_s"] + a["human_s"] == 3600
    flags = [f for r in snap.rows for f in r.flags]
    assert any("acme" in f and "niepotwierdzone" in f for f in flags)
    owned, lost, _ = split_human({"acme": [(100.0, 200.0)]}, {"summit": [manual.Entry(
        "i", "summit", datetime.fromtimestamp(50, UTC), datetime.fromtimestamp(300, UTC), "", "", "", "k", "",
        True)]}, {"acme": [190.0]})
    assert owned == {"summit": [(50.0, 300.0)]} and lost == {"acme": [(100.0, 200.0)]}


def test_project_with_later_start_counts_nothing_before(env):
    p = json.loads((cfg.projects_dir() / "acme.json").read_text())
    p["start"] = "2026-11-20T11:00:00Z"
    (cfg.projects_dir() / "acme.json").write_text(json.dumps(p))
    write_session(env.root, AC, "a.jsonl", [assistant(T0, cwd=ACME_CWD), assistant(T0 + timedelta(minutes=5),
                                                                                  cwd=ACME_CWD)])
    assert billed(run(), "acme")["agent_s"] == 0


def test_switching_project_inside_one_session(env):
    write_session(env.root, slug_of(ORCH_CWD), "o.jsonl", [
        user(T0, "deploy", cwd=ORCH_CWD),
        assistant(T0 + timedelta(minutes=1), cwd=ORCH_CWD, tools=[bash(f"cd {ACME_CWD} && make")], end=True),
        user(T0 + timedelta(minutes=30), "teraz drugie", cwd=ORCH_CWD),
        assistant(T0 + timedelta(minutes=31), cwd=ORCH_CWD, tools=[bash(f"git -C {SUMMIT_CWD} log")], end=True),
    ])
    snap = run()
    assert billed(snap, "acme")["human_s"] == 300 and billed(snap, "summit")["human_s"] == 300


def test_sum_of_project_human_never_exceeds_person_wallclock(env):
    import random

    rnd = random.Random(3)
    for i in range(6):
        slug, cwd = (ST, SUMMIT_CWD) if i % 2 else (AC, ACME_CWD)
        evs = [user(T0 + timedelta(minutes=rnd.uniform(0, 300)), "p", cwd=cwd) for _ in range(15)]
        write_session(env.root, slug, f"x{i}.jsonl", sorted(evs, key=lambda e: e["timestamp"]))
    snap = run()
    total = billed(snap, "summit")["human_s"] + billed(snap, "acme")["human_s"]
    from worktime import intervals as iv

    prompts = sorted(e.ts for s in snap.sessions for e in s.events if e.is_prompt)
    person = iv.total(iv.merge(((t - 300, t) for t in prompts), 900))
    assert abs(total - person) <= 2


def test_archived_project_is_frozen_for_writes(env):
    from worktime.cli import UserError, pick_project

    p = json.loads((cfg.projects_dir() / "acme.json").read_text())
    p["archived"] = True
    (cfg.projects_dir() / "acme.json").write_text(json.dumps(p))
    try:
        pick_project("acme", cfg.load_projects(), write=True)
        raise AssertionError("archived accepted")
    except UserError:
        pass
    assert pick_project(None, cfg.load_projects(), write=True).key == "summit"


def test_finished_days_freeze_and_recompute_difference_is_a_proposal(env):
    f = write_session(env.root, ST, "s.jsonl", [assistant(T0), assistant(T0 + timedelta(minutes=5))])
    snap = run(freeze=True)
    assert billed(snap)["agent_s"] == 300 and not snap.proposals
    f.unlink()  # transcript pruned by the client
    snap = run(freeze=True)
    assert billed(snap)["agent_s"] == 300  # frozen value kept
    assert [p.kind for p in snap.proposals] == ["korekta"]
    snap = run(freeze=True)
    assert len(snap.proposals) == 1  # stable, no duplicate rows


def test_day_in_progress_is_live_not_frozen(env):
    write_session(env.root, ST, "s.jsonl", [assistant(T0), assistant(T0 + timedelta(minutes=5))])
    snap = run(now=T0 + timedelta(minutes=10), freeze=True)
    assert [r.status for r in snap.rows if r.period == "billed"] == ["w toku"]
    assert not [r for r in engine.ledger_for(cfg.load_machine()).rows() if r["kind"] == "day"]


def test_backfill_before_onboarding_needs_acceptance(env):
    env.machine(onboarded_at="2026-11-22T00:00:00Z")
    write_session(env.root, ST, "s.jsonl", [assistant(T0), assistant(T0 + timedelta(minutes=5))])
    snap = run(freeze=True)
    assert billed(snap)["agent_s"] == 0  # proposed rows are shown, never billed
    assert [p.kind for p in snap.proposals] == ["propozycja"]
    m = cfg.load_machine()
    store.accept(engine.ledger_for(m), snap.proposals, "kamil", {})
    snap = run(freeze=True)
    assert billed(snap)["agent_s"] == 300 and not snap.proposals
    acc = [r for r in engine.ledger_for(m).rows() if r["kind"] == "day"]
    assert acc[0]["accepted_by"] == "kamil"


def test_rejected_proposal_never_billed_and_not_reproposed(env):
    env.machine(onboarded_at="2026-11-22T00:00:00Z")
    write_session(env.root, ST, "s.jsonl", [assistant(T0), assistant(T0 + timedelta(minutes=5))])
    snap = run(freeze=True)
    store.reject(cfg.data_dir(), snap.proposals, "kamil")
    snap = run(freeze=True)
    assert not snap.proposals and billed(snap)["agent_s"] == 0


def test_report_rows_add_up_to_total_and_sections_are_separate(env, tmp_path):
    for k in range(7):
        t = T0 + timedelta(hours=k * 5, seconds=17 * k)
        write_session(env.root, ST, f"s{k}.jsonl", [user(t, "x"), assistant(t + timedelta(seconds=97 + k))])
    write_session(env.root, slug_of(ORCH_CWD), "o.jsonl", [user(T0 + timedelta(hours=2), "summit?", cwd=ORCH_CWD)])
    snap = run()
    p = snap.projects["summit"]
    files = report.write_reports(tmp_path / "out", p, snap.rows, snap.generated_at)
    rows = report.billed_rows(snap.rows, "summit")
    t = report.totals(rows)
    assert t["human_s"] == sum(report.row_minutes(r)["human_s"] for r in rows)
    csv_text = (tmp_path / "out" / "summit-daily.csv").read_text()
    assert csv_text.strip().splitlines()[-1].startswith("TOTAL")
    assert "probable" not in csv_text
    assert "2026-11-20" in (tmp_path / "out" / "summit-probable.csv").read_text()
    assert len(files) == 4


def test_until_cutoff_ignores_later_events(env):
    write_session(env.root, ST, "s.jsonl", [assistant(T0), assistant(T0 + timedelta(minutes=5)),
                                            assistant(T0 + timedelta(minutes=9))])
    snap = run(until=(T0 + timedelta(minutes=6)).timestamp())
    assert billed(snap)["agent_s"] == 300


def test_acceptance_history_separates_auto_proposal_and_corrections():
    from worktime.store import ProposalRow, acceptance_history

    def day(date, by, sup=None, human=(0, 3600), prob=600, period="billed"):
        return {"kind": "day", "project": "summit", "period": period, "date": date, "accepted_by": by,
                "supersedes": sup, "values": {"human_iv": [list(human)], "agent_iv": [[0, 1800]],
                                              "probable_human_s": prob, "probable_agent_s": 60}}

    rows = [day("2026-11-01", "kamil"), day("2026-11-02", "kamil"), day("2026-11-25", "auto"),
            day("2026-11-02", "kamil", sup="h1", human=(0, 7200)),  # correction replaces the accepted 11-02
            {"kind": "manual_add", "project": "summit"}, day("2026-10-01", "kamil", period="pre-start")]
    pending = [ProposalRow("p-x", "propozycja", "summit", "billed", "2026-10-30", {}, None)]
    h = {(d["project"], d["period"]): d for d in acceptance_history(rows, pending)}
    b = h[("summit", "billed")]
    # 11-01 and 11-02 came from the proposal (11-02 later corrected 1 h -> 2 h), 11-25 froze by itself
    assert (b["auto_days"], b["proposal_days"], b["pending"]) == (1, 2, 1)
    assert (b["proposal_human_s"], b["proposal_agent_s"], b["proposal_probable_s"]) == (3600 + 7200, 3600, 1320)
    assert (b["corrected_days"], b["corrections"], b["correction_human_s"], b["correction_agent_s"]) == (1, 1, 3600, 0)
    assert h[("summit", "pre-start")]["proposal_days"] == 1
    assert acceptance_history([], []) == []
    # an auto-frozen day corrected by the person stays "auto" by origin and counts as corrected
    a = acceptance_history([day("2026-11-25", "auto"), day("2026-11-25", "kamil", sup="h", human=(0, 1800))], [])[0]
    assert (a["auto_days"], a["proposal_days"], a["corrected_days"], a["correction_human_s"]) == (1, 0, 1, -1800)
