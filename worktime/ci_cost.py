"""GitHub Actions minutes and their list price per project, day and current week (ADR-0011).

Pure: prices come in as data (`ci-pricing.json`), jobs from `ci_sources` (a local cache filled by `worktime ci-sync`),
repo -> project from `projects/<key>.json › repos`. A comparison with the plan, like ADR-0010: what GitHub actually
charged comes only from its billing API (shown apart, as reported), never from this arithmetic.
"""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path

from .config import REPO_ROOT, ConfigError, Project

SELF_HOSTED = "self_hosted"  # free in every repository (GitHub Docs, read 2026-11-28)
UNPRICED = "unpriced"  # larger runners and unknown labels: counted, never priced by guess
HOSTED_GROUP = "GitHub Actions"  # runner_group_name of standard GitHub-hosted runners


@dataclass(frozen=True)
class Job:
    repo: str  # owner/name, lower case
    job_id: int
    started: float
    completed: float
    sku: str
    private: bool = True


@dataclass(frozen=True)
class CiPricing:
    skus: dict[str, float]  # USD per minute
    included_usd: dict[str, float]  # plan -> included compute per month
    source: str
    as_of: str


def pricing_path() -> Path:
    return REPO_ROOT / "ci-pricing.json"


def _price(v: object, where: str) -> float:
    if isinstance(v, bool) or not isinstance(v, int | float) or v < 0:
        raise ConfigError(f"ci-pricing.json: {where} must be a number >= 0, not {v!r}")
    return float(v)


def pricing_from_dict(d: dict) -> CiPricing:
    """Strict: a typo in a price must fail loudly, not price everything at 0."""
    if not isinstance(d, dict) or d.get("schema_version") != 1:
        raise ConfigError("ci-pricing.json: schema_version 1 expected")
    skus, inc = d.get("skus"), d.get("included_usd_per_month", {})
    if not isinstance(skus, dict) or not skus or not isinstance(inc, dict):
        raise ConfigError("ci-pricing.json: skus must be a non-empty object, included_usd_per_month an object")
    return CiPricing({str(k): _price(v, f"skus.{k}") for k, v in skus.items()},
                     {str(k): _price(v, f"included_usd_per_month.{k}") for k, v in inc.items()},
                     str(d.get("source") or "")[:400], str(d.get("as_of") or "")[:20])


def load_pricing(path: Path | None = None) -> CiPricing:
    path = path or pricing_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigError(f"ci-pricing.json: cannot read ({type(e).__name__})") from e
    return pricing_from_dict(data)


_STANDARD = (  # labels of standard GitHub-hosted runners -> SKU; larger runners have their own names and stay unpriced
    (re.compile(r"^ubuntu-slim$"), "actions_linux_slim"),
    (re.compile(r"^ubuntu-(latest|\d\d\.\d\d)-arm$"), "actions_linux_arm"),
    (re.compile(r"^ubuntu-(latest|\d\d\.\d\d)$"), "actions_linux"),
    (re.compile(r"^windows-(11|latest|\d{4})-arm$"), "actions_windows_arm"),
    (re.compile(r"^windows-(latest|\d{4})$"), "actions_windows"),
    (re.compile(r"^macos-(latest|\d+)(-intel)?$"), "actions_macos"),
)


def sku_of(labels: list[str], runner_group: str | None) -> str:
    """Billing SKU of one job from its `runs-on` labels. Standard hosted labels only; anything else is not guessed
    (a runner group alone does not prove self-hosted: larger runners live in groups too)."""
    low = [str(x).lower() for x in labels]
    if "self-hosted" in low:
        return SELF_HOSTED
    if len(low) != 1 or runner_group not in (None, HOSTED_GROUP):
        return UNPRICED
    return next((sku for rx, sku in _STANDARD if rx.match(low[0])), UNPRICED)


def job_minutes(j: Job) -> int:
    """GitHub rounds each job up to a whole minute; a job that never ran (skipped) is 0."""
    return max(0, math.ceil((j.completed - j.started) / 60)) if j.completed > j.started else 0


def job_usd(pricing: CiPricing, j: Job) -> float | None:
    """List price of one job; 0 for public repos and self-hosted runners; None when the SKU has no price."""
    if not j.private or j.sku == SELF_HOSTED:
        return 0.0
    rate = pricing.skus.get(j.sku)
    return None if rate is None else job_minutes(j) * rate


@dataclass
class CiDay:
    minutes: float = 0.0
    usd: float = 0.0
    unpriced_minutes: float = 0.0
    by_sku: dict[str, float] = field(default_factory=dict)


@dataclass
class CiProject:
    minutes: float = 0.0
    usd: float = 0.0  # every job in the cache (since the first synced day)
    billed_minutes: float = 0.0
    billed_usd: float = 0.0  # since the project's billing start
    week_minutes: float = 0.0
    week_usd: float = 0.0  # since Monday 00:00 in the project's time zone
    unpriced_minutes: float = 0.0
    by_sku: dict[str, float] = field(default_factory=dict)
    repos: dict[str, float] = field(default_factory=dict)  # repo -> minutes
    public_repos: list[str] = field(default_factory=list)


@dataclass
class CiResult:
    days: dict[tuple[str, str], CiDay]  # (project, local date)
    projects: dict[str, CiProject]
    pricing: CiPricing
    billing: dict  # ci_sources billing snapshot, as reported by GitHub (may be empty)
    synced_at: float | None = None
    covered: dict[str, tuple[str, str]] = field(default_factory=dict)  # project -> days read for EVERY repo of it

    @property
    def since(self) -> str:
        return min((a for a, _ in self.covered.values()), default="")

    def has_data(self, project: str, day: str) -> bool:
        """True when a 0 for this project and day is a measured 0: every repo of the project was fully read for that
        day. A repo never synced, a failed sync or a day outside the read range is a gap (empty cell), never a 0."""
        rng = self.covered.get(project)
        return rng is not None and rng[0] <= day <= rng[1]


