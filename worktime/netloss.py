"""Time lost to the network, "stracone przez sieć" (plan step 3.10, ADR-0007). Pure functions, no I/O.

Three local sources, each an UPPER BOUND, shown in the report next to the billed hours and never added to them or
subtracted from them:
- API gaps: a Claude Code transcript line with a network API error until the next real reply of the same file,
  capped at API_GAP_CAP_S, minus that file's median reply time (normal model thinking is not a loss);
- link down: Wi-Fi disconnect -> next connect (wpa_supplicant), counted only inside Claude Code work spans;
- probe down: failed connectivity samples (`worktime net-probe`, every PROBE_PERIOD_S), same rule.
"""

from __future__ import annotations

import re
import statistics
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from . import intervals as iv

API_GAP_CAP_S = 30 * 60  # Kamil 2026-11-21: one event counts at most 30 min
REPLY_SAMPLE_MAX_S = 30 * 60  # longer input->reply waits are not "normal thinking" and stay out of the median
LINK_CAP_S = 60 * 60  # a disconnect with no reconnect in the journal (shutdown, journal rotated) counts at most 1 h
PROBE_PERIOD_S = 5 * 60

# Connection failures only: rate limits, overload and 5xx are the provider's state, not this machine's network.
NETWORK_ERROR_RE = re.compile(
    r"ECONNRESET|ETIMEDOUT|ENOTFOUND|EAI_AGAIN|ECONNREFUSED|ENETUNREACH|EHOSTUNREACH|Connection dropped|"
    r"Can't reach the API|No response from API|Connection error|fetch failed|socket hang up|network error", re.I)

COL_API_HUMAN = "api_ty"
COL_API_AGENTS = "api_agenci"
COL_LINK = "wifi"
COL_PROBE = "sonda"
COL_TOTAL = "razem"
COLUMNS = (COL_API_HUMAN, COL_API_AGENTS, COL_LINK, COL_PROBE, COL_TOTAL)


def is_network_error(text: str | None) -> bool:
    return bool(text) and bool(NETWORK_ERROR_RE.search(text or ""))


@dataclass
class FileTimeline:
    """One transcript file: when input reached the model, when it replied, when a network error ended a request."""

    key: str  # same as sources.Session.key ("<slug dir>/<relative file>")
    subagent: bool
    inputs: list[float] = field(default_factory=list)  # user lines (prompts and tool results)
    replies: list[float] = field(default_factory=list)  # assistant lines that are not API errors
    errors: list[float] = field(default_factory=list)  # assistant API error lines of the network class


def median_reply_s(t: FileTimeline) -> float:
    """Median wait from an input line to the first reply after it; 0 when there is no sample."""
    replies = sorted(t.replies)
    waits = []
    for u in t.inputs:
        i = bisect_right(replies, u)
        if i < len(replies) and replies[i] - u <= REPLY_SAMPLE_MAX_S:
            waits.append(replies[i] - u)
    return float(statistics.median(waits)) if waits else 0.0


@dataclass(frozen=True)
class ApiGap:
    key: str
    subagent: bool
    error_ts: float
    raw_s: float  # error -> next reply, capped
    lost_s: float  # raw minus the file's median reply time, >= 0

    @property
    def interval(self) -> iv.Interval:
        return (self.error_ts, self.error_ts + self.lost_s)


def api_gaps(t: FileTimeline) -> list[ApiGap]:
    """Network errors -> lost-time gaps. Errors before the same reply form ONE gap (retries count once). An error
    with no later reply in the file (session closed) is not counted: nothing shows how long the wait was."""
    replies = sorted(t.replies)
    med = median_reply_s(t)
    out: list[ApiGap] = []
    covered_until = float("-inf")
    for e in sorted(t.errors):
        if e < covered_until:
            continue
        i = bisect_right(replies, e)
        if i >= len(replies):
            break
        raw = min(replies[i] - e, API_GAP_CAP_S)
        out.append(ApiGap(t.key, t.subagent, e, raw, max(0.0, raw - med)))
        covered_until = replies[i]
    return out


