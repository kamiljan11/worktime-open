"""Which minutes of which session belong to which client project, and WHY.

Signals (ranked, owner decision 2026-11-20):
  certain  - `cwd`: the event's working directory is inside the project repo (exact path segment or a mapped
             local checkout); `tool_path`: a tool call input touches a path inside the project repo; `tag`:
             the person tagged the session (`worktime tag`).
  probable - `keyword`: the person's own text or a tool input names the project (whole word, aliases incl.);
             never from injected reminders, memory/skill listings, quoted logs or cross-session messages.
             `domain` (ADR-0008): a client domain is the target of an action (mail to x@client.tld, a request
             to client.tld); certain only in a turn whose own prompt names the project, otherwise probable.
  internal - work on the tracker itself (cwd/tool paths/keyword of the worktime repo): never billed.
A session can switch topic: attribution is per turn window, not per session. Every span carries reason codes.

Window rule: evidence outside a project cwd covers [first evidence - w, last evidence + w] of its turn, minus
turns that carry evidence for another target (so a window never spills into the next client's turn).
"""

from __future__ import annotations

import bisect
import os
import re
import sys
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from . import intervals as iv
from .action_hosts import action_hosts, under
from .config import Machine, Project, Team
from .fsutil import sha256_hex
from .rules import Rules
from .sources import NAMED, Event, Session

INTERNAL = "@internal"
RANK = {"cwd": 4, "tag": 4, "internal": 3, "tool_path": 2, "domain": 2, "keyword": 1}
CERTAIN_REASONS = {"cwd", "tag", "tool_path"}
DOMAIN = "domain"
PL_ENDINGS = r"(?:a|u|y|i|e|ie|em|iem|om|owi|owie|ów|ach|ami|owa|owe|owy|ową|owej|owego|owych)?"
PROMPT_CERTAIN_REASONS = {DOMAIN}  # certain only in a turn whose own prompt names the project (ADR-0008)
# A domain shared by many senders is not evidence for one client (ADR-0008); it is ignored for `domain` hits.
SHARED_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com", "me.com",
    "proton.me", "protonmail.com", "zoho.com", "zohomail.eu", "gmx.com", "gmx.net", "aol.com",
    "wp.pl", "o2.pl", "onet.pl", "op.pl", "interia.pl", "poczta.fm", "tlen.pl", "gazeta.pl",
    "github.com", "gitlab.com", "vercel.app", "supabase.co", "google.com", "microsoft.com", "onmicrosoft.com",
    "amazonaws.com", "cloudflare.com",
})
# Public suffixes pass the config check but name no one; only an exact match is refused (partner.test stays valid).
# Hand-kept (a full Public Suffix List is a 230 kB file to keep current for a handful of clients; ADR-0008). Polish
# functional and regional second-level domains are open to anyone, so a client is never just `waw.pl`.
PUBLIC_SUFFIXES = frozenset({
    "com.pl", "net.pl", "org.pl", "edu.pl", "gov.pl", "biz.pl", "info.pl", "co.pl", "waw.pl", "krakow.pl", "wroc.pl",
    "poznan.pl", "gda.pl", "lodz.pl", "rzeszow.pl", "katowice.pl", "lublin.pl", "szczecin.pl", "bydgoszcz.pl",
    "torun.pl", "olsztyn.pl", "bialystok.pl", "opole.pl", "kielce.pl", "zgora.pl", "slask.pl", "pomorze.pl",
    "mazowsze.pl", "malopolska.pl", "warmia.pl", "shop.pl", "sklep.pl", "media.pl", "nom.pl", "priv.pl",
    "co.uk", "org.uk", "com.de", "com.is", "co.jp", "com.au", "co.nz", "com.br",
    "github.io", "gitlab.io", "netlify.app", "pages.dev", "herokuapp.com", "web.app", "firebaseapp.com",
    "azurewebsites.net", "vercel.app", "lovable.app", "onrender.com", "fly.dev", "supabase.co",
})


def _shared(domain: str) -> bool:
    """A shared provider or any subdomain of one (mail.google.com), or a bare public suffix (com.pl)."""
    d = domain.lower()
    return d in PUBLIC_SUFFIXES or any(d == s or d.endswith("." + s) for s in SHARED_DOMAINS)


def related_domain(a: str, b: str) -> bool:
    """Equal, or one is a subdomain of the other (`mail.client.pl` ~ `client.pl`)."""
    return a == b or a.endswith("." + b) or b.endswith("." + a)

