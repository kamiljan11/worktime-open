"""Reader for `ci_cost` (ADR-0011): GitHub Actions jobs of the projects' repos and the account's billing usage.

The only module that calls the GitHub REST API for CI, and only from `worktime ci-sync` (never from a report or the GUI:
they read the local cache). Kept per job: id, start, end, billing SKU. No job names, logs, branches or commit messages.
Fails soft: a repo that cannot be read keeps its previous cache and gets a status line.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from . import ci_cost
from .ci_cost import CiResult, Job
from .fsutil import atomic_write, canonical
from .intervals import parse_ts
from .sources import SourceStatus

API = "https://api.github.com"
CACHE_VERSION = 1
TIMEOUT_S = 20
RUN_PAGE_CAP = 1000  # GitHub returns at most 1000 runs per filtered query: asked per week, warned when a week hits it
LOOKBACK_DAYS = 1  # runs are listed by creation day, jobs counted by end day: a run created the day before
#   `since` can still end on it (a run queued longer than this before `since` is the documented residual)
_REPO_RE = re.compile(r"^(?!\.{1,2}/)[a-z0-9_.-]+/(?!\.{1,2}$)[a-z0-9_.-]+$")  # no "." / ".." path segments
_NEXT_RE = re.compile(r'<([^>]+)>;\s*rel="next"')
TOKEN_ENVS = ("GITHUB_TOKEN", "GH_TOKEN")  # tried after machine.json › sync.secret_name

# (url) -> (HTTP status, body, Link header). Injected in tests; the real one is `github_http`.
Http = Callable[[str], tuple[int, bytes, str]]


def _d(x: object) -> dict:
    return x if isinstance(x, dict) else {}


class CiError(RuntimeError):
    """A request failed; the message is safe to show (no token, no response body)."""


class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    """urllib copies every header (Authorization too) to the redirect target: refuse any target off the API host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith(API + "/"):
            raise CiError("redirect off api.github.com refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def github_http(token: str) -> Http:
    opener = urllib.request.build_opener(_SameHostRedirect)

    def get(url: str) -> tuple[int, bytes, str]:
        if not url.startswith(API + "/"):
            raise CiError("unexpected URL")  # a Link header must never send the token elsewhere
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "worktime"}
        req = urllib.request.Request(url, headers=headers)
        try:
            with opener.open(req, timeout=TIMEOUT_S) as r:  # fixed https host, checked above and on redirects
                return r.status, r.read(), r.headers.get("Link") or ""
        except urllib.error.HTTPError as e:
            return e.code, b"", ""
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise CiError(f"network: {type(e).__name__}") from e

    return get


def _json(http: Http, url: str) -> tuple[int, object, str]:
    status, body, link = http(url)
    if status != 200:
        return status, None, ""
    try:
        return status, json.loads(body), link
    except ValueError as e:
        raise CiError("bad JSON from GitHub") from e


def _pages(http: Http, url: str, key: str) -> list[dict]:
    """Every item of a paginated list (`key` = the list field), following rel="next"."""
    out: list[dict] = []
    nxt: str | None = url
    while nxt:
        status, data, link = _json(http, nxt)
        if status != 200 or not isinstance(data, dict):
            raise CiError(f"HTTP {status}")
        out += [x for x in data.get(key) or [] if isinstance(x, dict)]
        m = _NEXT_RE.search(link)
        nxt = m.group(1) if m else None
    return out


def _job_row(j: dict) -> list | None:
    if j.get("status") != "completed" or not isinstance(j.get("id"), int):
        return None
    a, b = parse_ts(j.get("started_at")), parse_ts(j.get("completed_at"))
    if a is None or b is None:
        return None
    raw = j.get("labels")
    labels = [str(x) for x in raw] if isinstance(raw, list) else []
    group = j.get("runner_group_name") if isinstance(j.get("runner_group_name"), str) else None
    return [j["id"], a, b, ci_cost.sku_of(labels, group)]


def _weeks(since: date, today: date) -> list[str]:
    out, a = [], since
    while a <= today:
        b = min(a + timedelta(days=6), today)
        out.append(f"{a.isoformat()}..{b.isoformat()}")
        a = b + timedelta(days=1)
    return out


