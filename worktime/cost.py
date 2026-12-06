"""What the agents' work would cost at API list prices, per project and day, and as a share of the weekly limit.

A comparison, not a bill (ADR-0010): the agents run on the subscription. Pure: prices come in as data
(`pricing.json`), usage from `usage_sources`, attribution from the same spans that decide time (`attribution`), so a
message's cost lands on the project whose time contains it. Only `certain` spans count; `probable` cost is shown
apart, never added, exactly like probable time.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .attribution import INTERNAL, Span, project_of_target
from .config import REPO_ROOT, ConfigError, Project
from .measure import BEFORE, BILLED, period_windows

MTOK = 1_000_000
PRICE_FIELDS = ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h")
_DATED = re.compile(r"-\d{8}$")  # claude-haiku-4-5-20251001 = claude-haiku-4-5


@dataclass(frozen=True)
class Usage:
    msg_id: str
    session: str  # sources.Session.key of the transcript file
    ts: float
    model: str
    input: int
    output: int
    cache_read: int
    cache_write_5m: int
    cache_write_1h: int
    speed: str = "standard"


@dataclass(frozen=True)
class Price:  # USD per million tokens
    input: float
    output: float
    cache_read: float
    cache_write_5m: float
    cache_write_1h: float


@dataclass(frozen=True)
class Pricing:
    models: dict[str, Price]
    source: str
    as_of: str
    usd_per_weekly_pct: float
    limit_source: str
    reset_weekday: int = 4  # Monday = 0; the weekly limit resets on Friday 03:00 UTC
    reset_hour_utc: int = 3


def pricing_path() -> Path:
    return REPO_ROOT / "pricing.json"


def _num(d: dict, k: str, where: str) -> float:
    v = d.get(k)
    if isinstance(v, bool) or not isinstance(v, int | float) or v < 0:
        raise ConfigError(f"pricing.json: {where}.{k} must be a number >= 0, not {v!r}")
    return float(v)


def pricing_from_dict(d: dict) -> Pricing:
    """Strict: a typo in a price must fail loudly, not price everything at 0."""
    if not isinstance(d, dict) or d.get("schema_version") != 1:
        raise ConfigError("pricing.json: schema_version 1 expected")
    models = d.get("models")
    if not isinstance(models, dict) or not models:
        raise ConfigError("pricing.json: models must be a non-empty object")
    out: dict[str, Price] = {}
    for name, p in models.items():
        if not isinstance(p, dict) or set(p) != set(PRICE_FIELDS):
            raise ConfigError(f"pricing.json: models.{name} needs exactly {', '.join(PRICE_FIELDS)}")
        out[name] = Price(*(_num(p, f, f"models.{name}") for f in PRICE_FIELDS))
    lim = d.get("weekly_limit")
    if not isinstance(lim, dict):
        raise ConfigError("pricing.json: weekly_limit must be an object")
    per_pct = _num(lim, "usd_per_weekly_pct", "weekly_limit")
    if per_pct <= 0:
        raise ConfigError("pricing.json: weekly_limit.usd_per_weekly_pct must be > 0")
    wd, hr = lim.get("reset_weekday", 4), lim.get("reset_hour_utc", 3)
    if not (isinstance(wd, int) and 0 <= wd <= 6 and isinstance(hr, int) and 0 <= hr <= 23):
        raise ConfigError("pricing.json: weekly_limit.reset_weekday 0-6 and reset_hour_utc 0-23 expected")
    return Pricing(out, str(d.get("source") or "")[:300], str(d.get("as_of") or "")[:20], per_pct,
                   str(lim.get("source") or "")[:300], wd, hr)


def load_pricing(path: Path | None = None) -> Pricing:
    path = path or pricing_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigError(f"pricing.json: cannot read ({type(e).__name__})") from e
    return pricing_from_dict(data)


def price_of(pricing: Pricing, model: str) -> Price | None:
    """Exact model id, or the same id with a date suffix. (Fast mode is refused in `priced`, not here.)"""
    return pricing.models.get(model) or pricing.models.get(_DATED.sub("", model))


def usd(price: Price, u: Usage) -> float:
    return (u.input * price.input + u.output * price.output + u.cache_read * price.cache_read
            + u.cache_write_5m * price.cache_write_5m + u.cache_write_1h * price.cache_write_1h) / MTOK


def priced(pricing: Pricing, u: Usage) -> float | None:
    """USD of one message, or None when it cannot be priced honestly (unknown model, `<synthetic>`, fast mode)."""
    p = price_of(pricing, u.model)
    if p is None or u.speed not in ("standard", ""):
        return None
    return usd(p, u)


def weekly_pct(pricing: Pricing, amount: float) -> float:
    """Estimated percent of the weekly subscription limit (one measured conversion factor, not a quota API)."""
    return amount / pricing.usd_per_weekly_pct


def week_start(pricing: Pricing, now: float) -> float:
    """Start of the current limit week: the last reset weekday/hour (UTC) at or before `now`."""
    t = datetime.fromtimestamp(now, UTC)
    s = t.replace(hour=pricing.reset_hour_utc, minute=0, second=0, microsecond=0)
    s -= timedelta(days=(t.weekday() - pricing.reset_weekday) % 7)
    if s > t:
        s -= timedelta(days=7)
    return s.timestamp()


@dataclass
class DayCost:
    usd: float = 0.0
    probable_usd: float = 0.0
    messages: int = 0
    unpriced: int = 0


@dataclass
class ProjectCost:
    usd: float = 0.0  # certain, all periods
    billed_usd: float = 0.0  # certain, billed period only
    probable_usd: float = 0.0
    week_usd: float = 0.0  # certain, since week_start
    messages: int = 0
    unpriced: int = 0
    unpriced_models: dict[str, int] = field(default_factory=dict)


@dataclass
class CostResult:
    days: dict[tuple[str, str, str], DayCost]  # (project, period, local date)
    projects: dict[str, ProjectCost]
    week_start: float
    pricing: Pricing


def _period(p: Project, target: str, ts: float, windows: dict[str, list]) -> str | None:
    """The period whose window holds `ts`, by the same rule as time (measure._measure_period): a `key~per` target counts
    only inside that period's window; a plain `key` target in the billed window, else a prior period, else 'before'.
    None = outside every window (time does not count it either: before the lookback, after the end)."""

    def inside(per: str) -> bool:
        return any(a <= ts < b for a, b in windows.get(per, []))

    _, _, per = target.partition("~")
    if per:
        return per if inside(per) else None
    for cand in (BILLED, *(x.key for x in p.prior_periods), BEFORE):
        if inside(cand):
            return cand
    return None


def _targets(spans: list[Span], ts: float, projects: dict[str, Project]) -> tuple[str, list[str]]:
    """('certain' | 'probable' | '', targets) of the spans of one file that contain `ts`. Internal work wins nothing:
    a message inside tracker work is never a client's cost."""
    hit = [s for s in spans if s.lo <= ts <= s.hi]
    if any(s.confidence == "internal" or s.target == INTERNAL for s in hit):
        return "", []
    for conf in ("certain", "probable"):
        ts_ = sorted({s.target for s in hit if s.confidence == conf and project_of_target(s.target) in projects})
        if ts_:
            return conf, ts_
    return "", []


