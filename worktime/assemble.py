"""Assembly: frozen/live measurements + manual entries -> final day rows of one person. Pure functions.

Cross-project rule for HUMAN time (brief 15): one minute of a person is billed to at most one project. Where
measured or manual intervals of two projects overlap, the minute goes to the project of the most recent
genuine prompt / manual entry start before it (last touch). The minutes taken away are reported per day as
`switching_s` ("przełączanie"). A manual entry overlapping another project's measured time is flagged; it wins
only when it was added with explicit confirmation (`confirmed_overlap`). Agent time is per project, never split.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from . import intervals as iv
from .config import Project
from .manual import Entry
from .measure import BEFORE, BILLED, Measurement

STATUS_ACCEPTED = "zatwierdzony"
STATUS_LIVE = "w toku"
STATUS_PROPOSED = "propozycja"


@dataclass
class DayRow:
    person: str
    project: str
    period: str
    date: str
    status: str = STATUS_ACCEPTED
    human_s: int = 0
    human_auto_s: int = 0
    manual_s: int = 0
    switching_s: int = 0
    agent_s: int = 0
    wallclock_s: int = 0
    agent_session_s: int = 0
    probable_human_s: int = 0
    probable_agent_s: int = 0
    probable_agent_session_s: int = 0
    commits: int = 0
    commit_shas: list[str] = field(default_factory=list)
    reasons: dict[str, int] = field(default_factory=dict)
    sessions: int = 0
    method: str = ""
    flags: list[str] = field(default_factory=list)

    @property
    def sum_s(self) -> int:
        return self.human_s + self.agent_s

    @property
    def billed(self) -> bool:
        return self.period == BILLED and self.status != STATUS_PROPOSED


def _pieces(cover: dict[str, list[iv.Interval]]) -> list[tuple[float, float, set[str]]]:
    """Elementary pieces of the union with the set of projects covering each."""
    pts = sorted({x for ivs in cover.values() for a, b in ivs for x in (a, b)})
    merged = {k: iv.merge(v) for k, v in cover.items()}
    out = []
    for a, b in zip(pts, pts[1:], strict=False):
        mid = (a + b) / 2
        owners = {k for k, ivs in merged.items() if any(s <= mid <= e for s, e in ivs)}
        if owners:
            out.append((a, b, owners))
    return out


def split_human(auto: dict[str, list[iv.Interval]], manual: dict[str, list[Entry]],
                touches: dict[str, list[float]]) -> tuple[dict[str, list[iv.Interval]], dict[str, list[iv.Interval]],
                                                          dict[str, set[str]]]:
    """-> (owned intervals per project, intervals taken away per project, overlap flags per project)."""
    cover: dict[str, list[iv.Interval]] = defaultdict(list)
    confirmed: dict[str, list[iv.Interval]] = defaultdict(list)
    tch: dict[str, list[float]] = {k: sorted(v) for k, v in touches.items()}
    for k, v in auto.items():
        cover[k] += v
    for k, ents in manual.items():
        for e in ents:
            span = (e.start.timestamp(), e.end.timestamp())
            cover[k].append(span)
            tch.setdefault(k, []).append(span[0])
            if e.confirmed_overlap:
                confirmed[k].append(span)
    for k in tch:
        tch[k].sort()
    flags: dict[str, set[str]] = defaultdict(set)
    for k, ents in manual.items():
        for e in ents:
            span = [(e.start.timestamp(), e.end.timestamp())]
            for q, ivs in auto.items():
                if q != k and iv.intersect(span, ivs):
                    flags[k].add(f"wpis ręczny nakłada się na zmierzony czas projektu {q}"
                                 + (" (potwierdzone)" if e.confirmed_overlap else " (niepotwierdzone)"))
    owned: dict[str, list[iv.Interval]] = defaultdict(list)
    lost: dict[str, list[iv.Interval]] = defaultdict(list)
    for a, b, owners in _pieces(cover):
        if len(owners) == 1:
            owned[next(iter(owners))].append((a, b))
            continue
        conf = sorted(k for k in owners if any(s <= a and b <= e for s, e in confirmed.get(k, [])))
        if conf:
            win = conf[0]
        else:
            win = max(sorted(owners), key=lambda k, end=b: _last_touch(tch.get(k, []), end))
        owned[win].append((a, b))
        for k in owners - {win}:
            lost[k].append((a, b))
    return ({k: iv.merge(v) for k, v in owned.items()}, {k: iv.merge(v) for k, v in lost.items()}, flags)


def _last_touch(ts: list[float], end: float) -> float:
    i = bisect_right(ts, end)
    return ts[i - 1] if i else float("-inf")


def _fl(pairs) -> list[iv.Interval]:
    return [(float(a), float(b)) for a, b in pairs]


def _method(m: Measurement | None, has_manual: bool) -> str:
    parts = []
    if m is not None and m.human_iv:
        parts.append("prompts+presence" if m.presence else "prompts")
    if m is not None and m.agent_iv:
        parts.append("agent")
    if has_manual:
        parts.append("manual")
    return "+".join(parts) or "-"


def assemble(person: str, projects: dict[str, Project], meas: dict[tuple[str, str, str], tuple[Measurement, str]],
             manual: list[Entry], day_max_s: float = 16 * 3600, hole_s: float = 1800) -> list[DayRow]:
    """`meas`: key -> (measurement, status). Returns rows for billed + informational periods."""
    rows: list[DayRow] = []
    # ---- billed: cross-project human split
    auto: dict[str, list[iv.Interval]] = defaultdict(list)
    touches: dict[str, list[float]] = defaultdict(list)
    for (proj, period, _), (m, status) in meas.items():
        if period == BILLED and status != STATUS_PROPOSED:
            auto[proj] += _fl(m.human_iv)
            touches[proj] += [float(t) for t in m.touches]
    man_by: dict[str, list[Entry]] = defaultdict(list)
    for e in manual:
        if e.project in projects:
            man_by[e.project].append(e)
    owned, lost, flags = split_human(dict(auto), dict(man_by), dict(touches))
    for p in projects.values():
        tz = p.tz
        days = {d for (k, per, d) in meas if k == p.key and per == BILLED}
        h_day = iv.day_seconds(owned.get(p.key, []), tz)
        lost_day = iv.day_seconds(lost.get(p.key, []), tz)
        man_iv = [(e.start.timestamp(), e.end.timestamp()) for e in man_by.get(p.key, [])]
        man_day = iv.day_seconds(man_iv, tz)
        days |= set(h_day) | set(man_day)
        agent_all = _fl(x for (k, per, _), (m, st) in meas.items()
                        if k == p.key and per == BILLED and st != STATUS_PROPOSED for x in m.agent_iv)
        wall_day = iv.day_seconds(iv.merge(owned.get(p.key, []) + agent_all), tz)
        measured_all = iv.merge(owned.get(p.key, []) + agent_all + man_iv)
        for d in sorted(days):
            m, status = meas.get((p.key, BILLED, d), (None, STATUS_ACCEPTED))
            r = DayRow(person, p.key, BILLED, d, status)
            if m is not None and status != STATUS_PROPOSED:
                _fill_measured(r, m)
                r.human_auto_s = m.human_s
                holes = [t for t in m.own_commit_ts
                         if not any(a - hole_s <= t <= b + hole_s for a, b in measured_all)]
                if holes:
                    r.flags.append(f"dziura w pomiarze: {len(holes)} commit(ów) bez zmierzonego czasu ±30 min")
            r.human_s = h_day.get(d, 0)
            r.manual_s = man_day.get(d, 0)
            r.switching_s = lost_day.get(d, 0)
            r.wallclock_s = wall_day.get(d, 0)
            r.method = _method(m if status != STATUS_PROPOSED else None, d in man_day)
            if r.human_s > day_max_s:
                r.flags.append(f"ponad {day_max_s / 3600:.0f} h czasu człowieka w dniu")
            r.flags += sorted(f for f in flags.get(p.key, set())
                              if any(_day(e.start.timestamp(), tz) == d for e in man_by.get(p.key, [])))
            rows.append(r)
    # ---- informational periods (prior + before): measured only, no manual, no split
    for (proj, period, d), (m, status) in sorted(meas.items()):
        if period == BILLED or proj not in projects:
            continue
        r = DayRow(person, proj, period, d, status)
        _fill_measured(r, m)
        r.human_s = r.human_auto_s = m.human_s
        r.wallclock_s = int(iv.total(iv.merge(_fl(m.human_iv + m.agent_iv))))
        r.method = _method(m, False)
        rows.append(r)
    return rows


def _fill_measured(r: DayRow, m: Measurement) -> None:
    r.agent_s = m.agent_s
    r.agent_session_s = m.agent_session_s
    r.probable_human_s = m.probable_human_s
    r.probable_agent_s = m.probable_agent_s
    r.probable_agent_session_s = m.probable_agent_session_s
    r.commits = m.commits
    r.commit_shas = list(m.commit_shas)
    r.reasons = dict(m.reasons)
    r.sessions = len(m.sessions)


def _day(ts: float, tz) -> str:
    return datetime.fromtimestamp(ts, tz).date().isoformat()


PERIOD_LABELS = {BILLED: "rozliczane od startu", BEFORE: "przed startem (poza okresami)"}


def period_label(p: Project, period: str) -> str:
    for per in p.prior_periods:
        if per.key == period:
            return per.label
    return PERIOD_LABELS.get(period, period)