def link_down(events: Iterable[tuple[float, bool]], hi: float) -> list[iv.Interval]:
    """(ts, is_up) link events -> merged down intervals. A down with no later up lasts until `hi`, at most
    LINK_CAP_S. Repeated downs before an up keep the first one."""
    out: list[iv.Interval] = []
    down_at: float | None = None
    for ts, up in sorted(events):
        if up:
            if down_at is not None:
                out.append((down_at, min(ts, down_at + LINK_CAP_S)))
            down_at = None
        elif down_at is None:
            down_at = ts
    if down_at is not None and hi > down_at:
        out.append((down_at, min(hi, down_at + LINK_CAP_S)))
    return iv.merge(out)


def probe_down(samples: Iterable[tuple[float, bool]], period: float = PROBE_PERIOD_S) -> list[iv.Interval]:
    """Each failed sample stands for the `period` before it (the time since the previous sample); merged."""
    return iv.merge((ts - period, ts) for ts, ok in samples if not ok)


@dataclass(frozen=True)
class WorkSpan:
    """The part of a Claude Code span this module needs (attribution.Span without its evidence)."""

    session: str
    project: str
    lo: float
    hi: float


def _project_of(key: str, ts: float, spans_by_session: dict[str, list[WorkSpan]]) -> str | None:
    for sp in spans_by_session.get(key, ()):
        if sp.lo <= ts <= sp.hi:
            return sp.project
    return None


def day_seconds(gaps: Sequence[ApiGap], link: Sequence[iv.Interval], probe: Sequence[iv.Interval],
                spans: Sequence[WorkSpan], tzs: dict,
                present: Sequence[iv.Interval] | None = None) -> dict[tuple[str, str], dict[str, int]]:
    """(project, local date) -> seconds per column. API gaps belong to the project of the span holding the error;
    link and probe intervals count where they overlap that project's spans. COL_TOTAL is the union of everything
    for the project (no double counting), so it is <= the sum of the columns.

    `present` (presence slots: the person was at an awake machine) gates everything that waits for a PERSON: link,
    probe and the human API gaps. A session span stays open while the lid is closed or the laptop is off, and
    suspend itself drops Wi-Fi (2026-11-16: 3 h of "link down" were suspends). Agent gaps are not gated: an agent
    waits whether or not anybody watches. None = no presence source (spans only, documented upper bound)."""
    by_session: dict[str, list[WorkSpan]] = defaultdict(list)
    work: dict[str, list[iv.Interval]] = defaultdict(list)
    for sp in spans:
        if sp.project in tzs:
            by_session[sp.session].append(sp)
            work[sp.project].append((sp.lo, sp.hi))
    per: dict[str, dict[str, list[iv.Interval]]] = defaultdict(lambda: defaultdict(list))
    for g in gaps:
        if g.lost_s <= 0:
            continue
        p = _project_of(g.key, g.error_ts, by_session)
        if p is None:
            continue
        if g.subagent:
            per[p][COL_API_AGENTS].append(g.interval)
        else:
            per[p][COL_API_HUMAN] += [g.interval] if present is None else iv.intersect([g.interval], present)
    for p, w0 in work.items():
        w = w0 if present is None else iv.intersect(w0, present)
        if link:
            per[p][COL_LINK] = iv.intersect(link, w)
        if probe:
            per[p][COL_PROBE] = iv.intersect(probe, w)
    out: dict[tuple[str, str], dict[str, int]] = defaultdict(dict)
    for p, cols in per.items():
        union: list[iv.Interval] = []
        for col, ivs in cols.items():
            union += ivs
            for d, secs in _sum_by_day(ivs, tzs[p]).items():
                out[(p, d)][col] = secs
        for d, secs in iv.day_seconds(iv.merge(union), tzs[p]).items():
            out[(p, d)][COL_TOTAL] = secs
    return {k: v for k, v in out.items() if v.get(COL_TOTAL)}


def _sum_by_day(ivs: Sequence[iv.Interval], tz) -> dict[str, int]:
    """Per-day sum WITHOUT merging: two agents waiting at the same time lost twice the agent time."""
    per: dict[str, float] = defaultdict(float)
    for a in ivs:
        for d, v in iv.split_by_day([a], tz).items():
            per[d] += v
    return {d: int(round(v)) for d, v in per.items() if round(v) > 0}