def _add(day: DayCost, pc: ProjectCost, u: Usage, conf: str, amount: float | None, share: float, period: str,
         this_week: bool) -> None:
    if conf == "probable":
        day.probable_usd += share
        pc.probable_usd += share
        return
    day.messages += 1
    pc.messages += 1
    if amount is None:
        day.unpriced += 1
        pc.unpriced += 1
        name = u.model if u.speed in ("standard", "") else f"{u.model} ({u.speed})"
        pc.unpriced_models[name] = pc.unpriced_models.get(name, 0) + 1
        return
    day.usd += share
    pc.usd += share
    if period == BILLED:
        pc.billed_usd += share
    if this_week:
        pc.week_usd += share


def attribute(usages: list[Usage], spans: list[Span], projects: dict[str, Project], pricing: Pricing,
              now: float) -> CostResult:
    """Cost per (project, period, day). A message covered by several projects' certain spans is split evenly, so
    one message is never counted twice (time may overlap between projects; money must not).

    `usages` may hold several copies of one message id (a resumed session copies earlier messages into its own
    file). Each id counts once: on the first copy (input order) that certain spans place, else the first that
    probable spans place, else nowhere. The answer does not depend on file mtimes."""
    by_session: dict[str, list[Span]] = defaultdict(list)
    for s in spans:
        by_session[s.session].append(s)
    windows = {k: period_windows(p, p.rules, now) for k, p in projects.items()}
    wk = week_start(pricing, now)
    days: dict[tuple[str, str, str], DayCost] = defaultdict(DayCost)
    totals: dict[str, ProjectCost] = {k: ProjectCost() for k in projects}
    copies: dict[str, list[Usage]] = defaultdict(list)
    for u in usages:
        copies[u.msg_id].append(u)

    def place(u: Usage) -> tuple[str, list[tuple[str, str]]]:
        conf, targets = _targets(by_session.get(u.session, []), u.ts, projects)
        return conf, [(project_of_target(t), per) for t in targets
                      if (per := _period(projects[project_of_target(t)], t, u.ts, windows[project_of_target(t)]))]

    for group in copies.values():
        found = [(u, *place(u)) for u in group]
        chosen = next((f for f in found if f[1] == "certain" and f[2]), None) \
            or next((f for f in found if f[2]), None)
        if chosen is None:
            continue
        u, conf, placed = chosen
        amount = priced(pricing, u)
        share = (amount or 0.0) / len(placed)  # split only between the projects that count it: no money lost
        for key, period in placed:
            p = projects[key]
            day = days[(key, period, datetime.fromtimestamp(u.ts, UTC).astimezone(p.tz).date().isoformat())]
            _add(day, totals[key], u, conf, amount, share, period, u.ts >= wk)
    return CostResult(dict(days), totals, wk, pricing)


def fmt_usd(amount: float) -> str:
    return f"${amount:,.2f}"


def pct_label(pricing: Pricing, amount: float) -> str:
    return f"~{weekly_pct(pricing, amount):.1f}% tyg. limitu (szac.)"
