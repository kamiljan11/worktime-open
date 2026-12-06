"""Read-only data sources: Claude Code transcripts, session metadata, git log, presence.db.

Transcripts are reduced to compact `Event`s carrying attribution evidence (`hits`), never prompt text: the
text is inspected while scanning and dropped (privacy). Every source reports a status, so a missing or broken
source is visible instead of silently returning nothing (FIXLIST 4).
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .fsutil import atomic_write, canonical
from .intervals import parse_ts
from .rules import ACTIVITY_TYPES, HUMAN_TAGS, INJECTED_TAGS, NOISE_SYSTEM_SUBTYPES, NON_PROMPT_PREFIXES

P_PROMPT = 1  # genuine human prompt
P_ENDS_TURN = 2  # assistant message that ends its turn (stop_reason end_turn)
P_BOUNDARY = 4  # a user message that starts a new turn (genuine or synthetic, not a tool result)


@dataclass
class Event:
    ts: float
    flags: int = 0
    hits: tuple[str, ...] = ()  # "target|reason", e.g. "summit|cwd", "@internal|tool_path"

    @property
    def is_prompt(self) -> bool:
        return bool(self.flags & P_PROMPT)

    @property
    def ends_turn(self) -> bool:
        return bool(self.flags & P_ENDS_TURN)

    @property
    def boundary(self) -> bool:
        return bool(self.flags & P_BOUNDARY)


@dataclass
class Session:
    key: str  # "<slug dir>/<relative file>" - one transcript file (main or subagent)
    slug: str
    session_id: str  # CLI session uuid (main file stem, or the parent dir of a subagents/ file)
    subagent: bool
    events: list[Event] = field(default_factory=list)
    title: str = ""  # from desktop-app metadata, if any (hint only, never evidence)


@dataclass
class SourceStatus:
    name: str
    status: str  # ok | unavailable | error
    detail: str = ""
    count: int = 0


# ----------------------------------------------------------------------------- prompt text

_INJECTED_RE = re.compile(
    r"^\s*(?:<(" + "|".join(INJECTED_TAGS) + r")\b[^>]*>.*?</\1>|<(" + "|".join(INJECTED_TAGS) + r")\b[^>]*/>)",
    re.S)


NAMED = "named"  # hit marker, not a reason: the person's prompt names the project (ADR-0008); never a span on its own
# any injected tag left in the person's text (a quoted `</system-reminder>` inside a sub-session note ends the block
# early): such a text may carry another session's words, so it never names a project for ADR-0008
_TAG_REMNANT_RE = re.compile(r"</?(?:" + "|".join(INJECTED_TAGS) + r")\b", re.I)


def strip_injected(text: str) -> str:
    """Remove leading injected blocks (system-reminder etc.) the client glued in front of the person's text."""
    prev = None
    while prev != text:
        prev = text
        text = _INJECTED_RE.sub("", text, count=1)
    return text.strip()


def _is_human_text(text: str) -> bool:
    if not text:
        return False
    if text.startswith("<"):
        m = re.match(r"<([\w-]+)", text)
        return bool(m and m.group(1) in HUMAN_TAGS)
    return not text.startswith(NON_PROMPT_PREFIXES)


def human_text(content: object) -> str | None:
    """The person's own text in a user message, or None if the message is not their input (FIXLIST 30).

    Injected blocks are dropped block by block; a block of the person's text after them still counts.
    Image blocks count as input (a pasted screenshot is work).
    """
    if isinstance(content, str):
        t = strip_injected(content)
        return t if _is_human_text(t) else None
    if not isinstance(content, list):
        return None
    texts: list[str] = []
    image = False
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "tool_result":
            continue
        if kind == "image":
            image = True
        elif kind == "text" and isinstance(block.get("text"), str):
            t = strip_injected(block["text"])
            if t:
                texts.append(t)
    human = [t for t in texts if _is_human_text(t)]
    if human:
        return "\n".join(human)
    if image and not texts:
        return "[obraz]"
    return None


def genuine_prompt_text(ev: dict) -> str | None:
    """Return the person's text if `ev` is a real human prompt, else None."""
    if ev.get("type") != "user" or ev.get("isSidechain") is True:
        return None
    if ev.get("isMeta") or ev.get("isCompactSummary") or ev.get("isVisibleInTranscriptOnly"):
        return None
    origin = ev.get("origin")
    if origin is not None and not (isinstance(origin, dict) and origin.get("kind") == "human"):
        return None
    if ev.get("turnOrigin") not in (None, "human"):
        return None
    msg = ev.get("message")
    if not isinstance(msg, dict):
        return None
    return human_text(msg.get("content"))


def is_turn_boundary(ev: dict) -> bool:
    """A user message that is not only tool results starts a new turn."""
    if ev.get("type") != "user":
        return False
    msg = ev.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, list):
        return any(isinstance(b, dict) and b.get("type") != "tool_result" for b in content)
    return isinstance(content, str)


