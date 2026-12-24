# worktime

Counts the hours of people and of their AI agents (Claude Code) per client project, for billing. For freelancers
and small teams who bill clients and work with Claude Code. Python standard library only, no dependencies.
**The window, the reports and the command messages are in Polish** (`docs/GLOSSARY.md` translates the terms).

```
Acme: Ty 0:46, agenci 0:48, suma 1:34, zegarowo 1:13 (rozliczane: suma (Ty + agenci))
Harbor: Ty 0:21, agenci 0:15, suma 0:36, zegarowo 0:27 (rozliczane: suma (Ty + agenci))
```

That is: per client, your time (`Ty`), agent time (`agenci`), the sum, and the elapsed time (`zegarowo`); the part in
brackets says which one is billed. Each client also gets CSV files and a Markdown report.

## Try it on sample data (one minute, changes nothing)

Needs Git and Python 3.11+. Ubuntu / Debian:

<!-- ci: readme-linux -->
```bash
sudo apt-get update
sudo apt-get install -y git python3
git clone https://github.com/kamiljan11/worktime-open.git ~/src/worktime
cd ~/src/worktime
python3 examples/demo/run.py
```

Windows (PowerShell; install [Git](https://git-scm.com/downloads/win) and [Python](https://www.python.org/downloads/)
first; checked against their documentation, **not run on Windows for this README**):

```powershell
git clone https://github.com/kamiljan11/worktime-open.git
cd worktime-open
python -m pip install --user tzdata
python examples/demo/run.py
```

You see the two lines above and the paths of the report files. The sessions and the clients are invented
(`examples/demo/`). The demo reads none of your sessions, installs no timer and writes only to
`<temp folder>/worktime-demo`. The window: `python3 examples/demo/run.py ui --open`, and
`python3 examples/demo/run.py ui stop` to close it.

## Set it up for your own clients

Opening this repo in Claude Code? Ask it to "set up worktime for me": `AGENTS.md` is the step-by-step it follows.
By hand, on Linux or macOS, in the folder you cloned (the key `ola` is you; change it in both files and commands):

<!-- ci: readme-linux -->
```bash
mkdir -p ~/.config/worktime/projects
cp examples/team.json ~/.config/worktime/team.json
cp examples/projects/acme.json ~/.config/worktime/projects/acme.json
python3 -m worktime setup --person ola --dry-run
```

On Windows:

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\.config\worktime\projects"
Copy-Item examples\team.json "$env:USERPROFILE\.config\worktime\team.json"
Copy-Item examples\projects\acme.json "$env:USERPROFILE\.config\worktime\projects\acme.json"
python -m worktime setup --person ola --dry-run
```

Then edit the two files before going on:

- `team.json`: yourself in `persons` (name, the author name(s) you use in `git log`). The key is what `--person` takes.
- `projects/<key>.json`, one file per client (the file name must equal `key`): `path_names` = names of the folders
  you work in for that client; `start` = when counting starts (UTC, like `2026-11-01T00:00:00Z`); `timezone` = your
  IANA zone, e.g. `Europe/Oslo` (it decides where a day starts). Field rules: `worktime/config.py`.

Read the plan printed by `--dry-run` and [what `setup` installs](#what-setup-installs-read-before-running-it). Then:

```bash
python3 -m worktime setup --person ola   # without systemd add --no-schedule
python3 -m worktime report               # hours per client
python3 -m worktime ui --open            # the window
python3 -m worktime doctor               # what is found, what is missing
```

Past days arrive as a proposal (`python3 -m worktime proposal list`, then `accept`); nothing is billed before that.

Your config lives outside the code (`~/.config/worktime/`, Windows `%USERPROFILE%\.config\worktime\`), so updates
keep applying. **What it reads:** Claude Code transcripts in `~/.claude/projects`, git commits of your project
folders, and, only if you switch them on, browser history, sent-mail headers and a calendar. **What it sends:** by
default no work data; the network contacts are listed under "What `setup` installs" below. **Rights:** your own user account, no administrator.
**Remove:** `docs/RUNBOOK.md` › "Uninstall", then delete the code folder.

A session counts for a client when its folder, a file or repo it touches, or a prompt naming the client points there
(`docs/adr/0004`, `docs/adr/0008`). Check with `python3 -m worktime attribution`.

## If something goes wrong

| You see | Way out |
|---|---|
| `git: command not found` | Install Git (first commands above). |
| `cp: cannot create regular file ... No such file or directory` | Run the `mkdir -p ~/.config/worktime/projects` line first. |
| `[BŁĄD] ... brak systemctl` from `setup` | No systemd here: run `setup` with `--no-schedule` and schedule by cron (`docs/PORTING.md`). |
| `UWAGA acme: nie znaleziono lokalnego repo` | The client's folder was not found: add `--project-path acme=/full/path`. |
| A report full of `0:00`, or `BŁĄD transkrypty: nie znaleziono katalogu` in `doctor` | No Claude Code sessions found for that client yet. Check `path_names` and `start`; other folder for transcripts: `WORKTIME_TRANSCRIPTS`. |
| `No module named pytest` (tests only) | `sudo apt install python3-pytest`, or `pip install pytest ruff` in a virtual environment. |

**Report a problem:** open an [issue](https://github.com/kamiljan11/worktime-open/issues) (leave out client names and
paths), or write to hello@kamiljan.com. Licence: [MIT](LICENSE).

## What `setup` installs (read before running it)
To remove it again: `docs/RUNBOOK.md` › "Uninstall" (per system). macOS has not been tried on a real Mac.

`setup` is idempotent and never needs a token. It writes `~/.config/worktime/machine.json`, detects local checkouts of
the projects you are a member of (`--project-path KEY=PATH`, `--scan-root DIR`), backfills the past as a proposal
(nothing is billed until you accept it), and per system:

| System | Scheduler (`--no-schedule` skips) | Shortcut (`--no-shortcut` skips) |
|---|---|---|
| Linux with systemd | user timers: `worktime-sync` every 15 min, `worktime-report` daily 23:50, `worktime-net` every 5 min | "Czas pracy" `.desktop` |
| Windows | Task Scheduler task `worktime-sync` every 15 min and once at 23:50 (a sync run, not the daily report; no daily-report or network-probe timer yet) | "Czas pracy" `.lnk` |
| macOS | LaunchAgents `local.worktime.{sync,report,net}` (same schedule; generated and unit-tested, not yet run on a real Mac) | none: `python3 -m worktime ui --open` |
| Linux without systemd, other | setup stops with an error and the cron lines to use (`docs/PORTING.md`) | `.desktop` |

`worktime-net` is a connectivity probe: one HTTPS request to `api.anthropic.com` every 5 minutes, only to measure time lost
to network outages (ADR-0007). Windows without a time-zone database: setup runs `pip install --user tzdata` (network).
With `--remote`, setup and every push ask GitHub anonymously (`GET api.github.com/repos/<owner>/<repo>`) whether the
data repository is public and refuse it if so. When GitHub cannot answer (rate limit, outage, no network) the push waits
for the next tick: the data stays on the machine. Git `insteadOf` rewrites and ssh host aliases (`Host work` + `HostName github.com`) are resolved first;
every ssh form git accepts (`git+ssh://`, `[host]:path`, ...) is read, a wiki remote (`o/r.wiki.git`) is checked
as its repo, and a GitHub URL or a URL form that still cannot be read (`ext::`, unknown schemes) is refused with the
form to use. A remote given by IP address, an ssh alias of another GitHub host (gist), or an ssh remote whose real host ssh cannot name (`ssh -G`, with your
`core.sshCommand` / `GIT_SSH_COMMAND` options), is refused the same way. Remotes on other hosts (GitLab, your own server) are not checked: make sure they are private. If you know the
repository is private and GitHub's API stays unreachable, `WORKTIME_UNVERIFIED_REMOTE_OK=1` in the environment of
the sync lets an unverifiable remote through (a remote GitHub reports as public is never let through).

## Team sync (optional)

Each person runs `setup --person <key> --remote <URL>` where URL is your team's own **private** repository (create an
empty one; everyone needs write access). It receives per-day hours, manual-entry notes and company names on its `data`
branch. **Never use a public repository and never this code repository's public upstream**: worktime refuses a GitHub
repository that answers as public. Show each person the table in `docs/PRIVACY.md` before their first sync.
Git credentials: the env variable named in `sync.secret_name` (Linux: `--sync-wrapper`), otherwise git's own
credential helper (Git Credential Manager on Windows, Keychain on macOS; sign in once with `git fetch` on the URL).
New companies added in the window (Firmy › Dodaj firmę) or with `project add` reach the others with the next sync.
`team.json` does not travel: give every member the same `team.json` (and the starting `projects/`) for their own
`~/.config/worktime/`, as AGENTS.md step 2 describes.

