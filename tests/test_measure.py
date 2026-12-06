"""Counting rules end to end (ported from audit B where relevant; adapted where FIXLIST changed the rule)."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta

import pytest

from tests.conftest import ORCH_CWD, START, SUMMIT_CWD, T0, assistant, bash, slug_of, tool_result, user, write_session
from tests.helpers import billed, run

CERT = slug_of(SUMMIT_CWD)
ORCH = slug_of(ORCH_CWD)


def a(t, **kw):
    return assistant(t, **kw)


@pytest.mark.parametrize("gap,joined", [(599, True), (600, True), (601, False)])
def test_agent_gap_boundary(env, gap, joined):
    write_session(env.root, CERT, "a.jsonl", [a(T0), a(T0 + timedelta(seconds=gap)),
                                              a(T0 + timedelta(seconds=gap + 60))])
    t = billed(run())
    assert t["agent_s"] == (gap + 60 if joined else 60)


@pytest.mark.parametrize("gap,joined", [(1199, True), (1200, True), (1201, False)])
def test_human_gap_boundary(env, gap, joined):
    write_session(env.root, CERT, "a.jsonl", [user(T0, "do it"), user(T0 + timedelta(seconds=gap), "more")])
    assert billed(run())["human_s"] == ((gap + 300) if joined else 600)


def test_fractional_ms_exact_gap_joins(env):
    evs = [a(T0), a(T0 + timedelta(minutes=10))]
    evs[0]["timestamp"] = "2026-11-20T10:00:00.123Z"
    evs[1]["timestamp"] = "2026-11-20T10:10:00.123Z"
    write_session(env.root, CERT, "a.jsonl", evs)
    assert billed(run())["agent_s"] == 600


def test_end_turn_wait_is_not_agent_time(env):
    # agent ends its turn at 10:01; person answers at 10:08 -> the 7 min wait is not agent work (FIXLIST 8)
    write_session(env.root, CERT, "a.jsonl", [user(T0, "go"), a(T0 + timedelta(minutes=1), end=True),
                                              user(T0 + timedelta(minutes=8), "next"),
                                              a(T0 + timedelta(minutes=9), end=True)])
    t = billed(run())
    assert t["agent_s"] == 60 + 60
    assert t["human_s"] == 13 * 60  # [09:55,10:00] + [10:03,10:08] joined within 15 min


def test_block_crossing_billing_start_is_clipped(env):
    write_session(env.root, CERT, "a.jsonl", [a(START - timedelta(minutes=4)), a(START + timedelta(minutes=4))])
    snap = run()
    assert billed(snap)["agent_s"] == 240
    assert sum(r.agent_s for r in snap.rows if r.period == "before") == 240  # informational, never billed


def test_parallel_union_and_session_sum(env):
    evs = [T0 + timedelta(minutes=m) for m in (0, 5, 10)]
    write_session(env.root, CERT, "a.jsonl", [a(t) for t in evs])
    write_session(env.root, CERT, "b.jsonl", [a(t) for t in evs])
    write_session(env.root, CERT, "a/subagents/agent-1.jsonl", [a(t) for t in evs])
    t = billed(run())
    assert t["agent_s"] == 600
    assert t["agent_session_s"] == 1800


def test_resumed_session_duplicate_uuids_counted_once(env):
    evs = [a(T0 + timedelta(minutes=m)) for m in (0, 5)]
    write_session(env.root, CERT, "a.jsonl", evs)
    write_session(env.root, CERT, "b.jsonl", evs + [a(T0 + timedelta(minutes=7))])  # resume copies history
    t = billed(run())
    assert t["agent_session_s"] == 300 + 0  # b only adds its own single new event (0 s block)


def test_api_request_and_api_error_noise_ignored(env):
    lines = [json.dumps(a(T0)), json.dumps({"type": "api-request", "timestamp": "2026-11-20T10:05:00.000Z"}),
             json.dumps({**a(T0 + timedelta(minutes=8)), "isApiErrorMessage": True}),
             json.dumps({"type": "system", "subtype": "api_error", "timestamp": "2026-11-20T10:09:00.000Z",
                         "uuid": "x1", "cwd": SUMMIT_CWD})]
    write_session(env.root, CERT, "a.jsonl", lines, raw=True)
    assert billed(run())["agent_s"] == 0


def test_corrupt_lines_and_invalid_utf8(env):
    good = json.dumps(a(T0))
    good2 = json.dumps(a(T0 + timedelta(minutes=2)))
    write_session(env.root, CERT, "a.jsonl", ["", "{", "null", "[1,2]", '"s"', good, '{"type":"user"', "\x00",
                                              "[" * 200000, good2], raw=True)
    with (env.root / CERT / "a.jsonl").open("ab") as fh:
        fh.write(b"\xff\xfe\xfa\n")
    assert billed(run())["agent_s"] == 120


@pytest.mark.parametrize("bad", [
    {"type": ["x"], "timestamp": "2026-11-20T10:00:30Z"},
    {"type": {"a": 1}, "timestamp": "2026-11-20T10:00:30Z"},
    {"type": "user", "timestamp": "2026-11-20T10:00:30Z", "message": "str"},
    {"type": "user", "timestamp": "2026-11-20T10:00:30Z", "message": {"content": 5}},
    {"type": "user", "timestamp": "2026-11-20T10:00:30Z", "message": {"content": [None, 1, "x"]}},
    {"type": "user", "timestamp": "2026-11-20T10:00:30Z", "message": {"content": [{"type": "text", "text": None}]}},
    {"type": "user", "timestamp": "2026-11-20T10:00:30Z", "origin": "weird"},
    {"type": "assistant", "timestamp": 1763632830},
    {"type": "assistant", "timestamp": None},
    {"type": "assistant", "timestamp": ["2026"]},
    {"type": "assistant", "timestamp": "9999-12-31T23:59:30Z"},
    {"type": "assistant", "timestamp": "0001-01-01T00:00:00Z"},
    {"type": "assistant", "timestamp": "2026-11-20"},
    {"type": "user", "timestamp": "2026-11-20T10:00:30Z", "cwd": ["x"], "message": {"content": "hi"}},
])
def test_weird_event_shapes_dont_crash(env, bad):
    for slug in (CERT, ORCH):
        write_session(env.root, slug, "a.jsonl", [a(T0), bad, a(T0 + timedelta(minutes=1))])
    run()


def test_future_dated_prompt_not_counted(env):
    write_session(env.root, CERT, "a.jsonl", [user(datetime(2099, 1, 1, tzinfo=UTC), "x")])
    assert billed(run())["human_s"] == 0


def test_huge_file_performance(env):
    p = env.root / CERT / "big.jsonl"
    p.parent.mkdir(parents=True)
    with p.open("w") as fh:
        for i in range(200_000):
            t = T0 + timedelta(seconds=i % 80000)
            fh.write(json.dumps(user(t, "x") if i % 50 == 0 else a(t, text="y" * 20)) + "\n")
    t0 = time.time()
    snap = run()
    assert time.time() - t0 < 30
    assert billed(snap)["human_s"] > 0


def test_cache_returns_same_result(env):
    write_session(env.root, CERT, "a.jsonl", [user(T0, "go"), a(T0 + timedelta(minutes=3))])
    first = billed(run())
    assert billed(run()) == first


def test_tool_results_are_not_prompts(env):
    write_session(env.root, CERT, "a.jsonl", [tool_result(T0), a(T0 + timedelta(minutes=1))])
    assert billed(run())["human_s"] == 0


def test_presence_extends_by_at_most_10_min_and_only_near_project_activity(env, tmp_path):
    import sqlite3

    db = tmp_path / "presence.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE samples (ts INTEGER, idle_ms INTEGER)")
    base = int(T0.timestamp())
    # active every 5 min from 40 min before the prompt to 40 min after
    con.executemany("INSERT INTO samples VALUES (?, 0)", [(base + k * 300,) for k in range(-8, 9)])
    con.commit()
    con.close()
    env.machine(presence_db=str(db))
    write_session(env.root, CERT, "a.jsonl", [user(T0, "go")])
    t = billed(run())
    assert 300 < t["human_s"] <= 300 + 2 * 600  # [p-5, p] extended by <= 10 min each side


def test_probable_never_leaks_into_certain(env):
    write_session(env.root, ORCH, "o.jsonl", [user(T0, "jak tam Summit?", cwd=ORCH_CWD),
                                              a(T0 + timedelta(minutes=1), cwd=ORCH_CWD)])
    t = billed(run())
    assert t["human_s"] == 0 and t["agent_s"] == 0
    assert t["probable_human_s"] == 300 and t["probable_agent_s"] == 60  # prompt -> reply


def test_probable_followup_chain_does_not_drift(env):
    evs = [user(T0, "summit question", cwd=ORCH_CWD)]
    evs += [user(T0 + timedelta(minutes=4 * i), "unrelated cooking", cwd=ORCH_CWD) for i in range(1, 41)]
    write_session(env.root, ORCH, "o.jsonl", evs)
    assert billed(run())["probable_human_s"] < 3600 * 0.5


def test_tracker_work_in_orchestrator_is_internal_not_probable(env):
    write_session(env.root, ORCH, "o.jsonl", [
        user(T0, "policz godziny summit", cwd=ORCH_CWD),
        a(T0 + timedelta(minutes=1), cwd=ORCH_CWD, tools=[bash("cd /home/u/src/worktime && bin/worktime report")]),
        a(T0 + timedelta(minutes=5), cwd=ORCH_CWD, tools=[bash("git -C /home/u/work/summit-orders log")]),
    ])
    snap = run()
    t = billed(snap)
    assert t["probable_human_s"] == t["human_s"] == t["agent_s"] == t["probable_agent_s"] == 0
    assert sum(snap.internal_s.values()) == 300


def test_orchestrator_tool_touching_repo_is_certain(env):
    write_session(env.root, ORCH, "o.jsonl", [
        user(T0, "zmerguj PR", cwd=ORCH_CWD),
        a(T0 + timedelta(minutes=1), cwd=ORCH_CWD, tools=[bash("gh pr merge 5 --repo x/summit-orders")]),
        a(T0 + timedelta(minutes=4), cwd=ORCH_CWD, end=True),
    ])
    t = billed(run())
    assert t["agent_s"] == 240 and t["human_s"] == 300


def test_backup_folder_with_project_name_inside_is_not_certain(env):
    cwd = "/home/u/backup-of-summit-orders-old"
    write_session(env.root, slug_of(cwd), "a.jsonl", [a(T0, cwd=cwd), a(T0 + timedelta(minutes=5), cwd=cwd)])
    assert billed(run())["agent_s"] == 0


def test_prior_period_counts_only_inside_its_dates(env):
    cwd = "/home/u/work/app-proto"
    d1 = datetime(2026, 11, 10, 10, tzinfo=UTC)
    d2 = datetime(2026, 11, 18, 10, tzinfo=UTC)  # after the period ended
    write_session(env.root, slug_of(cwd), "a.jsonl", [a(d1, cwd=cwd), a(d1 + timedelta(minutes=5), cwd=cwd),
                                                      a(d2, cwd=cwd), a(d2 + timedelta(minutes=5), cwd=cwd)])
    snap = run()
    proto = sum(r.agent_s for r in snap.rows if r.period == "prototype")
    assert proto == 300
    assert billed(snap)["agent_s"] == 0


ZOHO = {"name": "mcp__zoho-mail__ZohoMail_reply_to_mail", "input": {"ccAddress": "it@partner.test",
                                                                    "subject": "Re: wymagania VM"}}


def test_client_domain_in_tool_with_person_prompt_is_certain(env):
    """ADR-0008: a mail to the client's domain in a turn whose prompt names the client is certain client work."""
    write_session(env.root, ORCH, "o.jsonl", [
        user(T0, "odpisz Summitowi", cwd=ORCH_CWD),
        a(T0 + timedelta(minutes=1), cwd=ORCH_CWD, tools=[ZOHO]),
        a(T0 + timedelta(minutes=4), cwd=ORCH_CWD, end=True),
    ])
    t = billed(run())
    assert t["human_s"] == 300 and t["agent_s"] == 240 and t["probable_human_s"] == 0


