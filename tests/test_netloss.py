"""Time lost to the network, "stracone przez sieć" (plan 3.10, ADR-0007)."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from tests.conftest import SUMMIT_CWD, T0, assistant, iso, slug_of, tool_result, user, write_session
from worktime import engine, netloss, netloss_sources, setup, sync
from worktime.cli import main
from worktime.netloss import (
    API_GAP_CAP_S,
    COL_API_AGENTS,
    COL_API_HUMAN,
    COL_LINK,
    COL_PROBE,
    COL_TOTAL,
    LINK_CAP_S,
    ApiGap,
    FileTimeline,
    WorkSpan,
)

UTC0 = ZoneInfo("UTC")
B = T0.timestamp()


def net_error(t: datetime, text: str = "API Error: Connection dropped (ECONNRESET).") -> dict:
    """Final failure line, as Claude Code writes it (2026-11-21 transcripts)."""
    return {"parentUuid": None, "isSidechain": False, "type": "assistant", "uuid": f"e-{t.timestamp()}",
            "timestamp": iso(t), "cwd": SUMMIT_CWD, "isApiErrorMessage": True, "error": "server_error",
            "message": {"model": "<synthetic>", "role": "assistant", "content": [{"type": "text", "text": text}]}}


def retry(t: datetime, code: str = "ECONNRESET") -> dict:
    """Retry line written before a request is retried (also when the retry later succeeds)."""
    return {"parentUuid": None, "isSidechain": False, "type": "system", "subtype": "api_error", "level": "error",
            "uuid": f"r-{t.timestamp()}", "timestamp": iso(t), "cwd": SUMMIT_CWD,
            "error": {"message": "Connection error.", "connection": {"code": code}}, "retryAttempt": 1}


# ----------------------------------------------------------------------------- pure core

@pytest.mark.parametrize("text,net", [
    ("API Error: Can't reach the API server — check your internet or DNS (EAI_AGAIN)", True),
    ("API Error: Connection dropped (ECONNRESET). A VPN ...", True),
    ("API Error: No response from API (waited 3m)", True),
    ("API Error: 429 rate_limit_error", False),
    ("API Error: 529 overloaded_error", False),
    ("", False),
])
def test_network_error_class(text, net):
    assert netloss.is_network_error(text) is net


def test_median_reply_time():
    t = FileTimeline("k", False, inputs=[B, B + 100, B + 200], replies=[B + 4, B + 110, B + 206])
    assert netloss.median_reply_s(t) == 6
    assert netloss.median_reply_s(FileTimeline("k", False)) == 0.0


def test_api_gap_minus_median_retries_counted_once():
    t = FileTimeline("k", False, inputs=[B, B + 1000], replies=[B + 10, B + 1010, B + 1300],
                     errors=[B + 1100, B + 1150, B + 1200])
    (g,) = netloss.api_gaps(t)
    assert (g.error_ts, g.raw_s, g.lost_s) == (B + 1100, 200, 190)


def test_api_gap_capped_and_needs_a_later_reply():
    t = FileTimeline("k", False, replies=[B + 5 * 3600], errors=[B])
    assert netloss.api_gaps(t)[0].raw_s == API_GAP_CAP_S
    assert netloss.api_gaps(FileTimeline("k", False, replies=[B - 10], errors=[B])) == []


def test_link_down_pairs_repeats_restart_and_cap():
    ev = [(B, False), (B + 5, False), (B + 30, True), (B + 100, False), (B + 120, True), (B + 500, False)]
    assert netloss.link_down(ev, hi=B + 10 * 3600) == [(B, B + 30), (B + 100, B + 120), (B + 500, B + 500 + LINK_CAP_S)]
    assert netloss.link_down([(B, False)], hi=B + 60) == [(B, B + 60)]
    assert netloss.link_down([(B, True)], hi=B + 60) == []


def test_probe_down_merges_failed_samples():
    s = [(B + 300, False), (B + 600, False), (B + 900, True), (B + 1500, False)]
    assert netloss.probe_down(s) == [(B, B + 600), (B + 1200, B + 1500)]


def test_day_seconds_attributes_and_intersects_with_work():
    spans = [WorkSpan("main", "summit", B, B + 3600), WorkSpan("agent", "summit", B, B + 3600),
             WorkSpan("other", "acme", B + 7200, B + 9000)]
    gaps = [ApiGap("main", False, B + 100, 300, 240),
            ApiGap("agent", True, B + 100, 300, 240), ApiGap("agent", True, B + 100, 300, 240),
            ApiGap("main", False, B + 5000, 300, 240)]  # outside every span of its session: not attributed
    link = [(B - 600, B + 60), (B + 4000, B + 7300)]  # only the parts inside work count
    probe = [(B + 3500, B + 3700)]
    out = netloss.day_seconds(gaps, link, probe, spans, {"summit": UTC0, "acme": UTC0})
    st = out[("summit", "2026-11-20")]
    assert st[COL_API_HUMAN] == 240
    assert st[COL_API_AGENTS] == 480  # two agents waiting at the same time = twice the agent time
    assert st[COL_LINK] == 60 and st[COL_PROBE] == 100
    assert st[COL_TOTAL] == 60 + 240 + 100  # union: overlapping waits are counted once
    assert out[("acme", "2026-11-20")] == {COL_LINK: 100, COL_TOTAL: 100}


def test_day_seconds_ignores_unknown_targets_and_zero_loss():
    spans = [WorkSpan("s", "internal", B, B + 99)]
    assert netloss.day_seconds([ApiGap("s", False, B, 5, 0)], [(B, B + 50)], [], spans, {"summit": UTC0}) == {}


# ----------------------------------------------------------------------------- transcript reader

def test_read_transcripts_finds_gaps_skips_other_errors_and_uses_cache(tmp_path):
    root = tmp_path / "projects"
    slug = slug_of(SUMMIT_CWD)
    t = [T0 + timedelta(seconds=s) for s in range(0, 4000, 10)]
    write_session(root, slug, "s.jsonl", [
        user(t[0], "go"), assistant(t[1]), tool_result(t[2]), assistant(t[3]),
        retry(t[10]), net_error(t[12]), user(t[30], "again"), assistant(t[31]),
        net_error(t[50], "API Error: 429 rate_limit_error"), assistant(t[60])])
    write_session(root, slug, "s/subagents/agent-a1.jsonl", [user(t[0], "task"), assistant(t[1])])
    cache = tmp_path / "cache.json"
    gaps, st = netloss_sources.read_transcripts((root,), B - 1, B + 9999, cache)
    assert st.status == "ok" and st.count == 1 and st.detail == "2 plików"
    (g,) = gaps
    assert g.key == f"{slug}/s.jsonl" and not g.subagent
    assert g.error_ts == t[10].timestamp() and g.raw_s == 210 and g.lost_s == 200  # median reply 10 s
    assert json.loads(cache.read_text(encoding="utf-8"))["files"][str(root / slug / "s.jsonl")][1]  # cached
    # cached results are reused (file unchanged) and filtered by the window
    assert netloss_sources.read_transcripts((root,), B + 200, B + 9999, cache)[0] == []
    # a changed file is read again
    f = root / slug / "s.jsonl"
    with f.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(net_error(t[70])) + "\n" + json.dumps(assistant(t[80])) + "\n")
    os.utime(f, (t[80].timestamp(), t[80].timestamp() + 1))
    assert len(netloss_sources.read_transcripts((root,), B - 1, B + 9999, cache)[0]) == 2
    # a rule change (other fingerprint) re-reads unchanged files instead of mixing old and new rules
    data = json.loads(cache.read_text(encoding="utf-8"))
    for v in data["files"].values():
        v[1] = [[B, 1.0, 999.0]]
    data["v"] = "old-rules"
    cache.write_text(json.dumps(data), encoding="utf-8")
    assert all(g.lost_s != 999.0 for g in netloss_sources.read_transcripts((root,), B - 1, B + 9999, cache)[0])


def test_read_transcripts_skips_old_files_and_survives_garbage(tmp_path):
    root = tmp_path / "projects"
    f = write_session(root, "x", "old.jsonl", [retry(T0), assistant(T0 + timedelta(seconds=30))])
    os.utime(f, (B - 86400, B - 86400))
    write_session(root, "x", "bad.jsonl", ['{"subtype":"api_error" broken', "\xff", "[]"], raw=True)
    gaps, st = netloss_sources.read_transcripts((root, tmp_path / "missing"), B - 10, B + 99, tmp_path / "c.json")
    assert gaps == [] and st.status == "ok" and st.detail == "1 plików"


# ----------------------------------------------------------------------------- Wi-Fi journal

def _jl(ts: float, msg: str) -> str:
    return json.dumps({"__REALTIME_TIMESTAMP": str(int(ts * 1e6)), "MESSAGE": msg})


def test_parse_journal_keeps_only_link_events():
    lines = [_jl(B, "wlp194s0: CTRL-EVENT-DISCONNECTED bssid=aa:bb reason=4"),
             _jl(B + 3, "wlp194s0: CTRL-EVENT-SCAN-STARTED"),
             _jl(B + 9, "wlp194s0: CTRL-EVENT-CONNECTED - Connection to aa:bb completed"),
             _jl(B + 20, "Successfully initialized wpa_supplicant"), "not json", json.dumps({"MESSAGE": 1})]
    assert netloss_sources.parse_journal(lines) == [(B, False), (B + 9, True), (B + 20, True)]


def test_read_link_runs_journalctl_and_fails_soft(monkeypatch):
    import sys

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(netloss_sources.shutil, "which", lambda n: "/usr/bin/journalctl")
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, _jl(B, "w: CTRL-EVENT-DISCONNECTED") + "\n", "")

    monkeypatch.setattr(netloss_sources.subprocess, "run", fake_run)
    ev, st = netloss_sources.read_link(B - 10, B + 10)
    assert ev == [(B, False)] and st.status == "ok" and st.count == 1
    assert seen["cmd"][1:3] == ["-t", "wpa_supplicant"]

    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 20)

    monkeypatch.setattr(netloss_sources.subprocess, "run", boom)
    assert netloss_sources.read_link(B, B + 1)[1].status == "error"
    monkeypatch.setattr(netloss_sources.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", ""))
    ev, st = netloss_sources.read_link(B, B + 1)  # exit 0 but nothing at all: no journal access or iwd
    assert ev == [] and st.status == "unavailable" and "wpa_supplicant" in st.detail
    monkeypatch.setattr(netloss_sources.shutil, "which", lambda n: None)
    assert netloss_sources.read_link(B, B + 1)[1].status == "unavailable"


# ----------------------------------------------------------------------------- probe

def test_probe_record_read_and_prune(tmp_path, monkeypatch):
    log = tmp_path / "net-probe.jsonl"
    netloss_sources.record_probe(True, now=B, path=log)
    netloss_sources.record_probe(False, now=B + 300, path=log)
    with log.open("a", encoding="utf-8") as fh:
        fh.write("garbage\n")
    rows, st = netloss_sources.read_probe(B - 1, B + 999, path=log)
    assert rows == [(B, True), (B + 300, False)] and st.status == "ok" and st.count == 1 and "1 złych" in st.detail
    keep = netloss_sources.PROBE_KEEP_S
    netloss_sources.record_probe(True, now=B + keep + 3600, path=log)  # oldest not yet a day past retention: kept
    assert len(log.read_text(encoding="utf-8").splitlines()) == 4
    netloss_sources.record_probe(True, now=B + keep + 86400 + 200, path=log)  # pruned by AGE, not by size
    kept = [json.loads(x)["ts"] for x in log.read_text(encoding="utf-8").splitlines()]
    assert kept == [B + keep + 3600, B + keep + 86400 + 200]
    assert netloss_sources.read_probe(0, 1, path=tmp_path / "none")[1].status == "unavailable"


def test_corrupt_first_probe_line_does_not_block_pruning(tmp_path):
    log = tmp_path / "net-probe.jsonl"
    log.write_text("garbage\n" + json.dumps({"ts": B, "ok": True}) + "\n", encoding="utf-8")
    now = B + netloss_sources.PROBE_KEEP_S + 2 * 86400
    netloss_sources.record_probe(False, now=now, path=log)
    assert [json.loads(x)["ts"] for x in log.read_text(encoding="utf-8").splitlines()] == [now]


def test_net_probe_cli_skips_a_sample_when_the_log_is_locked(env, monkeypatch, capsys):
    from worktime.fsutil import LockTimeout

    def locked(*a, **k):
        raise LockTimeout("busy")

    monkeypatch.setattr(netloss_sources, "probe_once", lambda *a, **k: True)
    monkeypatch.setattr(netloss_sources, "record_probe", locked)
    assert main(["net-probe"]) == 1  # worktime-net.service has no OnFailure: exit 1 only marks the skipped sample
    assert "próbka pominięta" in capsys.readouterr().err


def test_stale_probe_log_is_not_reported_as_no_loss(tmp_path):
    log = tmp_path / "net-probe.jsonl"
    netloss_sources.record_probe(True, now=B, path=log)
    st = netloss_sources.read_probe(B - 10, B + 2 * 3600, path=log)[1]
    assert st.status == "unavailable" and "2 h temu" in st.detail


def test_probe_once_offline(monkeypatch):
    def refuse(*a, **k):
        raise OSError("EAI_AGAIN")

    monkeypatch.setattr(netloss_sources.socket, "create_connection", refuse)
    assert netloss_sources.probe_once() is False


def test_net_probe_cli_writes_a_sample(env, monkeypatch, capsys):
    monkeypatch.setattr(netloss_sources, "probe_once", lambda *a, **k: False)
    assert main(["net-probe"]) == 0
    assert "brak połączenia" in capsys.readouterr().out
    assert json.loads((env.base / "state" / "net-probe.jsonl").read_text(encoding="utf-8"))["ok"] is False


def test_setup_installs_the_probe_timer():
    units = setup.unit_texts(setup.cfg.REPO_ROOT, "/usr/bin/python3")
    assert "net-probe --quiet" in units["worktime-net.service"]
    assert "OnCalendar=*:0/5" in units["worktime-net.timer"]
    assert "worktime-net.timer" in setup.UNITS


# ----------------------------------------------------------------------------- report

def _session_with_outage(env) -> None:
    t = [T0 + timedelta(seconds=s) for s in range(0, 4000, 10)]
    write_session(env.root, slug_of(SUMMIT_CWD), "s.jsonl", [
        user(t[0], "zrob summit"), assistant(t[1]), tool_result(t[2]), assistant(t[3]),
        retry(t[10]), net_error(t[12]), user(t[30], "dalej"), assistant(t[31]), tool_result(t[32]),
        assistant(t[33], end=True)])


def test_report_writes_network_section_and_csv(env, tmp_path):
    _session_with_outage(env)
    out = tmp_path / "out"
    assert main(["report", "--project", "summit", "--out", str(out), "--no-freeze"]) == 0
    md = (out / "summit-report.md").read_text(encoding="utf-8")
    assert "Stracone przez sieć (NIE wliczone, NIE odjęte)" in md
    assert "| 2026-11-20 | 0:03 | 0:00 | 0:00 | 0:00 | 0:03 |" in md  # 200 s lost in the human session
    assert "sieć: błędy API" in md and "sieć: sonda" in md
    rows = (out / "summit-network.csv").read_text(encoding="utf-8").splitlines()
    assert rows[1] == "2026-11-20,0.05,0.00,0.00,0.00,0.05"


def test_network_loss_never_changes_billing_or_push(env, tmp_path, monkeypatch):
    """Same transcripts with and without the network sources: billed/probable CSVs and the pushed docs are byte-
    identical, while the loss demonstrably was found (otherwise this test would prove nothing)."""
    _session_with_outage(env)
    now = T0.timestamp() + 86400

    def run(tag: str) -> tuple[dict, dict]:
        out = tmp_path / tag
        assert main(["report", "--project", "summit", "--out", str(out), "--no-freeze"]) == 0
        files = {f.name: f.read_bytes() for f in out.iterdir() if f.name != "summit-report.md"}
        docs = sync.export_docs(engine.run(now=now, freeze=False), [], now)
        docs.get("heartbeat.json", {}).pop("generated_at", None)
        return files, docs

    on_files, on_docs = run("on")
    monkeypatch.setattr(netloss_sources, "collect", lambda *a: ([], [], [], []))
    off_files, off_docs = run("off")
    net_on, net_off = on_files.pop("summit-network.csv").decode(), off_files.pop("summit-network.csv").decode()
    assert len(net_off.splitlines()) == 1 and "0.05" in net_on
    assert len(on_files["summit-daily.csv"].splitlines()) > 1
    assert off_files == on_files
    assert json.dumps(off_docs, sort_keys=True) == json.dumps(on_docs, sort_keys=True)


def test_link_drop_outside_work_is_not_a_loss(env, tmp_path, monkeypatch):
    _session_with_outage(env)
    far = (datetime(2026, 11, 20, 18, 0, tzinfo=UTC).timestamp())
    monkeypatch.setattr(netloss_sources, "read_link", lambda lo, hi: (
        [(far, False), (far + 600, True), (B + 5, False), (B + 65, True)],
        netloss_sources.SourceStatus("sieć: Wi-Fi", "ok")))
    out = tmp_path / "out"
    assert main(["report", "--project", "summit", "--out", str(out), "--no-freeze"]) == 0
    row = (out / "summit-network.csv").read_text(encoding="utf-8").splitlines()[1].split(",")
    assert row[3] == "0.02"  # only the 60 s drop inside the session counts, not the evening one


def test_presence_gates_link_probe_and_human_gaps_not_agents():
    """2026-11-16: suspends dropped Wi-Fi inside open session spans; only time at an awake machine may count."""
    spans = [WorkSpan("main", "summit", B, B + 3600), WorkSpan("agent", "summit", B, B + 3600)]
    gaps = [ApiGap("main", False, B + 100, 600, 600), ApiGap("agent", True, B + 100, 600, 600)]
    link = [(B + 1000, B + 3000)]  # e.g. a suspend
    present = [(B, B + 400), (B + 2900, B + 3600)]
    st = netloss.day_seconds(gaps, link, [], spans, {"summit": UTC0}, present)[("summit", "2026-11-20")]
    assert st[COL_API_HUMAN] == 300 and st[COL_API_AGENTS] == 600 and st[COL_LINK] == 100
    assert netloss.day_seconds([], link, [], spans, {"summit": UTC0}, [])  == {}


def test_dns_failure_with_the_link_up_is_seen_only_by_the_probe(monkeypatch):
    """2026-11-22 14:15:52 UTC: sync failed resolving github.com while Wi-Fi stayed up (no wpa/NM event). The journal
    alone reports no loss; the DNS + TLS probe is the source that sees it."""
    failed_sync = datetime(2026, 11, 22, 14, 15, 52, tzinfo=UTC).timestamp()

    def no_dns(*a, **k):
        raise netloss_sources.socket.gaierror(-3, "Temporary failure in name resolution")

    monkeypatch.setattr(netloss_sources.socket, "create_connection", no_dns)
    assert netloss_sources.probe_once() is False  # a DNS failure is a failed sample, not an exception
    tick = failed_sync - failed_sync % netloss.PROBE_PERIOD_S + netloss.PROBE_PERIOD_S  # next 5-min timer run
    samples = [(tick - netloss.PROBE_PERIOD_S, True), (tick, False), (tick + netloss.PROBE_PERIOD_S, True)]
    probe = netloss.probe_down(samples)
    assert any(lo <= failed_sync <= hi for lo, hi in probe)
    link = netloss.link_down([], tick + 3600)  # no disconnect in the journal
    assert link == []
    spans = [WorkSpan("main", "summit", failed_sync - 1800, failed_sync + 1800)]
    day = netloss.day_seconds([], link, probe, spans, {"summit": UTC0})[("summit", "2026-11-22")]
    assert COL_LINK not in day and day[COL_PROBE] == netloss.PROBE_PERIOD_S == day[COL_TOTAL]


def test_hung_resolver_is_a_failed_sample_within_the_deadline(monkeypatch):
    """getaddrinfo ignores the socket timeout (review 2026-11-22): a hung DNS must still end as ok=False in time."""
    import time as _t

    def hang(*a, **k):
        _t.sleep(2)
        raise OSError("late")

    monkeypatch.setattr(netloss_sources.socket, "create_connection", hang)
    t0 = _t.monotonic()
    assert netloss_sources.probe_once(deadline=0.2) is False
    assert _t.monotonic() - t0 < 1.5


def test_probe_status_off_linux_says_unsupported(tmp_path, monkeypatch):
    monkeypatch.setattr(netloss_sources.sys, "platform", "win32")
    st = netloss_sources.read_probe(0, 1, path=tmp_path / "none")[1]
    assert st.status == "unavailable" and "tylko na Linuksie" in st.detail


def test_failed_pruning_is_reported_not_silent(tmp_path, monkeypatch, capsys):
    log = tmp_path / "net-probe.jsonl"
    netloss_sources.record_probe(True, now=B, path=log)

    def broken(*a, **k):
        raise OSError("disk")

    monkeypatch.setattr(netloss_sources, "read_jsonl", broken)
    netloss_sources.record_probe(True, now=B + netloss_sources.PROBE_KEEP_S + 3 * 86400, path=log)
    assert "przycinanie logu pominięte (OSError)" in capsys.readouterr().err
    assert len(log.read_text(encoding="utf-8").splitlines()) == 2  # the new sample is kept


def test_unreadable_module_source_does_not_break_the_fingerprint(tmp_path):
    assert netloss_sources._source_hash(str(tmp_path / "missing.py")) == "no-source"
    assert len(netloss_sources._source_hash(netloss.__file__)) == 64