## Updates

The code updates only from the `stable` branch of the repository you cloned, and only by fast-forward (ADR-0009). In
the original repository CI moves `stable` after a green check; in the public copy CI only runs the tests: `stable` moves with each
release, after the owner's local export gates (leak scan, gitleaks, the full test suite). A team that keeps its own
private copy of the code creates `stable` once (`git push origin main:stable`) and moves it only after its own tests pass
(`python3 -m pytest -q`); a bad release is undone by pushing a fixed commit on top, never by moving `stable` back. If you cloned the public upstream, updates are manual by default: `python3 -m worktime update`
shows the new commits, `--yes` applies them. `setup --auto-update` (or `"auto_update": true` in `machine.json`) lets each
sync tick do it: then new code from the upstream's `stable` runs on your machine without review, so only turn it on if
you trust the upstream's owner (a compromised upstream account would reach every opted-in machine). A team that keeps code and data in its own repository updates automatically; `"auto_update": false`
turns that off. Local edits to tracked files pause automatic updates; keep your config in `~/.config/worktime/` instead.

## Commands

`python3 -m worktime <command>` (or `bin/worktime`). Exit codes: 0 ok, 1 user error, 2 a source or sync failed.

| Command | What it does |
|---|---|
| `report [--project KEY\|all] [--since D] [--until ISO] [--no-freeze] [--out DIR]` | measure, freeze finished days, write `<key>-daily.csv`, `-probable.csv`, `-prior.csv`, `-report.md` |
| `ci-sync [--since D] [--repo github.com/o/n] [--days N]` | network: read GitHub Actions runs/jobs and billing usage of the projects' repos into `ci-cache.json` (token from env, see "GitHub Actions minutes and list price") |
| `add --from HH:MM [--to HH:MM \| --hours H] [--date D] --note ... [--type spotkanie\|telefon\|"praca offline"] [--confirm-overlap]` | add a manual entry (project-local time; no overlap with your other entries) |
| `start` / `stop [--to HH:MM] [--discard]` | manual timer; a timer over 16 h needs `--to` or `--discard` |
| `delete ID [--reason ...]` | tombstone a manual entry (the trace stays in the ledger) |
| `list [--project KEY]` | list active manual entries |
| `project add\|list\|show\|archive [KEY]` | `add` writes a company (with team sync it reaches the others with the next sync, ADR-0009; `--start` like `2026-11-01T00:00:00Z`); companies in code live in `projects/<key>.json` |
| `tag SESSION TARGET` | assign a whole session to a project, `@internal` or `none` (local) |
| `attribution [--project KEY] [--top N]` | sessions with attributed time and the reasons |
| `proposal list\|accept\|reject [IDS] [--all]` | backfill and correction rows waiting for the person's decision |
| `sync [--no-push]` | one watchdog tick: measure, freeze, export aggregates, push to the `data` branch |
| `doctor [--json]` | source coverage, canary, ledger chain, heartbeat, presence freshness, daily report, days with only probable time, proposals waiting > 3 days |
| `suggest [--project KEY] [--since D]` | manual-entry suggestions from sent mail and calendar (prints `worktime add` lines; adds nothing) |
| `setup --person KEY ...` | configure this machine (see above) |
| `update [--yes]` | show incoming code commits from `origin/stable`; apply only fast-forward and only with `--yes` (see "Updates") |
| `ui [stop] [--open] [--port N] [--dry-run]` | local window on 127.0.0.1 (see "GUI") |

