"""The ONE module holding every counting rule. Projects may override numbers via `rules` in their JSON.

Change a rule here (or in a project's JSON), nowhere else. README.md › Rules documents each of them.
`version()` fingerprints the effective rules; frozen days carry it, so a rule change never silently
rewrites accepted history (FIXLIST 2).
"""

from __future__ import annotations

import dataclasses
import hashlib
from dataclasses import dataclass
from typing import Any

MIN = 60.0
HOUR = 3600.0
TRACKER_VERSION = "0.2.0"


@dataclass(frozen=True)
class Rules:
    # agent_h: consecutive events <= this apart are continuous work, unless the earlier one ends a turn
    agent_gap_s: float = 10 * MIN
    # human_h: a genuine prompt at time p covers [p - lead, p] (reading + typing)
    human_lead_s: float = 5 * MIN
    # human_h: prompt intervals closer than this are merged into one block
    human_gap_s: float = 15 * MIN
    # presence: a sample at ts covers [ts - slot, ts]; "active" if idle_ms < threshold
    presence_slot_s: float = 5 * MIN
    presence_idle_max_ms: int = 5 * 60 * 1000
    # presence may only extend a project prompt block by this much on each side (FIXLIST 34)
    presence_extend_max_s: float = 10 * MIN
    # probable: window around an event whose own text/tool input names the project
    probable_window_s: float = 10 * MIN
    # probable follow-up: a later turn without evidence stays probable only this long after the last naming turn
    probable_followup_s: float = 10 * MIN
    # manual entries: longest single entry, and the per-person day sanity limit (flag)
    manual_max_s: float = 16 * HOUR
    day_max_s: float = 16 * HOUR
    # commits with no measured interval within +- this are flagged "dziura w pomiarze"
    commit_hole_s: float = 30 * MIN
    # sanity window for transcript timestamps: [project start - this, now + future_skew]
    history_window_s: float = 400 * 24 * HOUR
    future_skew_s: float = 24 * HOUR
    # "before" period: how far before the start (or the earliest prior period) the scan looks for past work
    lookback_s: float = 60 * 24 * HOUR


# Transcript line types that count as activity. Everything else (api-request*, queue-operation, titles,
# cost-state, file-history, pr-link ...) is bookkeeping written by the client, not work (FIXLIST 35).
ACTIVITY_TYPES = frozenset({"user", "assistant", "system", "attachment"})
# system subtypes that are noise, not work
NOISE_SYSTEM_SUBTYPES = frozenset({"api_error"})

# Injected blocks inside a user message that are never the person's own text (FIXLIST 30).
INJECTED_TAGS = ("system-reminder", "artifact-content-authored-by-others", "user-prompt-submit-hook")
# A user text that starts with "<tag>" is machine text, except these tags which wrap the person's own input.
HUMAN_TAGS = ("bash-input", "command-name", "command-message", "command-args")
# user text prefixes that are never a genuine human prompt
NON_PROMPT_PREFIXES: tuple[str, ...] = (
    "Another Claude session sent a message",
    "This session is being continued",
    "[Request interrupted",
    "Base directory for this skill",
    "The previous response failed to produce",
    "Caveat: The messages below were generated",
    "[SYSTEM",
    "Your response above was cut off",
    "Stop hook feedback",
    "Budzik",
    "[Image: original",
    "The summarized conversation",
)

RULES = Rules()


def with_overrides(base: Rules, overrides: dict[str, Any]) -> Rules:
    """Rules with a project's numeric overrides; unknown keys are an error (no silent typos)."""
    names = {f.name for f in dataclasses.fields(Rules)}
    bad = sorted(set(overrides) - names)
    if bad:
        raise ValueError(f"unknown rule override(s): {', '.join(bad)}")
    clean = {k: float(v) if isinstance(getattr(base, k), float) else int(v) for k, v in overrides.items()}
    return dataclasses.replace(base, **clean)


def version(rules: Rules) -> str:
    """Short fingerprint of the effective rules + tracker version."""
    raw = repr((dataclasses.astuple(rules), sorted(ACTIVITY_TYPES), INJECTED_TAGS, HUMAN_TAGS, NON_PROMPT_PREFIXES))
    return hashlib.sha256(raw.encode()).hexdigest()[:12]