@dataclass
class RepoSync:
    entry: dict
    fetched_jobs: int
    capped: bool
    error: str = ""  # set when the sync stopped half-way: `entry` then holds what was read plus the older cache


def _covered(old: dict, since: date, today: date) -> list[str]:
    """[from, to] (ISO dates) fully read after a successful sync of `since..today`: joined with the old range when
    the two touch, else only the new one (a hole between them is never claimed as covered)."""
    rng = old.get("covered")
    new = [since.isoformat(), today.isoformat()]
    if isinstance(rng, list) and len(rng) == 2 and all(isinstance(x, str) for x in rng):
        touches_end = since <= date.fromisoformat(rng[1]) + timedelta(days=1)
        touches_start = today >= date.fromisoformat(rng[0]) - timedelta(days=1)
        if touches_end and touches_start:
            return [min(rng[0], new[0]), max(rng[1], new[1])]
    return new


def sync_repo(http: Http, repo: str, since: date, today: date, old: dict) -> RepoSync:
    """Runs created since `since`; jobs re-read only for a run that is new or changed (re-run = new attempt).
    Cached runs older than `since` stay (a later --since never deletes history). A failure half-way keeps what was
    read so far on top of the older cache, so a long cold sync makes progress across attempts."""
    status, meta, _ = _json(http, f"{API}/repos/{repo}")
    if status != 200 or not isinstance(meta, dict):
        raise CiError(f"HTTP {status} for the repository")
    old_runs = _d(old.get("runs"))
    runs: dict[str, dict] = dict(old_runs)  # never drop a cached run: a later --since must not delete history
    fetched, capped, open_from = 0, False, None
    private = bool(meta.get("private", True))
    try:
        listed_from = since - timedelta(days=LOOKBACK_DAYS)
        fetched, capped, open_from = _sync_weeks(http, repo, listed_from, today, old_runs, runs)
    except CiError as e:  # partial: runs kept, coverage NOT extended (unread days stay a gap, never a 0)
        return RepoSync(_kept(private, old_runs | runs, old), fetched, capped, str(e))
    if capped:  # a week hit the API's 1000-run limit: runs past it were never listed, so nothing new is claimed read
        return RepoSync(_kept(private, old_runs | runs, old), fetched, capped,
                        f"tydzień z >= {RUN_PAGE_CAP} runów (limit API), zakres nie rozszerzony")
    hi = today if open_from is None else min(today, open_from - timedelta(days=1))
    if hi < since:  # every new day still has a run in progress
        return RepoSync(_kept(private, runs, old), fetched, capped)
    return RepoSync({"private": private, "runs": runs, "covered": _covered(old, since, hi)}, fetched, capped)


def _kept(private: bool, runs: dict, old: dict) -> dict:
    """Cache entry whose read range stays the old one (or none)."""
    entry: dict = {"private": private, "runs": runs}
    if isinstance(old.get("covered"), list):
        entry["covered"] = old["covered"]
    return entry


def _sync_weeks(http: Http, repo: str, since: date, today: date, old_runs: dict,
                runs: dict) -> tuple[int, bool, date | None]:
    """Fills `runs` in place (so a failure keeps the part already read); (jobs fetched now, a week hit the cap,
    UTC start day of the earliest run still in progress: days from it on are not fully read yet)."""
    fetched, capped, open_from = 0, False, None
    for week in _weeks(since, today):
        items = _pages(http, f"{API}/repos/{repo}/actions/runs?created={week}&per_page=100", "workflow_runs")
        capped = capped or len(items) >= RUN_PAGE_CAP
        for r in items:
            rid = r.get("id")
            if not isinstance(rid, int):
                continue
            hit = old_runs.get(str(rid))
            if r.get("status") != "completed":  # read again next time; an older cached attempt stays meanwhile
                if isinstance(hit, dict):
                    runs[str(rid)] = hit
                day = _day(r.get("run_started_at") or r.get("created_at")) or today
                open_from = day if open_from is None else min(open_from, day)
                continue
            sig = f"{r.get('updated_at')}|{r.get('run_attempt')}"
            if isinstance(hit, dict) and hit.get("sig") == sig:
                runs[str(rid)] = hit
                continue
            jobs = _pages(http, f"{API}/repos/{repo}/actions/runs/{rid}/jobs?filter=all&per_page=100", "jobs")
            runs[str(rid)] = {"sig": sig, "jobs": [row for j in jobs if (row := _job_row(j))]}
            fetched += 1
    return fetched, capped, open_from


