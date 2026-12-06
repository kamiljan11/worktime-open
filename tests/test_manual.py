"""Manual entries on the append-only ledger (FIXLIST 1, 3; audit B ported, adapted where the rule changed)."""

from __future__ import annotations

import json
import multiprocessing as mp
import sys
import threading
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from worktime import manual as man
from worktime.ledger import Ledger

TZ = ZoneInfo("Europe/Warsaw")
NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)
CTX = "fork" if sys.platform != "win32" else "spawn"


def L(tmp_path: Path) -> Ledger:
    return Ledger(tmp_path / "ledger.jsonl", "kamil", "m1")


def add(led, frm: str = "08:00", to: str | None = "09:00", day=date(2026, 11, 19), project="summit", note="n", **kw):
    return man.add(led, project, note, day, frm, to, TZ, now=kw.pop("now", NOW), **kw)


def test_add_idempotent_and_listed_with_author(tmp_path):
    led = L(tmp_path)
    assert add(led)
    assert not add(led)
    (e,) = man.entries(led.rows())
    assert e.author == "kamil" and e.created_at and e.seconds == 3600
    assert led.problems() == []


@pytest.mark.parametrize("kw,code", [
    (dict(frm="09:00", to="08:00"), "end_before_start"),
    (dict(frm="25:00", to="26:00"), "bad_time"),
    (dict(frm="09:00", to="09:00"), "end_before_start"),
    (dict(frm="09:00", to=None, hours=0), "bad_hours"),
    (dict(frm="09:00", to=None, hours=17), "bad_hours"),
    (dict(frm="09:00", to=None, hours=float("inf")), "bad_hours"),
    (dict(frm="09:00", to=None, hours=float("nan")), "bad_hours"),
    (dict(frm="09:00", to=None, hours=-1), "bad_hours"),
    (dict(frm="09:00", to=None, hours=0.0001), "too_short"),
    (dict(frm="", to="10:00"), "missing_from"),
    (dict(frm="09:00", to=None), "missing_end"),  # past day without --to/--hours (FIXLIST 3)
    (dict(frm="09:00", to="10:00", day=date(2026, 11, 22)), "future"),
    (dict(frm="09:00", to="10:00", day=date(1, 1, 1)), "bad_date"),
    (dict(frm="09:00", to="10:00", note="x" * 201), "note_long"),
])
def test_validation(tmp_path, kw, code):
    with pytest.raises(man.ManualError) as e:
        add(L(tmp_path), **kw)
    assert e.value.code == code


def test_today_without_end_ends_now_and_is_capped(tmp_path):
    led = L(tmp_path)
    assert add(led, frm="11:00", to=None, day=date(2026, 11, 20))  # 11:00 Warsaw = 10:00Z -> 2 h
    assert man.entries(led.rows())[0].seconds == 7200
    with pytest.raises(man.ManualError) as e:
        man.append_entry(led, "summit", NOW - timedelta(hours=17), NOW, "x", now=NOW)
    assert e.value.code == "too_long"


def test_overlap_across_projects_rejected_adjacent_ok(tmp_path):
    led = L(tmp_path)
    assert add(led)
    with pytest.raises(man.ManualError):
        add(led, frm="08:30", to="09:30", project="acme", note="m")
    assert add(led, frm="09:00", to="10:00", note="m")


def test_dst_days(tmp_path):
    led = L(tmp_path)
    later = datetime(2028, 1, 1, tzinfo=UTC)
    add(led, "00:00", "06:00", date(2026, 10, 25), note="a", now=later)  # fall back: 7 real hours
    add(led, "00:00", "06:00", date(2027, 3, 28), note="b", now=later)  # spring forward: 5 real hours
    secs = sorted(e.seconds for e in man.entries(led.rows()))
    assert secs == [5 * 3600, 7 * 3600]


def test_dst_ambiguous_and_missing_hour_typed_naturally(tmp_path):
    led = L(tmp_path)
    later = datetime(2028, 1, 1, tzinfo=UTC)
    add(led, "02:30", "03:30", date(2026, 10, 25), note="a", now=later)
    add(led, "02:30", "03:30", date(2027, 3, 28), note="b", now=later)
    assert [e.seconds for e in man.entries(led.rows())] == [3600, 3600]