## Sync settings

Optional. In `~/.config/worktime/machine.json`:

```json
{ "person": "kamil", "sync": { "remote": "https://github.com/<owner>/<repo>.git", "branch": "data",
                                 "secret_name": "GITHUB_Token", "enabled": true } }
```

- `setup --remote URL` writes `sync.remote` (a private repository, see "Team sync"). The branch `data` is kept in a
  separate clone under the data directory; the code checkout is not touched by the data exchange. Each person writes
  only `data/<person>/`.
- The token is read from the environment variable named by `sync.secret_name` and passed to git through a credential helper
  (never in argv or `.git/config`). Under an Infisical-style secret bridge, wrap the command, e.g.
  `setup --sync-wrapper "python3 ~/infisical/infisical_bridge.py run --secrets GITHUB_Token --"` (Linux units only).
- `sync.push_command` (list of argv items with `{repo}`, `{remote}`, `{branch}`, `{secret}`) replaces plain `git push`.
  It must be exactly `git -C {repo} push [-q|-v|-f|--force-with-lease|--atomic|-u] <target> [refspecs]` with target
  `{remote}` or an address (which passes the same public-repo check), and `sync.push_cwd` empty. Any other form
  (a shell, a script, `-c`, other options, a remote name) cannot be read and is refused unless
  `WORKTIME_UNVERIFIED_REMOTE_OK=1` (then where it pushes is yours to keep private).
