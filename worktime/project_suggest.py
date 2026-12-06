"""New company: a mapping proposal from local data and a preview of the hours it would catch (ADR-0009).

Free to use: local files only, no network, no model. The person edits the proposal and accepts it; nothing is saved
here (`shared_projects.queue` saves).
"""

from __future__ import annotations

import re
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import config as cfg
from .shared_projects import slug

PREVIEW_DAYS = 7
MIN_WORD = 5
# words in company names that would match unrelated folders and text (keywords stay probable evidence anyway)
STOP = {"firma", "grupa", "group", "polska", "poland", "company", "spolka", "studio", "serwis", "service",
        "services", "solutions", "systems", "system", "consulting", "sklep", "biuro", "centrum", "nowa", "nowy"}


def _words(name: str) -> list[str]:
    return [w for w in slug(name).split("-") if len(w) >= MIN_WORD and not w.isdigit() and w not in STOP]


def _tokens(name: str) -> set[str]:
    key = slug(name)
    return ({key, key.replace("-", "")} if key else set()) | set(_words(name))


def find_repos(name: str, roots: list[Path], taken: set[str]) -> list[dict]:
    """Git checkouts whose folder name or origin remote contains a token of the company name."""
    from .setup import _remote_url, _walk

    toks = _tokens(name)
    out: list[dict] = []
    seen: set[Path] = set()
    if not toks:
        return out
    for root in roots:
        for d in _walk(root):
            if d in seen or not (d / ".git").exists():
                continue
            seen.add(d)
            low = d.name.lower()
            url = _remote_url(d)
            flat_low, flat_url = re.sub(r"[^a-z0-9]", "", low), re.sub(r"[^a-z0-9/.]", "", url)
            if low in taken or not any(t in flat_low or t in flat_url for t in toks):
                continue
            out.append({"path": str(d), "name": d.name, "remote": url})
    return out


def suggest(name: str, existing: dict[str, cfg.Project], roots: list[Path] | None = None,
            today: datetime | None = None) -> dict:
    """Editable proposal: key, keywords, repo folders and remotes, empty domains (the person knows them)."""
    from .setup import default_scan_roots

    name = " ".join(name.split())[:80]
    key = slug(name)
    taken = {n.lower() for p in existing.values() for n in p.path_names}
    repos = find_repos(name, roots if roots is not None else default_scan_roots(), taken)
    keywords = list(dict.fromkeys([key, key.replace("-", ""), *_words(name)]))
    today = today or datetime.now(UTC)
    return {
        "candidate": {"key": key, "client": name, "label": name, "start": today.strftime("%Y-%m-%dT00:00:00Z"),
                      "keywords": keywords, "path_names": list(dict.fromkeys(r["name"] for r in repos)),
                      "repos": sorted({r["remote"] for r in repos if r["remote"]}), "domains": []},
        "found": repos,
        "key_taken": key in existing,
    }


def preview(raw: dict, existing: dict[str, cfg.Project], now: float | None = None,
            days: int = PREVIEW_DAYS, run=None) -> dict:
    """Hours the candidate would have caught in the last `days` days (nothing frozen, nothing saved).
    A separate scan cache: the candidate changes the matcher, the real cache must stay valid."""
    from . import engine

    now = now or time.time()
    start = datetime.fromtimestamp(now, UTC) - timedelta(days=days)
    cand = cfg.project_from_dict(raw | {"start": start.strftime("%Y-%m-%dT00:00:00Z")}, "podgląd")
    # saved, it is the newest shared company: code and older shared companies outrank its folders
    cand = replace(cand, evidence_rank=1 + max((p.evidence_rank for p in existing.values()), default=0))
    if cand.key in existing:
        raise cfg.ConfigError(f"firma {cand.key!r} już istnieje")
    run = run or engine.run
    snap = run(projects=existing | {cand.key: cand}, now=now, freeze=False,
               cache_path=cfg.state_dir() / "preview-scan-cache.json")
    rows = [r for r in snap.rows if r.project == cand.key and r.period == "billed"]
    reasons: dict[str, int] = {}
    for r in rows:
        for k, v in r.reasons.items():
            reasons[k] = reasons.get(k, 0) + v
    return {"key": cand.key, "days": days,
            "certain_human_s": sum(r.human_s for r in rows), "certain_agent_s": sum(r.agent_s for r in rows),
            "probable_human_s": sum(r.probable_human_s for r in rows),
            "probable_agent_s": sum(r.probable_agent_s for r in rows),
            "per_day": [{"date": r.date, "human_s": r.human_s, "agent_s": r.agent_s,
                         "probable_human_s": r.probable_human_s} for r in sorted(rows, key=lambda r: r.date)],
            "reasons": reasons}
