"""Configuration as DATA: projects/<key>.json + team.json in the repo, machine.json per computer.

Nothing client-specific lives in code (brief 15). Shared files are reviewed in git; machine.json holds only
local paths and the person key of this computer. All loaders validate strictly: unknown keys are errors.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from . import rules as rules_mod
from .rules import Rules
from .schema import SCHEMA_VERSION

REPO_ROOT = Path(__file__).resolve().parent.parent
KEY_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}$")


class ConfigError(ValueError):
    pass


def _home() -> Path:
    return Path(os.environ.get("WORKTIME_HOME", Path.home()))


def data_dir() -> Path:
    """Local state (manual log, day store, outbox, data clone). Same layout on Linux and Windows."""
    env = os.environ.get("WORKTIME_DATA")
    return Path(env) if env else _home() / ".local" / "share" / "worktime"


def state_dir() -> Path:
    env = os.environ.get("WORKTIME_STATE")
    return Path(env) if env else _home() / ".local" / "state" / "worktime"


def config_dir() -> Path:
    env = os.environ.get("WORKTIME_CONFIG")
    return Path(env) if env else _home() / ".config" / "worktime"


def projects_dir() -> Path:
    """WORKTIME_PROJECTS, else the user's own `<config_dir>/projects/` when it holds a project file, else the repo's.
    Own config outside the checkout keeps the code clean, so updates from an upstream still fast-forward."""
    env = os.environ.get("WORKTIME_PROJECTS")
    if env:
        return Path(env)
    own = config_dir() / "projects"
    return own if own.is_dir() and any(own.glob("*.json")) else REPO_ROOT / "projects"  # an empty folder hides nothing


def hidden_repo_projects() -> list[str]:
    """Keys of the repo's projects/*.json that are not read because the user's own projects/ folder replaces it
    (a key the user copied into their own folder is read from there, so it is not hidden)."""
    repo = REPO_ROOT / "projects"
    if os.environ.get("WORKTIME_PROJECTS") or projects_dir().resolve() == repo.resolve():
        return []  # an explicit WORKTIME_PROJECTS is a choice, not a folder that hides the repo's by accident
    own = {p.stem for p in projects_dir().glob("*.json")}
    return sorted(p.stem for p in repo.glob("*.json") if p.stem not in own)


def team_path() -> Path:
    """WORKTIME_PROJECTS set: team.json next to that folder (tests, overrides). Otherwise the user's own
    `<config_dir>/team.json` when it exists, else the repo's. Independent of projects_dir(): a person who created only
    `<config_dir>/projects/` keeps the repo's team instead of silently getting an empty one."""
    if os.environ.get("WORKTIME_PROJECTS"):
        return projects_dir().parent / "team.json"
    own = config_dir() / "team.json"
    return own if own.is_file() else REPO_ROOT / "team.json"


def _check_keys(obj: dict, allowed: set[str], where: str) -> None:
    from .schema import SchemaError, check_version

    bad = sorted(set(obj) - allowed)
    if bad:
        raise ConfigError(f"{where}: unknown key(s) {', '.join(bad)}")
    if "schema_version" in allowed:
        try:
            check_version(obj, where)
        except SchemaError as exc:
            raise ConfigError(str(exc)) from exc


def _parse_utc(value: str, where: str) -> datetime:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as exc:
        raise ConfigError(f"{where}: bad timestamp {value!r}") from exc
    if dt.tzinfo is None:
        raise ConfigError(f"{where}: timestamp needs a timezone")
    return dt.astimezone(UTC)


def _strs(obj: Any, where: str) -> tuple[str, ...]:
    if not isinstance(obj, list) or not all(isinstance(x, str) and x for x in obj):
        raise ConfigError(f"{where}: expected a list of non-empty strings")
    return tuple(obj)


@dataclass(frozen=True)
class PriorPeriod:
    """Informational period before billing (never in billed totals). Dates are project-local, inclusive.

    `path_names`: extra repo directory names that belong to the project only inside this period
    (e.g. the prototype repo). until=None means "up to the project start".
    """

    key: str
    label: str
    since: date
    until: date | None
    path_names: tuple[str, ...] = ()
    note: str = ""