_FENCE_RE = re.compile(r"```.*?(```|$)", re.S)
_LOGLINE_RE = re.compile(
    r"^\s*(?:\d{4}-\d{2}-\d{2}[T ]\d|\[\d|[|>]|at\s|File \"|Traceback|\$ |#\s|\{|\}|\"[\w-]+\":)")


def strip_quoted(text: str) -> str:
    """Drop pasted material (fenced code, log/table/JSON lines, quoted lines) before keyword search.

    A keyword that appears only inside a pasted log is not evidence that the person worked on the project.
    """
    text = _FENCE_RE.sub(" ", text)
    return "\n".join(ln for ln in text.splitlines() if not _LOGLINE_RE.match(ln) and len(ln) < 400)


def _norm(p: str) -> str:
    p = p.replace("\\", "/").rstrip("/")
    return p.lower() if sys.platform == "win32" else p


@dataclass(frozen=True)
class Target:
    key: str  # project key, "<project>~<period>" for prior-period-only repos, or INTERNAL
    path_names: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    local_paths: tuple[str, ...] = ()  # normalised absolute paths of local checkouts
    domains: tuple[str, ...] = ()  # client mail/web domains (tool inputs only, ADR-0008)
    rank: int = 0  # Project.evidence_rank: 0 = code company; shared companies rank after it, older first

    def regexes(self) -> tuple[re.Pattern | None, re.Pattern | None]:
        names = "|".join(re.escape(n) for n in self.path_names)
        local = "|".join(re.escape(p) for p in self.local_paths)
        alts = [x for x in (rf"(?:^|[/\\]){'(?:' + names + ')'}(?=$|[/\\\"'\s:;,)\]])" if names else "",
                            rf"(?:{local})(?=$|[/\\\"'\s:;,)\]])" if local else "") if x]
        path_re = re.compile("|".join(alts), re.I if sys.platform == "win32" else 0) if alts else None
        kw_re = re.compile(r"\b(?:" + "|".join(re.escape(k) for k in self.keywords) + r")\b", re.I) \
            if self.keywords else None
        return path_re, kw_re


def _not_shadowed(depth: dict[str, int], rank: dict[str, int]) -> set[str]:
    """Keys whose folder match in one path stands. Another company's match shadows it when that company ranks
    first (a code company over any shared one, an older shared over a newer one: a folder typed by the partner,
    above or below another company's folder, never takes its time) or, both in code, when it is deeper (an
    ancestor folder is no evidence). "<project>~<period>" shares its project's base and never shadows it."""
    def shadows(k2: str, k: str) -> bool:
        if k2.split("~")[0] == k.split("~")[0]:
            return False
        r, r2 = rank.get(k, 0), rank.get(k2, 0)
        return r2 < r or (r2 == r == 0 and depth[k2] > depth[k])
    return {k for k in depth if not any(shadows(k2, k) for k2 in depth)}


_TOKEN = re.compile(r"[^\s\"'`,;()\[\]<>]+")  # one path-like run of text


def _spoken_re(keywords: Iterable[str]) -> re.Pattern | None:
    words = "|".join(re.escape(k) for k in keywords)
    return re.compile(r"\b(?:" + words + ")" + PL_ENDINGS + r"\b", re.I) if words else None


