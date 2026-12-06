"""Measurement: attributed spans -> per (project, period, day) intervals and seconds. Pure functions.

A Measurement is the unit that gets frozen (FIXLIST 2): integer-second intervals of certain human and agent
time, prompt touch times (for the cross-project split), commit counts and evidence codes. Manual entries are
NOT part of a measurement; they are applied on top at assembly time (`assemble.py`), so adding a meeting to
a finished day never needs a re-measurement.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import intervals as iv
from .attribution import Span, attribute_session, session_hash, unattributed
from .config import Project
from .rules import Rules
from .sources import Commit, Session

BILLED = "billed"
BEFORE = "before"


@dataclass
class Measurement:
    project: str
    period: str
    date: str
    human_iv: list[tuple[int, int]] = field(default_factory=list)  # certain auto human, before the split
    agent_iv: list[tuple[int, int]] = field(default_factory=list)
    touches: list[int] = field(default_factory=list)
    agent_session_s: int = 0
    probable_human_s: int = 0
    probable_agent_s: int = 0
    probable_agent_session_s: int = 0
    commits: int = 0
    commit_shas: list[str] = field(default_factory=list)
    own_commit_ts: list[int] = field(default_factory=list)
    reasons: dict[str, int] = field(default_factory=dict)
    sessions: list[str] = field(default_factory=list)  # hashed session ids (certain)
    probable_sessions: int = 0
    presence: bool = False

    def values(self) -> dict:
        """Canonical content (what acceptance compares and what gets hashed)."""
        return {
            "human_iv": [list(x) for x in self.human_iv], "agent_iv": [list(x) for x in self.agent_iv],
            "touches": self.touches, "agent_session_s": self.agent_session_s,
            "probable_human_s": self.probable_human_s, "probable_agent_s": self.probable_agent_s,
            "probable_agent_session_s": self.probable_agent_session_s, "commits": self.commits,
            "commit_shas": self.commit_shas, "own_commit_ts": self.own_commit_ts, "reasons": self.reasons,
            "sessions": self.sessions, "probable_sessions": self.probable_sessions, "presence": self.presence,
        }

    @classmethod
    def from_values(cls, project: str, period: str, date: str, v: dict) -> Measurement:
        return cls(project, period, date, [tuple(x) for x in v.get("human_iv", [])],
                   [tuple(x) for x in v.get("agent_iv", [])], list(v.get("touches", [])),
                   int(v.get("agent_session_s", 0)), int(v.get("probable_human_s", 0)),
                   int(v.get("probable_agent_s", 0)), int(v.get("probable_agent_session_s", 0)),
                   int(v.get("commits", 0)), list(v.get("commit_shas", [])), list(v.get("own_commit_ts", [])),
                   dict(v.get("reasons", {})), list(v.get("sessions", [])), int(v.get("probable_sessions", 0)),
                   bool(v.get("presence", False)))

    @property
    def human_s(self) -> int:
        return int(iv.total(self.human_iv))

    @property
    def agent_s(self) -> int:
        return int(iv.total(self.agent_iv))

    def is_empty(self) -> bool:
        return not (self.human_iv or self.agent_iv or self.probable_human_s or self.probable_agent_s
                    or self.commits)


@dataclass
class PersonInput:
    sessions: list[Session]
    commits: dict[str, list[Commit]]  # target key -> commits of its local repos
    presence: Sequence[tuple[int, int | None]] = ()
    tags: dict[str, str] = field(default_factory=dict)  # session_id -> project key | @internal | none
    own_authors: tuple[str, ...] = ()
    now: float = 0.0


@dataclass
class MeasureResult:
    measurements: dict[tuple[str, str, str], Measurement]
    spans: list[Span]
    unattributed_s: dict[str, int]  # local date (Europe/Warsaw of the first project) -> seconds
    internal_s: dict[str, int]
    future_events: int = 0


def period_windows(p: Project, rules: Rules, now: float) -> dict[str, list[iv.Interval]]:
    """Billing window, each prior period's window (capped at start), and 'before' = the rest before start."""
    tz = p.tz
    start = p.start.timestamp()
    out: dict[str, list[iv.Interval]] = {BILLED: [(start, p.end.timestamp() if p.end else now + rules.future_skew_s)]}
    prior: list[iv.Interval] = []
    for per in p.prior_periods:
        lo = datetime.combine(per.since, datetime.min.time(), tzinfo=tz).timestamp()
        hi = start
        if per.until is not None:
            hi = min(hi, datetime.combine(per.until + timedelta(days=1), datetime.min.time(), tzinfo=tz).timestamp())
        out[per.key] = [(lo, hi)] if hi > lo else []
        prior += out[per.key]
    floor = min([start] + [a for a, _ in prior]) - rules.lookback_s
    out[BEFORE] = iv.subtract([(floor, start)], prior)
    return out


