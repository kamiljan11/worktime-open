# ADR-0003 — Manual entries (and frozen days) in an append-only hash-chained ledger with tombstones

Date: 2026-11-21 | Status: accepted | Doors: one-way (record format is pushed and hashed) | Review: 2027-02-21

**Context:** manual entries (meetings, calls, offline work) are billable and always counted regardless of project start.
Before this, they lived in `manual.jsonl` (plain rows). Billing disputes need to show who added or removed what and when,
and the second person's entries are exchanged through git (ADR-0002). Phase: production, 2 users, 1 maintainer.

**Criteria (weights before scoring):** audit/tamper-evidence 35 % · stdlib, one maintainer, human-readable 25 % ·
safe concurrent writes (UI + CLI + timer) 15 % · comparable across machines 15 % · migration cost 10 %.

| criterion (weight) | A: keep mutable `manual.jsonl` | B: SQLite | C: hash-chained JSONL ledger | D: append-only service |
|---|---|---|---|---|
| audit (35) | 1: edits and deletes leave no trace | 2: rows updatable, trace only if built | 4: any edit/removal breaks the chain; `Ledger.problems()` names the record (tamper-evident, not proof) | 5: server-side |
| stdlib/readable (25) | 5 | 4: stdlib, but binary | 5: `ledger.py` 71 lines, text | 1: server to run |
| concurrency (15) | 3 | 5 | 4: `Ledger.lock()` + `fsutil.append_line`; check and append are one step (`manual.append_entry`) | 5 |
| comparable (15) | 2: nothing to compare | 2 | 5: pushed `chain.json` (id, kind, hash, prev) + sha256 log (ADR-0002) | 4 |
| migration (10) | 5 | 2 | 3: one-time `manual.migrate_legacy` | 1 |
| **weighted** | 2.85 | 2.95 | **4.30** | 3.45 |

Confidence: medium (estimates; the audit score rests on `ledger.py` behaviour, covered by `tests/test_manual.py`).

**Decision:** C. `ledger.jsonl` (one per machine, `engine.ledger_for`) holds records of kind `manual_add`, `manual_delete`
(tombstone with `target`, `reason`, `author`) and `day` (frozen measurement, `store.py`). Each record has `prev` and `hash`
over canonical JSON (`ledger.record_hash`); the first `prev` is 64 zeros (`GENESIS`). A correction is a new record,
never a rewrite. Serves priority 1 (every hour reproducible).

**Rejected:** A: no audit. B: binary file, hard to diff or push, and mutable by design. D: needs a server (ADR-0002).

**Migration:** `manual.migrate_legacy` imports `manual.jsonl` rows once; ids are `sha1(project|from|to|note|source)[:12]`,
the n-th repeat gets a suffixed id, bad rows are logged with their line number, a re-run imports nothing. Imported rows get
`source = "legacy:<old source>"`. `engine._run_locked` calls it on every run while the file exists; the file is not deleted
by code (it still exists in `data_dir` on the owner's machine).

**Consequences:**
- Chain problems surface as `Snapshot.ledger_problems` -> report flags, doctor check "rejestr", heartbeat `ok=false`; sync still pushes.
  No repair command exists [to confirm whether one is wanted].
- Overlap rule: one human minute, one project, checked across all of a person's entries (`append_entry`).
- Tamper-evident only: whoever can write the file can rebuild a chain; the pushed-copy comparison catches that across machines.

**Pitfalls:** never edit `ledger.jsonl` by hand (breaks the chain from that record on). Deleting = `worktime delete <id>` (tombstone), not removing a line.

**Rollback:** the ledger is plain JSONL; `manual.entries()` reconstructs the active set. Going back to a mutable file loses the audit trail (not planned).

**Return signal:** a real chain break not caused by a bug, or a need for edits/GDPR erasure inside the ledger (see `docs/PRIVACY.md`) -> design a redaction mechanism.
Fitness: `Ledger.problems()` via `worktime doctor`; owner reacts to a red "rejestr" row.
