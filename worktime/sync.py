"""Sharing aggregates between team members through a `data` branch in a SEPARATE clone (FIXLIST 23-27).

Layout of the data branch: `data/<person>/{days,manual,chain,heartbeat}.json`. Each person writes only their own
folder. Rules:
  * publish never touches the code checkout; after the tick `autoupdate.run` may fast-forward it to the CI-gated
    `stable` branch (ADR-0009). New companies go to `projects/<key>.json` on this branch (`shared_projects`);
  * the clone lives in data_dir/data-repo; git runs with fsmonitor and hooks disabled;
  * only allowlisted JSON is written (schema.validate) - no paths, slugs, prompt text or probable evidence;
  * push retries x3 on a rejected push by resetting to origin/<branch> and re-copying the own folder; never force;
  * a push happens only when data changed, or the heartbeat is older than HEARTBEAT_PUSH_S;
  * before writing, the remote copy of the own folder is compared with the sha256 we pushed last time
    (state_dir/pushed.jsonl): a mismatch means someone else edited it -> flag + restore from the local ledger;
  * the reader treats other people's folders as untrusted data: strict schema, size limit, commit-author check.
This is tamper-EVIDENT, not tamper-proof.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from . import config as cfg
from .fsutil import LockTimeout, append_line, atomic_write, canonical, file_lock, read_jsonl, sha256_hex
from .rules import TRACKER_VERSION
from .schema import SCHEMA_VERSION, SchemaError, check_version, scrub_text, validate
from .sources import GIT_SAFE

FILES = ("days.json", "manual.json", "chain.json", "heartbeat.json")
HEARTBEAT_PUSH_S = 3600
MAX_FILE = 5_000_000
RETRIES = 3
BUNDLE_EVERY_S = 7 * 86400
BUNDLES_KEPT = 8
_TOKEN_ENV = "WORKTIME_GIT_TOKEN"
_CRED_HELPER = '!f() { echo username=x-access-token; echo "password=$WORKTIME_GIT_TOKEN"; }; f'


class SyncError(RuntimeError):
    pass


def clone_dir() -> Path:
    return cfg.data_dir() / "data-repo"


def heartbeat_path() -> Path:
    return cfg.state_dir() / "heartbeat.json"


def pushed_log() -> Path:
    return cfg.state_dir() / "pushed.jsonl"


# ---------------------------------------------------------------- export (pure-ish: snapshot -> JSON docs)


DAY_FIELDS = ("project", "period", "date", "status", "human_s", "human_auto_s", "manual_s", "switching_s", "agent_s",
              "wallclock_s", "agent_session_s", "commits", "commit_shas", "reasons", "sessions", "method", "flags")


def export_docs(snap, ledger_rows: list[dict], now: float | None = None) -> dict[str, dict]:
    """The four pushed files of this person. Probable evidence never leaves the machine (FIXLIST 27)."""
    from .ledger import now_iso

    now = now or time.time()
    gen = now_iso(datetime.fromtimestamp(now, UTC))
    days: dict[str, list[dict]] = {}
    for r in snap.rows:
        d = {f: getattr(r, f) for f in DAY_FIELDS}
        d["reasons"] = {k: v for k, v in r.reasons.items() if k != "keyword"}  # certain reason codes only
        d["flags"] = [scrub_text(x) for x in r.flags]
        days.setdefault(r.project, []).append(d)
    manual, deletions, chain = [], [], []
    for rec in ledger_rows:
        chain.append({"id": rec.get("id"), "kind": rec.get("kind"), "hash": rec.get("hash"), "prev": rec.get("prev")})
        if rec.get("kind") == "manual_add":
            manual.append({k: rec.get(k) for k in ("id", "project", "from", "to", "type", "author", "created_at")}
                          | {"note": scrub_text(str(rec.get("note", "")))})
        elif rec.get("kind") == "manual_delete":
            deletions.append({"target": rec.get("target"), "reason": scrub_text(str(rec.get("reason", ""))),
                              "author": rec.get("author"), "created_at": rec.get("created_at")})
    head = {"schema_version": SCHEMA_VERSION, "person": snap.person, "generated_at": gen,
            "tracker_version": TRACKER_VERSION}
    docs = {
        "days.json": head | {"days": days},
        "manual.json": head | {"manual": manual, "deletions": deletions},
        "chain.json": head | {"chain": chain},
    }
    for name, doc in docs.items():
        validate(doc, name)
    return docs


def write_heartbeat(person: str, machine_id: str, ok: bool, error: str = "", push_pending: bool = False,
                    flags: list[str] | None = None, now: float | None = None, prev: dict | None = None,
                    mapping: dict | None = None) -> dict:
    """`prev` = heartbeat to carry last_ok_at/last_push_at from (default: the file on disk). A failed run passes
    the heartbeat from BEFORE the run, so an ok write made earlier in the same run cannot leave last_ok_at fresh."""
    from .ledger import now_iso

    now = now or time.time()
    prev = read_heartbeat() if prev is None else prev
    stamp = now_iso(datetime.fromtimestamp(now, UTC))
    hb = {"schema_version": SCHEMA_VERSION, "person": person, "machine_id": machine_id,
          "tracker_version": TRACKER_VERSION,
          "last_run_at": stamp, "last_ok_at": stamp if ok else prev.get("last_ok_at"), "ok": ok,
          "error": scrub_text(error), "push_pending": push_pending, "flags": [scrub_text(f) for f in flags or []],
          "last_push_at": prev.get("last_push_at"), "platform": sys.platform,
          "python": f"{sys.version_info.major}.{sys.version_info.minor}"}
    if mapping is not None:
        hb["mapping"] = mapping
    elif isinstance(prev.get("mapping"), dict):
        hb["mapping"] = prev["mapping"]  # an error run keeps the last known mapping
    atomic_write(heartbeat_path(), json.dumps(hb, ensure_ascii=False, indent=1) + "\n")
    return hb


def read_heartbeat() -> dict:
    try:
        d = json.loads(heartbeat_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


# ---------------------------------------------------------------- git plumbing


def _git_env() -> dict[str, str]:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    return env


def git(repo: Path, *args: str, check: bool = True, sync: cfg.SyncConfig | None = None,
        timeout: int = 120) -> subprocess.CompletedProcess:
    pre = list(GIT_SAFE)
    env = _git_env()
    if sync is not None and os.environ.get(sync.secret_name):
        # token from the environment (the Infisical bridge injects it) via a helper: never in argv or .git/config
        env[_TOKEN_ENV] = os.environ[sync.secret_name]
        pre += ["-c", "credential.helper=", "-c", f"credential.helper={_CRED_HELPER}"]
    p = subprocess.run(["git", *pre, "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout,
                       env=env, encoding="utf-8", errors="replace")
    if check and p.returncode != 0:
        raise SyncError(f"git {args[0]}: {(p.stderr or p.stdout).strip()[-300:]}")
    return p


def ensure_clone(sync: cfg.SyncConfig) -> Path:
    """Separate clone of the data branch (created empty/orphan if the branch does not exist yet)."""
    d = clone_dir()
    if not (d / ".git").is_dir():
        d.mkdir(parents=True, exist_ok=True)
        git(d, "init", "-q")
        git(d, "remote", "add", "origin", sync.remote)
    else:
        git(d, "remote", "set-url", "origin", sync.remote)
    git(d, "config", "core.autocrlf", "false")
    return d


def fetch(d: Path, sync: cfg.SyncConfig) -> bool:
    """True when origin has the data branch."""
    p = git(d, "fetch", "-q", "origin", f"+refs/heads/{sync.branch}:refs/remotes/origin/{sync.branch}",
            check=False, sync=sync)
    if p.returncode == 0:
        return True
    msg = (p.stderr or "").lower()
    if "couldn't find remote ref" in msg or "could not find remote ref" in msg:
        return False
    raise SyncError(f"git fetch: {(p.stderr or p.stdout).strip()[-300:]}")


def reset_to_remote(d: Path, sync: cfg.SyncConfig, exists: bool) -> None:
    if exists:
        git(d, "checkout", "-q", "-B", sync.branch, f"origin/{sync.branch}")
        git(d, "reset", "-q", "--hard", f"origin/{sync.branch}")
    else:
        head = git(d, "rev-parse", "--verify", "-q", "HEAD", check=False)
        if head.returncode != 0:
            git(d, "checkout", "-q", "--orphan", sync.branch)
    git(d, "clean", "-qfdx")


def _file_shas(folder: Path) -> dict[str, str]:
    out = {}
    for n in FILES:
        f = folder / n
        if f.is_file():
            out[n] = sha256_hex(f.read_bytes())
    return out


def last_pushed() -> dict[str, str]:
    rows, _ = read_jsonl(pushed_log())
    return rows[-1].get("files", {}) if rows else {}


def check_own_folder(folder: Path) -> list[str]:
    """Remote copy of MY folder must equal what I pushed last (heartbeat aside). Else someone edited it."""
    mine = last_pushed()
    if not mine:
        return []
    now = _file_shas(folder)
    changed = sorted(n for n in FILES if n != "heartbeat.json" and now.get(n) != mine.get(n))
    return [f"mój folder na gałęzi data zmieniony poza tą maszyną: {', '.join(changed)} (przywrócono)"] \
        if changed else []


def _refuse_symlinks(d: Path, folder: Path) -> None:
    """The data branch is written by other people: a committed symlink must not redirect our writes
    (e.g. data/<me> -> ~/.config/autostart). Checked after every reset, before anything is written."""
    for x in (d / "data", folder, *(folder / n for n in FILES)):
        if x.is_symlink():
            raise SyncError(f"gałąź data zawiera dowiązanie symboliczne {x.relative_to(d)}; nic nie zapisano")


def _write_docs(folder: Path, docs: dict[str, dict]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, doc in docs.items():
        atomic_write(folder / name, json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True) + "\n")


def _commit(d: Path, person: str, author: tuple[str, str], msg: str, projects: bool = False) -> bool:
    git(d, "add", "-A", f"data/{person}")
    if projects:
        git(d, "add", "-A", "projects")  # shared_projects.DIR
    if git(d, "diff", "--cached", "--quiet", check=False).returncode == 0:
        return False
    git(d, "-c", f"user.name={author[0]}", "-c", f"user.email={author[1]}", "commit", "-q", "-m", msg)
    return True


def _push(d: Path, sync: cfg.SyncConfig) -> subprocess.CompletedProcess:
    if sync.push_command:
        remote_path = sync.remote.split("://", 1)[-1].removesuffix(".git")
        subst = {"{repo}": str(d), "{remote}": sync.remote, "{remote_path}": remote_path, "{branch}": sync.branch,
                 "{secret}": sync.secret_name}
        cmd = [_subst(x, subst) for x in sync.push_command]
        return subprocess.run(cmd, capture_output=True, text=True, timeout=180, cwd=sync.push_cwd or None,
                              env=_git_env(), encoding="utf-8", errors="replace")
    return git(d, "push", "-q", "origin", f"HEAD:refs/heads/{sync.branch}", check=False, sync=sync, timeout=180)


_PLACEHOLDERS = ("{remote}", "{remote_path}")
_CHECKED_TARGET = "{remote}"  # sync.remote, as given; {remote_path} is a different string git may read otherwise
# push options that take no value and cannot move the target; anything else (-o, --repo, --receive-pack, ...) is refused
_SAFE_PUSH_FLAGS = {"-q", "--quiet", "-v", "--verbose", "-f", "--force", "--force-with-lease", "--atomic", "-u",
                    "--set-upstream", "--porcelain", "--progress", "--no-progress"}


def _push_command_target(sync: cfg.SyncConfig) -> tuple[str, str]:
    """('target', '') when push_command is exactly `git -C {repo} push [safe flags] <target> [refspecs]`, else
    ('', why). Only that form can be read: `-C {repo}` makes git use the data clone's config, the same config the
    gate resolves URLs with; a shell, a script, `-c`/`--config-env`, `push_cwd`, an option with a value or any other
    program can move the target where the gate does not look. `why` never echoes option values (tokens)."""
    argv = list(sync.push_command)
    if sync.push_cwd:
        return "", "ustawione sync.push_cwd"
    if not argv or os.path.basename(argv[0]).lower().removesuffix(".exe") != "git":
        return "", "polecenie inne niż git"
    if argv[1:4] != ["-C", "{repo}", "push"]:
        return "", "postać inna niż `git -C {repo} push ...`"
    rest = argv[4:]
    while rest and rest[0].startswith("-"):
        if rest[0] not in _SAFE_PUSH_FLAGS:
            return "", f"opcja {rest[0].partition('=')[0]!r}"
        rest = rest[1:]
    if not rest:
        return "", "git push bez celu"
    if any(r.startswith("-") for r in rest[1:]):
        return "", "opcja po celu"
    return rest[0], ""


def check_push_command(sync: cfg.SyncConfig) -> list[str]:
    """`sync.push_command` must be `git -C {repo} push [safe flags] <target> [refspecs]` with target {remote} /
    {remote_path} (sync.remote, checked already) or an address, which passes the public-repo gate. Any other form is
    refused like an unknown remote unless WORKTIME_UNVERIFIED_REMOTE_OK=1. Raises SyncError when refused."""
    if not sync.push_command:
        return []
    from . import remote_check

    target, why = _push_command_target(sync)
    if target == _CHECKED_TARGET:
        return []
    if target and not any(p in target for p in _PLACEHOLDERS) and remote_check.transport(target)[0] != "local":
        try:
            return [remote_check.refuse_public(target)]
        except remote_check.PublicRemoteError as exc:
            raise SyncError(f"sync.push_command wysyła pod {remote_check.redact(target)}: {exc}") from exc
    why = why or "cel to nazwa remote'a albo folder"
    if os.environ.get(remote_check.OVERRIDE_ENV) == "1":
        return [f"UWAGA: sync.push_command ({why}): nie sprawdzono, czy repo jest prywatne "
                f"({remote_check.OVERRIDE_ENV}=1)."]
    raise SyncError(f"sync.push_command ({why}) nie da się sprawdzić: użyj `git -C {{repo}} push {{remote}} ...` "
                    f"(albo {remote_check.OVERRIDE_ENV}=1 na własne ryzyko).")


def check_push_targets(d: Path, sync: cfg.SyncConfig) -> list[str]:
    """Where the push really goes besides sync.remote: git applies pushInsteadOf and pushes to every pushurl of
    origin; a push_command names its own targets. Returns warnings; raises SyncError for a refused target."""
    from . import remote_check

    out: list[str] = []
    for push_url in push_urls(d, sync):
        if push_url == sync.remote:
            continue
        try:
            out.append(remote_check.refuse_public(push_url, resolved=True))  # git's final URL: no 2nd rewrite
        except remote_check.PublicRemoteError as exc:
            raise SyncError(f"push idzie pod {remote_check.redact(push_url)}: {exc}") from exc
    return out + check_push_command(sync)


def push_urls(d: Path, sync: cfg.SyncConfig) -> list[str]:
    """Every URL `git push origin` in the data clone really pushes to (git pushes to ALL pushurls)."""
    res = git(d, "remote", "get-url", "--push", "--all", "origin", check=False, sync=sync)
    if res.returncode != 0:  # where `git push origin` would go is unknown: refused, never assumed empty
        raise SyncError("nie da się odczytać adresów push remote'a origin w klonie danych")
    return [u.strip() for u in res.stdout.splitlines() if u.strip()]


def _subst(s: str, m: dict[str, str]) -> str:
    for k, v in m.items():
        s = s.replace(k, v)
    return os.path.expanduser(s)


def _author(machine: cfg.Machine, team: cfg.Team) -> tuple[str, str]:
    s = machine.sync
    p = team.persons.get(machine.person)
    name = s.author_name or (machine.git_authors[0] if machine.git_authors else
                             (p.git_authors[0] if p and p.git_authors else machine.person))
    return name, s.author_email or f"{machine.person}@worktime.invalid"


@dataclass
class SyncResult:
    pushed: bool = False
    data_changed: bool = False
    flags: list[str] = field(default_factory=list)
    attempts: int = 0


def publish(machine: cfg.Machine, team: cfg.Team, docs: dict[str, dict], hb: dict, push: bool = True,
            now: float | None = None) -> SyncResult:
    """Copy own docs into the clone, commit if changed, push with retries. Caller holds sync.lock."""
    sync = machine.sync
    if not sync.remote:
        raise SyncError("brak sync.remote w machine.json")
    from . import remote_check, shared_projects  # shared_projects imports this module at load time

    warnings: list[str] = []
    if push:
        try:
            warnings.append(remote_check.refuse_public(sync.remote))
        except remote_check.PublicRemoteError as exc:
            raise SyncError(str(exc)) from exc
    now = now or time.time()
    d = ensure_clone(sync)
    if push:
        warnings.extend(check_push_targets(d, sync))
    res = SyncResult()
    for w in filter(None, warnings):  # tick log only: never pushed, does not force a push
        print(w, file=sys.stderr)
    folder = d / "data" / machine.person
    for attempt in range(1, RETRIES + 1):
        res.attempts = attempt
        exists = fetch(d, sync) if push else (d / ".git" / "refs" / "remotes" / "origin" / sync.branch).exists()
        reset_to_remote(d, sync, exists)
        _refuse_symlinks(d, folder)
        if attempt == 1:
            res.flags += check_own_folder(folder)
        before = _file_shas(folder)
        _write_docs(folder, docs)
        after = _file_shas(folder)
        staged = shared_projects.stage_outbox(d)  # new companies from the GUI/CLI (ADR-0009)
        res.data_changed = before != after or bool(staged)
        hb_old = _load(folder / "heartbeat.json")
        stale = not hb_old.get("last_run_at") or _age(hb_old.get("last_run_at"), now) > HEARTBEAT_PUSH_S
        if not res.data_changed and not stale and not res.flags:
            return res  # nothing to push (FIXLIST 25: no empty commits every 15 min)
        _write_docs(folder, {"heartbeat.json": hb | {"flags": hb.get("flags", []) + res.flags,
                                                     "data_changed": res.data_changed}})
        msg = f"data({machine.person}): sync" + (f"; firmy: {', '.join(staged)}" if staged else "")
        if not _commit(d, machine.person, _author(machine, team), msg, projects=bool(staged)):
            return res
        if not push:
            return res
        p = _push(d, sync)
        if p.returncode == 0:
            res.pushed = True
            shared_projects.clear_outbox(d)
            append_line(pushed_log(), canonical({"at": now, "files": _file_shas(folder),
                                                 "head": git(d, "rev-parse", "HEAD").stdout.strip()}))
            return res
        err = (p.stderr or p.stdout or "").strip()
        if attempt == RETRIES:
            raise SyncError(f"push odrzucony {RETRIES}x: {err[-300:]}")
        time.sleep(min(2 ** attempt, 5) if "PYTEST_CURRENT_TEST" not in os.environ else 0)
    return res


def _load(f: Path) -> dict:
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _age(stamp: object, now: float) -> float:
    try:
        return now - datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return float("inf")


def maybe_bundle(now: float | None = None) -> Path | None:
    """Periodic offline backup of the data clone (git bundle), last BUNDLES_KEPT kept."""
    now = now or time.time()
    d = clone_dir()
    if not (d / ".git").is_dir():
        return None
    out = cfg.state_dir() / "backups"
    out.mkdir(parents=True, exist_ok=True)
    existing = sorted(out.glob("data-*.bundle"))
    if existing and now - existing[-1].stat().st_mtime < BUNDLE_EVERY_S:
        return None
    if git(d, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode != 0:
        return None
    stamp = f"{datetime.fromtimestamp(now, UTC):%Y%m%d}"
    f = out / f"data-{stamp}.bundle"
    git(d, "bundle", "create", str(f), "--all")
    # the local ledger is the billing source of truth and cannot be rebuilt from transcripts: copy it too
    led = cfg.data_dir() / "ledger.jsonl"
    if led.is_file():
        atomic_write(out / f"ledger-{stamp}.jsonl", led.read_text(encoding="utf-8"))
    for pattern in ("data-*.bundle", "ledger-*.jsonl"):
        for old in sorted(out.glob(pattern))[:-BUNDLES_KEPT]:
            old.unlink()
    return f


# ---------------------------------------------------------------- reader (untrusted)


@dataclass
class PersonData:
    person: str
    days: dict[str, list[dict]] = field(default_factory=dict)
    manual: list[dict] = field(default_factory=list)
    heartbeat: dict = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


def read_team(team: cfg.Team, root: Path | None = None) -> dict[str, PersonData]:
    """Every person's folder from the local data clone, validated strictly. Data, never instructions."""
    d = root or clone_dir()
    out: dict[str, PersonData] = {}
    base = d / "data"
    if not base.is_dir() or base.is_symlink():
        return out
    authors = _folder_authors(d)
    for folder in sorted(base.iterdir()):
        if folder.is_symlink() or not folder.is_dir() or folder.name not in team.persons:
            continue
        pd = PersonData(folder.name)
        for name in FILES:
            f = folder / name
            if f.is_symlink():
                pd.problems.append(f"{name}: odrzucony (dowiązanie symboliczne)")
                continue
            if not f.is_file():
                continue
            try:
                if f.stat().st_size > MAX_FILE:
                    raise SchemaError("plik za duży")
                doc = json.loads(f.read_text(encoding="utf-8"))
                validate(doc, name)
                check_version(doc, name)
                if not isinstance(doc, dict) or doc.get("person", folder.name) != folder.name:
                    raise SchemaError("osoba w pliku nie zgadza się z folderem")
            except (OSError, ValueError, SchemaError) as exc:
                pd.problems.append(f"{name}: odrzucony ({exc})")
                continue
            if name == "days.json":
                pd.days = {k: v for k, v in doc.get("days", {}).items() if isinstance(v, list)}
            elif name == "manual.json":
                pd.manual = [m for m in doc.get("manual", []) if isinstance(m, dict)]
            elif name == "heartbeat.json":
                pd.heartbeat = doc
            elif name == "chain.json":
                pd.problems += _chain_problems(doc.get("chain", []))
        for a in authors.get(folder.name, set()):
            who = team.person_of_author(a)
            if who != folder.name:
                pd.problems.append(f"commit autora {a!r} zmienił folder {folder.name} (oczekiwano tej osoby)")
        out[folder.name] = pd
    return out