class Matcher:
    """Evidence extraction for the transcript scanner (pure; depends only on configuration)."""

    def __init__(self, targets: Iterable[Target]):
        self.targets = tuple(targets)
        self._compiled = [(t, *t.regexes()) for t in self.targets]
        self._rank = {t.key: t.rank for t in self.targets}
        self._domains = [(t, tuple(d.lower() for d in t.domains)) for t in self.targets if t.domains]
        # the person writes Polish: "Summitowi", "Summitu" name the project too (a case ending, not any suffix)
        self._spoken = [(t, path_re, _spoken_re(t.keywords)) for t, path_re, _ in self._compiled]

    @classmethod
    def build(cls, projects: dict[str, Project], team: Team, machine: Machine,
              tracker_paths: Iterable[Path] = ()) -> Matcher:
        targets = []
        all_domains = [(d.lower(), p.key) for p in projects.values() for d in p.domains]
        for p in projects.values():
            local = tuple(_norm(str(x)) for x in machine.project_paths.get(p.key, ()))
            # a shared domain, or one equal to / parent of / subdomain of another project's domain, is no evidence
            doms = tuple(d for d in p.domains if not _shared(d)
                         and not any(k != p.key and related_domain(d.lower(), o) for o, k in all_domains))
            targets.append(Target(p.key, p.path_names, p.keywords, local, doms, p.evidence_rank))
            for per in p.prior_periods:
                if per.path_names:
                    targets.append(Target(f"{p.key}~{per.key}", per.path_names, (), (), (), p.evidence_rank))
        targets.append(Target(INTERNAL, team.internal_path_names, team.internal_keywords,
                              tuple(_norm(str(x)) for x in tracker_paths)))
        return cls(targets)

    def needles(self) -> tuple[str, ...]:
        out: set[str] = set()
        for t in self.targets:
            out.update(n.lower() for n in t.path_names)
            out.update(k.lower() for k in t.keywords)
            out.update(p.lower() for p in t.local_paths)
            out.update(d.lower() for d in t.domains)
        return tuple(sorted(out))

    def fingerprint(self) -> str:
        return sha256_hex(repr(self.targets))[:16]

    def cwd_hits(self, cwd: str) -> set[str]:
        """Folder evidence of the working directory. Only the deepest match counts: a folder that is an ancestor of
        another company's folder (a user or `clients` folder) is no evidence there, so one turn never bills twice."""
        norm = _norm(cwd)
        segs = norm.split("/")
        depth: dict[str, int] = {}
        for t in self.targets:
            names = {n.lower() for n in t.path_names} if sys.platform == "win32" else set(t.path_names)
            d = max((i + 1 for i, x in enumerate(segs) if x in names), default=0)
            for lp in t.local_paths:
                if norm == lp or norm.startswith(lp + "/"):
                    d = max(d, len(lp.split("/")))
            if d:
                depth[t.key] = d
        return {f"{k}|cwd" for k in _not_shadowed(depth, self._rank)}

    def tool_hits(self, text: str, tool: str = "") -> set[str]:
        out = set()
        for key in self._deepest_paths(text):
            out.add(f"{key}|tool_path")
        for t, path_re, kw_re in self._compiled:
            if path_re is not None and path_re.search(text):
                continue  # path evidence (or an ancestor of a deeper one): never a keyword on top
            if kw_re is not None and kw_re.search(text):
                out.add(f"{t.key}|keyword")
        hosts = action_hosts(text, tool) if self._domains else set()
        for t, doms in self._domains:
            if any(under(h, d) for h in hosts for d in doms):
                out.add(f"{t.key}|{DOMAIN}")
        return out

    def _deepest_paths(self, text: str) -> set[str]:
        """Targets with path evidence in `text`; within one path token a match is dropped when another company's
        match ends further in (an ancestor folder of another company's folder is no evidence for that path)."""
        per_tok: dict[int, dict[str, int]] = {}  # token start -> target key -> furthest match end
        starts, ends = [], []
        for m in _TOKEN.finditer(text):
            starts.append(m.start())
            ends.append(m.end())
        for t, path_re, _ in self._compiled:
            if path_re is None:
                continue
            for m in path_re.finditer(text):
                i = bisect.bisect_right(starts, m.start()) - 1  # tokens do not overlap: one candidate
                tok = starts[i] if i >= 0 and m.start() < ends[i] else m.start()
                d = per_tok.setdefault(tok, {})
                d[t.key] = max(d.get(t.key, -1), m.end())
        return {k for d in per_tok.values() for k in _not_shadowed(d, self._rank)}

    def text_hits(self, text: str) -> set[str]:
        """The person's own words: a named path or keyword is a mention (probable), never certain."""
        clean = strip_quoted(text)
        out = set()
        for t, path_re, kw_re in self._spoken:
            if (kw_re is not None and kw_re.search(clean)) or (path_re is not None and path_re.search(clean)):
                out.add(f"{t.key}|keyword")
        return out


@dataclass
class Span:
    session: str
    target: str
    confidence: str  # certain | probable | internal
    lo: float
    hi: float
    reasons: frozenset[str] = field(default_factory=frozenset)


def _segments(events: list[Event]) -> list[tuple[int, int]]:
    """Turn windows: a new segment starts at every user message that starts a turn."""
    out, start = [], 0
    for i, e in enumerate(events):
        if e.boundary and i > start:
            out.append((start, i))
            start = i
    if events:
        out.append((start, len(events)))
    return out


def _evidence(events: list[Event]) -> dict[str, dict[str, list[float]]]:
    ev: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for e in events:
        for h in e.hits:
            target, _, reason = h.partition("|")
            if reason != NAMED:
                ev[target][reason].append(e.ts)
    return ev


