"""Probable activity outside Claude Code (ADR-0006). Pure functions, no I/O.

Readers in `activity_sources.py` turn browser visits, sent-mail headers and calendar events into
`Hit`s. The sensitive text (page title, URL, subject, address) is matched here and DROPPED: a Hit carries only time,
duration, project key and source name. Hits are never certain, never frozen, never billed and never pushed; the
report shows them in a separate section, and mail/calendar hits become manual-entry SUGGESTIONS that a person
may add with `worktime add` (the only way they can reach billing).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from . import intervals as iv

SOURCE_BROWSER = "przeglądarka"
SOURCE_MAIL = "poczta"
SOURCE_CALENDAR = "kalendarz"
SOURCES = (SOURCE_BROWSER, SOURCE_MAIL, SOURCE_CALENDAR)

MAIL_LEAD_S = 15 * 60  # writing time assumed before a sent mail (same as a prompt's human lead)
MAIL_MERGE_GAP_S = 30 * 60  # mails closer than this form one suggested block
VISIT_MIN_S, VISIT_MAX_S = 60, 15 * 60  # a browser visit counts 1..15 min (visit_duration is often 0)
EVENT_MAX_S = 8 * 3600


@dataclass(frozen=True)
class Hit:
    ts: float  # start, unix seconds
    dur_s: int
    project: str
    source: str  # one of SOURCES


@dataclass(frozen=True)
class Suggestion:
    project: str
    start: float
    end: float
    type: str  # manual entry type: spotkanie | praca offline
    source: str
    count: int  # mails / events behind this block


class ActivityMatcher:
    """Project of a text, host or e-mail address; None when no project or MORE than one project matches."""

    def __init__(self, projects: dict):
        self._kw: list[tuple[str, re.Pattern]] = []
        self._domains: list[tuple[str, tuple[str, ...]]] = []
        for key in sorted(projects):
            p = projects[key]
            if p.keywords:
                self._kw.append((key, re.compile(r"\b(?:" + "|".join(re.escape(k) for k in p.keywords) + r")\b",
                                                 re.I)))
            if p.domains:
                self._domains.append((key, p.domains))

    @staticmethod
    def one_of(keys: set[str]) -> str | None:
        return next(iter(keys)) if len(keys) == 1 else None

    def text(self, text: str | None) -> str | None:
        if not text:
            return None
        return self.one_of({k for k, rx in self._kw if rx.search(text)})

    def host(self, host: str | None) -> str | None:
        if not host:
            return None
        h = host.lower().strip(".")
        return self.one_of({k for k, ds in self._domains if any(h == d or h.endswith("." + d) for d in ds)})

    def address(self, addr: str | None) -> str | None:
        if not addr or "@" not in addr:
            return None
        return self.host(addr.rsplit("@", 1)[1])

    def visit(self, host: str | None, title: str | None) -> str | None:
        """A web visit: the domain decides; otherwise the page title must name the project."""
        return self.host(host) or self.text(title) or self.text(host)


def clamp_visit(dur_s: float) -> int:
    return int(min(max(dur_s, VISIT_MIN_S), VISIT_MAX_S))


def day_seconds(hits: Iterable[Hit], tz) -> dict[tuple[str, str], dict[str, int]]:
    """(project, local date) -> seconds per source and 'razem' (union of all sources, no double counting)."""
    by: dict[str, dict[str, list[iv.Interval]]] = defaultdict(lambda: defaultdict(list))
    for h in hits:
        by[h.project][h.source].append((h.ts, h.ts + h.dur_s))
    out: dict[tuple[str, str], dict[str, int]] = defaultdict(dict)
    for project, per_source in by.items():
        union: list[iv.Interval] = []
        for source, ivs in per_source.items():
            merged = iv.merge(ivs)
            union += merged
            for d, secs in iv.day_seconds(merged, tz).items():
                out[(project, d)][source] = secs
        for d, secs in iv.day_seconds(iv.merge(union), tz).items():
            out[(project, d)]["razem"] = secs
    return dict(out)


def suggestions(hits: Iterable[Hit]) -> list[Suggestion]:
    """Sent mails -> 'praca offline' blocks (lead time before each mail, close mails merged); calendar events
    -> 'spotkanie'. Only suggestions: nothing is written to the ledger here."""
    out: list[Suggestion] = []
    mails: dict[str, list[float]] = defaultdict(list)
    for h in hits:
        if h.source == SOURCE_MAIL:
            mails[h.project].append(h.ts + h.dur_s)
        elif h.source == SOURCE_CALENDAR:
            out.append(Suggestion(h.project, h.ts, h.ts + h.dur_s, "spotkanie", h.source, 1))
    for project, sent in mails.items():
        sent.sort()
        start, end, n = sent[0] - MAIL_LEAD_S, sent[0], 1
        for t in sent[1:]:
            if t - end <= MAIL_MERGE_GAP_S:
                end, n = t, n + 1
            else:
                out.append(Suggestion(project, start, end, "praca offline", SOURCE_MAIL, n))
                start, end, n = t - MAIL_LEAD_S, t, 1
        out.append(Suggestion(project, start, end, "praca offline", SOURCE_MAIL, n))
    return sorted(out, key=lambda s: (s.start, s.project))


def add_command(s: Suggestion, tz) -> str:
    """The `worktime add` line a person can run to accept a suggestion (project-local time)."""
    a, b = datetime.fromtimestamp(s.start, tz), datetime.fromtimestamp(s.end, tz)
    what = f"{s.count} mail(e) wysłane" if s.source == SOURCE_MAIL else "wydarzenie w kalendarzu"
    return (f'worktime add --project {s.project} --date {a:%Y-%m-%d} --from {a:%H:%M} --to {b:%H:%M} '
            f'--type "{s.type}" --source suggestion --note "{what} (podpowiedź: {s.source})"')