- Decision and controls: `docs/adr/0002-data-exchange-via-git-data-branch.md`. Failure handling: `docs/RUNBOOK.md`.
- New companies (GUI › Firmy › Dodaj firmę) travel on the same branch as `projects/<key>.json`; code updates: see
  "Updates" (the GUI restarts by itself after one). Measuring only the listed companies (own work not billed): top-level `"unclaimed_ok": true` makes
  doctor's "bez firmy" ok (hours still shown). Decision: `docs/adr/0009-shared-companies-and-auto-update.md`.

## GUI

Desktop shortcut or `python3 -m worktime ui --open`: a stdlib server on 127.0.0.1 and a browser app window (Brave/Chromium on
Linux, Edge on Windows, default browser as fallback). Tabs: Dziś, Firmy, Koszty, Okresy, Zespół, Wpisy ręczne, Propozycja do
akceptacji, Sprawdzenie, Eksport. Firmy › "Skąd są zatwierdzone dni" reads the ledger per period: days frozen by
themselves vs accepted from a proposal (their hours, probable apart), days a correction replaced and by how much,
rows still waiting (`store.acceptance_history`, `/api/proposal` › `history`). Security model: `docs/adr/0001-local-gui-stdlib-server-browser-app-window.md`.

## Output per day

`<key>-daily.csv` has, per day: status (`zatwierdzony`, `w toku`, `propozycja`), human, agent, sum, wallclock and agent-session
time in hours, manual and switching time, the same in seconds, commits, method, reason codes, hashed sessions, commit shas, flags.
Cost columns are appended at the end: `api_usd`, `weekly_limit_pct_est` (ADR-0010), then `ci_minutes`, `ci_list_usd` (ADR-0011; only on
rows of billed days, empty when the day was not fully read, unpriced minutes left out of `ci_list_usd`).
- `sum = human + agent` double counts time when both work at once; `wallclock` is the union, so the overlap is visible.
- The billed number is chosen per project by `billing_basis`: `sum`, `wallclock` or `human`.
- Days are calendar days in the project time zone. One human minute is billed to at most one project; minutes moved away are `switching_s`.
- Manual entries are always counted, regardless of the project start.
- `probable` time (keyword evidence only) is written to `<key>-probable.csv` and never added to the billed rows.
- A tool call that names a client domain from `projects/<key>.json › domains` (a mail to `x@client.tld`, `dig client.tld`) is
  certain only in a turn whose own prompt names the project ("odpisz Summitowi"; "odpisz im" or "dzialaj" is not enough),
  probable otherwise (ADR-0008: a fetched page or file cannot write your prompt, so prompt injection cannot bill). Only the target of an action counts: the host of a fetched
  or opened URL, a recipient of a mail you send, the host of a network command (dig, curl, ssh, ...). A client name in a
  note, a search, a plan, a subagent prompt, a mail body or a query to another site does not. Never list a shared
  mail provider there.