def test_delete_is_a_tombstone_with_audit_trail(tmp_path):
    led = L(tmp_path)
    add(led)
    eid = man.entries(led.rows())[0].id
    assert man.delete_entry(led, eid, "pomyłka")
    assert not man.delete_entry(led, eid)
    assert man.entries(led.rows()) == []
    kinds = [r["kind"] for r in led.rows()]
    assert kinds == ["manual_add", "manual_delete"]
    assert led.problems() == []


def test_chain_detects_edit(tmp_path):
    led = L(tmp_path)
    add(led)
    add(led, "10:00", "11:00", note="b")
    lines = led.path.read_text().splitlines()
    rec = json.loads(lines[0])
    rec["to"] = "2026-11-19T12:00:00Z"
    led.path.write_text(json.dumps(rec) + "\n" + lines[1] + "\n")
    assert any("hash" in p for p in led.problems())


def test_missing_trailing_newline_repaired(tmp_path):
    led = L(tmp_path)
    add(led)
    led.path.write_text(led.path.read_text().rstrip("\n"))
    add(led, "10:00", "11:00", note="b")
    assert len(man.entries(led.rows())) == 2


def test_garbage_line_reported_not_fatal(tmp_path):
    led = L(tmp_path)
    add(led)
    with led.path.open("ab") as fh:
        fh.write(b"\xff\xfe garbage\n")
    assert len(man.entries(led.rows())) == 1
    assert any("linia 2" in p for p in led.problems())


def test_legacy_migration_once(tmp_path):
    legacy = tmp_path / "manual.jsonl"
    legacy.write_text(json.dumps({"project": "summit", "from": "2026-11-18T08:00:00Z", "to": "2026-11-18T17:00:00Z",
                                  "note": "spotkanie", "source": "manual-owner"}) + "\n{bad\n")
    led = L(tmp_path)
    assert man.migrate_legacy(led, legacy) == 1
    assert man.migrate_legacy(led, legacy) == 0
    assert man.entries(led.rows())[0].seconds == 9 * 3600


def test_timer_forgotten_is_not_billed_silently(tmp_path):
    act, led = tmp_path / "active.json", L(tmp_path)
    t0 = datetime(2026, 11, 19, 9, tzinfo=UTC)
    man.start_timer(act, "summit", "x", now=t0)
    with pytest.raises(man.ManualError) as e:
        man.stop_timer(act, led, TZ, now=t0 + timedelta(hours=20))
    assert e.value.code == "timer_too_long" and act.exists()
    assert man.stop_timer(act, led, TZ, now=t0 + timedelta(hours=20), to="11:30")
    assert not act.exists()
    assert man.entries(led.rows())[0].seconds == int(1.5 * 3600)


def test_timer_overlap_keeps_timer_until_resolved(tmp_path):
    act, led = tmp_path / "a.json", L(tmp_path)
    t0 = datetime(2026, 11, 20, 9, tzinfo=UTC)
    man.start_timer(act, "summit", "x", now=t0)
    man.append_entry(led, "summit", t0 + timedelta(minutes=10), t0 + timedelta(minutes=20), "other", now=NOW)
    with pytest.raises(man.ManualError):
        man.stop_timer(act, led, TZ, now=t0 + timedelta(hours=1))
    assert act.exists()  # nothing lost; the person decides
    assert man.stop_timer(act, led, TZ, now=t0 + timedelta(hours=1), discard=True) is False
    assert not act.exists()


def _w_append(args):
    f, i, same = args
    led = Ledger(Path(f), "kamil", "m1")
    s = datetime(2026, 11, 19, 8, tzinfo=UTC) + (timedelta(0) if same else timedelta(hours=i))
    try:
        return man.append_entry(led, "summit", s, s + timedelta(minutes=30), f"n{i}", now=NOW)
    except man.ManualError:
        return False


@pytest.mark.parametrize("same", [True, False])
def test_concurrent_appends(tmp_path, same):
    f = tmp_path / "ledger.jsonl"
    n = 8
    with mp.get_context(CTX).Pool(n) as p:
        res = p.map(_w_append, [(str(f), i, same) for i in range(n)])
    led = Ledger(f, "kamil", "m1")
    assert len(man.entries(led.rows())) == sum(res) == (1 if same else n)
    assert led.problems() == []