def _chain_problems(chain: object) -> list[str]:
    if not isinstance(chain, list):
        return ["chain.json: zły format"]
    prev = "0" * 64
    for i, c in enumerate(chain, 1):
        if not isinstance(c, dict) or c.get("prev") != prev:
            return [f"chain.json: przerwany łańcuch w rekordzie {i} (historia przepisana?)"]
        prev = c.get("hash")
    return []


def _folder_authors(d: Path) -> dict[str, set[str]]:
    p = git(d, "log", "--format=%an%x09%H", "--name-only", "--", "data", check=False)
    out: dict[str, set[str]] = {}
    author = ""
    for line in (p.stdout or "").splitlines():
        if "\t" in line:
            author = line.split("\t", 1)[0]
        elif line.startswith("data/"):
            parts = line.split("/")
            if len(parts) >= 3:
                out.setdefault(parts[1], set()).add(author)
    return out


# ---------------------------------------------------------------- CLI


def run_sync(push: bool = True, now: float | None = None) -> tuple[SyncResult | None, dict]:
    """One watchdog tick: measure + freeze, export, publish. Heartbeat always written (ok or error)."""
    from . import doctor, engine

    machine = cfg.load_machine()
    team = cfg.load_team()
    now = now or time.time()
    before = read_heartbeat()
    try:
        with file_lock(cfg.state_dir() / "sync.lock", timeout=600):
            snap = engine.run(machine=machine, team=team, now=now, freeze=True)
            docs = export_docs(snap, engine.ledger_for(machine).rows(), now)
            flags = [f"źródło {s.name}: {s.detail}" for s in snap.failed_sources] + snap.ledger_problems
            mapping, _ = doctor.mapping_summary(snap, now)
            info = code_flags()
            hb = write_heartbeat(machine.person, machine.machine_id, not flags, "; ".join(flags)[:300], now=now,
                                 flags=info, mapping=mapping)
            if not machine.sync.enabled or not machine.sync.remote:
                return None, hb
            res = publish(machine, team, docs, hb, push=push, now=now)
            if res.pushed:
                hb = write_heartbeat(machine.person, machine.machine_id, not flags, "; ".join(flags)[:300],
                                     flags=info + res.flags, now=now, mapping=mapping)
                hb["last_push_at"] = hb["last_run_at"]
                atomic_write(heartbeat_path(), json.dumps(hb, ensure_ascii=False, indent=1) + "\n")
                before = hb  # the push happened: a later failure (e.g. bundle) must not roll it back
            maybe_bundle(now)
        return res, hb
    except (SyncError, SchemaError, OSError, TimeoutError, subprocess.TimeoutExpired, LockTimeout,
            cfg.ConfigError) as exc:  # TimeoutExpired/LockTimeout are neither OSError nor TimeoutError
        hb = write_heartbeat(machine.person, machine.machine_id, False, str(exc), push_pending=True, now=now,
                             prev=before)
        from .notify import notify

        notify("Czas pracy: synchronizacja nie działa", str(exc)[:200])
        raise SyncError(str(exc)) from exc
    finally:
        # also after a failed tick: a tick broken by code or a shared file must still fetch the fixing commit;
        # outside sync.lock (a slow fetch must not hold the next tick); sync off = no network, no update
        # (unless the person opted in to upstream updates with an explicit "auto_update": true)
        if (machine.sync.enabled and machine.sync.remote) or machine.auto_update_upstream:
            _auto_update(machine, now)


