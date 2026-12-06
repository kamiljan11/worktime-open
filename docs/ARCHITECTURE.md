# ARCHITECTURE — mapa dla obcego (1 strona)

<!-- Cel: senior, ktory nigdy nie widzial repo, znajduje miejsce zmiany w 15 min. Aktualizuj przy kazdym ADR. -->

## Cel architektury
<!-- pg/design.md B.0. Czyta to `arch-check --brief` na starcie kazdej sesji (zespol = Kamil + agenci). Zastap <...>; placeholder = brak celu.
     Konflikt miedzy obszarami (cache vs spojnosc, koszt vs region) rozstrzyga WYZSZY priorytet; ADR podaje, ktoremu priorytetowi sluzy. -->
Cel: 2 osoby (Linux + Windows) widza i rozliczaja godziny pracy ludzi i agentow per klient z dokladnoscia do 15 min, bez wysylania surowych danych poza wlasne maszyny.
1. Poprawnosc rozliczenia (kazda godzina do odtworzenia ze zrodla; ledger z lancuchem hashy)
2. Prywatnosc / lokalnosc (surowe logi nie opuszczaja maszyny; GUI tylko na 127.0.0.1)
3. Utrzymanie przez 1 osobe (Python stdlib, zero build toolchain)
Swiadomie poswiecamy: wyglad UI (okno przegladarki zamiast natywnej apki) i natychmiastowy sync (tylko git, opoznienie do 1 przebiegu).

## Co to jest (3 zdania)
- worktime counts the hours of people and of their AI agents per client project for billing, from Claude Code transcripts, git commits, an optional presence database and manual entries.
- Users: the owner (Linux) and one collaborator (Windows); each measures locally and shares only per-day aggregates through a git `data` branch.
- Who pays: the owner bills the client from the CSV/Markdown report (`billing_basis` per project); the tool bills no money. It shows agents' work at API list prices only as a comparison with the subscription (`cost.py`, ADR-0010), and the projects' GitHub Actions minutes at list price (`ci_cost.py`, ADR-0011).

## Stack
- Python >= 3.11, standard library only (`pyproject.toml`); vanilla HTML/CSS/JS for the local GUI (`worktime/web/`).
- Storage: JSON/JSONL files plus a read-only SQLite presence database. Hosting: none; git (any remote) carries the shared data branch.
- Dev tooling: pytest, ruff (`python3 -m pytest -q && ruff check worktime tests`). Scheduler: systemd user timers (Linux), Task Scheduler (Windows).

