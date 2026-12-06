"""Imperative shell: load config, read sources, measure, freeze, assemble. Everything else is pure.

One run at a time per machine (`run.lock`): the timer, the UI and a CLI call never measure/freeze in parallel.
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from . import config as cfg
from .assemble import STATUS_ACCEPTED, STATUS_LIVE, STATUS_PROPOSED, DayRow, assemble
from .attribution import Matcher, Span, env_tracker_paths
from .fsutil import canonical, file_lock, read_jsonl, sha256_hex
from .ledger import Ledger
from .manual import Entry, entries, migrate_legacy
from .measure import Measurement, PersonInput, measure
from .rules import version
from .sources import Commit, Scanner, Session, SourceStatus, git_commits, read_presence, session_titles
from .store import ProposalRow, accepted_days, load_rejected, reconcile, save_proposal


def ledger_for(machine: cfg.Machine) -> Ledger:
    return Ledger(cfg.data_dir() / "ledger.jsonl", machine.person, machine.machine_id)


def load_tags(path: Path | None = None) -> dict[str, str]:
    """session_id -> project | @internal | none (latest wins). Local only: session ids never leave the machine."""
    rows, _ = read_jsonl(path or cfg.data_dir() / "tags.jsonl")
    out: dict[str, str] = {}
    for r in rows:
        if isinstance(r.get("session"), str) and isinstance(r.get("target"), str):
            out[r["session"]] = r["target"]
    return out


@dataclass
class Snapshot:
    person: str
    machine: cfg.Machine
    projects: dict[str, cfg.Project]
    rows: list[DayRow]
    proposals: list[ProposalRow]
    statuses: list[SourceStatus]
    ledger_problems: list[str]
    unattributed_s: dict[str, int]
    internal_s: dict[str, int]
    spans: list[Span] = field(default_factory=list)
    sessions: list[Session] = field(default_factory=list)
    manual: list[Entry] = field(default_factory=list)
    generated_at: float = 0.0
    future_events: int = 0
    until: float | None = None

    @property
    def failed_sources(self) -> list[SourceStatus]:
        return [s for s in self.statuses if s.status == "error"]


def _commits(projects: dict[str, cfg.Project], machine: cfg.Machine,
             statuses: list[SourceStatus]) -> dict[str, list[Commit]]:
    out: dict[str, list[Commit]] = {}
    keys = set(projects) | {f"{p.key}~{per.key}" for p in projects.values() for per in p.prior_periods}
    for key in keys:
        acc: dict[str, Commit] = {}
        for repo in machine.project_paths.get(key, ()):
            cs, st = git_commits(repo)
            statuses.append(st)
            for c in cs:
                acc[c.sha] = c
        out[key] = list(acc.values())
    return out


def run(projects: dict[str, cfg.Project] | None = None, machine: cfg.Machine | None = None,
        now: float | None = None, until: float | None = None, freeze: bool = True,
        team: cfg.Team | None = None, cache_path: Path | None = None) -> Snapshot:
    """Measure everything for this machine's person. `until`: as-of cutoff (no freezing, for comparisons)."""
    machine = machine or cfg.load_machine()
    all_projects = projects if projects is not None else cfg.load_projects()
    team = team or cfg.load_team()
    now = now or time.time()
    hi = until if until is not None else now
    from . import shared_projects  # local: shared_projects -> sync -> engine

    blocked = False
    if freeze and (why := shared_projects.freeze_blocker()) is not None:
        print(f"worktime: nowe dni nie są zamrażane, bo firm wspólnych nie da się teraz odczytać: {why}",
              file=sys.stderr)
        blocked = True  # only NEW freezing stops; days frozen earlier keep their frozen values (view, export)
    with file_lock(cfg.state_dir() / "run.lock", timeout=300):
        return _run_locked(all_projects, machine, team, now, hi, until, freeze,
                           cache_path or cfg.data_dir() / "scan-cache.json", blocked)


