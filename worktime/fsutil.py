"""Cross-platform file primitives: inter-process lock, atomic write, durable append, canonical JSON.

Every writer of shared local state (manual log, day store, sync outbox) goes through this module, so a
UI process, a CLI call and the timer never interleave half-written lines (FIXLIST 1, 2, 12c).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any


class LockTimeout(RuntimeError):
    """Another process holds the lock for longer than the timeout."""


def _lock_fd(fd: int) -> bool:
    if sys.platform == "win32":
        import msvcrt

        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock_fd(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        with contextlib.suppress(OSError):
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def file_lock(path: Path, timeout: float = 30.0) -> Iterator[None]:
    """Exclusive lock on `path` (a sidecar .lock file) across processes.

    The OS releases the lock when the holder dies, so a crashed run never leaves a stale lock behind;
    the PID written into the file is only for humans reading it.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + timeout
    try:
        while not _lock_fd(fd):
            if time.monotonic() > deadline:
                raise LockTimeout(f"lock busy: {path}")
            time.sleep(0.02)
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()}\n".encode())
            os.lseek(fd, 0, os.SEEK_SET)
            yield
        finally:
            _unlock_fd(fd)
    finally:
        os.close(fd)


def canonical(obj: Any) -> str:
    """Deterministic JSON: sorted keys, no spaces, UTF-8 kept. Same input -> same bytes."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def sha256_hex(data: str | bytes) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def atomic_write(path: Path, text: str) -> None:
    """Write via temp file + fsync + rename; readers see the old or the new file, never half."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def append_line(path: Path, line: str) -> None:
    """Append one line durably; repairs a missing trailing newline first (FIXLIST 1)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as fh:
        if fh.tell() > 0:
            with path.open("rb") as rd:
                rd.seek(-1, os.SEEK_END)
                if rd.read(1) != b"\n":
                    fh.write(b"\n")
        fh.write(line.encode("utf-8") + b"\n")
        fh.flush()
        os.fsync(fh.fileno())


def read_jsonl(path: Path) -> tuple[list[dict], list[tuple[int, str]]]:
    """(rows, problems): problems are (line number, reason) for lines that are not a JSON object."""
    rows: list[dict] = []
    bad: list[tuple[int, str]] = []
    if not path.is_file():
        return rows, bad
    with path.open("rb") as fh:
        for n, raw in enumerate(fh, 1):
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError):
                bad.append((n, "not valid UTF-8 JSON"))
                continue
            if not isinstance(obj, dict):
                bad.append((n, "not a JSON object"))
                continue
            rows.append(obj)
    return rows, bad
