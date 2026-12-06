# ADR-0009 — New companies travel on the data branch; code updates itself from a CI-gated `stable` branch

Date: 2026-11-22 | Status: accepted (Kamil 2026-11-22); automatic update partly superseded by ADR-0012 (opt-in outside the team's own repo) | Door: two-way | Review: 2026-12-20

**Context:** Kamil 2026-11-22: "dodaj tez mozliwosc dodania nowej firmy w jakis efektywny sposob ... zeby partner jakos mial
auto aktualizacje ... bez recznego pobierania z githuba". Until now a company was `projects/<key>.json` in the code repo
(ADR-0005), so a new company needed a PR, a merge and `worktime update --yes` on every machine. The same day the GUI showed
"Błąd wewnętrzny: ConfigError": a server started on 21.11 ran the old code and refused the newer `summit.json` (unknown key
`domains`); the machine had been updated four times without restarting the GUI. Serves priority 1 (every billed hour
traceable) and the "cost of use" rule (`docs/ARCHITECTURE.md › Cel architektury`).

**Kamil's choices (2026-11-22, asked with options):** companies on the data branch; automatic update only from a commit with
green CI that came from a PR; the mapping proposed from local data with a preview of the hours.

**Criteria:** (a) a new company reaches the other person without a code release; (b) only CI-gated code reaches a machine by itself (limit: see the accepted risk below);
(c) no false certain time from a hastily added company; (d) one bad file never stops the app; (e) cost of use about 0.

**Decision:**
1. **Shared companies** (`worktime/shared_projects.py`): `projects/<key>.json` on the `data` branch, next to the person
   folders. Added from the GUI (Firmy › Dodaj firmę) or `worktime project add`; written to a local outbox first (visible at
   once), committed and pushed by the next sync tick, outbox cleared after the push. Only `SHARED_KEYS` are allowed: rule
   overrides and prior periods stay in reviewed code. Code projects are the seed and win on a key collision; on a collision
   between two people the first pushed file wins and the other copy stays as `<key>.json.conflict` in the outbox (named in
   `doctor`). A file committed by an author outside `team.json` is ignored; with no persons in `team.json` all data-branch
   companies are skipped (fail closed). A company read from the data branch counts on a machine only from the moment that
   machine first saw it (`state_dir/shared-seen.json`), so a remote file cannot claim past local time; the start typed on
   one's own machine is kept. Known limit: first seen is per key, so a later edit of an already seen file (new folders,
   keywords) applies back to that first-seen time for days not yet frozen; editing shared companies is B22: until then every machine uses the file as first pushed (a later edit, and also deleting or renaming the file, is ignored and shown in `doctor`, so nobody can move another company's folder into an older company or drop a person from it), an outbox copy of a key already on the branch does not count (first pushed wins before any day is frozen), and a broken `shared-seen.json` is kept as `.bad` and shown in `doctor`. A company whose folder names, repo remotes or domains (also a subdomain or parent domain of another company's domain, which the matcher would drop on both sides) belong to another company is refused (GUI/CLI) or skipped (data branch): that is certain evidence and agent time is never split, so the same turn would bill twice; between two shared companies the one whose file was committed first keeps it on every machine (position in the shared history, `git log --topo-order`; not the committer's clock, which the writer sets, and not file-name order, so a newer company cannot hide an older one's hours); while the shared companies cannot all be read (unreadable `team.json`, authors not checkable, `git log` failing, first version unreadable) no NEW day is frozen, because a skipped company's time would freeze under another one, while days frozen earlier keep their frozen values in the GUI, the reports and the pushed day files (blocking never swaps them for live values); a file committed by an author outside `team.json` is skipped but does not block, because that commit stays in the history forever and would stop freezing for good; folders count also from code companies' prior periods, this machine's `project_paths` and the segments of its home folder (local only, never pushed; a company named after an account folder would take every no-company turn); frozen days of a company that is skipped later stay in the ledger and `doctor` raises "zamrożone dni bez firmy"; when folders of several companies match one path, trust decides, not position: a code company (defined in this repo) always beats a shared one, an older shared company beats a newer one, and only between code companies the deepest folder wins (an ancestor such as a user or `clients` folder is then no evidence); this holds for the working directory and for tool paths alike (`attribution._not_shadowed`, rank = `Project.evidence_rank`, never stored; a project and its prior periods share one base and both stay), so a folder name typed by the partner, above or below another company's folder, never takes that company's time; a shared company's folder name must be one specific segment (not a path, not a generic folder such as `src`, `Documents` or `worktime`), because a generic segment would be certain evidence in almost every session and a path would leave the machine; shared keywords stay allowed (probable only). A bad file is skipped and shown in `doctor` ("firmy wspólne"), never fatal. Editing or
   archiving a shared company: B22.