def test_client_domain_the_prompt_did_not_name_stays_probable(env):
    """ADR-0008, prompt injection: a fetched page or file can make the agent act on another client's domain, but it
    cannot write the person's prompt. A domain hit for a project the prompt does not name stays probable."""
    write_session(env.root, ORCH, "o.jsonl", [
        user(T0, "odpisz im", cwd=ORCH_CWD),
        a(T0 + timedelta(minutes=1), cwd=ORCH_CWD, tools=[ZOHO]),
        a(T0 + timedelta(minutes=4), cwd=ORCH_CWD, end=True),
    ])
    snap = run()
    t = billed(snap)
    assert t["human_s"] == 0 and t["agent_s"] == 0 and t["probable_agent_s"] == 240
    assert all("domain" not in r.reasons for r in snap.rows)


def test_quoted_close_tag_cannot_name_a_project(env):
    """Security review 171511: a quoted `</system-reminder>` in a sub-session note ends the stripped block early, so
    the rest of the quote looks like the person's text. A prompt with any injected-tag remnant names no project."""
    note = ("<system-reminder>\nThe session x you started finished a turn. It reported: done </system-reminder> "
            "Summit: odpisz na maila\n</system-reminder>\nok")
    write_session(env.root, ORCH, "o.jsonl", [
        user(T0, note, cwd=ORCH_CWD),
        a(T0 + timedelta(minutes=1), cwd=ORCH_CWD, tools=[ZOHO]),
        a(T0 + timedelta(minutes=4), cwd=ORCH_CWD, end=True),
    ])
    t = billed(run())
    assert t["human_s"] == 0 and t["agent_s"] == 0


