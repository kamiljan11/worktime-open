"""Append-only, hash-chained event log of one person (FIXLIST 1, 16).

Records are never rewritten: a delete is a tombstone, a correction of a frozen day is a new `day` record that
supersedes the old one. Each record carries `prev` (hash of the previous record) and its own `hash` over the
canonical JSON, so any edit or removal inside the file breaks the chain and `verify()` names the line.
This is tamper-EVIDENT, not tamper-proof: whoever can write the file can rebuild a chain; the sync ledger
(`sync.py`) compares the pushed copy with the local one to catch that.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

from .fsutil import append_line, canonical, file_lock, read_jsonl, sha256_hex

GENESIS = "0" * 64
KINDS = ("manual_add", "manual_delete", "day")


def now_iso(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def record_hash(rec: dict) -> str:
    return sha256_hex(canonical({k: v for k, v in rec.items() if k != "hash"}))


class Ledger:
    def __init__(self, path: Path, person: str, machine_id: str):
        self.path, self.person, self.machine_id = path, person, machine_id
        self.lock_path = path.with_name(path.name + ".lock")

    def lock(self):
        return file_lock(self.lock_path)

    def rows(self) -> list[dict]:
        rows, _ = read_jsonl(self.path)
        return rows

    def problems(self) -> list[str]:
        """Chain/line problems with line numbers (shown in report flags, never silently dropped)."""
        rows, bad = read_jsonl(self.path)
        out = [f"linia {n}: {why}" for n, why in bad]
        prev = GENESIS
        for i, r in enumerate(rows, 1):
            if r.get("prev") != prev:
                out.append(f"rekord {i}: przerwany łańcuch (prev)")
            if r.get("hash") != record_hash(r):
                out.append(f"rekord {i}: hash nie zgadza się z treścią")
            prev = r.get("hash", "")
        return out

    def _last_hash(self) -> str:
        rows = self.rows()
        return rows[-1].get("hash", GENESIS) if rows else GENESIS

    def append_locked(self, kind: str, body: dict, now: datetime | None = None) -> dict:
        """Append one record; caller must hold `lock()` (so check + append are one step)."""
        if kind not in KINDS:
            raise ValueError(f"unknown ledger kind {kind}")
        rec = {"v": 1, "kind": kind, "id": body.pop("id", None) or uuid.uuid4().hex, "person": self.person,
               "machine_id": self.machine_id, "created_at": now_iso(now), **body, "prev": self._last_hash()}
        rec["hash"] = record_hash(rec)
        append_line(self.path, canonical(rec))
        return rec

    def append(self, kind: str, body: dict, now: datetime | None = None) -> dict:
        with self.lock():
            return self.append_locked(kind, body, now)