## Modules and boundaries
| Module (`worktime/`) | Responsibility | Secret (what it hides) | Entry points | Tier |
|---|---|---|---|---|
| `rules.py` | every counting rule and number | what counts as work; `version()` fingerprint | `RULES`, `with_overrides`, `version` | T2 |
| `config.py` | projects, team, machine config as data; paths | file formats, strict key checks, directory layout | `load_projects`, `load_team`, `load_machine` | T2 |
| `sources.py` | read-only transcript, git, presence, session-title readers | transcript format, what is dropped (prompt text) | `Scanner`, `git_commits`, `read_presence` | T2 |
| `attribution.py` | which turn belongs to which project and why | evidence signals and window rule (ADR-0004) | `Matcher`, `attribute_session` | T2 |
| `action_hosts.py` | which hosts a tool call acts on (URL host, sent-mail recipient, network command target) | which tools and command options count as an action (ADR-0008) | `action_hosts`, `under` | T2 |
| `measure.py`, `intervals.py` | spans to per-day intervals (pure) | interval math, human/agent time rules | `measure` | T2 |
| `assemble.py` | frozen/live measurements + manual entries to day rows; cross-project split | last-touch rule, `switching_s` | `assemble` | T2 |
| `ledger.py`, `manual.py`, `store.py` | hash-chained log; manual entries; frozen days and the proposal (ADR-0003); read-only acceptance history (GUI Firmy, via `/api/proposal` › `history`) | record format, chain, freeze/correction logic | `Ledger`, `append_entry`, `reconcile`, `acceptance_history` | T3 |
| `engine.py` | imperative shell: load, scan, measure, freeze, assemble under `run.lock` | order of the pipeline | `run`, `ledger_for` | T2 |
| `schema.py`, `sync.py` | allowlist of pushed fields; data-branch exchange, heartbeat, bundles, code update (ADR-0002) | git plumbing, token handling, tamper checks | `export_docs`, `publish`, `read_team`, `run_sync` | T3 |
| `activity.py`, `activity_sources.py` | probable activity outside Claude Code: browser history, IMAP Sent headers, ICS (ADR-0006) | which text is matched and dropped; source formats | `collect`, `day_seconds`, `suggestions` | T3 |
| `netloss.py`, `netloss_sources.py` | time lost to the network: API error gaps, Wi-Fi journal, connectivity probe (ADR-0007) | error classes, gap rule, source formats | `collect`, `day_seconds`, `probe_once` | T3 |
| `cost.py`, `usage_sources.py` | agents' work at API prices per project/day/week, share of the weekly limit (ADR-0010) | price table format (`pricing.json`), message dedup, how usage is read | `attribute`, `load_pricing`, `cost_for` | T1 |
| `shared_projects.py`, `project_suggest.py` | companies on the data branch (outbox, restricted keys, author check); new-company proposal from local repos + 7-day preview (ADR-0009) | where companies live and which keys a shared file may hold | `load`, `queue`, `stage_outbox`, `suggest`, `preview` | T3 |
| `autoupdate.py` | fast-forward the code checkout to CI-gated `origin/stable` after each sync tick (ADR-0009); automatic only for the team's own code repo or with an explicit `"auto_update": true` (ADR-0012) | update conditions, ledger backup | `run`, `last` | T3 |
| `remote_check.py` | refuse a public (or, on GitHub, an unverifiable) data remote before setup writes it and before every push (ADR-0012) | how visibility is asked (no cache) | `refuse_public`, `visibility` | T3 |
| `ci_cost.py`, `ci_sources.py` | GitHub Actions minutes and list price per project/day/week; GitHub's own billing figures beside them (ADR-0011) | runner label -> SKU, rounding, price table format (`ci-pricing.json`), REST paging and the job cache | `attribute`, `run_sync`, `ci_cost_for` | T1 |
| `report.py` | CSV and Markdown output | report layout | `write_reports` | T1 |
| `ui.py`, `web/` | local server + launcher (ADR-0001) | loopback security, browser launch | `serve`, `launch`, `stop` | T2 |
| `setup.py`, `doctor.py`, `notify.py` | machine onboarding and scheduler; health checks; desktop notice | OS specifics (systemd, Task Scheduler, shortcuts) | `run_cli` | T2 |
| `fsutil.py` | cross-platform lock, atomic write, durable append, canonical JSON | OS file-locking differences | `file_lock`, `atomic_write`, `append_line` | T3 |
| `cli.py` | argparse commands, exit codes | command surface | `main`, `build_parser` | T1 |

## Module boundaries
The machine-checked boundary tool (`module-boundaries.js`) only parses JS/TS imports, so it is switched off here
(`"pg.boundaries": false`). The layering below is by convention and read from the imports:
`fsutil, rules, intervals` (leaf) <- `config, ledger, sources` <- `attribution, manual, measure` <- `assemble, store`
<- `engine, sync, doctor, report` <- `ui, setup, cli`. Pure modules (`measure`, `assemble`, `intervals`, `attribution`, `action_hosts`) do no I/O; `engine` is the shell.

```json
{ "pg.boundaries": false }
```

## Data flow
```mermaid
flowchart LR
  T[Claude Code transcripts] --> S[sources.Scanner] --> A[attribution] --> M[measure]
  G[git log of project repos] --> M
  P[presence.db] --> M
  B[browser History / IMAP Sent / ICS] --> AC[activity: match + drop text] --> RP
  M --> R[store.reconcile: freeze or proposal] --> L[(ledger.jsonl)]
  H[manual entries / timer] --> L
  L --> AS[assemble] --> RP[report CSV/MD + GUI]
  AS --> X[sync.export_docs + schema.validate] --> D[(clone data-repo, branch data)] --> O[(git remote)]
  O --> RT[sync.read_team: other person, untrusted] --> RP
```

## Where is...
- counting rules: `rules.py` (per-project numeric overrides in `projects/<key>.json › rules`) · project and person data: `projects/`, `team.json`, `machine.json` · pushed fields: `schema.py`
- logs: `state_dir/ui.log`, `ui.out`; sync status: `state_dir/heartbeat.json` and tab "Zespół" · secrets: only the git token, from the env var `sync.secret_name`, never in files
- UI strings: Polish, in `worktime/web/` and `ui.PL_ERRORS` (no i18n layer) · feature flags: none

