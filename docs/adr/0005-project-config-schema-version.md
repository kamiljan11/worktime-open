# ADR-0005 — Project configuration as versioned data files, strict keys, `schema_version`

Date: 2026-11-21 | Status: accepted (enforcement of the migration rule: proposed, not in code yet) | Doors: two-way for project JSON, one-way for pushed files | Review: 2027-02-21

**Context:** nothing client-specific may live in code (`config.py` docstring). Both persons must count a project with the
same start, repos, keywords and billing basis, and a typo in a config file must not silently change billed hours. Pushed JSON
(ADR-0002) is read by the other person's possibly older code.

**Criteria (weights before scoring):** client data out of code 30 % · shared and reviewable between two persons 30 % · one maintainer, simple 25 % · detects incompatible files 15 %.

| criterion (weight) | A: constants in `rules.py` | B: `projects/<key>.json` + `team.json` in git, strict keys | C: only `machine.json` per person | D: hosted config |
|---|---|---|---|---|
| out of code (30) | 1 | 5 | 4 | 4 |
| shared/reviewable (30) | 4 | 5: git review; `members` decides who counts | 1: two persons can diverge on `start`/`keywords` | 4 |
| simple (25) | 5 | 4: `worktime project add` writes the file | 5 | 1 |
| detects incompatibility (15) | 2 | 3: unknown keys are errors; `schema_version` is written but its value is not checked | 1 | 4 |
| **weighted** | 3.05 | **4.45** | 2.90 | 3.25 |

**Decision:** B. Shared data: `projects/<key>.json` (file name must equal `key`, `KEY_RE`) and `team.json`; per-machine data
(person, paths, sync remote, onboarding time) only in `~/.config/worktime/machine.json`. Loaders reject unknown keys
(`config._check_keys`) and rule overrides outside `Rules` fields (`rules.with_overrides`). Every file carries `schema_version: 1`
(`project_to_dict`, `machine_to_dict`, `export_docs`, heartbeat). `rules.version()` fingerprints the effective rules; frozen days store it.

**Migration rule (target):**
1. An incompatible change (renamed or removed key, new meaning) bumps `schema_version` and needs an ADR.
2. Readers must refuse an unknown version with a named error. Today nothing compares the value (`grep schema_version worktime`) [to confirm: add the check].
3. Adding a key to pushed files: first add it to `schema.ALLOWED_KEYS` and release to both persons (`worktime update --yes`), only then write it. A reader with the old allowlist rejects the whole file (`read_team` -> "odrzucony"), so the writer would vanish from the other's view.
4. Project JSON edits go through a git PR; `worktime update` is the only code/config update path (`sync.update_cli`, fast-forward only).

**Rejected:** A: client change = code release. C: divergence between persons. D: a service for 2 users.

**Consequences:** changing `start` or `keywords` changes future measurement for both persons after update; accepted days stay frozen, differences appear as "korekta" (ADR-0004). Windows needs `tzdata` for non-UTC zones (`config.project_from_dict` error text).

**Rollback:** revert the JSON in git; rules unchanged -> same fingerprint.
**Return signal:** a third person or a schema change that readers mishandle. Fitness: `tests/test_setup_doctor.py`, `tests/test_sync.py` (schema validation).

**Amended 2026-11-21 by ADR-0006:** unknown top-level `machine.json` keys are kept (`Machine.extra`) and reported by `doctor` instead of refused; `schema_version` still refuses a breaking format; project/team files stay strict (they ship with the code); optional blocks (`activity`, `domains`) are written only when set.

**Amended 2026-11-22 by ADR-0009:** point 4 is superseded. New companies are `projects/<key>.json` on the data branch
(`shared_projects.py`, restricted keys, a bad file is skipped); code updates itself from the CI-gated `stable` branch
(`autoupdate.py`). Code `projects/` stay the seed and win on a key collision.
