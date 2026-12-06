# RUNBOOK — operations and failures

worktime is a local tool (no hosting, no production URL). Phase `production`, `pg.sla: internal` (CLAUDE.md): no contractual
response times; the owner reacts when the heartbeat goes red.

## Basics
- Repo: github.com/<owner>/worktime (code). Shared data: branch `data` of the same private repo (`sync.remote` = https://github.com/<owner>/<your-private-repo>.git, checked 2026-11-22 in machine.json; one repo, one invitation, ADR-0009).
- Other teams (public upstream, ADR-0012): code is a clone of the public repository, data lives in the team's OWN
  private repository (`sync.remote`, never the code repository; README › Team sync). The lines above and below
  describe the original team. The release tooling (`tools/publish_open/`) is not part of the public copy.
- Owner: Kamil Jan. Second user: Partner Example (Windows).
- Commands: `python3 -m worktime <cmd>` (Windows: `python -m worktime <cmd>`). Directories (defaults):
  data `~/.local/share/worktime`, state `~/.local/state/worktime`, config `~/.config/worktime`.
- Health at a glance: `python3 -m worktime doctor` (OK/UWAGA/BŁĄD per source, canary, ledger, heartbeat; exit 2 on error) and the GUI tab "Zespół".

## Sync failing
Symptoms: desktop notice "Czas pracy: synchronizacja nie działa", tab "Zespół" red (no run for > X h, `ok=false`, or problems), `worktime sync` exits 2.
1. `cat ~/.local/state/worktime/heartbeat.json` -> `error`, `last_ok_at`, `last_push_at`, `push_pending`, `flags`.
2. `python3 -m worktime doctor` -> which row is red (source, canary, "rejestr", "strażnik (heartbeat)").
3. Run once by hand to see the error: `python3 -m worktime sync` (add `--no-push` to separate measuring from the network).
4. Match the message (`worktime/sync.py`):

| Message | Cause | Action |
|---|---|---|
| `brak sync.remote w machine.json` | remote not set | `setup --person KEY --remote URL` or edit `machine.json` |
| `git fetch: ...` / auth error | token missing or expired in the env var `sync.secret_name` (default `GITHUB_Token`); the scheduled task must have it | provide the variable to the timer (Linux: `--sync-wrapper`; Windows: without the variable git uses Git Credential Manager — sign in once), run again |
| `repo danych ... jest PUBLICZNE` | the data repository is public on GitHub | nothing was pushed; make it private or point `sync.remote` at a private one (README "Team sync") |
| `nie da się teraz sprawdzić, czy repo danych ... jest prywatne` | GitHub API rate limit, outage or no network | nothing was pushed, the data waits; next tick asks again. Only if the repo is known private and the API stays down: `WORKTIME_UNVERIFIED_REMOTE_OK=1` in the sync's environment (ADR-0012) |
| `nie rozpoznaję adresu repo danych ...` | URL form, IP address or ssh alias the check cannot resolve | use `https://github.com/<owner>/<repo>.git` or `git@github.com:<owner>/<repo>.git` |
| `push odrzucony 3x` | remote moved 3 times or rejected the push | run again; check branch protection on `data` and the token's write access |
| `gałąź data zawiera dowiązanie symboliczne ...` | someone committed a symlink under `data/` | nothing was written; the remote owner removes the symlink from branch `data` |
| flag `mój folder na gałęzi data zmieniony poza tą maszyną` | the own folder on the remote differs from the last push (`pushed.jsonl`) | it was restored from the local ledger; find who pushed: `git -C ~/.local/share/worktime/data-repo log -- data/<person>` |
| other person: `... odrzucony (...)`, `przerwany łańcuch`, `commit autora ... zmienił folder` | their file failed schema validation, chain or author check | tell them; do not edit their folder; ADR-0002 |
| lock timeout | another run holds `sync.lock` (600 s) or `run.lock` (300 s) | wait; a stuck process: end it, the lock is released with the process |

5. Timers: Linux `systemctl --user list-timers | grep worktime`, `journalctl --user -u worktime-sync.service -n 50`;
   Windows: Task Scheduler task `worktime-sync` (last run result).
6. Stop sharing temporarily: `sync.enabled=false` in `machine.json`. Counting and reports keep working.

## GUI does not open
1. `python3 -m worktime ui --dry-run` prints the server command, browser and state file.
2. Logs: `~/.local/state/worktime/ui.out` (server stdout/stderr, startup errors) and `ui.log` (refused requests, errors; rotating).
3. `python3 -m worktime ui stop`, then open the shortcut again (or `python3 -m worktime ui --open`). State file: `ui.json` (pid, port, instance).
4. Page says "brak lub zły token" (403): the page is from a previous server instance; reload the window.
5. No Chromium-family browser: it opens in the default browser. The shortcut must call `worktime ui --open` (`tests/test_launcher.py`); recreate it with `setup`.
6. Windows: the shortcut runs `pythonw.exe -m worktime ui --open` in the repo folder; re-create it with `python -m worktime setup --person KEY --no-schedule`.

## Manual timer
- `worktime start --project KEY --note "..."`, `worktime stop`. Running timer file: `data_dir/active.json`.
- "already running": `worktime stop` or `worktime stop --discard`.
- Forgot to stop (> X h): `worktime stop --to HH:MM` (real end time) or `--discard`. On any error the timer stays; nothing is lost.
- A mistaken entry: `worktime list`, `worktime delete ID --reason "..."` (tombstone; the trace stays).

## Restore from a bundle
`sync.maybe_bundle` writes `~/.local/state/worktime/backups/data-YYYYMMDD.bundle` (git bundle of the data clone) at most weekly and keeps the last 8.
- Your own hours do not depend on it: `ledger.jsonl` is the source and `publish` rebuilds your folder from it. The bundle matters for the OTHER person's folder or if the remote is lost.
- Broken local clone: `mv ~/.local/share/worktime/data-repo ~/data-repo.bad`, then
  `git clone ~/.local/state/worktime/backups/data-YYYYMMDD.bundle ~/.local/share/worktime/data-repo`; the next `worktime sync` points `origin` back at `sync.remote` and resets to it.
- Remote lost: the owner of the new remote pushes the bundle's `data` branch: `git -C <restored clone> push <new remote> HEAD:refs/heads/data`, then each person runs `worktime sync`.
- `ledger.jsonl` is copied weekly next to the bundle as `backups/ledger-YYYYMMDD.jsonl` (`sync.maybe_bundle`, last 8 kept). Restore = copy it back to the data dir, then `worktime doctor` (chain must be green).
- Last restore test: 2026-11-21 — `tests/test_sync.py::test_backup_restores_data_branch_and_ledger` (clone from bundle + ledger copy verifies); runs in CI on Linux and Windows.
- The GUI assumes one person per OS account: any local account can read `/` (token) and `/api/state` on 127.0.0.1.
- Ledger chain broken ("rejestr" red in doctor): do not edit by hand; restore the file from a copy and report which record number is named.

## Who counts what (two machines)
Each machine counts only its own person's time from its own transcripts; the other person's files on the data branch
are read for display only (Zespół, team totals) and are validated strictly: a bad or foreign file is named under
"Uwagi" and never changes local numbers (CP5). Local code changes on one machine (e.g. a Windows fix) stop automatic
updates there ("aktualizacja: skipped ..." in Zespół › Uwagi, together with "kod <commit>"), they do not touch the other
machine; only a merged PR with a green Quality Gate (Linux + Windows jobs) reaches both. Zespół › "Mapowanie
(ostatnie 7 dni)" shows per person what was mapped to each company (certain / only probable) and how many session files
and how much time have no company; Sprawdzenie › "bez firmy (7 dni)" names the local folders (they are never pushed). You measure only the companies in the list (own work is not billed): top-level `"unclaimed_ok": true` in
`machine.json` turns that warning into ok; the hours stay in the detail.

## Adding a company (ADR-0009)
GUI › Firmy › Dodaj firmę: name -> "Zaproponuj mapowanie" (local repos and keywords) -> edit -> "Podgląd godzin (7 dni)"
(first run up to 3 min, measured 82 s on the laptop; later about 5 s) -> "Zapisz firmę". The partner gets it with the next sync (up to N min). CLI:
`python3 -m worktime project add KEY --client "Name" --start YYYY-MM-DDT00:00:00Z --keywords a,b`. A bad shared file is
skipped and named in `doctor` › "firmy wspólne". A company that came from the other machine counts here from the moment
this machine first saw it (`state_dir/shared-seen.json`), whatever start the file says; to bill earlier days, add it on
your own machine. Both people added the same key at once: the first push wins, yours stays as
`state_dir/projects-outbox/<key>.json.conflict` and `doctor` names it (pick a new key, delete the `.conflict` file).
`team.json` without persons: companies from the data branch are skipped (authors cannot be checked). Editing or
archiving a shared company: copy it into `projects/` by PR (code wins on the key) until B22.

## Update
Automatic since ADR-0009 for our own checkouts (`origin` = `sync.remote`); a clone of the public copy updates
automatically only with `"auto_update": true` (ADR-0012), otherwise by the manual steps below. Each such sync tick fast-forwards the checkout to `origin/stable` (in the original repository moved by CI only after a green
Quality Gate on a merged PR; in the public copy moved by each release after the owner's export gates), copies the ledger to `backups/pre-update-ledger-*.jsonl` first, and the GUI restarts by
itself. After the fast-forward a fresh interpreter must import the code; if not, the checkout goes back to the previous
commit, that commit is remembered as bad (`state_dir/update.json` › `bad`) and a desktop notice says so. `doctor` row
"aktualizacja kodu" shows the last result; "wstrzymana: lokalne zmiany" = someone edited the checkout (commit it or
`git checkout -- .`). Off switch: top-level `"auto_update": false` in `machine.json`. The manual steps below stay for
the first update to this version and for a machine with auto-update off; `worktime update` reads the same `stable`.
After updating to ADR-0012: a checkout whose `origin` is not the team's `sync.remote` (code and data in different
repositories) shows "kod z upstreamu" in that doctor row and no longer updates by itself; set `"auto_update": true`
in its `machine.json` if it should.

**Bad release on `stable`** (imports fine, wrong behaviour): revert the PR on `main` by a new PR; after its green Quality
Gate CI moves `stable` forward to the revert and every machine takes it on the next tick. Faster on one machine:
`"auto_update": false`, then `git checkout <previous commit>` (a detached checkout is never auto-updated) and later
`git checkout main` + `"auto_update": true`. The `stable` job fails red (Actions) when main was rewritten or a commit has
no merged PR: then `stable` stays where it was, clients keep the old code.

0. When the update changes attribution rules (an ADR says so), first:
   `python3 -m worktime ui stop` (an old UI keeps rewriting the scan cache) and
   a copy of the ledger, from the checkout, on Linux and Windows alike (`python` on Windows):
   `python3 -c "import shutil,time;from worktime import config as c;d=c.state_dir()/'backups';d.mkdir(parents=True,exist_ok=True);shutil.copy2(c.data_dir()/'ledger.jsonl',d/time.strftime('pre-update-ledger-%Y%m%d-%H%M.jsonl'))"`
   (it honours `WORKTIME_DATA` / `WORKTIME_STATE`; the name does not match the `ledger-*.jsonl` rotation, so it
   never pushes a weekly copy out). The sync timer freezes finished days with whichever rules run.
1. `python3 -m worktime update` lists incoming commits (nothing is applied): from `origin/stable` on this version, from `origin/main` on code older than ADR-0009 - both are merged code.
2. Read them; then `python3 -m worktime update --yes` (fast-forward only; fails if the checkout has local changes).
3. `python3 -m worktime doctor`. Schema changes to pushed files must reach both persons before anyone writes the new field (ADR-0005).
4. Rollback: `git checkout <previous commit>` in the code checkout. Days frozen automatically while the newer rules ran stay in the ledger;
   a differing recompute comes back as a "korekta" proposal (ADR-0003). A changed `CACHE_VERSION` means one full rescan.
   Do not copy the step-0 ledger back after a sync published newer days: the data branch already has them. It is
   for a failed update before any sync; then stop the timers, restore it, and start them again.

## Publish the public copy (ADR-0012)
Original team only: the export tool is not part of the public copy (a fork publishes its own way).
The public repository (`worktime-open`) is built only by `tools/publish_open/publish.py`; never push this repo there.
1. Merged change on `main` of this repo, clean checkout of the current `origin/main` (`git status` empty; the tool
   fetches `origin main` itself and refuses any other commit, older ones too).
2. Clone the public repo into an empty `<dir>` and empty its tree, so each release is a commit ON TOP of its history
   (strangers' machines update only by fast-forward) and files removed here disappear there:
   `git clone <public URL> <dir> && git -C <dir> rm -r -q --ignore-unmatch .` (keeps `.git`).
3. `python3 tools/publish_open/publish.py <dir>` (docker needed for gitleaks). Required: exit 0,
   `RESULT: publishable` and the printed `source commit`. Exit 3 = a test copy (`--allow-unmerged` or `--no-gitleaks`):
   never publish it. Any `GATE ... FAILED` = fix here (or add the name to `deny.txt`) and rerun.
4. `cd <dir> && git add -A && git commit -m "export of <source commit>" && git push --atomic origin HEAD:main HEAD:stable`
   (`--atomic`: both refs move or neither; no `--force`: a rejected push means the public history moved).
   No GitHub Actions run on the public copy (its CI workflows are not exported): this local run is the gate. Machines with
   `"auto_update": true` take it on their next tick.
5. Clients in `projects/*.json` (key, name, label, domains, keywords, folder names, owner/repo) are added to the leak scan by the tool.
   A partner or client name that has no project file: add it to `tools/publish_open/deny.txt` in the same PR.

**Rollback:** a bad public release = a NEW release on top: revert the change here (PR), export again (steps 1-4).
Never move `stable` back: machines that already took the bad commit would stay on it (fast-forward only).
**Leak** (name, number, secret) in the public history: make the repo private at once, rotate any secret, then
rebuild the history from a clean export (force-push of one fresh commit; deleting a file in a new commit leaves it
in history). Forks and clones made before keep the old history, and GitHub may serve old commits by sha for a
while: ask GitHub Support to purge cached views, and treat any leaked secret as public (rotation is the only
fix). After a rewrite no machine updates by itself: announce it in the README of the public repo; each
clone runs `git fetch origin && git reset --hard origin/stable` once (their config lives outside the checkout).

## Adding a client domain
`projects/<key>.json › domains` makes billed time (ADR-0008). Before adding one, check it is the client's own domain: a
mass mail or hosting provider (gmail.com, wp.pl, vercel.app, ...) must be in `SHARED_DOMAINS` or `PUBLIC_SUFFIXES`
(`worktime/attribution.py`); add it there first, in a PR, if it is missing.

## Uninstall (Odinstalowanie)
- Linux: `systemctl --user disable --now worktime-sync.timer worktime-report.timer worktime-net.timer`; remove `~/.config/systemd/user/worktime-*`, `~/.local/share/applications/worktime.desktop`, the desktop shortcut; `systemctl --user daemon-reload`.
- Windows: `Unregister-ScheduledTask -TaskName worktime-sync`; delete the desktop shortcut "Czas pracy.lnk".
- macOS: `for j in sync report net; do launchctl bootout gui/$(id -u)/local.worktime.$j; done`, then delete
  `~/Library/LaunchAgents/local.worktime.*.plist` (logs: `~/Library/Logs/worktime-*.log`).
- Data: delete the three directories only after exporting reports. Changing the person of a machine = delete `machine.json` deliberately (`setup.build_machine` refuses otherwise).

## Activity sources off (kill switch)
Remove `activity` from `machine.json` (or set its lists empty). Nothing else changes: activity is computed at report time only.

## Network-loss section (ADR-0007)
- Probe on (machine installed before ADR-0007): run `worktime setup` again (writes `worktime-net.service/.timer`), or, when the
  units exist, `systemctl --user enable --now worktime-net.timer`. Check: `systemctl --user list-timers worktime-net.timer`.
- Probe off: `systemctl --user disable --now worktime-net.timer` (the section then says "sonda: unavailable"; nothing else changes).
- Status `sieć: sonda unavailable ... h temu`: the timer stopped (no sample for > X h); `systemctl --user status worktime-net.timer`.
- Status `sieć: Wi-Fi unavailable brak wpisów wpa_supplicant`: the user cannot read the system journal (`groups` lacks
  `systemd-journal`/`adm`) or the machine uses iwd; the Wi-Fi column is then not measured, not zero.
- Numbers look too high: check the status rows `sieć: *` in the report; "presence unavailable" means link/probe were counted
  over whole session spans. Suspends are excluded only through presence.
- Cache rebuild: delete `~/.local/share/worktime/netloss-cache.json` (next report re-reads transcripts of the last 35 days,
  ~15 s on the laptop, 2026-11-22).

## Agent cost at API prices (ADR-0010)
- Status `koszt: cennik error`: `pricing.json` is invalid (the detail names the field); only the cost section is dropped.
- "Bez ceny: N wiadomości (model: n)": that model id is missing from `pricing.json` › `models`; add it with its list price
  (USD per million tokens, cache writes 1.25x input for 5 min, 2x for X h) and set `as_of`. `<synthetic>` stays unpriced.
- Limit percentage off: re-measure (USD of one window / percentage points of the weekly limit it used) and edit
  `weekly_limit.usd_per_weekly_pct`; it is an estimate, labelled "(szac.)".
- Cache rebuild: delete `~/.local/share/worktime/usage-cache.json` (cold read of all transcripts: ~11 s on the laptop,
  2026-11-23).

## GitHub Actions cost (ADR-0011)
- Refresh: `cd ~/infisical && python3 infisical_bridge.py run --secrets GITHUB_Token -- worktime ci-sync` (laptop). Exit 1 =
  a repo or the billing call failed (the line says which; what was read is saved, run again to continue), 2 = no token or
  no repo. Billing the token may not read is status `unavailable` with exit 0 (minutes and list price are complete).
- A cold sync reads one jobs list per run (~1 s each; Summit had ~N runs in 30 days): it saves after every repo and
  keeps partial progress on an error, so a rerun continues. A later `--since` never deletes older cached runs.
- Status `koszt CI: GitHub Actions unavailable`: no cache yet, run `ci-sync`. `koszt CI ... error`: `ci-pricing.json` is
  invalid (the detail names the field).
- "billing GitHub niedostępny tym tokenem [NIEPEWNE]": the token cannot read `settings/billing/usage` of that account (needs
  a token of the account owner on the enhanced billing platform; the exact fine-grained permission is not on the REST docs
  page, checked 2026-11-28). Minutes and list price still work.
- "tydzień z >= 1000 runów (limit API), zakres nie rozszerzony": GitHub returned its maximum for one week, so runs past it
  were never listed; status is error and the read range stays as it was. Check the repo's runs by hand (no workaround in
  the tool yet).
- Empty `ci_minutes` cells: that day is outside the range fully read for every repo of the project (new repo, failed or
  never-run sync). Run `ci-sync --since <day>`; the report line "Odczytane dni" shows the range.
- Prices changed: edit `ci-pricing.json` (repo root) (`skus`: USD per minute, `as_of`, `source`) from
  docs.github.com/en/billing/reference/actions-runner-pricing. A new runner label shows as "bez ceny" until `ci_cost._STANDARD`
  knows it (labels are code: they decide which SKU a job is, not a price).
- Cache rebuild: delete `~/.local/share/worktime/ci-cache.json` (next sync reads every run's jobs again: ~1 request per run).

## Common failures
| Symptom | First step |
|---|---|
| Day shows X h although you worked | `worktime doctor` row "mapowanie KEY": 0 certain sessions -> set `--project-path KEY=PATH` in `setup`; `worktime attribution --project KEY` |
| Canary row red | transcript format changed or rules edited: `tests/` then `rules.py`; do not bill until resolved |
| "dziura w pomiarze" flag | commits without measured time nearby: add a manual entry or ignore consciously |
| Rows "korekta" in the proposal | recompute differs from an accepted day: `worktime proposal list`, accept or reject |
| doctor "obecność (świeżość)" red | presence timer: `systemctl --user status bsm-presence.timer`; the check only fails while transcripts show activity in the last N min |
| doctor "raport dzienny" red | `systemctl --user status worktime-report.service`, `journalctl --user -u worktime-report.service`; Windows: no daily report is scheduled, so the row appears only after a full `worktime report` (all projects) wrote `state_dir/report-last.json`; a one-project report writes no trace; yellow "brak śladu uruchomienia raportu" on Linux = `worktime-report.service` never ran (a fresh manual report does not count): `systemctl --user enable --now worktime-report.timer` |
| doctor "dni tylko prawdopodobne" | `worktime attribution --project KEY` for that day, then `worktime tag` or a manual entry |
| doctor "propozycje czekają" | `worktime proposal list`, accept or reject |
| Report source "aktywność:poczta:..." unavailable | the secret env var is missing in that run: report timer needs the wrapper (`setup --sync-wrapper`); `error OSError` = network/host |
| doctor "aktywność (źródła)" | a configured activity source did not read in the last report: `worktime suggest` prints which and why (class only); certain hours are unaffected |
| doctor "konfiguracja" | `machine.json` has a top-level key this version does not know: newer worktime on this machine (`worktime update`) or a typo; the key is kept and ignored |
| Time zone error on Windows | `pip install tzdata` |
| Hours of the other person missing | their heartbeat in "Zespół"; their last push; `worktime sync` on your side to refresh the clone |
