"""Manual entries (meetings, calls, offline work) on top of the person's ledger.

Append-only: add = `manual_add`, delete = `manual_delete` tombstone with author and time (audit trail).
The overlap check and the append run under one cross-process lock, so the UI, the CLI and a second terminal
cannot create overlapping entries or lose each other's writes (FIXLIST 1).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .fsutil import atomic_write, file_lock, read_jsonl
from .ledger import Ledger
from .rules import RULES

log = logging.getLogger("worktime.manual")

ENTRY_TYPES = ("spotkanie", "telefon", "praca offline")
FUTURE_SKEW = timedelta(minutes=15)
MAX_PAST = timedelta(days=730)
MIN_ENTRY = timedelta(minutes=1)
NOTE_MAX = 200


class ManualError(ValueError):
    """Validation failure; `code` lets the UI show a localized message."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Entry:
    id: str
    project: str
    start: datetime
    end: datetime
    note: str
    type: str
    source: str
    author: str
    created_at: str
    confirmed_overlap: bool = False

    @property
    def seconds(self) -> int:
        return int((self.end - self.start).total_seconds())


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _from_iso(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else None


_LEGACY_FIELDS = ("project", "from", "to", "note", "source")


def legacy_id(row: dict, k: int = 0) -> str:
    """Id for the k-th repeat of a pre-ledger manual.jsonl row (hash of project, from, to, note, source)."""
    raw = "|".join(str(row.get(f, "")) for f in _LEGACY_FIELDS)
    return hashlib.sha256(f"{raw}|{k}".encode()).hexdigest()[:12]


def migrate_legacy(ledger: Ledger, legacy: Path) -> int:
    """Import rows of the old manual.jsonl once; a re-run imports nothing.

    "Already imported" is decided by row CONTENT (project, from, to, note, source), counted per repeat, not by id:
    ledgers migrated by an earlier version hold sha1-based ids, and content matching recognises them without
    recomputing the old hash. Tombstoned rows still count as imported (their manual_add stays in the ledger).
    Two equal rows are two entries: the n-th repeat gets its own id, so one tombstone never deletes both.
    Rows that cannot be imported are logged with their line number instead of being dropped silently.
    """
    rows, bad = read_jsonl(legacy)
    for line, why in bad:
        log.warning("manual.jsonl line %s not imported: %s", line, why)
    if not rows:
        return 0
    n = 0
    seen: dict[tuple[str, ...], int] = {}
    with ledger.lock():
        done: dict[tuple[str, ...], int] = {}
        ids = set()
        for r in ledger.rows():
            ids.add(r.get("id"))
            if r.get("kind") == "manual_add" and str(r.get("source", "")).startswith("legacy:"):
                key = tuple(str(r.get(f, "")) for f in _LEGACY_FIELDS)
                done[key] = done.get(key, 0) + 1
        for i, row in enumerate(rows, 1):
            s, e = _from_iso(row.get("from")), _from_iso(row.get("to"))
            if s is None or e is None or e <= s or not isinstance(row.get("project"), str):
                log.warning("manual.jsonl row %s not imported: needs project and from < to", i)
                continue
            note = str(row.get("note", ""))[:NOTE_MAX]
            source = f"legacy:{row.get('source', 'manual')}"
            key = (row["project"], _iso(s), _iso(e), note, source)
            k = seen.get(key, 0)
            seen[key] = k + 1
            if k < done.get(key, 0):
                continue
            lid = legacy_id(row, k)
            if lid in ids:
                log.warning("manual.jsonl row %s not imported: id %s already in the ledger", i, lid)
                continue
            ids.add(lid)
            ledger.append_locked("manual_add", {
                "id": lid, "project": row["project"], "from": _iso(s), "to": _iso(e),
                "note": note, "type": str(row.get("type", "")),
                "source": source, "author": ledger.person,
                "confirmed_overlap": False, "legacy_added": str(row.get("added", ""))})
            n += 1
    return n


def entries(ledger_rows: list[dict], project: str | None = None) -> list[Entry]:
    """Active entries (adds without a tombstone), oldest first. Broken rows are skipped (ledger reports them)."""
    deleted = {r.get("target") for r in ledger_rows if r.get("kind") == "manual_delete"}
    out = []
    for r in ledger_rows:
        if r.get("kind") != "manual_add" or r.get("id") in deleted:
            continue
        s, e = _from_iso(r.get("from")), _from_iso(r.get("to"))
        if s is None or e is None or e <= s or not isinstance(r.get("project"), str):
            continue
        if project and r["project"] != project:
            continue
        out.append(Entry(str(r["id"]), r["project"], s, e, str(r.get("note", "")), str(r.get("type", "")),
                         str(r.get("source", "")), str(r.get("author", r.get("person", ""))),
                         str(r.get("created_at", "")), bool(r.get("confirmed_overlap", False))))
    return sorted(out, key=lambda x: x.start)


def validate(start: datetime, end: datetime, now: datetime, max_s: float = RULES.manual_max_s) -> None:
    if end <= start:
        raise ManualError("end_before_start", "end must be after start")
    if end - start < MIN_ENTRY:
        raise ManualError("too_short", "entry shorter than 1 minute")
    if (end - start).total_seconds() > max_s:
        raise ManualError("too_long", f"entry longer than {max_s / 3600:.0f} h")
    if end > now + FUTURE_SKEW:
        raise ManualError("future", "entry ends in the future")
    if start < now - MAX_PAST:
        raise ManualError("bad_date", "entry more than 2 years in the past")


def append_entry(ledger: Ledger, project: str, start: datetime, end: datetime, note: str,
                 source: str = "manual", now: datetime | None = None, entry_type: str = "",
                 confirmed_overlap: bool = False) -> bool:
    """Validate and append one human interval. False = identical entry already present (idempotent).

    Raises ManualError: end_before_start | too_short | too_long | future | bad_date | overlap | note_long.
    Overlap is checked against the person's entries of EVERY project: one human minute, one project.
    """
    now = now or datetime.now(UTC)
    validate(start, end, now)
    if len(note) > NOTE_MAX:
        raise ManualError("note_long", "note too long")
    with ledger.lock():
        current = entries(ledger.rows())
        for old in current:
            if (old.project, old.start, old.end, old.note) == (project, start, end, note):
                return False
        for old in current:
            if start < old.end and old.start < end:
                raise ManualError("overlap", f"overlaps entry {_iso(old.start)} - {_iso(old.end)} ({old.project})")
        ledger.append_locked("manual_add", {
            "project": project, "from": _iso(start), "to": _iso(end), "note": note, "type": entry_type,
            "source": source, "author": ledger.person, "confirmed_overlap": bool(confirmed_overlap)}, now)
    return True


def delete_entry(ledger: Ledger, eid: str, reason: str = "", now: datetime | None = None) -> bool:
    """Tombstone the entry; False when there is no such active entry."""
    with ledger.lock():
        if not any(e.id == eid for e in entries(ledger.rows())):
            return False
        ledger.append_locked("manual_delete", {"target": eid, "reason": reason[:NOTE_MAX],
                                               "author": ledger.person}, now)
    return True


def _parse_hhmm(value: object) -> time:
    try:
        h, m = str(value).strip().split(":")
        return time(int(h), int(m))
    except (ValueError, AttributeError) as exc:
        raise ManualError("bad_time", f"bad time {value!r}, expected HH:MM") from exc


def local_span(day: date, frm: time, to: time, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """Local wall-clock HH:MM pair -> aware datetimes. On DST days pick the fold that makes the real duration
    equal to the wall-clock difference when one exists (02:30-03:30 = 1 h on both change days)."""
    naive = (datetime.combine(day, to) - datetime.combine(day, frm)).total_seconds()
    best = None
    for fs in (0, 1):
        for fe in (0, 1):
            s = datetime.combine(day, frm, tzinfo=tz).replace(fold=fs)
            e = datetime.combine(day, to, tzinfo=tz).replace(fold=fe)
            dur = (e.astimezone(UTC) - s.astimezone(UTC)).total_seconds()
            if dur == naive:
                return s, e
            if best is None:
                best = (s, e)
    assert best is not None
    return best


def add(ledger: Ledger, project: str, note: str, day: date | None, frm: str | None, to: str | None,
        tz: ZoneInfo, source: str = "manual", now: datetime | None = None, entry_type: str = "",
        hours: float | None = None, confirmed_overlap: bool = False) -> bool:
    """`worktime add`: local HH:MM on `day` (default today). Without --to: --hours after --from; only for
    today may both be omitted (end = now). A past day needs --to or --hours (FIXLIST 3)."""
    now = now or datetime.now(UTC)
    today = now.astimezone(tz).date()
    day = day or today
    if day.year < 2000:
        raise ManualError("bad_date", "bad date")
    if not frm:
        raise ManualError("missing_from", "--from HH:MM is required")
    start_t = _parse_hhmm(frm)
    if to:
        start, end = local_span(day, start_t, _parse_hhmm(to), tz)
    elif hours is not None:
        if not isinstance(hours, (int, float)) or math.isnan(hours) or math.isinf(hours) or hours <= 0 or hours > 16:
            raise ManualError("bad_hours", "hours must be in (0, 16]")
        start = datetime.combine(day, start_t, tzinfo=tz)
        end = start + timedelta(hours=hours)
    elif day == today:
        start = datetime.combine(day, start_t, tzinfo=tz)
        end = now
    else:
        raise ManualError("missing_end", "a past day needs --to or --hours")
    return append_entry(ledger, project, start, end, note, source, now, entry_type, confirmed_overlap)


# ----------------------------------------------------------------------------- timer

def start_timer(active: Path, project: str, note: str, now: datetime | None = None) -> None:
    with file_lock(active.with_name(active.name + ".lock")):  # UI and CLI may start at the same moment
        if active.is_file():
            raise ManualError("timer_running", f"already running: {active.read_text(encoding='utf-8').strip()}")
        now = now or datetime.now(UTC)
        atomic_write(active, json.dumps({"project": project, "from": _iso(now), "note": note}))


def timer_state(active: Path) -> dict | None:
    if not active.is_file():
        return None
    try:
        st = json.loads(active.read_text(encoding="utf-8"))
    except ValueError:
        return None
    return st if isinstance(st, dict) else None


def stop_timer(active: Path, ledger: Ledger, tz: ZoneInfo, project: str | None = None,
               now: datetime | None = None, to: str | None = None, discard: bool = False) -> bool:
    """Store the running timer. A timer longer than 16 h is never billed silently: the person must say
    when it ended (`--to HH:MM`) or `--discard` it. On any error the timer stays, nothing is lost."""
    st = timer_state(active)
    if st is None:
        raise ManualError("no_timer", "no timer running")
    if project and st.get("project") != project:
        raise ManualError("timer_other", f"running timer is for {st.get('project')}, not {project}")
    if discard:
        active.unlink()
        return False
    now = now or datetime.now(UTC)
    start = _from_iso(st.get("from"))
    if start is None:
        raise ManualError("timer_broken", "timer file is unreadable; use --discard")
    end = now
    if to:
        local = start.astimezone(tz)
        end = datetime.combine(local.date(), _parse_hhmm(to), tzinfo=tz)
        if end <= start:
            end += timedelta(days=1)
    if (end - start).total_seconds() > RULES.manual_max_s:
        raise ManualError("timer_too_long", "timer ran over 16 h: give --to HH:MM or --discard")
    created = append_entry(ledger, str(st["project"]), start, end, str(st.get("note", "")), "manual-timer", now)
    active.unlink()
    return created