def _day(v: object) -> date | None:
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).astimezone(UTC).date()
    except ValueError:
        return None


def _months(since: date, today: date) -> list[tuple[int, int]]:
    out, y, m = [], since.year, since.month
    while (y, m) <= (today.year, today.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _billing_month(http: Http, owner: str, y: int, m: int) -> dict | None:
    """Actions usage of one month as GitHub reports it, per repo and for the account; None = not readable."""
    for base in (f"{API}/users/{owner}", f"{API}/organizations/{owner}"):
        status, data, _ = _json(http, f"{base}/settings/billing/usage?year={y}&month={m}")
        if status == 200 and isinstance(data, dict):
            break
    else:
        return None
    acc = {"minutes": 0.0, "gross": 0.0, "discount": 0.0, "net": 0.0}
    repos: dict[str, dict] = {}
    for it in data.get("usageItems") or []:
        if not isinstance(it, dict) or str(it.get("product", "")).lower() != "actions":
            continue
        r = repos.setdefault(str(it.get("repositoryName") or "?").lower(), dict.fromkeys(acc, 0.0))
        try:
            mins = float(it.get("quantity") or 0) if str(it.get("unitType", "")).lower() == "minutes" else 0.0
            amounts = {k: float(it.get(f) or 0) for k, f in
                       (("gross", "grossAmount"), ("discount", "discountAmount"), ("net", "netAmount"))}
        except (TypeError, ValueError) as e:
            raise CiError(f"billing {y:04d}-{m:02d}: not a number ({type(e).__name__})") from e
        for row in (acc, r):
            row["minutes"] += mins
            for k, v in amounts.items():
                row[k] += v
    return {"account": acc, "repos": repos}


def sync_billing(http: Http, owners: list[str], since: date, today: date, old: dict) -> tuple[dict, list[str]]:
    """{owner: {"YYYY-MM": month}}; a month fetched after it ended (`final`) is not asked again; one fetched while
    it was running is asked again on the next sync, so the cache never freezes a partial month."""
    out: dict[str, dict] = {}
    missing: list[str] = []
    for owner in owners:
        prev = _d(old.get(owner))
        months: dict[str, dict] = {}
        for y, m in _months(since, today):
            key = f"{y:04d}-{m:02d}"
            if _d(prev.get(key)).get("final"):
                months[key] = prev[key]
                continue
            got = _billing_month(http, owner, y, m)
            if got is None:
                missing.append(owner)
                break
            # final from the 2nd day of the next month on (GitHub may still add the last day's usage on the 1st)
            got["final"] = today >= (date(y + 1, 1, 2) if m == 12 else date(y, m + 1, 2))
            got["fetched"] = today.isoformat()
            months[key] = got
        out[owner] = prev | months  # a failed month never drops months cached before
    return out, sorted(set(missing))


def cache_path() -> Path:
    from .config import data_dir

    return data_dir() / "ci-cache.json"


def load_cache(path: Path | None = None) -> dict:
    try:
        data = json.loads((path or cache_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("v") == CACHE_VERSION else {}


def token_from_env(secret_name: str) -> str | None:
    for name in (secret_name, *TOKEN_ENVS):
        if name and os.environ.get(name):
            return os.environ[name]
    return None


def run_sync(repos: list[str], since: date, http: Http, path: Path | None = None,
             now: float | None = None) -> list[SourceStatus]:
    """Fill the cache for `repos` (owner/name). Repos not asked this time keep their cached runs."""
    path = path or cache_path()
    now = now if now is not None else datetime.now(UTC).timestamp()
    today = datetime.fromtimestamp(now, UTC).date()
    cache = load_cache(path)
    old_repos = _d(cache.get("repos"))
    new_repos: dict[str, dict] = dict(old_repos)
    statuses: list[SourceStatus] = []
    for repo in repos:
        if not _REPO_RE.match(repo):
            statuses.append(SourceStatus(f"CI: {repo[:60]}", "error", "zła nazwa repozytorium"))
            continue
        try:
            res = sync_repo(http, repo, since, today, _d(old_repos.get(repo)))
        except CiError as e:
            statuses.append(SourceStatus(f"CI: {repo}", "error", f"{e} (zostaje poprzedni stan)"))
            continue
        new_repos[repo] = res.entry
        n = sum(len(r["jobs"]) for r in res.entry["runs"].values())
        detail = f"{len(res.entry['runs'])} runów, {n} jobów, {res.fetched_jobs} pobranych teraz"
        if res.error:
            detail = f"{res.error}: przerwane, zapisano częściowo ({detail}); uruchom ponownie"
        statuses.append(SourceStatus(f"CI: {repo}", "error" if res.error else "ok", detail, n))
        _write(path, now, new_repos, _d(cache.get("billing")))  # progress survives a kill
    owners = sorted({r.split("/")[0] for r in repos if _REPO_RE.match(r)})
    try:
        billing, missing = sync_billing(http, owners, since, today, _d(cache.get("billing")))
        statuses.append(SourceStatus("CI: billing GitHub", "unavailable" if missing else "ok",
                                     f"brak dostępu dla: {', '.join(missing)}" if missing else ", ".join(owners)))
    except CiError as e:
        billing = _d(cache.get("billing"))
        statuses.append(SourceStatus("CI: billing GitHub", "error", str(e)))
    _write(path, now, new_repos, billing)
    return statuses


def _write(path: Path, now: float, repos: dict, billing: dict) -> None:
    atomic_write(path, canonical({"v": CACHE_VERSION, "synced_at": now, "repos": repos, "billing": billing}))


def coverage(cache: dict) -> dict[str, tuple[str, str]]:
    """owner/name -> (from, to) ISO dates fully read for that repo; a repo without a full sync is absent."""
    out: dict[str, tuple[str, str]] = {}
    for repo, e in _d(cache.get("repos")).items():
        rng = _d(e).get("covered")
        if isinstance(rng, list) and len(rng) == 2 and all(isinstance(x, str) for x in rng):
            out[str(repo)] = (rng[0], rng[1])
    return out


def jobs_of(cache: dict) -> list[Job]:
    return read_jobs(cache)[0]


def read_jobs(cache: dict) -> tuple[list[Job], int]:
    """(jobs, rows that could not be read): a skipped row is counted in the status, never dropped silently."""
    out: list[Job] = []
    bad = 0
    for repo, e in _d(cache.get("repos")).items():
        private = bool(_d(e).get("private", True))
        for run in _d(_d(e).get("runs")).values():
            rows = _d(run).get("jobs")
            for row in rows if isinstance(rows, list) else []:
                try:
                    out.append(Job(str(repo), int(row[0]), float(row[1]), float(row[2]), str(row[3]), private))
                except (TypeError, ValueError, IndexError):
                    bad += 1
    return out, bad


def ci_cost_for(snap, path: Path | None = None) -> tuple[CiResult | None, list[SourceStatus]]:
    """CI cost of an engine Snapshot from the local cache only (no network). None + a status when there is no cache
    or the price file is broken: never a made-up $0."""
    from .config import ConfigError

    name = "koszt CI: GitHub Actions"
    try:
        pricing = ci_cost.load_pricing()
    except ConfigError as e:
        return None, [SourceStatus(name, "error", str(e)[:200])]
    cache = load_cache(path)
    if not cache:
        return None, [SourceStatus(name, "unavailable", "brak danych: uruchom `worktime ci-sync`")]
    jobs, bad = read_jobs(cache)
    synced = cache.get("synced_at") if isinstance(cache.get("synced_at"), int | float) else None
    res = ci_cost.attribute(jobs, snap.projects, pricing, snap.until or snap.generated_at,
                            _d(cache.get("billing")), synced, coverage(cache))
    when = datetime.fromtimestamp(synced, UTC).strftime("%Y-%m-%d %H:%M UTC") if synced else "?"
    detail = f"{len(jobs)} jobów, stan na {when}"
    if bad:
        detail += f", {bad} nieczytelnych wierszy pominięto (zaniżone)"
    return res, [SourceStatus(name, "ok", detail, len(jobs))]