def tool_inputs(ev: dict) -> list[tuple[str, str]]:
    """(tool name, JSON text of its input) for every tool_use in an assistant message."""
    msg = ev.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(content, list):
        return []
    out = []
    for b in content:
        if isinstance(b, dict) and b.get("type") == "tool_use":
            try:
                out.append((str(b.get("name") or ""), json.dumps(b.get("input", {}), ensure_ascii=False)))
            except (TypeError, ValueError):
                continue
    return out


# ----------------------------------------------------------------------------- transcripts

_TAIL_RE = re.compile(r'"type":"(assistant|attachment)","uuid":"([^"]+)","timestamp":"([^"]+)"')
_HEAD_TYPE_RE = re.compile(r'^\{"type":\s*"([^"]+)"')
_CWD_RE = re.compile(r'"cwd":"((?:[^"\\]|\\.)*)"')
_END_TURN_RE = re.compile(r'"stop_reason":\s*"end_turn"')
_API_ERR_RE = re.compile(r'"isApiErrorMessage":\s*true')
CACHE_VERSION = 7  # 4: `domain` hits depend on the tool name; 5: shell comments; 6: prompt names (ADR-0008);
# 7: folder evidence by trust rank, a path hit drops the keyword hit (ADR-0009)


def _unescape(raw: str) -> str:
    try:
        return json.loads(f'"{raw}"')
    except ValueError:
        return raw


class Scanner:
    """Turns transcript files into Sessions. `matcher` (attribution.Matcher) supplies the evidence hits."""

    def __init__(self, matcher, lo: float, hi: float, cache_path: Path | None = None):
        self.matcher = matcher
        self.lo, self.hi = lo, hi  # sanity window for timestamps (FIXLIST 5)
        self.cache_path = cache_path
        self.needles = matcher.needles()

    def _event_from_dict(self, ev: dict, ts: float, cwd_hits: tuple[str, ...]) -> Event:
        flags = 0
        hits: set[str] = set(cwd_hits)
        etype = ev.get("type")
        if etype == "user":
            text = genuine_prompt_text(ev)
            if text is not None:
                flags |= P_PROMPT
                spoken = self.matcher.text_hits(text)
                hits |= spoken
                if not _TAG_REMNANT_RE.search(text):  # the person's own words name these projects (ADR-0008)
                    hits |= {f"{h.partition('|')[0]}|{NAMED}" for h in spoken}
            if is_turn_boundary(ev):
                flags |= P_BOUNDARY
        elif etype == "assistant":
            msg = ev.get("message")
            if isinstance(msg, dict) and msg.get("stop_reason") == "end_turn":
                flags |= P_ENDS_TURN
            for name, raw in tool_inputs(ev):
                hits |= self.matcher.tool_hits(raw, name)
        return Event(ts, flags, tuple(sorted(hits)))

    def scan_file(self, file: Path, seen: set[str]) -> list[Event]:
        events: list[Event] = []
        cwd_cache: dict[str, tuple[str, ...]] = {}

        def cwd_hits(raw: str | None) -> tuple[str, ...]:
            if raw is None:
                return ()
            if raw not in cwd_cache:
                cwd_cache[raw] = tuple(sorted(self.matcher.cwd_hits(_unescape(raw))))
            return cwd_cache[raw]

        with file.open("rb") as fh:
            for raw_line in fh:
                try:
                    line = raw_line.decode("utf-8")
                except UnicodeDecodeError:
                    continue
                head = _HEAD_TYPE_RE.match(line)
                if head and head.group(1) not in ACTIVITY_TYPES:
                    continue
                tail = _TAIL_RE.findall(line) if not head else []
                if tail and not _API_ERR_RE.search(line):
                    low = line.lower()
                    if not any(n in low for n in self.needles):
                        etype, uuid, tstr = tail[-1]
                        ts = parse_ts(tstr)
                        if ts is None or not (self.lo <= ts <= self.hi) or uuid in seen:
                            continue
                        seen.add(uuid)
                        m = _CWD_RE.search(line)
                        flags = P_ENDS_TURN if etype == "assistant" and _END_TURN_RE.search(line) else 0
                        events.append(Event(ts, flags, cwd_hits(m.group(1) if m else None)))
                        continue
                try:
                    ev = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(ev, dict):
                    continue
                etype = ev.get("type")
                if not isinstance(etype, str) or etype not in ACTIVITY_TYPES:
                    continue
                if ev.get("isApiErrorMessage") or (etype == "system" and ev.get("subtype") in NOISE_SYSTEM_SUBTYPES):
                    continue
                ts = parse_ts(ev.get("timestamp"))
                if ts is None or not (self.lo <= ts <= self.hi):
                    continue
                uuid = ev.get("uuid")
                if isinstance(uuid, str) and uuid:
                    if uuid in seen:  # resumed/forked sessions copy history with the same uuids (FIXLIST 36)
                        continue
                    seen.add(uuid)
                cwd = ev.get("cwd") if isinstance(ev.get("cwd"), str) else None
                events.append(self._event_from_dict(ev, ts, cwd_hits(json.dumps(cwd)[1:-1] if cwd else None)))
        events.sort(key=lambda e: e.ts)
        return events

    def scan(self, roots: tuple[Path, ...], prune_before: float | None = None,
             titles: dict[str, str] | None = None) -> tuple[list[Session], list[SourceStatus]]:
        cache = self._cache_load()
        fresh: dict[str, list] = {}
        cfg = self.matcher.fingerprint() + f"|{CACHE_VERSION}|{self.lo:.0f}"
        sessions: list[Session] = []
        statuses: list[SourceStatus] = []
        for root in roots:
            if not root.is_dir():
                statuses.append(SourceStatus(f"transcripts:{root.name}", "unavailable", "folder nie istnieje"))
                continue
            n = 0
            for slug_dir in sorted(p for p in root.iterdir() if p.is_dir()):
                seen: set[str] = set()  # uuid dedupe inside one project folder (resume/fork copies)
                files = sorted(slug_dir.rglob("*.jsonl"), key=lambda f: (f.stat().st_mtime_ns, str(f)))
                for file in files:
                    st = file.stat()
                    if prune_before is not None and st.st_mtime < prune_before:
                        continue
                    rel = file.relative_to(slug_dir)
                    sub = "subagents" in rel.parts
                    sid = rel.parts[0] if sub else file.stem
                    sig = f"{st.st_mtime_ns}|{st.st_size}|{cfg}"
                    hit = cache.get(str(file))
                    if hit and hit[0] == sig:
                        events = [Event(e[0], e[1], tuple(e[2])) for e in hit[1]]
                        seen.update(hit[2])
                    else:
                        before = set(seen)
                        events = self.scan_file(file, seen)
                        hit = [sig, [[e.ts, e.flags, list(e.hits)] for e in events], sorted(seen - before)]
                    fresh[str(file)] = hit
                    n += 1
                    if events:
                        sessions.append(Session(f"{slug_dir.name}/{rel.as_posix()}", slug_dir.name, sid, sub,
                                                events, (titles or {}).get(sid, "")))
            statuses.append(SourceStatus(f"transcripts:{root.name}", "ok", "", n))
        self._cache_save(fresh)
        return sessions, statuses

    def _cache_load(self) -> dict:
        """JSON cache (never pickle: a writable cache must not be able to run code; FIXLIST tracker note)."""
        if self.cache_path is None or not self.cache_path.is_file():
            return {}
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _cache_save(self, data: dict) -> None:
        if self.cache_path is None:
            return
        try:
            atomic_write(self.cache_path, canonical(data))
        except OSError:
            pass  # the cache is only an optimisation