def repo_of(fragment: str) -> str | None:
    """`github.com/owner/name` (any case, optional scheme, .git) -> `owner/name`; other hosts -> None."""
    s = fragment.strip().lower().removesuffix("/").removesuffix(".git")
    for pre in ("https://", "http://", "ssh://git@", "git@"):
        s = s.removeprefix(pre)
    s = s.replace("github.com:", "github.com/", 1)
    parts = s.split("/")
    if len(parts) != 3 or parts[0] != "github.com" or not all(x not in ("", ".", "..") for x in parts[1:]):
        return None
    return f"{parts[1]}/{parts[2]}"


def repo_projects(projects: dict[str, Project]) -> dict[str, list[str]]:
    """owner/name -> project keys that list it (several projects sharing a repo split its minutes evenly)."""
    out: dict[str, list[str]] = defaultdict(list)
    for key, p in sorted(projects.items()):
        for frag in p.repos:
            r = repo_of(frag)
            if r and key not in out[r]:
                out[r].append(key)
    return dict(out)


def week_start(p: Project, now: float) -> float:
    t = datetime.fromtimestamp(now, UTC).astimezone(p.tz)
    return (t.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=t.weekday())).timestamp()


def _billed(p: Project, ts: float) -> bool:
    return ts >= p.start.timestamp() and (p.end is None or ts < p.end.timestamp())


def _add(pc: CiProject, day: CiDay, j: Job, mins: float, amount: float | None, billed: bool, week: bool) -> None:
    day.minutes += mins
    pc.minutes += mins
    day.by_sku[j.sku] = day.by_sku.get(j.sku, 0) + mins
    pc.by_sku[j.sku] = pc.by_sku.get(j.sku, 0) + mins
    pc.repos[j.repo] = pc.repos.get(j.repo, 0) + mins
    if not j.private and j.repo not in pc.public_repos:
        pc.public_repos.append(j.repo)
    if amount is None:
        day.unpriced_minutes += mins
        pc.unpriced_minutes += mins
        amount = 0.0
    day.usd += amount
    pc.usd += amount
    if billed:
        pc.billed_minutes += mins
        pc.billed_usd += amount
    if week:
        pc.week_minutes += mins
        pc.week_usd += amount


def attribute(jobs: list[Job], projects: dict[str, Project], pricing: CiPricing, now: float,
              billing: dict | None = None, synced_at: float | None = None,
              repo_coverage: dict[str, tuple[str, str]] | None = None) -> CiResult:
    """Minutes and list USD per (project, local date of the job's end). A job of a repo shared by n projects counts
    1/n for each, so the sum over projects equals the repo's total (minutes may then be fractional; shown rounded)."""
    owners = repo_projects(projects)
    days: dict[tuple[str, str], CiDay] = defaultdict(CiDay)
    totals = {k: CiProject() for k in projects}
    weeks = {k: week_start(p, now) for k, p in projects.items()}
    for j in jobs:
        keys = owners.get(j.repo, [])
        if not keys or j.completed > now:
            continue
        mins, amount = job_minutes(j), job_usd(pricing, j)
        n = len(keys)
        for key in keys:
            p = projects[key]
            d = datetime.fromtimestamp(j.completed, UTC).astimezone(p.tz).date().isoformat()
            _add(totals[key], days[(key, d)], j, mins / n, None if amount is None else amount / n,
                 _billed(p, j.completed), j.completed >= weeks[key])
    cov = project_coverage(projects, repo_coverage or {})
    return CiResult(dict(days), totals, pricing, billing or {}, synced_at, cov)


def project_coverage(projects: dict[str, Project], repo_cov: dict[str, tuple[str, str]]) -> dict[str, tuple[str, str]]:
    """Days for which every GitHub repo of the project was read: the intersection of the repos' ranges."""
    out: dict[str, tuple[str, str]] = {}
    for key, p in projects.items():
        repos = [r for r in (repo_of(x) for x in p.repos) if r]
        if not repos or any(r not in repo_cov for r in repos):
            continue
        lo, hi = max(repo_cov[r][0] for r in repos), min(repo_cov[r][1] for r in repos)
        local = _local_days(lo, hi, p.tz) if lo <= hi else None
        if local:
            out[key] = local
    return out


def _local_days(lo: str, hi: str, tz: tzinfo) -> tuple[str, str] | None:
    """Read range in UTC days -> the project's local days that lie wholly inside it (a local day straddling the
    UTC edge is partly unread, so it is a gap, not a measured value)."""
    start = datetime.fromisoformat(lo).replace(tzinfo=UTC)
    end = datetime.fromisoformat(hi).replace(tzinfo=UTC) + timedelta(days=1)
    first = start.astimezone(tz)
    d0 = first.date() if (first.hour, first.minute, first.second) == (0, 0, 0) else first.date() + timedelta(days=1)
    d1 = end.astimezone(tz).date() - timedelta(days=1)
    return (d0.isoformat(), d1.isoformat()) if d0 <= d1 else None


def fmt_usd(amount: float) -> str:
    return f"${amount:,.2f}"


def fmt_min(m: float) -> str:
    return f"{m:,.0f}".replace(",", " ")