def test_delete_racing_append_loses_nothing(tmp_path):
    led = L(tmp_path)
    base = datetime(2026, 11, 1, 8, tzinfo=UTC)
    for i in range(40):
        man.append_entry(led, "summit", base + timedelta(hours=i), base + timedelta(hours=i, minutes=30), f"s{i}",
                         now=NOW)
    ids = [e.id for e in man.entries(led.rows())][:20]
    added = []

    def writer():
        for i in range(40):
            s = datetime(2026, 11, 19, 0, tzinfo=UTC) + timedelta(minutes=2 * i)
            if man.append_entry(Ledger(led.path, "kamil", "m1"), "summit", s, s + timedelta(minutes=1),
                                f"new{i}", now=NOW):
                added.append(f"new{i}")

    th = threading.Thread(target=writer)
    th.start()
    for eid in ids:
        man.delete_entry(Ledger(led.path, "kamil", "m1"), eid)
    th.join()
    notes = {e.note for e in man.entries(led.rows())}
    assert all(a in notes for a in added)
    assert led.problems() == []


def test_legacy_rows_differing_only_in_type_get_distinct_ids(tmp_path, caplog):
    """Two legacy rows equal except `type` must not share an id (one tombstone would delete both)."""
    base = {"project": "summit", "from": "2026-11-18T08:00:00Z", "to": "2026-11-18T09:00:00Z", "note": "x",
            "source": "manual"}
    legacy = tmp_path / "manual.jsonl"
    legacy.write_text("\n".join(json.dumps(dict(base, type=t)) for t in ("call", "mail"))
                      + "\n" + json.dumps(dict(base, to="2026-11-18T07:00:00Z")) + "\n")
    led = L(tmp_path)
    with caplog.at_level("WARNING", logger="worktime.manual"):
        assert man.migrate_legacy(led, legacy) == 2
    ids = [r["id"] for r in led.rows() if r.get("kind") == "manual_add"]
    assert len(set(ids)) == 2
    assert man.migrate_legacy(led, legacy) == 0  # re-run stays idempotent
    assert any("row 3 not imported" in m for m in caplog.messages)


def test_legacy_id_is_pinned_and_differs_per_repeat():
    row = {"project": "p", "from": "2026-11-18T08:00:00Z", "to": "2026-11-18T09:00:00Z", "note": "n", "source": "s"}
    assert man.legacy_id(row) == man.legacy_id(dict(row))  # deterministic
    assert man.legacy_id(row, 0) != man.legacy_id(row, 1)
    assert len(man.legacy_id(row)) == 12


def test_legacy_rows_imported_by_older_version_are_not_reimported(tmp_path):
    """A ledger migrated by the sha1 version holds other ids; content matching must still skip those rows."""
    base = {"project": "summit", "from": "2026-11-18T08:00:00Z", "to": "2026-11-18T17:00:00Z",
            "note": "spotkanie", "source": "manual-owner"}
    legacy = tmp_path / "manual.jsonl"
    legacy.write_text("\n".join(json.dumps(base) for _ in range(3)) + "\n")
    led = L(tmp_path)
    with led.lock():
        for old_id in ("d91579eadaf0", "0123456789ab"):  # two repeats imported earlier under sha1-era ids
            led.append_locked("manual_add", {
                "id": old_id, "project": "summit", "from": "2026-11-18T08:00:00Z", "to": "2026-11-18T17:00:00Z",
                "note": "spotkanie", "type": "", "source": "legacy:manual-owner", "author": "kamil",
                "confirmed_overlap": False, "legacy_added": ""})
    led.append("manual_delete", {"target": "0123456789ab", "reason": "x", "author": "kamil"})  # tombstoned = imported
    assert man.migrate_legacy(led, legacy) == 1  # only the third repeat is new
    assert man.migrate_legacy(led, legacy) == 0
    adds = [r for r in led.rows() if r.get("kind") == "manual_add"]
    assert len(adds) == 3