def events_in(sess: Session, cover: list[iv.Interval]) -> list:
    """Events of a session inside the (merged, sorted) cover intervals; linear two-pointer walk."""
    out, j = [], 0
    for e in sess.events:
        while j < len(cover) and cover[j][1] < e.ts:
            j += 1
        if j == len(cover):
            break
        if cover[j][0] <= e.ts:
            out.append(e)
    return out


def presence_slots(samples: Sequence[tuple[int, int | None]], rules: Rules) -> list[iv.Interval]:
    return [(ts - rules.presence_slot_s, float(ts)) for ts, idle in samples
            if idle is not None and idle < rules.presence_idle_max_ms]


def human_blocks(prompts: list[float], rules: Rules, slots: list[iv.Interval],
                 activity: list[iv.Interval]) -> list[iv.Interval]:
    """Prompts -> blocks. Presence may extend a block by <= presence_extend_max_s, and only with slots that
    overlap the project's own activity (FIXLIST 34). Presence never creates time alone."""
    blocks = iv.merge(((p - rules.human_lead_s, p) for p in prompts), rules.human_gap_s)
    if not slots or not blocks:
        return blocks
    m = rules.presence_extend_max_s
    reach = [(s - m, e + m) for s, e in blocks]
    near_activity = iv.intersect(slots, [(a - rules.presence_slot_s, b + rules.presence_slot_s)
                                         for a, b in iv.merge(activity + blocks)])
    usable = iv.intersect(near_activity, reach)
    return iv.anchored_merge(blocks, usable, rules.human_gap_s)


def _ints(ivs: list[iv.Interval]) -> list[tuple[int, int]]:
    return [(int(round(a)), int(round(b))) for a, b in iv.merge(ivs) if round(b) > round(a)]


def _split_day(ivs: list[iv.Interval], tz) -> dict[str, list[iv.Interval]]:
    out: dict[str, list[iv.Interval]] = defaultdict(list)
    for s, e in ivs:
        cur = s
        while cur < e:
            local = datetime.fromtimestamp(cur, tz)
            midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), tzinfo=tz).timestamp()
            end = min(e, midnight)
            out[local.date().isoformat()].append((cur, end))
            cur = end
    return out


def _day_of(ts: float, tz) -> str:
    return datetime.fromtimestamp(ts, tz).date().isoformat()


def measure(projects: dict[str, Project], data: PersonInput, rules_for=lambda p: p.rules) -> MeasureResult:
    """All projects of one person. Agent time: per project independently; human: pre-split per project."""
    spans: list[Span] = []
    by_session: dict[str, Session] = {}
    unattr_prompts: list[float] = []
    for s in data.sessions:
        by_session[s.key] = s
        first = next(iter(projects.values()), None)
        sp = attribute_session(s, first.rules if first else rules_for(None), data.tags.get(s.session_id))
        spans += sp
        unattr_prompts += unattributed(s, sp)
    out: dict[tuple[str, str, str], Measurement] = {}
    certain_human_all: list[iv.Interval] = []
    staged = []
    slots_cache: dict[int, list[iv.Interval]] = {}
    for p in projects.values():
        rules = rules_for(p)
        slots = slots_cache.setdefault(id(rules), presence_slots(data.presence, rules))
        for period, windows in period_windows(p, rules, data.now).items():
            if not windows:
                continue
            targets = {p.key} | ({f"{p.key}~{period}"} if period not in (BILLED, BEFORE) else set())
            staged.append(_measure_period(p, rules, period, windows, targets, spans, by_session, data, slots))
            certain_human_all += staged[-1]["human"]
    certain_human_all = iv.merge(certain_human_all)
    for st in staged:
        _emit(st, certain_human_all, out)
    first_tz = next(iter(projects.values())).tz if projects else None
    unattr_s: dict[str, int] = {}
    internal_s: dict[str, int] = {}
    if first_tz is not None:
        r0 = next(iter(projects.values())).rules
        un = iv.subtract(iv.merge(((t - r0.human_lead_s, t) for t in unattr_prompts), r0.human_gap_s),
                         certain_human_all)
        unattr_s = iv.day_seconds(un, first_tz)
        internal_prompts = [e.ts for sp in spans if sp.confidence == "internal"
                            for e in by_session[sp.session].events if e.is_prompt and sp.lo <= e.ts <= sp.hi]
        internal_s = iv.day_seconds(iv.merge(((t - r0.human_lead_s, t) for t in internal_prompts),
                                             r0.human_gap_s), first_tz)
    future = sum(1 for s in data.sessions for e in s.events if e.ts > data.now + 300)
    return MeasureResult(out, spans, unattr_s, internal_s, future)