## Probable activity outside Claude Code (optional)

Off by default. Turn on per machine in `machine.json` (ADR-0006); `projects/<key>.json › domains` lists client domains:

```json
"activity": {
  "browser_history": "auto",
  "mail": [{"host": "imap.zoho.eu", "user": "me@example.com", "secret_env": "MAIL_APP_PASSWORD", "folder": "Sent"}],
  "calendar": [{"url_env": "PRIVATE_ICS_URL"}]
}
```

- `browser_history`: `"auto"` = Brave/Chrome/Edge/Chromium profiles of this user (Linux incl. snap Brave, Windows, macOS; folders per system in `AGENTS.md` step 4) or a list of `History` files. Firefox and Safari are not read.
- `mail`: header-only (`Date`, `To`, `Cc`) from the Sent folder, read-only; the password comes from the env var named in `secret_env` (the Linux timer gets it through `setup --sync-wrapper`; macOS/Windows scheduled runs do not have it yet).
- `calendar`: private ICS address (https) from an env var; timed events whose title/location names the project or whose attendees are on its domain.
- Report: section "Aktywność poza Claude Code" + `<key>-activity.csv`; never billed, never pushed. `worktime suggest` prints the matching `worktime add` lines.
- Window/app focus is not tracked (deferred, BACKLOG B13).
- Requires this version on the machine: an older worktime (before forward-compatible `machine.json`) refuses the `activity` key. Try it first with `WORKTIME_CONFIG=<temp dir>`, never by editing the live file from a branch.

## Time lost to the network ("stracone przez sieć")

