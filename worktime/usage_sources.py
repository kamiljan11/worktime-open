"""Reader for `cost` (ADR-0010): token usage of every assistant message in the Claude Code transcripts.

Only the message id, timestamp, model name and the four token counts leave this module: no prompt text, no tool
input, no reply text. Fails soft into a SourceStatus; a broken file or cache never stops a report.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import cost
from .cost import CostResult, Usage
from .fsutil import atomic_write, canonical, sha256_hex
from .intervals import parse_ts
from .sources import SourceStatus

# A line can carry usage only if it holds both marks; everything else is not parsed (most lines are tool results).
_MARKS = (b'"usage"', b'"assistant"')
CACHE_VERSION = 1


def _source_hash() -> str:
    try:
        return sha256_hex(Path(__file__).read_bytes())
    except OSError:
        return "no-source"


# A change of this reader re-reads every file instead of reusing records extracted by older code.
FINGERPRINT = sha256_hex(canonical([CACHE_VERSION, _source_hash()]))[:12]


def _int(v: object) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0


def usage_of(ev: dict, key: str) -> Usage | None:
    """One transcript line -> Usage, or None if it is not an assistant message with usage and an id."""
    if ev.get("type") != "assistant":
        return None
    msg = ev.get("message")
    if not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict):
        return None
    mid, ts = msg.get("id"), parse_ts(ev.get("timestamp"))
    if not isinstance(mid, str) or not mid or ts is None:
        return None
    u = msg["usage"]
    written = _int(u.get("cache_creation_input_tokens"))
    split = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
    w5 = min(_int(split.get("ephemeral_5m_input_tokens")), written)
    # Claude Code writes with the 1-hour TTL; a write without the TTL breakdown is priced as 1 h (ADR-0010)
    w1 = written - w5
    speed = u.get("speed") if isinstance(u.get("speed"), str) else "standard"
    return Usage(mid, key, ts, str(msg.get("model") or "?")[:80], _int(u.get("input_tokens")),
                 _int(u.get("output_tokens")), _int(u.get("cache_read_input_tokens")), w5, w1, speed[:20])


def read_file(file: Path, key: str) -> list[Usage]:
    """All usage lines of one file, in file order (duplicates of one message id kept; `collect` dedupes)."""
    out: list[Usage] = []
    with file.open("rb") as fh:
        for raw in fh:
            if not all(m in raw for m in _MARKS):
                continue
            try:
                ev = json.loads(raw)
            except (ValueError, RecursionError, UnicodeDecodeError):
                continue
            if isinstance(ev, dict) and (u := usage_of(ev, key)) is not None:
                out.append(u)
    return out


def _cache_path() -> Path:
    from .config import data_dir

    return data_dir() / "usage-cache.json"


def _cache_load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    files = data.get("files") if isinstance(data, dict) and data.get("v") == FINGERPRINT else None
    return files if isinstance(files, dict) else {}


def _row(u: Usage) -> list:
    return [u.msg_id, u.ts, u.model, u.input, u.output, u.cache_read, u.cache_write_5m, u.cache_write_1h, u.speed]


def _from_row(r: list, key: str) -> Usage:
    return Usage(str(r[0]), key, float(r[1]), str(r[2]), int(r[3]), int(r[4]), int(r[5]), int(r[6]), int(r[7]),
                 str(r[8]))


UNREADABLE = ([], [], 0)  # sentinel: the file exists but cannot be read; counted in the status, not silently dropped


def _file_usage(file: Path, slug_dir: Path, lo: float, cache: dict) -> tuple[list, list[Usage], int] | None:
    """(cache entry, usage, mtime_ns) for one file; None = older than the window; UNREADABLE = could not be read."""
    try:
        st = file.stat()
        # Safe for the copy choice (ADR-0010): a file is written after its lines, so mtime >= the time of every message
        # in it. A skipped file (mtime < lo) holds only messages before the earliest span, which no span places anyway.
        if st.st_mtime < lo:
            return None
        key = f"{slug_dir.name}/{file.relative_to(slug_dir).as_posix()}"  # = sources.Session.key
        sig = f"{st.st_mtime_ns}|{st.st_size}"
        hit = cache.get(str(file))
        if isinstance(hit, list) and len(hit) == 2 and hit[0] == sig:
            return hit, [_from_row(r, key) for r in hit[1]], st.st_mtime_ns
        found = read_file(file, key)
        return [sig, [_row(u) for u in found]], found, st.st_mtime_ns
    except (OSError, ValueError, TypeError, IndexError):
        return UNREADABLE


def collect(roots: tuple[Path, ...], lo: float, cache_path: Path | None = None) -> tuple[list[Usage], SourceStatus]:
    """Usage of every message in files modified since `lo`: one record per (file, message id).

    One message is written as several lines (one per content block) with the same id and usage: the first line of a
    file counts. A resumed or forked session copies earlier messages into a new file, so one id can come from several
    files; all copies are returned (ordered by file, never by mtime) and `cost.attribute` counts each id once, on the
    copy whose session's spans hold it. Picking a copy here by mtime made old days' cost move whenever an old
    transcript got a new line (ADR-0010).
    """
    name = "koszt: zużycie tokenów"
    cache_path = cache_path or _cache_path()
    cache = _cache_load(cache_path)
    fresh: dict[str, list] = {}
    found: list[tuple[int, str, list[Usage]]] = []
    present = [r for r in roots if r.is_dir()]
    if not present:  # no transcripts at all: say so, never show $0 as a result
        return [], SourceStatus(name, "unavailable", "brak katalogów transkryptów")
    unreadable = 0
    try:
        for root in present:
            for slug_dir in sorted(p for p in root.iterdir() if p.is_dir()):
                for file in slug_dir.rglob("*.jsonl"):
                    res = _file_usage(file, slug_dir, lo, cache)
                    if res is None:
                        continue
                    if res is UNREADABLE:
                        unreadable += 1
                        continue
                    fresh[str(file)] = res[0]
                    found.append((res[2], str(file), res[1]))
    except OSError as e:
        return [], SourceStatus(name, "error", type(e).__name__)
    out: list[Usage] = []
    for _, _, us in sorted(found, key=lambda x: x[1]):
        seen: set[str] = set()
        for u in us:
            if u.msg_id not in seen:
                seen.add(u.msg_id)
                out.append(u)
    try:
        atomic_write(cache_path, canonical({"v": FINGERPRINT, "files": fresh}))
    except OSError:
        pass  # the cache is only an optimisation
    detail = f"{len(found)} plików"
    if unreadable:
        detail += f", {unreadable} nieczytelnych pominięto (koszt zaniżony)"
    return out, SourceStatus(name, "ok", detail, len({u.msg_id for u in out}))


def cost_for(snap) -> tuple[CostResult | None, list[SourceStatus]]:
    """(cost.CostResult | None, statuses) for an engine Snapshot. Computed at report time from local transcripts,
    never frozen or pushed (ADR-0010). A bad pricing.json or an unreadable source drops only the cost (the status
    row says why), never the report or the GUI."""
    from .config import ConfigError

    try:
        pricing = cost.load_pricing()
    except ConfigError as e:
        return None, [SourceStatus("koszt: cennik", "error", str(e)[:200])]
    lo = min((s.lo for s in snap.spans), default=snap.generated_at)
    usages, st = collect(snap.machine.transcript_roots, lo)
    if st.status != "ok":
        return None, [st]
    if snap.until is not None:  # as-of report: nothing after the cutoff
        usages = [u for u in usages if u.ts <= snap.until]
    return cost.attribute(usages, snap.spans, snap.projects, pricing, snap.until or snap.generated_at), [st]
