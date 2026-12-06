"""Automatic code update (ADR-0009, supersedes the "explicit only" rule of ADR-0005 point 4).

The sync tick fast-forwards the code checkout to `origin/stable`. Only CI moves `stable`, and only to a `main` commit
that passed the whole Quality Gate and belongs to a merged pull request (`.github/workflows/stable.yml`). The client
updates only when:
  * the checkout is a git repo on branch `main` with no local changes to tracked files,
  * `HEAD` is an ancestor of `origin/stable` (fast-forward; never a force),
  * the target commit did not fail the import check before (`update.json › bad`),
  * `machine.json › auto_update` is not false (top-level key: older code keeps unknown top-level keys),
  * the code checkout's `origin` is the team's own repository (`sync.remote`), or the person opted in with an
    explicit `"auto_update": true` (`setup --auto-update`). A checkout cloned from the public upstream
    (github.com/kamiljan11/worktime-open) therefore never runs code it fetched by itself unless asked to;
    `worktime update` shows and applies the same `stable` commits by hand.
Before the fast-forward the ledger is copied under its lock to `state_dir/backups/pre-update-ledger-*.jsonl`
(last BACKUPS_KEPT kept). After it, a fresh interpreter must import every module; otherwise the checkout goes back to
the previous commit, the commit is remembered as bad and a desktop notice is raised.
A running GUI server notices the new code itself (`ui._watch_code`) and restarts on the same port.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import config as cfg
from .fsutil import LockTimeout, atomic_write, file_lock
from .setup import norm_remote
from .sync import SyncError, git

BRANCH = "stable"
BACKUPS_KEPT = 8
# every module of the package, also the lazily imported ones (notify, setup, cost, activity, ...): a broken one
# would pass a fixed list and fail later inside a tick, with no rollback; `__main__` would run the CLI
SMOKE = ("import importlib, pkgutil, worktime\n"
         "for m in pkgutil.iter_modules(worktime.__path__):\n"
         "    if m.name != '__main__':\n"
         "        importlib.import_module('worktime.' + m.name)")
UPDATE_LOCK_WAIT_S = 1.0  # another update holds the lock: skip this tick, the next one checks again
RUN_LOCK_WAIT_S = 300  # same lock as engine.run: no tick measures on a half-updated checkout


@dataclass
class UpdateResult:
    status: str  # updated | current | skipped | disabled | rolled_back | error
    detail: str = ""
    old: str = ""
    new: str = ""
    bad: bool = False  # the new commit failed the import check (also when the way back failed)


def state_path() -> Path:
    return cfg.state_dir() / "update.json"


def marker_path() -> Path:
    """Present while fast-forward + import check run; the GUI watcher waits (ui._watch_code)."""
    return cfg.state_dir() / "updating"


MARKER_STALE_S = 300


def updating(now: float | None = None) -> bool:
    try:
        return (now or time.time()) - marker_path().stat().st_mtime < MARKER_STALE_S
    except OSError:
        return False


def last() -> dict:
    try:
        d = json.loads(state_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _rev(repo: Path, ref: str) -> str:
    p = git(repo, "rev-parse", "--verify", "-q", ref, check=False)
    return p.stdout.strip() if p.returncode == 0 else ""


def _backup_ledger(now: float) -> None:
    led = cfg.data_dir() / "ledger.jsonl"
    if not led.is_file():
        return
    out = cfg.state_dir() / "backups"
    out.mkdir(parents=True, exist_ok=True)
    with file_lock(led.with_name(led.name + ".lock")):  # same lock as Ledger.append: no torn last line
        shutil.copy2(led, out / time.strftime("pre-update-ledger-%Y%m%d-%H%M%S.jsonl", time.localtime(now)))
    for old in sorted(out.glob("pre-update-ledger-*.jsonl"))[:-BACKUPS_KEPT]:
        old.unlink()


def smoke_ok(repo: Path) -> tuple[bool, str]:
    """The new code must at least import in a fresh interpreter (a broken import would stop every later tick,
    including the one that would fetch the fix)."""
    env = dict(os.environ, PYTHONPATH=str(repo))
    try:
        p = subprocess.run([sys.executable, "-c", SMOKE], cwd=str(repo), env=env, capture_output=True, text=True,
                           timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)[:200]
    return p.returncode == 0, (p.stderr or "").strip()[-200:]


def run(machine: cfg.Machine, repo: Path | None = None, now: float | None = None, smoke=smoke_ok) -> UpdateResult:
    """One check. Never raises; the result is written to state_dir/update.json."""
    if repo is None and "PYTEST_CURRENT_TEST" in os.environ:
        return UpdateResult("skipped", "testy: kod nie jest aktualizowany")
    repo = repo or cfg.REPO_ROOT
    now = now or time.time()
    prev = last()
    bad = [str(x) for x in prev.get("bad", []) if isinstance(x, str)][-20:]
    try:
        with file_lock(cfg.state_dir() / "update.lock", timeout=UPDATE_LOCK_WAIT_S):
            try:
                res = _check(machine, repo, now, set(bad), smoke)
            except (SyncError, OSError, subprocess.TimeoutExpired, LockTimeout) as exc:
                res = UpdateResult("error", str(exc)[:300])
    except LockTimeout:  # a parallel tick or `worktime update` is updating: it owns the marker and the result
        return UpdateResult("skipped", "inna aktualizacja w toku")
    if (res.status == "rolled_back" or res.bad) and res.new and res.new not in bad:
        bad.append(res.new)
    if res.status in ("error", "rolled_back") and prev.get("status") != res.status:
        from .notify import notify

        notify("Czas pracy: aktualizacja nie wyszła", res.detail[:200])
    try:
        atomic_write(state_path(), json.dumps({"at": now, "status": res.status, "detail": res.detail,
                                               "old": res.old, "new": res.new, "bad": bad},
                                              ensure_ascii=False) + "\n")
    except OSError:
        pass  # the doctor shows the stale file; an update problem must never fail the sync tick
    return res


def _reset_back(repo: Path, old: str) -> bool:
    """Tree was clean before the fast-forward: back to exactly the previous commit."""
    try:
        git(repo, "reset", "-q", "--keep", old)
        return True
    except (SyncError, OSError, subprocess.TimeoutExpired):
        return False


def _resume_interrupted(repo: Path, smoke) -> UpdateResult | None:
    """A process killed between fast-forward and import check leaves the marker: finish that check now."""
    try:
        old, new = marker_path().read_text(encoding="utf-8").split()
    except (OSError, ValueError):
        marker_path().unlink(missing_ok=True)
        return None
    keep = False
    try:
        if _rev(repo, "HEAD") != new:
            return None
        ok, why = smoke(repo)
        if ok:
            return None
        if not _reset_back(repo, old):
            keep = True  # HEAD is still the unchecked commit: the next tick retries the way back
            return UpdateResult("error", f"{new[:7]} nie importuje się, a powrót do {old[:7]} nie wyszedł; "
                                         "następna próba przy kolejnym liczeniu", old, new, bad=True)
        return UpdateResult("rolled_back", f"{new[:7]} nie importuje się (przerwana aktualizacja), wrócono do "
                                           f"{old[:7]}: {why}", old, new)
    finally:
        if not keep:
            marker_path().unlink(missing_ok=True)


def same_repo(a: str, b: str) -> bool:
    """Both URLs name the same repository: the same GitHub owner/repo, or the same host and path over the same
    transport. Only https, ssh and a local folder count: the team token never travels over http, git:// or ftp."""
    from .remote_check import github_repo, transport

    for url in (a, b):
        kind = transport(url)[0]
        if kind not in ("web", "ssh", "local") or (kind == "web" and not url.lower().startswith("https://")):
            return False
    ga, gb = github_repo(a), github_repo(b)
    if ga or gb:
        return ga == gb
    return transport(a)[0] == transport(b)[0] and norm_remote(a) == norm_remote(b)