## Invariants - read BEFORE planning a change
| Invariant | Enforced in | Consequence if broken |
|---|---|---|
| Ledger records are append-only; `prev`/`hash` chain from 64 zeros | `ledger.py` (`Ledger.problems`), `tests/test_manual.py` | silent edits of billed hours |
| A finished, accepted day is never overwritten; a differing recompute becomes a "korekta" proposal | `store.reconcile` | history changes under an issued invoice |
| Nothing before the person's onboarding is billed until accepted | `store.reconcile`, `engine._view` | backfill billed unseen |
| One human minute is billed to at most one project | `assemble.py` | double billing across clients |
| Only allowlisted JSON leaves the machine; the reader validates the same way | `schema.validate`, `sync.export_docs`, `sync.read_team`, `tests/test_sync.py` | prompt text or paths on a remote |
| Each person writes only `data/<person>/` and new files under `projects/` (never overwrites one); sync never forces a push | `sync.publish`, `shared_projects.stage_outbox` | overwriting the other person's data or company |
| Code changes on a machine only by fast-forward to `stable`, which CI moves only to a green `main` commit of a merged PR (public copy: no CI, moved by each release after the owner's export gates, ADR-0012); never with local changes; a commit that does not import is rolled back. Limit: a person with `write` can merge their own PR or push `stable` directly (no branch protection; accepted risk, ADR-0009) | `autoupdate._check`, `.github/workflows/stable.yml`, `tests/test_shared_projects.py` | broken code stops counting on both machines |
| A shared company file never carries rule overrides; a bad one is skipped, never fatal; code files win on the same key | `shared_projects.SHARED_KEYS`, `shared_projects.load` | billing rules changed outside review; GUI down |
| Activity hits (browser, mail, calendar) never enter measurements, the ledger or the data branch; no title/URL/address is stored | `activity_sources.collect` called only from `cli.cmd_report`/`cmd_suggest`; `tests/test_activity.py` | sensitive data billed or pushed |
| API-price cost is never frozen, pushed or added to billed values; one message is counted once (split evenly between projects) | `cost.attribute`, `usage_sources.cost_for` called only from `cli.cmd_report` and `ui`; `tests/test_cost.py` | a comparison number read as an invoice |
| CI cost is computed from the local cache only; the network is touched only by `worktime ci-sync`; never frozen, pushed or added to billed values; list price and GitHub's billed amount are shown apart | `ci_sources.ci_cost_for` (no HTTP), `ci_sources.run_sync` called only from `cli.cmd_ci_sync`; `tests/test_ci_cost.py` | a report that hangs on the network, or a list price read as the bill |
| Probable time is never added to billed rows | `measure.py`, `report.write_reports` | unreviewed time billed |
| A client domain makes time certain only as the target of an action (`action_hosts.action_hosts`: fetched URL host, sent-mail recipient, network command host) in a turn whose own prompt names the project (prompt injection cannot write that); never from the person's text, a note or subagent prompt, shared providers, public suffixes or a domain related to another project's | `attribution.Matcher.build`, `attribute_session`, `tests/test_measure.py` | tracker or foreign work billed to a client |
| The GUI answers only on loopback with Host/Origin/token checks | `ui.py`, `tests/test_ui.py` | exposure of billing data |
| All writers of shared local files use `file_lock`/`atomic_write` | `fsutil.py` | torn or interleaved lines |

## Irreversible decisions
List of ADRs: `docs/adr/` (0001 GUI, 0002 data exchange, 0003 ledger, 0004 attribution, 0005 config schema, 0006 activity sources + forward-compatible machine.json, amends 0005, 0007 network loss, 0008 client-domain evidence, 0009 shared companies + automatic update, amends 0005, 0010 agent cost at API prices, 0011 GitHub Actions cost, 0012 public upstream for other teams: private data remote, own config dir, opt-in updates, export gate; partly supersedes 0009).

## How to undo / kill switch
- Stop sharing: `sync.enabled=false` in `machine.json`; counting continues locally. Stop everything: disable the timers (`docs/RUNBOOK.md › Uninstall`).
- Code update from `stable` (ADR-0009), fast-forward only; automatic when `origin` is the team's own `sync.remote` or `"auto_update": true` (ADR-0012), manual (`worktime update`) for a clone of the public upstream; import-checked with rollback; off: top-level `"auto_update": false` in `machine.json`. Top-level `"unclaimed_ok": true` (same file): time with no company is expected, doctor shows it as ok with the hours. Roll back with `git checkout <previous commit>` in the code checkout (a checkout off `main` is never auto-updated).
- Local backup of the shared data: weekly git bundles (`sync.maybe_bundle`), restore in the RUNBOOK.