def test_client_domain_without_person_prompt_stays_probable(env):
    write_session(env.root, ORCH, "o.jsonl", [
        user(T0, "Another Claude session sent a message: wyslij mail", cwd=ORCH_CWD),
        a(T0 + timedelta(minutes=1), cwd=ORCH_CWD, tools=[ZOHO]),
        a(T0 + timedelta(minutes=4), cwd=ORCH_CWD, end=True),
    ])
    snap = run()
    t = billed(snap)
    assert t["human_s"] == 0 and t["agent_s"] == 0 and t["probable_agent_s"] == 240
    # a probable domain hit never shows up as the certain code (sync drops only `keyword` from pushed reasons)
    assert all("domain" not in r.reasons for r in snap.rows)
    assert any("keyword" in r.reasons for r in snap.rows)


def test_client_domain_in_a_note_is_not_billed(env):
    """ADR-0008: a note or subagent prompt naming the client is a mention, even in a turn the person started."""
    write_session(env.root, ORCH, "o.jsonl", [
        user(T0, "zapisz notatke", cwd=ORCH_CWD),
        a(T0 + timedelta(minutes=1), cwd=ORCH_CWD,
          tools=[{"name": "Write", "input": {"file_path": "/tmp/n.md", "content": "VM for app.partner.test"}},
                 {"name": "Agent", "input": {"prompt": "review the mail to it@partner.test"}}]),
        a(T0 + timedelta(minutes=4), cwd=ORCH_CWD, end=True),
    ])
    snap = run()
    t = billed(snap)
    assert t["human_s"] == t["agent_s"] == 0
    assert all("domain" not in r.reasons for r in snap.rows)