def _check(machine: cfg.Machine, repo: Path, now: float, bad: set[str], smoke) -> UpdateResult:
    if not machine.auto_update:
        return UpdateResult("disabled", "wyłączone (machine.json auto_update = false)")
    if not (repo / ".git").exists():
        return UpdateResult("skipped", "kod nie jest repozytorium git")
    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if branch != "main":
        return UpdateResult("skipped", "gałąź kodu to nie main")  # no branch name: detail is pushed
    if git(repo, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        return UpdateResult("skipped", "lokalne zmiany w kodzie")
    if marker_path().exists():  # an interrupted update is resolved first, whatever the origin or policy is now
        resumed = _resume_interrupted(repo, smoke)
        if resumed is not None:
            return resumed
    origin = git(repo, "remote", "get-url", "origin", check=False).stdout.strip()
    if not origin:
        return UpdateResult("skipped", "repo kodu nie ma origin")
    from .remote_check import effective_url  # resolves insteadOf / ssh aliases like the push gate

    a, b = effective_url(origin), effective_url(machine.sync.remote) if machine.sync.remote else ""
    own = bool(b) and same_repo(a, b)
    if not own and not machine.auto_update_upstream:  # the default for a clone of the public upstream
        return UpdateResult("disabled", "kod z upstreamu: aktualizacja ręcznie (worktime update) albo "
                                        "\"auto_update\": true w machine.json")
    git(repo, "fetch", "-q", "origin", f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}",
        sync=machine.sync if own else None)  # the team's token never goes to an upstream that is not the team's
    old, new = _rev(repo, "HEAD"), _rev(repo, f"origin/{BRANCH}")
    if not new:
        return UpdateResult("skipped", f"brak gałęzi {BRANCH} na serwerze", old)
    if old == new:
        return UpdateResult("current", "", old, new)
    if new in bad:
        return UpdateResult("skipped", f"{new[:7]} nie przeszedł testu importu; czekam na nowszy", old, new)
    if git(repo, "merge-base", "--is-ancestor", "HEAD", f"origin/{BRANCH}", check=False).returncode != 0:
        return UpdateResult("skipped", f"kod jest przed {BRANCH} albo obok (bez fast-forward)", old, new)
    with file_lock(cfg.state_dir() / "run.lock", timeout=RUN_LOCK_WAIT_S):
        return _fast_forward(repo, old, new, now, smoke)


def _fast_forward(repo: Path, old: str, new: str, now: float, smoke) -> UpdateResult:
    """Caller holds update.lock and run.lock: one updater at a time, no measuring on a half-updated checkout."""
    _backup_ledger(now)
    marker_path().parent.mkdir(parents=True, exist_ok=True)
    marker_path().write_text(f"{old} {new}", encoding="utf-8")
    keep = False
    try:
        git(repo, "merge", "-q", "--ff-only", f"origin/{BRANCH}")
        ok, why = smoke(repo)
        if not ok:
            if not _reset_back(repo, old):
                keep = True
                return UpdateResult("error", f"{new[:7]} nie importuje się, a powrót do {old[:7]} nie wyszedł; "
                                             "następna próba przy kolejnym liczeniu", old, new, bad=True)
            return UpdateResult("rolled_back", f"{new[:7]} nie importuje się, wrócono do {old[:7]}: {why}", old, new)
    finally:
        if not keep:
            marker_path().unlink(missing_ok=True)
    from .notify import notify

    notify("Czas pracy zaktualizowany", f"{old[:7]} -> {new[:7]}")
    return UpdateResult("updated", "", old, new)
