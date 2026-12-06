# ADR-0002 — Data exchange between persons: per-day aggregates on a `data` git branch in a separate clone

Date: 2026-11-21 | Status: accepted | Doors: one-way (pushed file format and history live on a remote) | Review: 2027-02-21

**Context:** two persons (Kamil on Linux, Partner on Windows) each count hours locally from their own Claude Code
transcripts, git and presence data. The owner bills per client, so each side must see the other's hours per day and
project. Raw logs must not leave a machine (`docs/ARCHITECTURE.md` priority 2). Phase: production, 2 users, 1 maintainer.

**Criteria (weights set before scoring):** covers the goal (both persons see both) 25 % · data stays local/minimal 20 % ·
one maintainer, no new infrastructure 20 % · integrity/audit of what the other person wrote 15 % · setup for a
non-technical Windows user 10 % · recurring cost 10 %.

**Step 0 (veto):** an option that sends raw transcripts, paths or prompt text off the machine is out. All options below
can satisfy it only because the export is built from `sync.export_docs` + `schema.validate` (allowlist), not because of the transport.

| criterion (weight) | A: nothing, each reads own report | B: `data` branch, separate clone | C: shared drive folder | D: hosted DB / API | E: CSV by e-mail |
|---|---|---|---|---|---|
| goal (25) | 1: owner cannot see the other's hours | 4: eventual, one watchdog run (N min timer, `setup.py:unit_texts`) late | 4: same latency | 5: near real time | 3: manual, per period |
| local/minimal (20) | 5: nothing leaves | 3: aggregates reach GitHub (processor), allowlist enforced in code | 2: files in a third-party sync, no allowlist at transport | 2: a server holds the data | 3: mail copies |
| 1 maintainer (20) | 5: nothing to run | 4: git only, ~490 lines in `sync.py`, no service | 3: conflict copies, sync tool to babysit | 1: server, auth, backup | 3: manual routine |
| integrity (15) | 1: no cross-check | 4: own-folder sha check, hash chain, author check (tamper-evident) | 2: no authorship | 4: server-side authz possible | 1: none |
| Windows setup (10) | 5 | 3: needs git + a token in env (`sync.secret_name`); untested on real Windows [to confirm] | 3 | 4: URL + token | 4 |
| cost (10) | 5 | 5: no extra service; GitHub plan [to confirm] | 4 | 2: hosting [to confirm amount] | 5 |
| **weighted (max 5)** | **3.40** | **3.80** | 3.00 | 3.05 | 3.00 |

Scores are estimates (no measurement) except facts read in code; confidence low on Windows setup. B and A differ by 0.40;
tie rule: the highest-weight criterion (goal) decides, and A scores 1 there.

**Decision:** B. Each person writes only `data/<person>/{days,manual,chain,heartbeat}.json` (`sync.FILES`) on branch `data`
(`SyncConfig.branch`) of `machine.json › sync.remote`, from a clone in `data_dir/data-repo` (`sync.clone_dir`); the code
checkout is never touched. Serves priorities 1 and 2, at the cost of immediacy (priority list in ARCHITECTURE).

**Controls (all in `worktime/sync.py` unless noted):**
- Export: `export_docs` copies only `DAY_FIELDS`, drops `keyword` (probable) reasons, scrubs free text; `schema.validate`
  rejects unknown keys, path-like text and non-token strings on write AND on read (`read_team`, files > `MAX_FILE` rejected).
- Own-folder tamper check: `check_own_folder` compares the remote copy with sha256 values in `state_dir/pushed.jsonl`; a
  mismatch raises a flag and the folder is restored from the local ledger. Readers also check commit authors (`_folder_authors`
  vs `team.json`) and chain linkage (`_chain_problems`).
- Push: `RETRIES = 3`; a rejected (non-fast-forward) push resets to `origin/<branch>`, re-copies the own folder, retries; never force.
  Push only when data changed or the heartbeat is older than `HEARTBEAT_PUSH_S` (3600 s).
- Token: read from env var `sync.secret_name` (default `GITHUB_Token`), handed to git as `WORKTIME_GIT_TOKEN` through an
  inline credential helper; never in argv or `.git/config`. `sync.push_command` can replace plain git push.
- Symlinks: `_refuse_symlinks` aborts if `data/`, the own folder or a file is a symlink; the reader skips symlinks.

**Rejected:** A fails the goal. C: no allowlist or authorship at transport, conflict copies and a sync tool to maintain. D: needs a server and auth for one maintainer. E: manual, no integrity.

**Consequences:** tamper-evident only: a person who controls their machine can rebuild chain and pushed log. A person's
hours and manual-entry notes sit on GitHub (`docs/PRIVACY.md`). Removing data from git history needs a history rewrite.
Pushed-file schema changes must reach readers first (ADR-0005).

**Recurring cost:** 0 extra; hosting of the remote is the owner's GitHub account [plan to confirm].

**Rollback:** set `sync.enabled=false` in `machine.json`; counting and reports keep working locally. Delete branch `data` on the remote to drop shared state.

**Return signal:** more than 2 persons, or a person who cannot run git/token on Windows, or a tamper incident -> reconsider D.
Fitness: `tests/test_sync.py` (local bare repo, no network). Reaction: owner, red heartbeat in the "Zespół" tab.

**Amended 2026-11-22 by ADR-0009:** the data exchange still never touches the code checkout; after each sync tick a separate step fast-forwards the code to `origin/stable` (CI-gated, see ADR-0009).