# ----------------------------------------------------------------------------- session metadata

def session_titles(roots: tuple[Path, ...]) -> tuple[dict[str, str], SourceStatus]:
    """cliSessionId -> title from desktop-app metadata (local_*.json). Hint for `worktime tag`, not evidence."""
    out: dict[str, str] = {}
    found = False
    for root in roots:
        if not root.is_dir():
            continue
        found = True
        for f in root.rglob("local_*.json"):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(d, dict) and isinstance(d.get("cliSessionId"), str):
                out[d["cliSessionId"]] = str(d.get("title") or "")[:120]
    status = SourceStatus("session-metadata", "ok" if found else "unavailable",
                          "" if found else "brak folderu metadanych aplikacji", len(out))
    return out, status


# ----------------------------------------------------------------------------- git

@dataclass(frozen=True)
class Commit:
    sha: str
    ts: float
    author: str  # "name <email>"


GIT_SAFE = ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=", "-c", "protocol.file.allow=user"]


def git_commits(repo: Path) -> tuple[list[Commit], SourceStatus]:
    """All commits on all branches (deduplicated by sha), author time."""
    name = f"git:{repo.name}"
    if not (repo / ".git").exists() and not (repo / "HEAD").is_file():
        return [], SourceStatus(name, "unavailable", "brak repozytorium")
    try:
        out = subprocess.run(
            ["git", *GIT_SAFE, "-C", str(repo), "log", "--all", "--format=%H%x09%at%x09%an <%ae>"],
            capture_output=True, text=True, check=True, timeout=60, encoding="utf-8", errors="replace",
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        return [], SourceStatus(name, "error", type(exc).__name__)
    seen: dict[str, Commit] = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[1].isdigit():
            seen[parts[0]] = Commit(parts[0], float(parts[1]), parts[2])
    return list(seen.values()), SourceStatus(name, "ok", "", len(seen))


# ----------------------------------------------------------------------------- presence

def read_presence(db: Path | None) -> tuple[list[tuple[int, int | None]], SourceStatus]:
    """(ts, idle_ms) samples from presence.db (bsm-bot ADR-0006), opened read-only."""
    if db is None:
        return [], SourceStatus("presence", "unavailable", "nie skonfigurowano")
    if not db.is_file():
        return [], SourceStatus("presence", "unavailable", "brak pliku")
    try:
        con = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
        try:
            rows = [(int(t), i if isinstance(i, int) else None)
                    for t, i in con.execute("SELECT ts, idle_ms FROM samples ORDER BY ts")]
        finally:
            con.close()
    except (sqlite3.Error, ValueError, TypeError) as exc:
        return [], SourceStatus("presence", "error", type(exc).__name__)
    return rows, SourceStatus("presence", "ok", "", len(rows))
