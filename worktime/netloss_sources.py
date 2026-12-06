"""Readers for `netloss` (ADR-0007): transcript timelines, the Wi-Fi journal, the connectivity probe log.

Only timestamps and an error CLASS leave these functions: no prompt text, no error text, no SSID/BSSID. Every reader
fails soft into a SourceStatus; nothing here can stop a report.
"""

from __future__ import annotations

import json
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import netloss
from .fsutil import append_line, atomic_write, canonical, file_lock, read_jsonl, sha256_hex
from .intervals import parse_ts
from .sources import SourceStatus

# Final failures are assistant lines with isApiErrorMessage; every retry before them (also the ones that later
# succeeded) is a system line with subtype api_error. Both mark the start of a wait.
# Loose byte marks (no quotes/colons: the JSON may be written with or without spaces); a hit only means "parse".
_ERR_MARKS = (b"isApiErrorMessage", b"api_error")
_CHUNK = 8 << 20
CACHE_VERSION = 1


def _source_hash(path: str) -> str:
    """Hash of a module's source; an install without readable sources must not stop the import (sync, net-probe)."""
    try:
        return sha256_hex(Path(path).read_bytes())
    except OSError:
        return "no-source"


# Cached gaps were computed with these rules: changing any of them must re-read every file, not only changed ones.
# The source of netloss.py and of this module is part of it, so a logic change (api_gaps, read_timeline) cannot reuse
# gaps computed by older code without anybody remembering to bump CACHE_VERSION. Trade-off: any edit of these two files
# (also probe-only edits) costs one full re-read of the transcripts (~15 s cold, RUNBOOK).
RULES_FINGERPRINT = sha256_hex(canonical([CACHE_VERSION, netloss.NETWORK_ERROR_RE.pattern, netloss.API_GAP_CAP_S,
                                          netloss.REPLY_SAMPLE_MAX_S, _source_hash(netloss.__file__),
                                          _source_hash(__file__)]))[:12]

PROBE_HOST = "api.anthropic.com"
PROBE_TIMEOUT_S = 5.0
PROBE_DEADLINE_S = 15.0  # whole probe incl. DNS (getaddrinfo ignores the socket timeout); unit limit is 30 s
PROBE_KEEP_S = 60 * 86400
PROBE_STALE_S = 3600  # timer runs every 5 min; an hour without a sample = probe not running
JOURNAL_TIMEOUT_S = 20


def probe_log() -> Path:
    from .config import state_dir

    return state_dir() / "net-probe.jsonl"


# ----------------------------------------------------------------------------- transcripts

def _error_text(ev: dict) -> str:
    msg = ev.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    parts = [b.get("text", "") for b in content if isinstance(b, dict)] if isinstance(content, list) else []
    return " ".join(str(p) for p in parts) + " " + str(ev.get("error") or "")


def has_api_error(file: Path) -> bool:
    """Cheap pre-check: most transcript files never saw an API error and are not parsed at all."""
    keep = max(len(m) for m in _ERR_MARKS)
    tail = b""
    with file.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            buf = tail + chunk
            if any(m in buf for m in _ERR_MARKS):
                return True
            tail = chunk[-keep:]
    return False


def read_timeline(file: Path, key: str, subagent: bool) -> netloss.FileTimeline:
    """Whole-file timeline (parse only files with an API error: has_api_error first)."""
    t = netloss.FileTimeline(key, subagent)
    with file.open("rb") as fh:
        for raw in fh:
            try:
                ev = json.loads(raw)
            except (ValueError, RecursionError, UnicodeDecodeError):
                continue
            if not isinstance(ev, dict):
                continue
            ts = parse_ts(ev.get("timestamp"))
            etype = ev.get("type")
            if ts is None:
                continue
            if etype == "system":
                if ev.get("subtype") == "api_error" and netloss.is_network_error(_error_text(ev)):
                    t.errors.append(ts)
            elif etype not in ("user", "assistant"):
                continue
            elif ev.get("isApiErrorMessage"):
                if netloss.is_network_error(_error_text(ev)):
                    t.errors.append(ts)
            elif etype == "user":
                t.inputs.append(ts)
            else:
                t.replies.append(ts)
    return t


def _cache_path() -> Path:
    from .config import data_dir

    return data_dir() / "netloss-cache.json"


def _cache_load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    files = data.get("files") if isinstance(data, dict) and data.get("v") == RULES_FINGERPRINT else None
    return files if isinstance(files, dict) else {}