2. **Proposal + preview** (`worktime/project_suggest.py`): from the name, the key (ASCII slug), keywords (key, joined key,
   words of 5+ letters outside a stop list such as "firma", "nowa"), repo folders and origin remotes under the scan roots
   whose name or remote contains the key. Domains are typed by the person. The preview runs the normal engine with the
   candidate for the last 7 days, `freeze=False`, with its own scan cache (`state_dir/preview-scan-cache.json`), so the
   real cache stays valid. Measured on the laptop (real transcripts, temp data dir): proposal 0.5 s, first preview 82 s,
   next 4.9 s. Keywords stay probable evidence (ADR-0004), so a generic keyword cannot bill.
3. **Automatic code update** (`worktime/autoupdate.py`, called after each sync tick): fast-forward the code checkout to
   `origin/stable` only when it is on `main`, has no local changes to tracked files, and `HEAD` is an ancestor of
   `stable`. The ledger is copied under its lock to `backups/pre-update-ledger-*.jsonl` first (last 8 kept). After the
   fast-forward a fresh interpreter must import every module of the package (also the lazily imported ones), otherwise the checkout returns to the previous commit and the
   commit is remembered as bad. `worktime update` (manual) reads the same `stable`. `stable` is moved only by
   `.github/workflows/stable.yml`: after the whole Quality Gate passed on a `main` push, only to a commit that belongs to
   a merged PR into `main`, fast-forward only; a refusal fails the job red. One updater at a time (`state_dir/update.lock`; a second one skips the tick); the fast-forward and the import check hold engine's `run.lock`, so no tick measures on a half-updated checkout. Kill switch: top-level `"auto_update": false`
   in `machine.json` (top level, because older code keeps unknown top-level keys on rewrite).
4. **GUI restart on new code** (`ui._watch_code`: `code_fingerprint` every 30 s): when the code files change, the server
   restarts on the same port (exec on Linux, a new detached process on Windows); the page compares its instance id with
   `/health` every 10 s and reloads.

5. **Mapping visibility** (`doctor.mapping_summary`, tabs Zespół and Sprawdzenie): each sync tick puts a `mapping` field
   in the heartbeat: per company key, for the last 7 days, the number of transcript files with certain evidence, the
   number with probable evidence only, and for `bez-firmy` the number of unclaimed files and their unattributed seconds.
   The heartbeat, not a new file: it is already pushed every tick and already read by the partner's Zespół tab, so the
   check costs no new schema document and no extra push. Numbers only: the unclaimed folder names stay local (Sprawdzenie
   on one's own machine), because a folder name can name a client or a person and would leave the machine
   (`docs/PRIVACY.md`). A partner on older code sends no `mapping` and the tab shows nothing for them instead of failing.

**Considered alternatives:** companies stay in code, update brings them (rejected by Kamil: every company waits for a
merge); auto-update from `main` without a CI gate (any push runs on the partner's machine); a "new version" button
(still a manual step for Partner); a model-written mapping in a Claude session (works only on Kamil's machine, costs
subscription limits, the local proposal + preview gives evidence instead of a guess).

**Consequences:** ADR-0005 point 4 ("`worktime update` is the only code/config update path") is superseded: code arrives by
itself, companies arrive with data. A company added on one machine counts on the other machine from the next tick;
a company added on one's own machine with a start in the past freezes its finished days with the first run (accepted days
of other companies never change). Code and the `data` branch stay in one private repo
(Kamil 2026-11-22: "Partner tylko potrzebuje dostep do jednego repo"; a separate data repo was tried the same day and
reverted, because it adds a second invitation and protects nothing while Partner keeps `write`). **Accepted risk (Kamil
2026-11-22, asked with options):** Partner has `write` on the repo (a personal GitHub repo has no read role for
collaborators; a read-only deploy key or an organization were offered and declined), so he could push code to
`main`/`stable` that both machines would run. Mitigations that stay: the `stable` job moves only to a commit of a merged
PR with a green Quality Gate, the import check rolls back code that does not start, the ledger copy precedes every
update, and `"auto_update": false` stops it per machine. Revisit at the review date or when a third person joins. The first update to this version is
manual on each machine (`worktime update --yes`), later ones are automatic.

**Recurring cost:** 0 money. One `git fetch` of `stable` per sync tick (N min); the `stable` job runs once per merge
(< 1 min of Actions). Pushes to `data` trigger no CI. The sync tick itself is unchanged: 4-9 s CPU, about 650 MB peak
(`journalctl --user -u worktime-sync.service`, 2026-11-22).

**Reversibility:** `"auto_update": false` per machine; deleting `stable.yml` stops all updates. Shared companies can be
moved back to code by copying the file into `projects/` (code wins on the key). Nothing in the ledger changes.

**Traps for future self:** never let the client fetch `main` directly; never add `rules` to `SHARED_KEYS` without a review
path; a new key in shared files must first ship in code (older readers skip the file, they do not crash).
