"""Frozen days and the acceptance proposal (FIXLIST 2, brief 13).

A finished day's Measurement is frozen as a `day` record in the person's ledger. A later recompute that differs
(pruned transcript, rule change, new source) never overwrites it: it becomes a "korekta" row in the proposal.
Days before the person's onboarding are never accepted automatically: they become "propozycja" rows the person
accepts or rejects in the UI or CLI. Rejections stay local (audit), they are never pushed as hours.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .fsutil import atomic_write, canonical, read_jsonl, sha256_hex
from .ledger import Ledger, now_iso
from .measure import Measurement
from .rules import TRACKER_VERSION

Key = tuple[str, str, str]  # project, period, date


def accepted_days(rows: list[dict]) -> dict[Key, dict]:
    """Latest accepted `day` record per key (a later record supersedes an earlier one)."""
    out: dict[Key, dict] = {}
    for r in rows:
        if r.get("kind") != "day":
            continue
        k = (str(r.get("project")), str(r.get("period")), str(r.get("date")))
        out[k] = r
    return out


def iv_seconds(v: dict, name: str) -> int:
    """Seconds of a frozen interval list (`human_iv` / `agent_iv`) in measurement values."""
    return int(sum(b - a for a, b in v.get(name, [])))


def acceptance_history(rows: list[dict], pending: list[ProposalRow]) -> list[dict]:
    """Per (project, period): how the accepted days came in, read from the ledger (nothing new is stored).

    A day's origin is its FIRST record: `auto_days` were frozen without a question (after onboarding),
    `proposal_days` the person accepted from a "propozycja" row (backfill before onboarding); `proposal_*_s` are those
    days' seconds as they stand now. Probable time stays separate in the frozen values, it is never moved into billed
    time. `corrected_days`: days later replaced by an accepted "korekta" row (`corrections` = such records);
    `correction_human_s` / `correction_agent_s`: current minus first certain seconds of those days. `pending`: rows
    still waiting in the proposal."""
    out: dict[tuple[str, str], dict] = {}
    first: dict[Key, dict] = {}
    n_corr: dict[Key, int] = {}
    for r in rows:
        if r.get("kind") != "day":
            continue
        k = (str(r.get("project")), str(r.get("period")), str(r.get("date")))
        first.setdefault(k, r)
        if r.get("supersedes"):
            n_corr[k] = n_corr.get(k, 0) + 1

    def slot(project: str, period: str) -> dict:
        return out.setdefault((project, period), {
            "project": project, "period": period, "auto_days": 0, "proposal_days": 0, "proposal_human_s": 0,
            "proposal_agent_s": 0, "proposal_probable_s": 0, "corrected_days": 0, "corrections": 0,
            "correction_human_s": 0, "correction_agent_s": 0, "pending": 0})

    for k, r in accepted_days(rows).items():
        d, v, v0 = slot(k[0], k[1]), r.get("values") or {}, first[k].get("values") or {}
        if first[k].get("accepted_by") == "auto":
            d["auto_days"] += 1
        else:
            d["proposal_days"] += 1
            d["proposal_human_s"] += iv_seconds(v, "human_iv")
            d["proposal_agent_s"] += iv_seconds(v, "agent_iv")
            d["proposal_probable_s"] += int(v.get("probable_human_s", 0)) + int(v.get("probable_agent_s", 0))
        if n_corr.get(k):
            d["corrected_days"] += 1
            d["corrections"] += n_corr[k]
            d["correction_human_s"] += iv_seconds(v, "human_iv") - iv_seconds(v0, "human_iv")
            d["correction_agent_s"] += iv_seconds(v, "agent_iv") - iv_seconds(v0, "agent_iv")
    for pr in pending:
        slot(pr.project, pr.period)["pending"] += 1
    return sorted(out.values(), key=lambda d: (d["project"], d["period"]))


def values_hash(values: dict) -> str:
    return sha256_hex(canonical(values))[:16]


@dataclass
class ProposalRow:
    id: str
    kind: str  # propozycja (backfill) | korekta (recompute differs from accepted)
    project: str
    period: str
    date: str
    values: dict
    old_values: dict | None

    def as_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "project": self.project, "period": self.period,
                "date": self.date, "values": self.values, "old_values": self.old_values}


def reconcile(ledger: Ledger, measurements: dict[Key, Measurement], tzs: dict[str, ZoneInfo],
              rules_versions: dict[str, str], onboarded_at: datetime | None, rejected: set[str],
              now: datetime | None = None,
              fingerprint: str = "", would_freeze: set[Key] | None = None) -> list[ProposalRow]:
    """Freeze finished days after onboarding automatically; everything else goes into the proposal.
    `would_freeze` given = dry run: nothing is written, the keys that would be frozen are collected instead."""
    now = now or datetime.now(UTC)
    proposals: list[ProposalRow] = []
    with ledger.lock():
        acc = accepted_days(ledger.rows())
        keys = set(measurements) | {k for k in acc if k[0] in tzs}
        for key in sorted(keys):
            project, period, day = key
            tz = tzs[project]
            if day >= now.astimezone(tz).date().isoformat():
                continue  # day in progress: shown live, frozen tomorrow
            m = measurements.get(key)
            values = m.values() if m is not None else Measurement(project, period, day).values()
            old = acc.get(key)
            if old is not None:
                if canonical(old.get("values")) == canonical(values):
                    continue
                pid = f"k-{values_hash({'k': list(key), 'v': values})}"
                if pid not in rejected:
                    proposals.append(ProposalRow(pid, "korekta", project, period, day, values, old.get("values")))
                continue
            if m is None or m.is_empty():
                continue
            onboard_day = onboarded_at.astimezone(tz).date().isoformat() if onboarded_at else None
            if (onboard_day is None or day >= onboard_day) and would_freeze is not None:
                would_freeze.add(key)
            elif onboard_day is None or day >= onboard_day:
                ledger.append_locked("day", _day_body(key, values, rules_versions.get(project, ""), "auto",
                                                      fingerprint, None), now)
            else:
                pid = f"p-{values_hash({'k': list(key), 'v': values})}"
                if pid not in rejected:
                    proposals.append(ProposalRow(pid, "propozycja", project, period, day, values, None))
    return proposals


def _day_body(key: Key, values: dict, rules_version: str, by: str, fingerprint: str, supersedes: str | None) -> dict:
    return {"project": key[0], "period": key[1], "date": key[2], "values": values, "rules_version": rules_version,
            "tracker_version": TRACKER_VERSION, "source_fingerprint": fingerprint, "accepted_by": by,
            "accepted_at": now_iso(), "supersedes": supersedes}


def accept(ledger: Ledger, rows: list[ProposalRow], by: str, rules_versions: dict[str, str],
           now: datetime | None = None) -> int:
    with ledger.lock():
        acc = accepted_days(ledger.rows())
        for r in rows:
            key = (r.project, r.period, r.date)
            prev = acc.get(key)
            ledger.append_locked("day", _day_body(key, r.values, rules_versions.get(r.project, ""), by, "",
                                                  prev.get("hash") if prev else None), now)
    return len(rows)


def proposal_path(data_dir: Path) -> Path:
    return data_dir / "proposal.json"


def rejects_path(data_dir: Path) -> Path:
    return data_dir / "rejected.jsonl"


def seen_path(data_dir: Path) -> Path:
    return data_dir / "proposal-seen.json"


def load_seen(data_dir: Path) -> dict[str, float]:
    """proposal row id -> unix time it first appeared (for the doctor's "waiting > 3 days" check)."""
    import json

    try:
        d = json.loads(seen_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): float(v) for k, v in d.items() if isinstance(v, (int, float))} if isinstance(d, dict) else {}