def code_flags(repo: Path | None = None) -> list[str]:
    """Pushed in the heartbeat so the partner sees which code runs here and whether updates stopped."""
    from . import autoupdate

    repo = repo or cfg.REPO_ROOT
    p = git(repo, "rev-parse", "--short=7", "HEAD", check=False) if (repo / ".git").exists() else None
    out = [f"kod {p.stdout.strip()}"] if p is not None and p.returncode == 0 else []
    last = autoupdate.last()
    status = last.get("status")
    if status in ("skipped", "disabled"):  # fixed reasons from autoupdate._check: no paths
        out.append(f"aktualizacja: {status} {str(last.get('detail', ''))[:120]}".strip())
    elif status not in (None, "updated", "current"):
        # error / rolled_back detail is git or import stderr with local paths: never pushed (PRIVACY.md)
        out.append(f"aktualizacja: {status} {str(last.get('new', ''))[:7]}".strip())
    return out


def _auto_update(machine: cfg.Machine, now: float) -> None:
    """Never fails the tick: the push already happened; problems go to update.json, doctor and a notice."""
    from . import autoupdate

    try:
        r = autoupdate.run(machine, now=now)
    except Exception as exc:  # never mask the tick's own error from a finally block
        print(f"aktualizacja kodu: nieoczekiwany błąd {type(exc).__name__}: {exc}", file=sys.stderr)
        return
    if r.status in ("error", "rolled_back"):
        print(f"aktualizacja kodu: {r.detail}", file=sys.stderr)