def _file_gaps(file: Path, slug_dir: Path, lo: float, cache: dict) -> tuple[list, list[netloss.ApiGap]] | None:
    """(cache entry, gaps) for one transcript file; None = skipped (older than the window, or unreadable)."""
    try:
        st = file.stat()
        if st.st_mtime < lo:
            return None
        rel = file.relative_to(slug_dir)
        key, sub = f"{slug_dir.name}/{rel.as_posix()}", "subagents" in rel.parts
        sig = f"{st.st_mtime_ns}|{st.st_size}"
        hit = cache.get(str(file))
        if not (isinstance(hit, list) and len(hit) == 2 and hit[0] == sig):
            found = netloss.api_gaps(read_timeline(file, key, sub)) if has_api_error(file) else []
            hit = [sig, [[g.error_ts, g.raw_s, g.lost_s] for g in found]]
    except OSError:
        return None
    return hit, [netloss.ApiGap(key, sub, float(e), float(r), float(x)) for e, r, x in hit[1]]


def read_transcripts(roots: tuple[Path, ...], lo: float, hi: float,
                     cache_path: Path | None = None) -> tuple[list[netloss.ApiGap], SourceStatus]:
    """API gaps whose error lies in [lo, hi]. Per-file results are cached by (mtime, size): a daily report reads
    only the files that changed (35 days of transcripts were ~7 GB on the laptop, 2026-11-22)."""
    name = "sieć: błędy API"
    cache_path = cache_path or _cache_path()
    cache = _cache_load(cache_path)
    fresh: dict[str, list] = {}
    gaps: list[netloss.ApiGap] = []
    files = 0
    try:
        for root in roots:
            if not root.is_dir():
                continue
            for slug_dir in sorted(p for p in root.iterdir() if p.is_dir()):
                for file in sorted(slug_dir.rglob("*.jsonl")):
                    found = _file_gaps(file, slug_dir, lo, cache)
                    if found is None:
                        continue
                    fresh[str(file)] = found[0]
                    files += 1
                    gaps += [g for g in found[1] if lo <= g.error_ts <= hi]
    except OSError as e:
        return gaps, SourceStatus(name, "error", type(e).__name__)
    try:
        atomic_write(cache_path, canonical({"v": RULES_FINGERPRINT, "files": fresh}))
    except OSError:
        pass  # the cache is only an optimisation
    return gaps, SourceStatus(name, "ok", f"{files} plików", len(gaps))


# ----------------------------------------------------------------------------- Wi-Fi journal (Linux)

_UP = ("CTRL-EVENT-CONNECTED", "Successfully initialized wpa_supplicant")  # a restart also ends a pending down
_DOWN = ("CTRL-EVENT-DISCONNECTED",)


def parse_journal(lines: list[str]) -> list[tuple[float, bool]]:
    """`journalctl -o json` lines -> (ts, is_up). Other wpa_supplicant messages are ignored."""
    out: list[tuple[float, bool]] = []
    for line in lines:
        try:
            ev = json.loads(line)
            msg = ev["MESSAGE"]
            ts = int(ev["__REALTIME_TIMESTAMP"]) / 1e6
        except (ValueError, KeyError, TypeError):
            continue
        if not isinstance(msg, str):
            continue
        if any(k in msg for k in _DOWN):
            out.append((ts, False))
        elif any(k in msg for k in _UP):
            out.append((ts, True))
    return out