@dataclass(frozen=True)
class Project:
    key: str
    client: str
    label: str
    start: datetime  # billing start (UTC); nothing automatic before it is billed
    timezone: str = "Europe/Warsaw"
    end: datetime | None = None
    archived: bool = False
    members: tuple[str, ...] = ()
    repos: tuple[str, ...] = ()  # remote URL fragments, e.g. github.com/owner/repo
    path_names: tuple[str, ...] = ()  # repo directory names matched as an exact path segment
    keywords: tuple[str, ...] = ()  # whole-word, case-insensitive; aliases included (FIXLIST 37)
    prior_periods: tuple[PriorPeriod, ...] = ()
    rules: Rules = field(default_factory=Rules)
    data_remote: str = "default"
    billing_basis: str = "sum"  # sum | wallclock | human: which number is billed (owner decision, FIXLIST 11)
    # 0 = defined in code (or a stand-in); n > 0 = n-th shared company in data-branch order (shared_projects).
    # Folder evidence of a lower rank always wins over a higher one in the same path (attribution). Never stored.
    evidence_rank: int = 0
    domains: tuple[str, ...] = ()  # client mail/web domains: activity (ADR-0006) + tool-input evidence (ADR-0008)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def name(self) -> str:  # backwards-compatible alias
        return self.key


PROJECT_KEYS = {"schema_version", "key", "client", "label", "start", "end", "archived", "timezone", "members",
                "repos", "path_names", "keywords", "prior_periods", "rules", "data_remote", "billing_basis",
                "domains"}
DOMAIN_RE = re.compile(r"^(?=.{3,253}$)[a-z0-9-]+(\.[a-z0-9-]+)+$")
PERIOD_KEYS = {"key", "label", "since", "until", "path_names", "note"}


def project_from_dict(d: dict, where: str = "project") -> Project:
    if not isinstance(d, dict):
        raise ConfigError(f"{where}: not an object")
    _check_keys(d, PROJECT_KEYS, where)
    key = d.get("key")
    if not isinstance(key, str) or not KEY_RE.match(key):
        raise ConfigError(f"{where}: key must match {KEY_RE.pattern}")
    periods = []
    for i, p in enumerate(d.get("prior_periods", [])):
        pw = f"{where}.prior_periods[{i}]"
        if not isinstance(p, dict):
            raise ConfigError(f"{pw}: not an object")
        _check_keys(p, PERIOD_KEYS, pw)
        try:
            since = date.fromisoformat(p["since"])
            until = date.fromisoformat(p["until"]) if p.get("until") else None
        except (KeyError, TypeError, ValueError) as exc:
            raise ConfigError(f"{pw}: since/until must be YYYY-MM-DD") from exc
        periods.append(PriorPeriod(str(p["key"]), str(p.get("label", p["key"])), since, until,
                                   _strs(p.get("path_names", []), pw), str(p.get("note", ""))))
    try:
        rules = rules_mod.with_overrides(rules_mod.RULES, d.get("rules", {}) or {})
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{where}.rules: {exc}") from exc
    tzname = str(d.get("timezone", "Europe/Warsaw"))
    try:
        ZoneInfo(tzname)
    except Exception as exc:  # ZoneInfoNotFoundError on Windows without tzdata
        raise ConfigError(f"{where}: unknown timezone {tzname!r} (on Windows: pip install tzdata)") from exc
    return Project(
        key=key, client=str(d.get("client", key)), label=str(d.get("label", key)),
        start=_parse_utc(str(d.get("start", "")), f"{where}.start"),
        timezone=tzname,
        end=_parse_utc(d["end"], f"{where}.end") if d.get("end") else None,
        archived=bool(d.get("archived", False)),
        members=_strs(d.get("members", []), f"{where}.members"),
        repos=_strs(d.get("repos", []), f"{where}.repos"),
        path_names=_strs(d.get("path_names", []), f"{where}.path_names"),
        keywords=tuple(k.lower() for k in _strs(d.get("keywords", []), f"{where}.keywords")),
        prior_periods=tuple(periods), rules=rules, data_remote=str(d.get("data_remote", "default")),
        billing_basis=_basis(d.get("billing_basis", "sum"), where),
        domains=_domains(d.get("domains", []), f"{where}.domains"),
    )


