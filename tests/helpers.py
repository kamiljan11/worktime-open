"""Run the engine on an `env` fixture and read totals quickly."""

from __future__ import annotations

from collections import defaultdict

from tests.conftest import NOW
from worktime import engine
from worktime.measure import BILLED


def run(now=NOW, freeze=False, until=None):
    return engine.run(now=now.timestamp(), freeze=freeze, until=until)


def billed(snap, project="summit") -> dict[str, int]:
    t: dict[str, int] = defaultdict(int)
    for r in snap.rows:
        if r.project == project and r.period == BILLED:
            for f in ("human_s", "agent_s", "wallclock_s", "agent_session_s", "manual_s", "switching_s",
                      "probable_human_s", "probable_agent_s", "probable_agent_session_s", "commits"):
                t[f] += getattr(r, f)
    return t


def period(snap, key, project="summit") -> dict[str, int]:
    t: dict[str, int] = defaultdict(int)
    for r in snap.rows:
        if r.project == project and r.period == key:
            t["human_s"] += r.human_s
            t["agent_s"] += r.agent_s
    return t
