"""Pure interval arithmetic on (start, end) epoch-second tuples."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

Interval = tuple[float, float]


def parse_ts(value: object) -> float | None:
    """ISO-8601 date+time (Z or offset; naive = UTC) -> epoch seconds; None when unparseable or date-only."""
    if not isinstance(value, str) or len(value) < 16 or len(value) > 40:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    try:
        return dt.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def merge_events(events: Iterable[tuple[float, bool]], gap: float) -> list[tuple[float, float, bool]]:
    """(ts, ends_turn) points of ONE session -> blocks (start, end, closed).

    Consecutive points <= gap apart are one block unless the earlier point ends an agent turn: the agent then
    waits for the person, and that wait is not agent work (FIXLIST 8). `closed` = block ended by a turn end.
    """
    out: list[list] = []
    for ts, ends in sorted(events):
        if out and not out[-1][2] and ts - out[-1][1] <= gap:
            out[-1][1] = ts
            out[-1][2] = ends
        else:
            out.append([ts, ts, ends])
    return [(a, b, c) for a, b, c in out]


def union_blocks(blocks: Iterable[tuple[float, float, bool]], gap: float) -> list[Interval]:
    """Union of blocks from several sessions; an open block (agent still busy) bridges to the next one
    within `gap`, a closed block (turn ended) never bridges."""
    out: list[list] = []
    for s, e, closed in sorted(blocks):
        if out and (s <= out[-1][1] or (not out[-1][2] and s - out[-1][1] <= gap)):
            if e >= out[-1][1]:
                out[-1][1] = e
                out[-1][2] = closed
        else:
            out.append([s, e, closed])
    return [(a, b) for a, b, _ in out]


def subtract(a: Iterable[Interval], b: Iterable[Interval]) -> list[Interval]:
    """a minus b (both unioned first)."""
    bm = merge(b)
    out: list[Interval] = []
    for s, e in merge(a):
        if s == e:  # a point survives unless some b covers it
            if not any(bs <= s <= be for bs, be in bm):
                out.append((s, e))
            continue
        cur = s
        for bs, be in bm:
            if be <= cur or bs >= e:
                continue
            if bs > cur:
                out.append((cur, bs))
            cur = max(cur, be)
            if cur >= e:
                break
        if cur < e:
            out.append((cur, e))
    return out


def merge(intervals: Iterable[Interval], gap: float = 0.0) -> list[Interval]:
    """Union of intervals; neighbours closer than/equal to `gap` are joined."""
    out: list[Interval] = []
    for s, e in sorted(i for i in intervals if i[1] >= i[0]):
        if out and s - out[-1][1] <= gap:
            if e > out[-1][1]:
                out[-1] = (out[-1][0], e)
        else:
            out.append((s, e))
    return out


def merge_points(points: Iterable[float], gap: float) -> list[Interval]:
    """Timestamps -> work blocks: consecutive points <= gap apart are one block."""
    return merge(((p, p) for p in points), gap)


def total(intervals: Iterable[Interval]) -> float:
    return sum(e - s for s, e in intervals)


def clip(intervals: Iterable[Interval], lo: float | None, hi: float | None = None) -> list[Interval]:
    out = []
    for s, e in intervals:
        if lo is not None:
            s = max(s, lo)
        if hi is not None:
            e = min(e, hi)
        if e > s:
            out.append((s, e))
    return out


def intersect(a: Iterable[Interval], b: Iterable[Interval]) -> list[Interval]:
    am, bm = merge(a), merge(b)
    out: list[Interval] = []
    i = j = 0
    while i < len(am) and j < len(bm):
        s, e = max(am[i][0], bm[j][0]), min(am[i][1], bm[j][1])
        if e > s:
            out.append((s, e))
        if am[i][1] < bm[j][1]:
            i += 1
        else:
            j += 1
    return out


def anchored_merge(anchors: Sequence[Interval], extras: Sequence[Interval], gap: float) -> list[Interval]:
    """Merge anchors+extras (gap-joined) but keep only groups holding >= 1 anchor.

    Extras never create time on their own; they only extend an anchor.
    """
    tagged = sorted([(s, e, 1) for s, e in anchors] + [(s, e, 0) for s, e in extras])
    groups: list[list[float]] = []  # [start, end, has_anchor]
    for s, e, is_anchor in tagged:
        if groups and s - groups[-1][1] <= gap:
            groups[-1][1] = max(groups[-1][1], e)
            groups[-1][2] = max(groups[-1][2], is_anchor)
        else:
            groups.append([s, e, is_anchor])
    return [(g[0], g[1]) for g in groups if g[2]]


def intersect_each(items: Iterable[Interval], windows: Sequence[Interval]) -> list[Interval]:
    """Each interval cut to the windows, WITHOUT merging (keeps per-session sums)."""
    out: list[Interval] = []
    for s, e in items:
        for a, b in windows:
            lo, hi = max(s, a), min(e, b)
            if hi > lo:
                out.append((lo, hi))
    return out


def day_seconds(intervals: Iterable[Interval], tz: ZoneInfo) -> dict[str, int]:
    """Integer seconds per local date (rounded once per day; FIXLIST 10)."""
    return {d: int(round(v)) for d, v in split_by_day(intervals, tz).items() if round(v) > 0}


def split_by_day(intervals: Iterable[Interval], tz: ZoneInfo) -> dict[str, float]:
    """Seconds per local calendar date (YYYY-MM-DD); intervals are cut at local midnight."""
    per_day: dict[str, float] = defaultdict(float)
    for s, e in intervals:
        cur = s
        while cur < e:
            local = datetime.fromtimestamp(cur, tz)
            nxt_date = local.date() + timedelta(days=1)
            midnight = datetime.combine(nxt_date, time(0), tzinfo=tz).timestamp()
            end = min(e, midnight)
            per_day[local.date().isoformat()] += end - cur
            cur = end
    return dict(per_day)
