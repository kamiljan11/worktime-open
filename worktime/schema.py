"""Allowlist schema for every JSON file that leaves the machine or arrives from another person (FIXLIST 26, 27).

Pushed data may contain only counts, seconds, timestamps, dates, project/person keys, reason codes, short commit
shas, hashed session ids and the person's own manual notes. No paths, no slugs, no prompt text. The same check
runs on the READER side: another person's files are untrusted data, validated strictly and never executed or
read as instructions. Unknown keys are rejected.
"""

from __future__ import annotations

import re
from typing import Any

ALLOWED_KEYS = frozenset({
    # common / heartbeat / doctor
    "schema_version", "person", "machine_id", "tracker_version", "rules_version", "generated_at", "last_run_at",
    "last_ok_at", "ok", "error", "push_pending", "sources", "name", "status", "detail", "count", "files_7d",
    "events_7d", "newest_event", "mapping", "canary", "expected", "got", "passed", "flags", "platform",
    "python", "projects", "sessions_7d",
    # day files
    "project", "period", "date", "human_s", "human_auto_s", "manual_s", "switching_s", "agent_s", "wallclock_s",
    "agent_session_s", "probable_human_s", "probable_agent_s", "probable_agent_session_s", "commits", "commit_shas",
    "reasons", "sessions", "method", "sum_s", "cwd", "tool_path", "keyword", "tag",
    # ledger records
    "v", "kind", "id", "created_at", "prev", "hash", "from", "to", "note", "type", "source", "author",
    "confirmed_overlap", "legacy_added", "target", "reason", "values", "human_iv", "agent_iv", "touches",
    "own_commit_ts", "presence", "source_fingerprint", "accepted_by", "accepted_at", "supersedes",
    # pushed bundle
    "days", "manual", "deletions", "chain", "client", "label", "billing_basis", "last_push_at", "data_changed",
})
MAP_KEYS = frozenset({"reasons", "mapping", "projects", "days"})  # dicts keyed by codes / project keys
FREE_TEXT_KEYS = frozenset({"note", "reason", "flags", "error", "detail"})  # bounded text, no paths
MAX_TEXT = 300
_TOKEN = re.compile(r"^[\w@~.:+\- ]{0,80}$")
_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}:\d{2}Z)?$")
_PATH = re.compile(r"(^|[\s\"'(=])(/[\w.\-]+/|~/|[A-Za-z]:\\|\\\\)")


class SchemaError(ValueError):
    pass


def scrub_text(s: str) -> str:
    """Free text that is pushed: path-like fragments are removed, length bounded."""
    return _PATH.sub(r"\1[ścieżka]", s)[:MAX_TEXT]


def _check_str(key: str, value: str, where: str) -> None:
    if key in FREE_TEXT_KEYS:
        if len(value) > MAX_TEXT or _PATH.search(value):
            raise SchemaError(f"{where}: text not allowed (too long or a path)")
        return
    if not (_TOKEN.match(value) or _STAMP.match(value)):
        raise SchemaError(f"{where}: value {value[:40]!r} is not an allowed token")


SCHEMA_VERSION = 1  # format of every file this version reads and writes (ADR-0005)


def check_version(doc: Any, where: str) -> None:
    """A file from a newer worktime is refused by name instead of being read with v1 meaning (missing = 1)."""
    v = doc.get("schema_version", SCHEMA_VERSION) if isinstance(doc, dict) else SCHEMA_VERSION
    if v != SCHEMA_VERSION:
        raise SchemaError(f"{where}: schema_version {v!r}, this worktime reads {SCHEMA_VERSION} "
                          "(run `worktime update` on the older machine)")


def validate(obj: Any, where: str = "$", key: str = "") -> None:
    """Raise SchemaError unless every key is allowlisted and every string is an allowed token."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not isinstance(k, str):
                raise SchemaError(f"{where}: non-string key")
            # reason-code maps and per-target maps use codes/keys as dict keys
            if k not in ALLOWED_KEYS and not (key in MAP_KEYS and _TOKEN.match(k)):
                raise SchemaError(f"{where}: key {k!r} not allowed")
            validate(v, f"{where}.{k}", k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            validate(v, f"{where}[{i}]", key)
    elif isinstance(obj, str):
        _check_str(key, obj, where)
    elif obj is None or isinstance(obj, bool | int | float):
        return
    else:
        raise SchemaError(f"{where}: unsupported type {type(obj).__name__}")