def _domains(v: object, where: str) -> tuple[str, ...]:
    out = tuple(x.lower().strip(".") for x in _strs(v, where))
    bad = [x for x in out if not DOMAIN_RE.match(x)]
    if bad:
        raise ConfigError(f"{where}: not a domain: {', '.join(bad)}")
    return out


def _basis(v: object, where: str) -> str:
    if v not in ("sum", "wallclock", "human"):
        raise ConfigError(f"{where}: billing_basis must be sum, wallclock or human")
    return str(v)


def project_to_dict(p: Project) -> dict:
    import dataclasses

    base = rules_mod.RULES
    overrides = {f.name: getattr(p.rules, f.name) for f in dataclasses.fields(Rules)
                 if getattr(p.rules, f.name) != getattr(base, f.name)}
    return {
        "schema_version": SCHEMA_VERSION, "key": p.key, "client": p.client, "label": p.label,
        "start": p.start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "end": p.end.strftime("%Y-%m-%dT%H:%M:%SZ") if p.end else None,
        "archived": p.archived, "timezone": p.timezone, "members": list(p.members), "repos": list(p.repos),
        "path_names": list(p.path_names), "keywords": list(p.keywords), "data_remote": p.data_remote,
        "billing_basis": p.billing_basis,
        **({"domains": list(p.domains)} if p.domains else {}),  # absent = a project file an older version reads
        "rules": overrides,
        "prior_periods": [{"key": x.key, "label": x.label, "since": x.since.isoformat(),
                           "until": x.until.isoformat() if x.until else None,
                           "path_names": list(x.path_names), "note": x.note} for x in p.prior_periods],
    }


def load_projects(directory: Path | None = None, shared: bool | None = None) -> dict[str, Project]:
    """Code projects (strict: a bad file is an error). With the default directory, the companies shared through
    the data branch are added (ADR-0009; a bad shared file is skipped, `shared_projects.load` reports it)."""
    seed = _load_dir(directory or projects_dir())
    if shared is False or (shared is None and directory is not None):
        return seed
    from . import shared_projects

    return seed | shared_projects.load(seed).projects