def _measure_period(p: Project, rules: Rules, period: str, windows: list[iv.Interval], targets: set[str],
                    spans: list[Span], by_session: dict[str, Session], data: PersonInput,
                    slots: list[iv.Interval]) -> dict:
    cov: dict[str, dict[str, list[iv.Interval]]] = defaultdict(lambda: defaultdict(list))
    reasons: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for sp in spans:
        if sp.target not in targets or sp.confidence == "internal":
            continue
        if not any(sp.lo <= b and sp.hi >= a for a, b in windows):
            continue
        parts = iv.intersect([(sp.lo, sp.hi)], windows) or [(max(sp.lo, windows[0][0]), sp.hi)]
        # whole span: a block that crosses the window edge is built first, then clipped
        cov[sp.confidence][sp.session].append((sp.lo, sp.hi))
        for r in sp.reasons:
            for a, _ in parts:
                reasons[_day_of(a, p.tz)][r] += 1
    res: dict[str, object] = {"p": p, "period": period, "reasons": reasons}
    by_conf: dict[str, dict] = {}
    for conf in ("certain", "probable"):
        blocks_all, per_session, prompts, sessions_by_day = [], [], [], defaultdict(set)
        for key, cover in cov[conf].items():
            cover = iv.merge(cover)
            sess = by_session[key]
            inside = events_in(sess, cover)
            blocks = iv.merge_events([(e.ts, e.ends_turn) for e in inside], rules.agent_gap_s)
            blocks_all += blocks
            per_session += [(a, b) for a, b, _ in blocks]
            sh = session_hash(sess.session_id)
            for e in inside:
                if e.is_prompt:
                    prompts.append(e.ts)
            for d in {_day_of(e.ts, p.tz) for e in inside}:
                sessions_by_day[d].add(sh)
        agent = iv.intersect(iv.union_blocks(blocks_all, rules.agent_gap_s), windows)
        by_conf[conf] = {"agent": agent, "prompts": prompts, "sessions": sessions_by_day,
                         "per_session": iv.intersect_each(per_session, windows)}
        res[conf] = by_conf[conf]
    cert = by_conf["certain"]
    human = iv.intersect(human_blocks(cert["prompts"], rules, slots, cert["agent"]), windows)
    res["human"] = human
    res["presence"] = bool(slots)
    commits = [c for t in targets for c in data.commits.get(t, [])]
    res["commits"] = [c for c in commits if any(a <= c.ts < b for a, b in windows)]
    res["own_authors"] = tuple(a.lower() for a in data.own_authors)
    res["rules"] = rules
    res["windows"] = windows
    return res


def _emit(st: dict, certain_human_all: list[iv.Interval], out: dict) -> None:
    p: Project = st["p"]
    tz = p.tz
    period = st["period"]
    windows = st["windows"]
    cert, prob = st["certain"], st["probable"]
    days: dict[str, Measurement] = {}

    def m(d: str) -> Measurement:
        if d not in days:
            days[d] = Measurement(p.key, period, d)
        return days[d]

    for d, ivs in _split_day(st["human"], tz).items():
        m(d).human_iv = _ints(ivs)
    for d, ivs in _split_day(cert["agent"], tz).items():
        m(d).agent_iv = _ints(ivs)
    for t in cert["prompts"]:
        if any(a <= t < b for a, b in windows):
            m(_day_of(t, tz)).touches.append(int(round(t)))
    for d, secs in iv.day_seconds(cert["per_session"], tz).items():
        m(d).agent_session_s = secs
    p_agent = iv.subtract(prob["agent"], cert["agent"])
    for d, secs in iv.day_seconds(p_agent, tz).items():
        m(d).probable_agent_s = secs
    for d, secs in iv.day_seconds(prob["per_session"], tz).items():
        m(d).probable_agent_session_s = secs
    rules: Rules = st["rules"]
    p_human = iv.subtract(iv.intersect(iv.merge(((t - rules.human_lead_s, t) for t in prob["prompts"]),
                                                rules.human_gap_s), windows), certain_human_all)
    for d, secs in iv.day_seconds(p_human, tz).items():
        m(d).probable_human_s = secs
    for c in st["commits"]:
        x = m(_day_of(c.ts, tz))
        x.commits += 1
        x.commit_shas.append(c.sha[:7])
        if any(a in c.author.lower() for a in st["own_authors"] if a):
            x.own_commit_ts.append(int(c.ts))
    for d, rs in st["reasons"].items():
        m(d).reasons = dict(sorted(rs.items()))
    for d, hs in cert["sessions"].items():
        m(d).sessions = sorted(hs)
    for d, hs in prob["sessions"].items():
        m(d).probable_sessions = len(hs)
    for d, x in days.items():
        x.touches.sort()
        x.commit_shas.sort()
        x.own_commit_ts.sort()
        x.presence = bool(st["presence"]) and bool(x.human_iv)
        if not x.is_empty():
            out[(p.key, period, d)] = x