On by default, local only (ADR-0007). The report adds a section "Stracone przez sieć (NIE wliczone, NIE odjęte)" and
`<key>-network.csv` with, per day: API connection errors in Claude Code transcripts until the next reply (max 30 min, minus
the session's median reply time; "Ty" = your sessions, "agenci" = subagents), Wi-Fi drops (wpa_supplicant journal, Linux) and
failed connectivity probes (`worktime net-probe`, the `worktime-net.timer` every 5 min installed by `setup` on Linux). Wi-Fi,
probe and your own API waits count only while you were at an awake machine (presence) inside a Claude Code session of the
project. These are upper bounds: the billed hours are not reduced, deciding is yours. A machine installed before this
feature has no probe timer until `worktime setup` is run again (RUNBOOK › Network-loss); until then "sonda" shows as unavailable.

## Agents at API prices (comparison, not a bill)

On by default, local only (ADR-0010). The report adds a section "Koszt agentów w cenach API (porównanie, NIE rachunek)" and
two columns at the end of `<key>-daily.csv`: `api_usd` (what the project's agent messages of that day would cost on the paid
API) and `weekly_limit_pct_est` (the same as an estimated share of the weekly subscription limit). The GUI has a tab "Koszt
agentów" (whole project, billed period, current limit week, per day). A message counts for a project when it falls in a
certain span of that project, the same rule as time; probable cost is shown apart. Prices and the limit factor live in
`pricing.json` (`models`: USD per million tokens; `weekly_limit.usd_per_weekly_pct`: USD per 1 % of the limit, a measured
estimate; `reset_weekday`/`reset_hour_utc`: start of the limit week, Monday = 0). Edit the file when prices change; a model
missing from it is shown as "Bez ceny" and not added. Never pushed to the data branch.

## GitHub Actions minutes and list price (comparison, not the bill)

Local only (ADR-0011). `worktime ci-sync` fetches the jobs of every repo in `projects/<key>.json › repos`
(`github.com/owner/name`) since the project start (at most 30 days back by default; `--since RRRR-MM-DD`, extra
`--repo github.com/owner/name`, summary window `--days`) into `~/.local/share/worktime/ci-cache.json`. It needs a GitHub
token with read access to Actions in the env var named by `machine.json › sync.secret_name` (default `GITHUB_Token`), or
`GITHUB_TOKEN` / `GH_TOKEN`; with the Infisical bridge:
`python3 infisical_bridge.py run --secrets GITHUB_Token -- worktime ci-sync`. Reports and the GUI read only that cache (no
network): section "Koszt GitHub Actions (minuty i cena listowa)", columns `ci_minutes`, `ci_list_usd` at the end of
`<key>-daily.csv`, and a section of its own under the GUI tab "Koszty" (agents at API prices and CI minutes are listed apart, never summed: one is a comparison, the other a list price). Each job is rounded up to a whole minute and priced per
runner SKU from `ci-pricing.json` in the repo root (`source`, `as_of`; edit it there, the change reaches the other machine with
the code); public repos and self-hosted runners are $0 (minutes shown); larger
runners are "bez ceny". The list price is not the bill: the plan's included compute is account-wide, so the section also shows
what GitHub's billing API reports (gross, discount = included compute, net) when the token may read it, else "[NIEPEWNE]".
A day of a project counts as measured only when every repo of the project was fully read for it; otherwise its CSV cells
stay empty (a gap, never a 0). Not run by any timer.

## Data locations

Defaults (override with `WORKTIME_HOME`, `WORKTIME_DATA`, `WORKTIME_STATE`, `WORKTIME_CONFIG`, `WORKTIME_PROJECTS`; same layout on Windows under the user profile):

| Directory | Contents |
|---|---|
| `~/.config/worktime/` | `machine.json` (person, paths, sync) |
| `~/.local/share/worktime/` | `ledger.jsonl`, legacy `manual.jsonl`, `proposal.json`, `proposal-seen.json`, `rejected.jsonl`, `tags.jsonl`, `active.json` (timer), `scan-cache.json`, `netloss-cache.json`, `usage-cache.json`, `ci-cache.json` (GitHub Actions jobs + billing, ADR-0011), `data-repo/` (clone of the data branch), `reports/<key>/` |
| `~/.local/state/worktime/` | `heartbeat.json`, `report-last.json`, `net-probe.jsonl`, `pushed.jsonl`, `run.lock`, `sync.lock`, `ui.json`, `ui.log`, `ui.out`, `backups/` (weekly git bundles), `browser-profile/` |
| repo | `projects/*.json`, `team.json`, `ci-pricing.json` (GitHub Actions list prices), code |

## Known limits

- Presence (laptop in use) can only extend a prompt block; it never creates project time. Work away from the laptop needs a manual entry.
- The 5 min lead before a prompt is a flat estimate of reading and typing; the 15 min gap decides when a pause ends a block (`rules.py`).
- Probable human time is a topic heuristic: an upper-ish estimate to review, not billable time.
- Activity sources: a browser visit counts 1-15 min (Chromium often stores 0); a sent mail suggests 15 min before it; recurring calendar events count once; a text naming two projects is ignored.
- Transcripts belong to Claude Code and may be pruned; the daily run freezes finished days so history survives.
- Tamper-evident, not tamper-proof: a person who controls their machine can rebuild the ledger chain.
- Sync delay is up to one watchdog run (15 min); the other person's hours are only as fresh as their last push.

## Tests

`python3 -m pytest -q && ruff check worktime tests`

Docs: `docs/ARCHITECTURE.md`, `docs/GLOSSARY.md`, `docs/RUNBOOK.md`, `docs/PRIVACY.md`, `docs/CRITICAL-PATHS.md`, `docs/adr/`.