def save_proposal(data_dir: Path, rows: list[ProposalRow], now: float | None = None) -> None:
    import time

    atomic_write(proposal_path(data_dir), canonical([r.as_dict() for r in rows]))
    old = load_seen(data_dir)
    t = int(now if now is not None else time.time())
    atomic_write(seen_path(data_dir), canonical({r.id: old.get(r.id, t) for r in rows}))


def load_proposal(data_dir: Path) -> list[ProposalRow]:
    import json

    p = proposal_path(data_dir)
    if not p.is_file():
        return []
    try:
        rows = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return []
    return [ProposalRow(r["id"], r["kind"], r["project"], r["period"], r["date"], r["values"], r.get("old_values"))
            for r in rows if isinstance(r, dict)]


def load_rejected(data_dir: Path) -> set[str]:
    rows, _ = read_jsonl(rejects_path(data_dir))
    return {str(r.get("id")) for r in rows}


def reject(data_dir: Path, rows: list[ProposalRow], by: str) -> int:
    from .fsutil import append_line, file_lock

    path = rejects_path(data_dir)
    with file_lock(path.with_name(path.name + ".lock")):
        for r in rows:
            append_line(path, canonical({**r.as_dict(), "rejected_by": by, "rejected_at": now_iso()}))
    return len(rows)