def attribute_session(sess: Session, rules: Rules, tag: str | None = None) -> list[Span]:
    """Spans for one transcript file. `tag` (project key, INTERNAL or "none") overrides evidence."""
    evs = sess.events
    if not evs:
        return []
    lo, hi = evs[0].ts, evs[-1].ts
    if tag:
        if tag == "none":
            return []
        conf = "internal" if tag == INTERNAL else "certain"
        return [Span(sess.key, tag, conf, lo, hi, frozenset({"tag"}))]
    segs = _segments(evs)
    bounds = []
    for n, (a, b) in enumerate(segs):
        end = evs[segs[n + 1][0]].ts - 1e-3 if n + 1 < len(segs) else evs[b - 1].ts  # half-open turn window
        bounds.append((evs[a].ts, end))
    seg_ev = [_evidence(evs[a:b]) for a, b in segs]
    # projects named by the person's own prompt in each turn: tool output (a fetched page, a file) cannot write
    # these words, so an injected instruction to act on another client's domain stays probable
    seg_named = [{h.partition("|")[0] for e in evs[a:b] if e.is_prompt for h in e.hits if h.endswith("|" + NAMED)}
                 for a, b in segs]
    seg_targets = [set(e) for e in seg_ev]
    hard: list[Span] = []  # cwd / internal: own their whole turn
    soft: list[Span] = []
    w = rules.probable_window_s
    for (s_lo, s_hi), ev, named in zip(bounds, seg_ev, seg_named, strict=True):
        cwd_targets = [t for t, r in ev.items() if "cwd" in r and t != INTERNAL]
        if INTERNAL in ev and "cwd" in ev[INTERNAL]:
            hard.append(Span(sess.key, INTERNAL, "internal", s_lo, s_hi, frozenset(ev[INTERNAL])))
            continue
        if cwd_targets:
            for t in cwd_targets:
                hard.append(Span(sess.key, t, "certain", s_lo, s_hi, frozenset(ev[t])))
            continue
        if INTERNAL in ev:  # tracker work in a generic session: the whole turn is internal
            hard.append(Span(sess.key, INTERNAL, "internal", s_lo, s_hi, frozenset(ev[INTERNAL])))
            continue
        for t, reasons in ev.items():
            ts = [x for r in reasons.values() for x in r]
            asked = t in named
            certain = CERTAIN_REASONS & set(reasons) or (asked and PROMPT_CERTAIN_REASONS & set(reasons))
            conf = "certain" if certain else "probable"
            codes = frozenset(reasons)
            if not asked:  # a domain hit the person's prompt did not ask for is a mention: reported as `keyword`
                codes = frozenset("keyword" if r in PROMPT_CERTAIN_REASONS else r for r in codes)
            soft.append(Span(sess.key, t, conf, min(ts) - w, max(ts) + w, codes))
    hard_iv = iv.merge((s.lo, s.hi) for s in hard)
    out = list(hard)
    for sp in soft:
        # never spill into a turn that carries evidence for another target
        foreign = [(b[0] - 1e-3, b[1]) for b, tg in zip(bounds, seg_targets, strict=True)
                   if tg and sp.target not in tg]
        a, b = max(sp.lo, lo), min(sp.hi, hi)  # keep zero-length spans (a session with one event)
        parts = iv.subtract([(a, b)], hard_iv + foreign) if b >= a else []
        out += [Span(sess.key, sp.target, sp.confidence, a, b, sp.reasons) for a, b in parts]
    return out


def unattributed(sess: Session, spans: list[Span]) -> list[float]:
    """Genuine prompts of the session not covered by any span (for the 'unattributed' overview)."""
    cov = iv.merge((s.lo, s.hi) for s in spans)
    out = []
    for e in sess.events:
        if e.is_prompt and not any(a <= e.ts <= b for a, b in cov):
            out.append(e.ts)
    return out


def session_hash(session_id: str) -> str:
    """Short hash of a session id for pushed evidence (no raw ids/paths leave the machine; FIXLIST 27)."""
    return sha256_hex(session_id)[:12]


def project_of_target(target: str) -> str:
    return target.split("~", 1)[0]


def env_tracker_paths() -> list[Path]:
    """The tracker's own repo + local data dirs count as internal work."""
    from .config import REPO_ROOT, data_dir

    out = [REPO_ROOT, data_dir()]
    extra = os.environ.get("WORKTIME_INTERNAL_PATHS")
    if extra:
        out += [Path(p) for p in extra.split(os.pathsep) if p]
    return out
