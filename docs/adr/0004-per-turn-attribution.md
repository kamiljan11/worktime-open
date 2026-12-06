# ADR-0004 — Attribute agent/human time to projects per turn, with `certain` and `probable` confidence

Date: 2026-11-21 | Status: accepted | Doors: two-way (algorithm; accepted days stay frozen) | Review: 2027-02-21

**Context:** one Claude Code session can switch client mid-way (`attribution.py` docstring), and some sessions run in an
orchestrator or scratch workspace whose `cwd` is not a client repo. Hours are billed, so a minute must go to a project with a stated
reason, and uncertain minutes must never be billed silently. Signal ranking is an owner decision of 2026-11-20 (same docstring).

**Criteria (weights before scoring):** accuracy on mixed sessions 40 % · explainable reasons 25 % · low effort per person (runs unattended) 20 % · privacy (no prompt text kept) 15 %.

**Step 0 (veto):** "the person tags every session by hand" is out: the watchdog counts unattended every N min (`setup.py`). It survives as an override, `worktime tag` (`attribute_session(tag=...)`).

| criterion (weight) | A: one project per session by `cwd` | B: per-turn evidence windows | D: keyword match only |
|---|---|---|---|
| accuracy (40) | 1: orchestrator sessions get nothing; topic switches charged to one project | 4: per turn; no measurement against ground truth yet [to confirm] | 2: false positives, never certain |
| reasons (25) | 5 | 3: several rules, but each span carries reason codes | 4 |
| effort (20) | 5 | 4: some probable time needs review | 5 |
| privacy (15) | 5 | 4: text inspected while scanning, only hit codes kept (`sources.py` docstring) | 4 |
| **weighted** | 3.40 | **3.75** | 3.40 |

**Decision:** B. Evidence per event: `cwd` (inside the project repo by path segment or mapped checkout, `Matcher.cwd_hits`),
`tool_path` (tool input touches the repo), `tag` -> **certain** (`CERTAIN_REASONS`; amended by ADR-0008: `domain` is certain only in a turn whose own prompt names the project); `keyword` (the person's own text, or a
tool input naming the project, `strip_quoted` removes pasted logs and fences) -> **probable**. Work on the tracker repo is
`@internal`, never billed. `attribute_session` splits a session into turns (`_segments`, a turn starts at an event with `boundary`):
- a turn with project `cwd` belongs wholly to it (`hard` span); tracker `cwd` -> internal;
- otherwise evidence covers [first - w, last + w], w = `Rules.probable_window_s` (N min), minus hard spans and turns that carry evidence for another target (no spill into a competitor's turn).
Probable time goes to `{project}-probable.csv` (`report.write_reports`) separately from the billed rows. Serves priority 1.

**Rejected:** A (see matrix). D: too many false positives; the keyword `S3` was deliberately left out of the Summit keywords because it also means AWS S3 (old README; absent from `projects/summit.json`).

**Consequences:** a rule change does not rewrite accepted days: a differing recompute becomes a "korekta" row in the proposal (`store.reconcile`). Attribution code is not part of `rules.version()`, so a matcher change shows up only through corrections [to confirm that is intended]. Probable human time is a topic heuristic: review it, do not bill it blindly.

**Pitfalls:** `project_paths` in `machine.json` must point at the local checkout, otherwise only a folder named like `path_names` is certain (`setup.py` warns; `worktime doctor` row "mapowanie").

**Rollback:** two-way; revert the code, run `worktime report`, review "korekta" rows.
**Return signal:** the owner's review rejects > [threshold to confirm] of proposed days, or doctor shows 0 certain sessions with recent activity. Fitness: canary transcript (`doctor.canary`) + `tests/test_attribution.py`.