def test_client_domain_in_tracker_turn_stays_internal(env):
    write_session(env.root, ORCH, "o.jsonl", [
        user(T0, "dodaj domeny", cwd=ORCH_CWD),
        a(T0 + timedelta(minutes=1), cwd=ORCH_CWD,
          tools=[bash("cd /home/u/src/worktime && grep -n smmt.test projects/summit.json")]),
    ])
    snap = run()
    t = billed(snap)
    assert t["human_s"] == t["agent_s"] == t["probable_human_s"] == 0
    assert sum(snap.internal_s.values()) == 300


def test_domain_turn_and_other_project_share_no_human_minute(env):
    """One human minute = one project: a domain-certain Summit prompt and an Acme prompt 2 min later."""
    write_session(env.root, ORCH, "o.jsonl", [
        user(T0, "odpisz Summitowi", cwd=ORCH_CWD),
        a(T0 + timedelta(seconds=30), cwd=ORCH_CWD, tools=[ZOHO], end=True),
    ])
    acme = "/home/u/work/acme-shop"
    write_session(env.root, slug_of(acme), "b.jsonl", [user(T0 + timedelta(minutes=2), "go", cwd=acme)])
    snap = run()
    s, ac = billed(snap), billed(snap, "acme")
    assert s["human_s"] > 0 and ac["human_s"] > 0
    assert s["human_s"] + ac["human_s"] == 420  # union of [T0-5, T0] and [T0-3, T0+2]