def _run_locked(projects, machine, team, now, hi, until, freeze, cache_path: Path,
                blocked: bool = False) -> Snapshot:
    statuses: list[SourceStatus] = []
    ledger = ledger_for(machine)
    legacy = cfg.data_dir() / "manual.jsonl"
    if legacy.is_file():  # one-time idempotent import of the pre-ledger manual file
        migrate_legacy(ledger, legacy)
    mine = {k: p for k, p in projects.items() if not p.members or machine.person in p.members
            or machine.person == "local"}
    matcher = Matcher.build(projects, team, machine, env_tracker_paths())
    rules0 = next(iter(mine.values())).rules if mine else cfg.rules_mod.RULES
    lo = min([p.start.timestamp() for p in mine.values()] or [now]) - rules0.history_window_s
    titles, st = session_titles(machine.session_meta_roots)
    statuses.append(st)
    scanner = Scanner(matcher, lo, hi + (0 if until is not None else rules0.future_skew_s),
                      cache_path)
    floor = min([p.start.timestamp() - rules0.lookback_s for p in mine.values()]
                + [min((datetime.combine(x.since, datetime.min.time(), tzinfo=p.tz).timestamp()
                        for x in p.prior_periods), default=now) - rules0.lookback_s for p in mine.values()]
                or [now])
    sessions, sts = scanner.scan(machine.transcript_roots, prune_before=floor, titles=titles)
    statuses += sts
    commits = _commits(mine, machine, statuses)
    if until is not None:
        commits = {k: [c for c in v if c.ts <= until] for k, v in commits.items()}
    presence, pst = read_presence(machine.presence_db)
    statuses.append(pst)
    if until is not None:
        presence = [x for x in presence if x[0] <= until]
    authors = machine.git_authors or (team.persons[machine.person].git_authors
                                      if machine.person in team.persons else ())
    res = measure(mine, PersonInput(sessions, commits, presence, load_tags(), authors, hi))
    rows_all = ledger.rows()
    man = [e for e in entries(rows_all) if until is None or e.end.timestamp() <= until]
    tzs = {k: p.tz for k, p in mine.items()}
    rv = {k: version(p.rules) for k, p in mine.items()}
    fp = sha256_hex(canonical(sorted(s.key for s in sessions)))[:12]
    proposals: list[ProposalRow] = []
    pending: set = set()  # blocked run: finished days that would freeze now, shown live (frozen once unblocked)
    if freeze:
        proposals = reconcile(ledger, res.measurements, tzs, rv, machine.onboarded_at,
                              load_rejected(cfg.data_dir()), datetime.fromtimestamp(now, UTC), fp,
                              would_freeze=pending if blocked else None)
        if not blocked:  # a blocked run writes nothing: the last saved proposal stays
            save_proposal(cfg.data_dir(), proposals)
        rows_all = ledger.rows()
    acc = accepted_days(rows_all) if freeze else {}
    orphans = orphan_stubs(acc, mine)  # frozen days of a company no longer defined stay billed and visible
    view = _view(res.measurements, acc, tzs | {k: p.tz for k, p in orphans.items()}, now, freeze, proposals,
                 pending)
    rows = assemble(machine.person, mine | orphans, view, man, rules0.day_max_s, rules0.commit_hole_s)
    return Snapshot(machine.person, machine, mine, rows, proposals, statuses, ledger.problems(),
                    res.unattributed_s, res.internal_s, res.spans, sessions, man, now, res.future_events, until)


def orphan_stubs(acc: dict, projects: dict[str, cfg.Project]) -> dict[str, cfg.Project]:
    """A company whose definition is gone (shared file skipped or removed, code project deleted) keeps its frozen
    days in reports and day docs: a minimal stand-in, never used for measuring. doctor still raises the error."""
    out: dict[str, cfg.Project] = {}
    for key in sorted({k[0] for k in acc} - set(projects)):
        try:
            start = datetime.fromisoformat(min(d for (k, _, d) in acc if k == key)).replace(tzinfo=UTC)
        except ValueError:  # a malformed ledger date must not stop the report; the doctor names the key
            start = datetime.fromtimestamp(0, UTC)
        out[key] = cfg.Project(key=key, client=key, label=f"{key} (bez definicji)", start=start)
    return out


def _view(live: dict, acc: dict, tzs: dict, now: float, freeze: bool,
          proposals: list[ProposalRow], pending: set | None = None) -> dict:
    """Per key: accepted values if frozen, live if the day is in progress, not frozen yet (no-freeze run) or
    would freeze but freezing is blocked (`pending`), and proposal rows (pre-onboarding) marked so they are shown
    but never billed. Rejected days stay hidden also while freezing is blocked."""
    out: dict[tuple[str, str, str], tuple[Measurement, str]] = {}
    for k, rec in acc.items():
        if k[0] in tzs:
            out[k] = (Measurement.from_values(k[0], k[1], k[2], rec.get("values") or {}), STATUS_ACCEPTED)
    proposed = {(r.project, r.period, r.date) for r in proposals if r.kind == "propozycja"}
    for k, m in live.items():
        if k in out:
            continue
        today = datetime.fromtimestamp(now, UTC).astimezone(tzs[k[0]]).date().isoformat()
        if k in proposed:
            out[k] = (m, STATUS_PROPOSED)
        elif k[2] >= today or not freeze or k in (pending or ()):
            out[k] = (m, STATUS_LIVE)
        # else: a finished day that is neither accepted nor proposed was rejected -> never shown as hours
    return out
