"""Shared test fixtures: an isolated worktime environment (env vars -> tmp dirs) and transcript builders."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from worktime import config as cfg

T0 = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)
START = datetime(2026, 11, 19, 19, 49, 17, tzinfo=UTC)
NOW = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
HOME = "/home/u"
SUMMIT_CWD = f"{HOME}/work/summit-orders"
ACME_CWD = f"{HOME}/work/acme-shop"
ORCH_CWD = f"{HOME}/.claude"

PROJECTS = {
    "summit": {"key": "summit", "client": "Summit", "label": "Summit", "start": "2026-11-19T19:49:17Z",
                "members": ["kamil", "partner"], "path_names": ["summit-orders"],
                "keywords": ["summit", "sumit"], "repos": ["github.com/x/summit-orders"],
                "domains": ["smmt.test", "partner.test"],
                "prior_periods": [{"key": "prototype", "label": "Prototyp", "since": "2026-11-01",
                                   "until": "2026-11-15", "path_names": ["app-proto"]}]},
    "acme": {"key": "acme", "client": "Acme", "label": "Acme", "start": "2026-11-01T00:00:00Z",
             "members": ["kamil"], "path_names": ["acme-shop"], "keywords": ["acme"]},
}


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


_n = [0]


def _uuid() -> str:
    _n[0] += 1
    return f"00000000-0000-0000-0000-{_n[0]:012d}"


def user(t: datetime, text, cwd: str = SUMMIT_CWD, **extra) -> dict:
    return {"parentUuid": None, "isSidechain": False, "type": "user", "uuid": _uuid(), "timestamp": iso(t),
            "cwd": cwd, "message": {"role": "user", "content": text}, **extra}


def assistant(t: datetime, text: str = "ok", cwd: str = SUMMIT_CWD, tools: list[dict] | None = None,
              end: bool = False, **extra) -> dict:
    content: list[dict] = [{"type": "text", "text": text}]
    for tool in tools or []:
        content.append({"type": "tool_use", "id": _uuid(), "name": tool.get("name", "Bash"),
                        "input": tool.get("input", {})})
    msg = {"role": "assistant", "content": content, "stop_reason": "end_turn" if end else "tool_use"}
    return {"parentUuid": None, "isSidechain": False, "type": "assistant", "uuid": _uuid(), "timestamp": iso(t),
            "cwd": cwd, "message": msg, **extra}


def tool_result(t: datetime, cwd: str = SUMMIT_CWD) -> dict:
    return {"parentUuid": None, "isSidechain": False, "type": "user", "uuid": _uuid(), "timestamp": iso(t),
            "cwd": cwd, "message": {"role": "user", "content": [{"type": "tool_result", "content": "x"}]}}


def bash(cmd: str) -> dict:
    return {"name": "Bash", "input": {"command": cmd}}


def write_session(root: Path, slug: str, name: str, events: list, raw: bool = False) -> Path:
    p = root / slug / name
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as fh:
        for e in events:
            fh.write(e if raw else json.dumps(e))
            fh.write("\n")
    return p


def slug_of(cwd: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in cwd)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated install: projects dir, machine.json, data/state dirs, transcripts root."""
    home = tmp_path / "home"
    (home / ".claude" / "projects").mkdir(parents=True)
    pdir = tmp_path / "repo" / "projects"
    pdir.mkdir(parents=True)
    for k, d in PROJECTS.items():
        (pdir / f"{k}.json").write_text(json.dumps(d), encoding="utf-8")
    (tmp_path / "repo" / "team.json").write_text(json.dumps({"persons": {
        "kamil": {"name": "Kamil", "github": "k", "git_authors": ["Kamil"]},
        "partner": {"name": "Partner", "github": "partner-gh", "git_authors": ["Partner"]}}}), encoding="utf-8")
    monkeypatch.setenv("WORKTIME_HOME", str(home))
    monkeypatch.setenv("WORKTIME_PROJECTS", str(pdir))
    monkeypatch.setenv("WORKTIME_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("WORKTIME_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("WORKTIME_CONFIG", str(tmp_path / "config"))
    monkeypatch.setenv("WORKTIME_TRANSCRIPTS", str(home / ".claude" / "projects"))
    monkeypatch.delenv("WORKTIME_INTERNAL_PATHS", raising=False)
    from worktime import remote_check

    def _no_network(url: str) -> int:  # a test that needs an answer replaces this; none may reach GitHub
        raise OSError("no network in tests")

    monkeypatch.setattr(remote_check, "_http_status", _no_network)
    # the test machine's own git insteadOf rules and ssh host aliases must not change URL classification
    # ssh -G answers like a machine without aliases: every host is itself
    monkeypatch.setattr(remote_check, "_local_config",
                        lambda cmd: f"hostname {cmd[-1]}\n" if cmd[-2:-1] == ["-G"] else "")
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    monkeypatch.delenv("GIT_SSH", raising=False)
    monkeypatch.setenv("WORKTIME_NO_NOTIFY", "1")
    # the real Wi-Fi journal of the test machine must not leak into reports (tests of read_link patch subprocess)
    from worktime import netloss_sources
    from worktime.sources import SourceStatus

    monkeypatch.setattr(netloss_sources, "read_link",
                        lambda lo, hi: ([], SourceStatus("sieć: Wi-Fi", "unavailable", "test")))
    machine = {"person": "kamil", "machine_id": "test", "project_paths": {},
               "session_meta_roots": [str(tmp_path / "meta")]}
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "machine.json").write_text(json.dumps(machine), encoding="utf-8")

    class Env:
        root = home / ".claude" / "projects"
        base = tmp_path

        @staticmethod
        def machine(**over) -> None:
            m = {**machine, **over}
            (tmp_path / "config" / "machine.json").write_text(json.dumps(m), encoding="utf-8")

        @staticmethod
        def projects() -> dict[str, cfg.Project]:
            return cfg.load_projects()

    return Env


def minutes_after(t: datetime, *mins: float) -> list[datetime]:
    return [t + timedelta(minutes=m) for m in mins]


# ---------------------------------------------------------------- data-branch sync helpers (local bare repo)


def g(repo: Path, *args: str) -> str:
    cmd = ["git", "-c", "core.hooksPath=", "-C", str(repo), *args]
    return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout


@pytest.fixture
def bare(env, tmp_path):
    b = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(b)], check=True)
    env.machine(sync={"remote": str(b), "enabled": True})
    write_session(env.root, slug_of(SUMMIT_CWD), "s.jsonl", [user(T0, "go"), assistant(T0 + timedelta(minutes=5))])
    return b


def other_clone(tmp_path: Path, bare: Path, person: str, author: str) -> Path:
    c = tmp_path / f"clone-{person}"
    subprocess.run(["git", "clone", "-q", "-b", "data", str(bare), str(c)], check=True)
    g(c, "config", "user.name", author)
    g(c, "config", "user.email", f"{person}@x.invalid")
    return c


def tick():
    from worktime import sync

    return sync.run_sync(now=NOW.timestamp())