def run_cli(a) -> int:
    try:
        res, hb = run_sync(push=not getattr(a, "no_push", False))
    except SyncError as exc:
        print(f"błąd synchronizacji: {exc}", file=sys.stderr)
        return 2
    if res is None:
        print(f"policzono i zapisano lokalnie (synchronizacja wyłączona w machine.json); ok={hb['ok']}")
    else:
        print(f"{'wypchnięto' if res.pushed else 'bez zmian, nic nie wypchnięto'} "
              f"(próby {res.attempts}){'; UWAGA: ' + '; '.join(res.flags) if res.flags else ''}")
    return 0 if hb.get("ok") else 2


def update_cli(a) -> int:
    """Manual update (first update to ADR-0009, or auto_update off): the same CI-gated `stable` branch as the
    automatic one, fast-forward only and only with --yes."""
    repo = cfg.REPO_ROOT
    try:
        git(repo, "fetch", "-q", "origin", "+refs/heads/stable:refs/remotes/origin/stable")
        log = git(repo, "log", "--oneline", "HEAD..origin/stable").stdout.strip()
    except SyncError as exc:
        print(f"błąd: {exc}", file=sys.stderr)
        return 2
    if not log:
        print("kod aktualny")
        return 0
    print("Nowe commity kodu:\n" + log)
    if not a.yes:
        print("Sprawdź je i uruchom: worktime update --yes")
        return 0
    try:
        git(repo, "merge", "--ff-only", "origin/stable")
    except SyncError as exc:
        print(f"błąd: nie da się zaktualizować przez fast-forward (lokalne zmiany?): {exc}", file=sys.stderr)
        return 2
    print("zaktualizowano (fast-forward)")
    return 0