def _load_dir(directory: Path) -> dict[str, Project]:
    out: dict[str, Project] = {}
    if not directory.is_dir():
        return out
    for f in sorted(directory.glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ConfigError(f"{f.name}: {exc}") from exc
        p = project_from_dict(d, f.name)
        if p.key != f.stem:
            raise ConfigError(f"{f.name}: key {p.key!r} must equal the file name")
        out[p.key] = p
    return out


@dataclass(frozen=True)
class Person:
    key: str
    name: str
    github: str = ""
    git_authors: tuple[str, ...] = ()  # author names/emails in project repos (commit cross-check)


@dataclass(frozen=True)
class Team:
    persons: dict[str, Person]
    internal_path_names: tuple[str, ...] = ("worktime", "worktime-audit")
    internal_keywords: tuple[str, ...] = ("worktime",)

    def person_of_author(self, author: str) -> str | None:
        low = author.lower()
        for p in self.persons.values():
            if any(a.lower() == low for a in p.git_authors) or (p.github and p.github.lower() == low):
                return p.key
        return None


def load_team(path: Path | None = None) -> Team:
    path = path or team_path()
    if not path.is_file():
        return Team(persons={})
    d = json.loads(path.read_text(encoding="utf-8"))
    _check_keys(d, {"schema_version", "persons", "internal"}, "team.json")
    persons = {}
    for k, v in (d.get("persons") or {}).items():
        if not KEY_RE.match(k) or not isinstance(v, dict):
            raise ConfigError(f"team.json: bad person {k!r}")
        _check_keys(v, {"name", "github", "git_authors"}, f"team.json.persons.{k}")
        persons[k] = Person(k, str(v.get("name", k)), str(v.get("github", "")),
                            _strs(v.get("git_authors", []), f"team.json.persons.{k}.git_authors"))
    internal = d.get("internal") or {}
    _check_keys(internal, {"path_names", "keywords"}, "team.json.internal")
    return Team(persons, _strs(internal.get("path_names", ["worktime", "worktime-audit"]), "team.internal"),
                tuple(k.lower() for k in _strs(internal.get("keywords", ["worktime"]), "team.internal")))


MACHINE_KEYS = {"schema_version", "person", "machine_id", "onboarded_at", "transcript_roots", "session_meta_roots",
                "project_paths", "presence_db", "out_dirs", "sync", "git_authors", "activity", "auto_update",
                "unclaimed_ok"}
ACTIVITY_KEYS = {"browser_history", "mail", "calendar"}
MAIL_KEYS = {"host", "port", "user", "secret_env", "folder"}
CALENDAR_KEYS = {"url_env"}
SYNC_KEYS = {"remote", "branch", "push_command", "push_cwd", "secret_name", "author_name", "author_email",
             "precheck_url", "enabled"}


@dataclass(frozen=True)
class SyncConfig:
    remote: str = ""
    branch: str = "data"
    push_command: tuple[str, ...] = ()  # empty = plain `git push origin <branch>` with the person's own credentials
    push_cwd: str = ""
    secret_name: str = "GITHUB_Token"
    author_name: str = ""
    author_email: str = ""
    precheck_url: str = ""
    enabled: bool = True


@dataclass(frozen=True)
class MailAccount:
    host: str
    user: str
    secret_env: str  # name of the env var holding the (app) password; never the value itself
    port: int = 993
    folder: str = "Sent"


@dataclass(frozen=True)
class ActivityConfig:
    """Probable-only activity sources (ADR-0006). Everything off unless the person turns it on in machine.json."""

    browser_history: tuple[str, ...] = ()  # "auto" or History file paths
    mail: tuple[MailAccount, ...] = ()
    calendar_url_envs: tuple[str, ...] = ()  # env vars holding private ICS URLs

    @property
    def enabled(self) -> bool:
        return bool(self.browser_history or self.mail or self.calendar_url_envs)


def activity_from_dict(d: object) -> ActivityConfig:
    if d is None:
        return ActivityConfig()
    if not isinstance(d, dict):
        raise ConfigError("machine.json.activity: not an object")
    _check_keys(d, ACTIVITY_KEYS, "machine.json.activity")
    bh = d.get("browser_history") or []
    browser = ("auto",) if bh == "auto" else _strs(bh, "activity.browser_history") if bh else ()
    mail = []
    for i, m in enumerate(d.get("mail") or []):
        w = f"activity.mail[{i}]"
        if not isinstance(m, dict):
            raise ConfigError(f"{w}: not an object")
        _check_keys(m, MAIL_KEYS, w)
        if not all(isinstance(m.get(k), str) and m.get(k) for k in ("host", "user", "secret_env")):
            raise ConfigError(f"{w}: host, user and secret_env are required strings")
        port = m.get("port", 993)
        if not isinstance(port, int) or not 0 < port < 65536:
            raise ConfigError(f"{w}: bad port")
        folder = str(m.get("folder") or "Sent")
        if any(c in folder for c in '"\\') or any(ord(c) < 32 for c in folder):
            raise ConfigError(f"{w}: folder must not contain quotes, backslashes or control characters")
        mail.append(MailAccount(m["host"], m["user"], m["secret_env"], port, folder))
    envs = []
    for i, c in enumerate(d.get("calendar") or []):
        w = f"activity.calendar[{i}]"
        if not isinstance(c, dict):
            raise ConfigError(f"{w}: not an object")
        _check_keys(c, CALENDAR_KEYS, w)
        if not isinstance(c.get("url_env"), str) or not c["url_env"]:
            raise ConfigError(f"{w}: url_env is required")
        envs.append(c["url_env"])
    return ActivityConfig(browser, tuple(mail), tuple(envs))


def activity_to_dict(a: ActivityConfig) -> dict:
    return {"browser_history": "auto" if a.browser_history == ("auto",) else list(a.browser_history),
            "mail": [{"host": m.host, "port": m.port, "user": m.user, "secret_env": m.secret_env, "folder": m.folder}
                     for m in a.mail],
            "calendar": [{"url_env": e} for e in a.calendar_url_envs]}


@dataclass(frozen=True)
class Machine:
    person: str
    machine_id: str
    onboarded_at: datetime | None = None
    transcript_roots: tuple[Path, ...] = ()
    session_meta_roots: tuple[Path, ...] = ()
    project_paths: dict[str, tuple[Path, ...]] = field(default_factory=dict)
    presence_db: Path | None = None
    out_dirs: dict[str, Path] = field(default_factory=dict)
    sync: SyncConfig = field(default_factory=SyncConfig)
    git_authors: tuple[str, ...] = ()
    activity: ActivityConfig = field(default_factory=ActivityConfig)
    # Top-level keys this version does not know (written by a newer worktime). Kept and written back unchanged, so
    # an older version neither crashes on them nor deletes them; doctor shows them (a typo looks the same).
    extra: dict[str, Any] = field(default_factory=dict)
    auto_update: bool = True  # fast-forward code to origin/stable after each sync tick (ADR-0009)
    # "auto_update": true written explicitly: also update from an upstream that is not the team's own repo
    # (e.g. someone who cloned the public worktime-open); the default only updates from the team's own repo
    auto_update_upstream: bool = False
    # Time with no company is expected here (the person measures only the listed companies): doctor shows it as ok
    unclaimed_ok: bool = False


def default_transcript_roots() -> tuple[Path, ...]:
    """Claude Code keeps transcripts under ~/.claude/projects on every OS (%USERPROFILE% on Windows).

    Cowork sessions in the desktop app write there too (cwd = scratch workspace). Override: WORKTIME_TRANSCRIPTS.
    """
    env = os.environ.get("WORKTIME_TRANSCRIPTS")
    if env:
        return tuple(Path(p) for p in env.split(os.pathsep) if p)
    return (_home() / ".claude" / "projects",)


def default_session_meta_roots() -> tuple[Path, ...]:
    """Desktop-app session metadata (title, cwd per CLI session). Linux: ~/.config/Claude; Windows: %APPDATA%\\Claude.

    The Windows location is a best guess until `worktime doctor` confirms it on a real machine.
    """
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", _home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = _home() / "Library" / "Application Support"
    else:
        base = _home() / ".config"
    return (base / "Claude" / "claude-code-sessions",)


def machine_path() -> Path:
    return config_dir() / "machine.json"


def machine_from_dict(d: dict) -> Machine:
    if not isinstance(d, dict):
        raise ConfigError("machine.json: not an object")
    extra = {k: v for k, v in d.items() if k not in MACHINE_KEYS}
    d = {k: v for k, v in d.items() if k in MACHINE_KEYS}
    _check_keys(d, MACHINE_KEYS, "machine.json")  # schema_version still refuses a breaking newer format
    person = d.get("person")
    if not isinstance(person, str) or not KEY_RE.match(person):
        raise ConfigError("machine.json: person must be a key like 'kamil'")
    s = d.get("sync") or {}
    _check_keys(s, SYNC_KEYS, "machine.json.sync")
    sync = SyncConfig(
        remote=str(s.get("remote", "")), branch=str(s.get("branch", "data")),
        push_command=_strs(s.get("push_command", []), "sync.push_command") if s.get("push_command") else (),
        push_cwd=str(s.get("push_cwd", "")), secret_name=str(s.get("secret_name", "GITHUB_Token")),
        author_name=str(s.get("author_name", "")), author_email=str(s.get("author_email", "")),
        precheck_url=str(s.get("precheck_url", "")), enabled=bool(s.get("enabled", True)),
    )
    paths = {}
    for k, v in (d.get("project_paths") or {}).items():
        paths[k] = tuple(Path(x).expanduser() for x in _strs(v, f"project_paths.{k}"))
    return Machine(
        person=person, machine_id=str(d.get("machine_id") or socket.gethostname()),
        onboarded_at=_parse_utc(d["onboarded_at"], "onboarded_at") if d.get("onboarded_at") else None,
        transcript_roots=tuple(Path(p).expanduser() for p in d["transcript_roots"])
        if d.get("transcript_roots") else default_transcript_roots(),
        session_meta_roots=tuple(Path(p).expanduser() for p in d["session_meta_roots"])
        if d.get("session_meta_roots") else default_session_meta_roots(),
        project_paths=paths,
        presence_db=Path(d["presence_db"]).expanduser() if d.get("presence_db") else None,
        out_dirs={k: Path(v).expanduser() for k, v in (d.get("out_dirs") or {}).items()},
        sync=sync, auto_update=_bool_flag(d.get("auto_update", True), "auto_update"),
        auto_update_upstream=d.get("auto_update") is True,
        unclaimed_ok=_bool_flag(d.get("unclaimed_ok", False), "unclaimed_ok"),
        git_authors=_strs(d.get("git_authors", []), "git_authors") if d.get("git_authors") else (),
        activity=activity_from_dict(d.get("activity")),
        extra=extra,
    )


def machine_to_dict(m: Machine) -> dict:
    s = m.sync
    return {
        "schema_version": SCHEMA_VERSION, "person": m.person, "machine_id": m.machine_id,
        "onboarded_at": m.onboarded_at.strftime("%Y-%m-%dT%H:%M:%SZ") if m.onboarded_at else None,
        "transcript_roots": [str(p) for p in m.transcript_roots],
        "session_meta_roots": [str(p) for p in m.session_meta_roots],
        "project_paths": {k: [str(p) for p in v] for k, v in m.project_paths.items()},
        "presence_db": str(m.presence_db) if m.presence_db else None,
        "out_dirs": {k: str(v) for k, v in m.out_dirs.items()},
        "git_authors": list(m.git_authors),
        **({"activity": activity_to_dict(m.activity)} if m.activity.enabled else {}),  # absent = older code reads it
        "sync": {"remote": s.remote, "branch": s.branch, "push_command": list(s.push_command),
                 "push_cwd": s.push_cwd, "secret_name": s.secret_name, "author_name": s.author_name,
                 "author_email": s.author_email, "precheck_url": s.precheck_url, "enabled": s.enabled},
        # top level: older code keeps it (ADR-0006); an explicit true survives (it opts in to upstream updates)
        **({"auto_update": True} if m.auto_update and m.auto_update_upstream
           else {} if m.auto_update else {"auto_update": False}),
        **({"unclaimed_ok": True} if m.unclaimed_ok else {}),  # same: top level, written only when on
        **{k: v for k, v in m.extra.items() if k not in MACHINE_KEYS},
    }


def _bool_flag(v: object, name: str) -> bool:
    if not isinstance(v, bool):  # "false" as a string would silently mean on
        raise ConfigError(f"machine.json: {name} must be true or false, not {v!r}")
    return v


def load_machine(path: Path | None = None) -> Machine:
    """machine.json, or a default for a person called "local" when none exists (report still works)."""
    path = path or machine_path()
    if not path.is_file():
        return Machine(person=os.environ.get("WORKTIME_PERSON", "local"), machine_id=socket.gethostname(),
                       transcript_roots=default_transcript_roots(),
                       session_meta_roots=default_session_meta_roots())
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ConfigError(f"machine.json: {exc}") from exc
    return machine_from_dict(d)


def out_dir(machine: Machine, project: Project) -> Path:
    return machine.out_dirs.get(project.key) or data_dir() / "reports" / project.key