def read_link(lo: float, hi: float) -> tuple[list[tuple[float, bool]], SourceStatus]:
    name = "sieć: Wi-Fi"
    exe = shutil.which("journalctl") if sys.platform == "linux" else None
    if exe is None:
        return [], SourceStatus(name, "unavailable", "brak journald (tylko Linux)")
    try:
        res = subprocess.run([exe, "-t", "wpa_supplicant", "--since", f"@{int(lo)}", "--until", f"@{int(hi) + 1}",
                              "-o", "json", "--output-fields=MESSAGE", "--no-pager", "-q"],
                             capture_output=True, text=True, timeout=JOURNAL_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        return [], SourceStatus(name, "error", type(e).__name__)
    if res.returncode != 0:
        return [], SourceStatus(name, "unavailable", f"journalctl kod {res.returncode}")
    lines = res.stdout.splitlines()
    if not lines:  # wpa_supplicant logs at every boot: nothing at all = no journal access or another Wi-Fi daemon
        return [], SourceStatus(name, "unavailable", "brak wpisów wpa_supplicant (uprawnienia dziennika lub iwd)")
    events = parse_journal(lines)
    return events, SourceStatus(name, "ok", "", sum(1 for _, up in events if not up))


# ----------------------------------------------------------------------------- connectivity probe

def probe_once(host: str = PROBE_HOST, timeout: float = PROBE_TIMEOUT_S, deadline: float = PROBE_DEADLINE_S) -> bool:
    """DNS + TCP + TLS handshake with a verified certificate, all within `deadline`. Sends no request and no data.
    A hung resolver counts as a failed sample: without the deadline systemd would kill the run before it records one,
    and exactly the outage would leave no trace."""
    result: list[bool] = []
    worker = threading.Thread(target=lambda: result.append(_handshake(host, timeout)), daemon=True)
    worker.start()
    worker.join(deadline)
    return bool(result and result[0])


def _handshake(host: str, timeout: float) -> bool:
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, 443), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host):
                return True
    except (OSError, ValueError):
        return False


def record_probe(ok: bool, now: float | None = None, path: Path | None = None) -> None:
    """Append one sample; once a day (oldest sample older than PROBE_KEEP_S + 1 day) drop samples past
    PROBE_KEEP_S. Append and prune hold the same lock, so a manual run next to the timer cannot lose a sample."""
    path = path or probe_log()
    now = time.time() if now is None else now
    with file_lock(path.with_name(path.name + ".lock"), timeout=10):
        append_line(path, canonical({"ts": round(now, 3), "ok": ok}))
        try:
            with path.open("rb") as fh:
                head = fh.readline()
            try:
                first = json.loads(head or b"{}")
            except (ValueError, RecursionError):
                first = None  # a corrupt first line must not stop pruning forever: rewrite without it
            oldest = first.get("ts") if isinstance(first, dict) else None
            if not isinstance(oldest, (int, float)) or oldest < now - PROBE_KEEP_S - 86400:
                rows, _ = read_jsonl(path)
                keep = [r for r in rows if isinstance(r.get("ts"), (int, float)) and r["ts"] >= now - PROBE_KEEP_S]
                atomic_write(path, "".join(canonical(r) + "\n" for r in keep))
        except (OSError, ValueError) as exc:  # pruning is housekeeping: keep the sample, say why it was not pruned
            print(f"sonda: przycinanie logu pominięte ({type(exc).__name__})", file=sys.stderr)


def read_probe(lo: float, hi: float, path: Path | None = None) -> tuple[list[tuple[float, bool]], SourceStatus]:
    path = path or probe_log()
    name = "sieć: sonda"
    if not path.is_file():
        if sys.platform != "linux":
            return [], SourceStatus(name, "unavailable", "sonda tylko na Linuksie (brak timera na tym systemie)")
        return [], SourceStatus(name, "unavailable", "brak pomiarów (timer worktime-net nie działa)")
    try:
        rows, bad = read_jsonl(path)
    except OSError as e:
        return [], SourceStatus(name, "error", type(e).__name__)
    out = [(float(r["ts"]), r["ok"]) for r in rows
           if isinstance(r.get("ts"), (int, float)) and isinstance(r.get("ok"), bool) and lo <= r["ts"] <= hi]
    detail = f"{len(bad)} złych linii" if bad else ""
    newest = max((r["ts"] for r in rows if isinstance(r.get("ts"), (int, float))), default=None)
    if newest is None or hi - newest > PROBE_STALE_S:  # a stopped timer must not read as "no loss"
        age = "brak próbek" if newest is None else f"ostatnia próbka {int((hi - newest) // 3600)} h temu"
        return out, SourceStatus(name, "unavailable", f"{age} (timer worktime-net nie działa?)",
                                 sum(1 for _, ok in out if not ok))
    return out, SourceStatus(name, "ok", detail, sum(1 for _, ok in out if not ok))


def collect(transcript_roots: tuple[Path, ...], lo: float, hi: float):
    """(api gaps, link down intervals, probe down intervals, statuses)."""
    gaps, s1 = read_transcripts(transcript_roots, lo, hi)
    link_ev, s2 = read_link(lo, hi)
    probe, s3 = read_probe(lo, hi)
    return gaps, netloss.link_down(link_ev, hi), netloss.probe_down(probe), [s1, s2, s3]
