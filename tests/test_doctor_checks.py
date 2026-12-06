"""The four freshness checks of `worktime doctor` (design 2026-11-21): pure functions, injected readers."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from worktime import doctor
from worktime.assemble import DayRow
from worktime.store import ProposalRow, load_seen, save_proposal

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC).timestamp()


def _db(path, ts_list):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE samples (ts INTEGER PRIMARY KEY, idle_ms INTEGER)")
    con.executemany("INSERT INTO samples VALUES (?, 0)", [(int(t),) for t in ts_list])
    con.commit()
    con.close()
    return path


def test_presence_not_configured_is_ok_for_windows():
    assert doctor.check_presence(None, NOW, NOW)["status"] == "ok"


def test_presence_fresh_ok(tmp_path):
    db = _db(tmp_path / "p.db", [NOW - 300])
    c = doctor.check_presence(db, NOW, NOW)
    assert c["status"] == "ok" and c["age_s"] == 300


def test_presence_stale_while_active_is_error(tmp_path):
    db = _db(tmp_path / "p.db", [NOW - 3600])
    assert doctor.check_presence(db, NOW - 60, NOW)["status"] == "error"


def test_presence_stale_without_activity_is_ok(tmp_path):
    db = _db(tmp_path / "p.db", [NOW - 3600])
    assert doctor.check_presence(db, NOW - 7200, NOW)["status"] == "ok"
    assert doctor.check_presence(db, None, NOW)["status"] == "ok"


def test_presence_missing_or_broken_file_is_error(tmp_path):
    assert doctor.check_presence(tmp_path / "nope.db", NOW, NOW)["status"] == "error"
    bad = tmp_path / "bad.db"
    bad.write_text("not sqlite")
    assert doctor.check_presence(bad, NOW, NOW)["status"] == "error"


def test_presence_empty_db(tmp_path):
    db = _db(tmp_path / "p.db", [])
    assert doctor.check_presence(db, NOW, NOW)["status"] == "error"
    assert doctor.check_presence(db, None, NOW)["status"] == "warn"


def _marker(age_s, ok=True):
    return {"at": datetime.fromtimestamp(NOW - age_s, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "ok": ok}


def test_daily_report_recent_marker_ok():
    assert doctor.check_daily_report(NOW, _marker(3600), None)["status"] == "ok"


def test_daily_report_older_than_26h_error_when_scheduled():
    unit = {"result": "success", "exit_ts": NOW - 27 * 3600}  # the scheduled unit itself is stale
    assert doctor.check_daily_report(NOW, _marker(27 * 3600), unit)["status"] == "error"


def test_daily_report_stale_trace_without_unit_is_only_a_warning():
    """Windows: nothing schedules the report, so an old manual trace must not raise a permanent error."""
    c = doctor.check_daily_report(NOW, _marker(27 * 3600), None)
    assert c["status"] == "warn" and "nic go tu nie planuje" in c["detail"]


def test_daily_report_systemd_failure_wins():
    unit = {"result": "exit-code", "exit_ts": NOW - 60}
    c = doctor.check_daily_report(NOW, _marker(60), unit)
    assert c["status"] == "error" and "exit-code" in c["detail"]


def test_daily_report_systemd_success_counts_as_run():
    assert doctor.check_daily_report(NOW, None, {"result": "success", "exit_ts": NOW - 600})["status"] == "ok"


def test_daily_report_manual_run_does_not_hide_dead_timer():
    unit = {"result": "success", "exit_ts": NOW - 30 * 3600}
    assert doctor.check_daily_report(NOW, _marker(60), unit)["status"] == "error"


def test_daily_report_unit_that_never_ran_is_not_hidden_by_a_manual_report():
    unit = {"result": "success", "exit_ts": None}
    assert doctor.check_daily_report(NOW, _marker(60), unit)["status"] == "warn"


def test_daily_report_no_trace_warn_and_failed_marker_error():
    assert doctor.check_daily_report(NOW, None, None)["status"] == "warn"
    assert doctor.check_daily_report(NOW, _marker(60, ok=False), None)["status"] == "error"


def test_write_report_marker_roundtrip(env):
    doctor.write_report_marker(True, NOW)
    m = doctor._read_marker(doctor.report_marker_path())
    assert m == {"at": "2026-11-21T12:00:00Z", "ok": True, "activity": []}


def test_marker_keeps_only_name_and_status_of_activity_sources(env):
    from worktime.sources import SourceStatus

    doctor.write_report_marker(True, NOW, [SourceStatus("aktywność:poczta", "error", "TimeoutError", 0),
                                           SourceStatus("aktywność:przeglądarka", "ok", "", 12)])
    m = doctor._read_marker(doctor.report_marker_path())
    assert m is not None and m["activity"] == [{"name": "aktywność:poczta", "status": "error"},
                             {"name": "aktywność:przeglądarka", "status": "ok"}]
    c = doctor.check_activity_sources(m)
    assert c is not None and c["status"] == "warn"
    assert "aktywność:poczta (error)" in c["detail"] and "przeglądarka" not in c["detail"]


def test_activity_sources_check_absent_when_nothing_configured():
    assert doctor.check_activity_sources(None) is None
    assert doctor.check_activity_sources({"at": "x", "ok": True}) is None  # marker of an older version
    c = doctor.check_activity_sources({"activity": [{"name": "a", "status": "ok"}]})
    assert c is not None and c["status"] == "ok"


def test_config_extra_is_a_warning_not_an_error():
    assert doctor.check_config_extra({}) is None
    c = doctor.check_config_extra({"focus": {}, "zz": 1})
    assert c is not None and c["status"] == "warn" and "focus, zz" in c["detail"]


def test_probable_only_flags_day_without_certain_time():
    rows = [DayRow("kamil", "summit", "billed", "2026-11-20", probable_human_s=900),
            DayRow("kamil", "summit", "billed", "2026-11-21", human_s=600, probable_human_s=900),
            DayRow("kamil", "summit", "prototype", "2026-11-19", probable_human_s=900),  # not billed period
            DayRow("kamil", "summit", "billed", "2026-10-01", probable_agent_s=900),  # older than 14 days
            DayRow("kamil", "acme", "billed", "2026-11-22", probable_agent_s=900)]  # today: in progress
    c = doctor.check_probable_only(rows, "2026-11-22")
    assert c["status"] == "warn" and c["days"] == ["summit 2026-11-20"]
    assert doctor.check_probable_only(rows[1:2], "2026-11-22")["status"] == "ok"


def _prop(pid):
    return ProposalRow(pid, "propozycja", "summit", "before", "2026-11-10", {}, None)


def test_proposals_waiting_over_3_days(tmp_path):
    save_proposal(tmp_path, [_prop("a")], now=NOW - 4 * 86400)
    save_proposal(tmp_path, [_prop("a"), _prop("b")], now=NOW - 3600)  # a keeps its first-seen time
    seen = load_seen(tmp_path)
    assert seen["a"] == NOW - 4 * 86400
    c = doctor.check_proposals([_prop("a"), _prop("b")], seen, NOW)
    assert c["status"] == "warn" and c["count"] == 1
    save_proposal(tmp_path, [_prop("b")], now=NOW)  # a accepted/rejected -> forgotten
    assert set(load_seen(tmp_path)) == {"b"}
    assert doctor.check_proposals([], {}, NOW)["status"] == "ok"


def test_probable_only_uses_each_projects_own_today():
    rows = [DayRow("kamil", "summit", "billed", "2026-11-21", probable_human_s=900),
            DayRow("kamil", "acme", "billed", "2026-11-21", probable_human_s=900)]
    # 21.11 is already over for summit (its local today is 22.11) but still today for acme
    c = doctor.check_probable_only(rows, {"summit": "2026-11-22", "acme": "2026-11-21"})
    assert c["status"] == "warn" and c["days"] == ["summit 2026-11-21"]


def test_only_an_all_projects_report_writes_the_marker(env, tmp_path):
    from worktime.cli import main

    assert main(["report", "--project", "summit", "--out", str(tmp_path / "a"), "--no-freeze"]) == 0
    assert not doctor.report_marker_path().exists()  # manual one-project run: no trace for the daily check
    assert main(["report", "--out", str(tmp_path / "b"), "--no-freeze"]) == 0
    assert doctor._read_marker(doctor.report_marker_path()) is not None


def test_daily_report_check_absent_without_unit_and_marker(env, monkeypatch):
    monkeypatch.setattr(doctor, "systemd_unit_state", lambda *a: None)  # Windows: no systemd, report never ran
    names = [c["name"] for c in doctor.report(now=NOW)["sources"]]
    assert "raport dzienny" not in names
    doctor.write_report_marker(True, NOW)
    assert "raport dzienny" in [c["name"] for c in doctor.report(now=NOW)["sources"]]
