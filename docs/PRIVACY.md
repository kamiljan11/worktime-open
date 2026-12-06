# PRIVACY — personal data inventory and processors

Scope: personal data of the persons who use worktime (today two: Kamil, Partner) and what is derived from their work
activity. Client project data is out of scope here except where a client name appears in a project key.
Sources of truth in code: `worktime/schema.py` (what may leave a machine), `worktime/sync.py` (what is pushed).

## Personal data we process

| Data | Where (file.field) | Purpose | Leaves the machine? | Retention | Processor | How to delete |
|---|---|---|---|---|---|---|
| Name, GitHub login, git author names | `team.json` › `persons.<key>.{name,github,git_authors}` | map commits and data-branch commits to a person | yes: committed to the code repo (private repo, checked 2026-11-21 via GitHub API) | while the person is on the team | GitHub | edit `team.json` via PR; git history keeps old versions |
| Hours per day and project (seconds), commit counts and short commit shas, reason codes, hashed session ids | `data/<person>/days.json` on the data branch | billing, cross-check between persons | yes: data branch of `sync.remote` | kept indefinitely (owner decision 2026-11-22) | GitHub (git hosting) | see "Deleting a person" |
| Manual entries: project, from/to, type, note (<= 200 chars, path-like text scrubbed), author; deletions with reason | `data/<person>/manual.json` | billing of meetings/calls/offline work | yes | kept indefinitely (owner decision 2026-11-22) | GitHub | see "Deleting a person" |
| Ledger chain: record id, kind, hash, prev hash | `data/<person>/chain.json` | integrity check across machines | yes | as above | GitHub | as above |
| Heartbeat: person, machine id (default `<person>-<hostname>`), platform, Python version, last run/ok/push time, error text and flags (scrubbed; include the code commit and a stopped update: a fixed reason for skipped/disabled, only status + commit for error/rolled_back, never git or import stderr), and per company the number of transcript files with certain / only probable evidence in the last 7 days plus the number of files and the time with no company (counts only: no folder names, no paths) | `data/<person>/heartbeat.json`, local `state_dir/heartbeat.json` | detect a silent watchdog | yes (pushed copy) | overwritten each push; history stays in git | GitHub | as above |
| Commit author identity of data pushes | git commits on the data branch: `sync.author_name` or first `git_authors`; e-mail `sync.author_email` or `<person>@worktime.invalid` | attribute the push to the person | yes | git history | GitHub | history rewrite only |
| Probable activity: browser visits, sent-mail headers (Date/To/Cc), calendar events (start/end/summary/location/attendees) | read at report time from the person's own browser History (temporary copy, deleted), IMAP Sent folder, ICS URL; kept only as (start, duration, project key, source) in the local report `<key>-report.md` / `<key>-activity.csv` | show work outside Claude Code, suggest manual entries (ADR-0006) | **no** (never in `schema`, never pushed; URLs, titles, subjects and addresses are matched in memory and dropped) | the report files only, overwritten each run | the person's own mail/calendar provider (already holds the data; read-only access) | remove `activity` from `machine.json`, delete the report files |
| Network loss: times of API connection errors (class only, no text), Wi-Fi disconnect/connect times, probe results (ts, ok) | transcripts and the wpa_supplicant journal read at report time; `state_dir/net-probe.jsonl` (60 days), `data_dir/netloss-cache.json` (error time + gap, keyed by the transcript file's local path, which names the project folder); report section + `<key>-network.csv` | show time lost to the network (ADR-0007) | **no** (never in `schema`, never pushed; SSID/BSSID and error text are not kept) | probe log 60 days (pruned daily by age); cache rewritten each report | api.anthropic.com sees one TLS handshake every 5 min (no request, no data) | `systemctl --user disable --now worktime-net.timer`, delete the two files |
| Agents' token usage per message: message id, time, model name, token counts (no text) | transcripts read at report time; `data_dir/usage-cache.json` (keyed by the transcript file's local path, which names the project folder); report section, `<key>-daily.csv` columns `api_usd`/`weekly_limit_pct_est`, GUI tab "Koszty" | agents' work at API prices and as an estimated share of the weekly limit (ADR-0010) | **no** (never in `schema`, never pushed; export is not built) | cache rewritten each report | none | delete the cache file and the report files |
| Shared company (ADR-0009): client name, label, start/end, members, keywords, folder names, repo remote fragments, client domains | `projects/<key>.json` on the data branch, written from the GUI or `project add` | the same company counts on both machines | yes (whole file) | until removed from the branch; history stays in git | GitHub | B22 (today: remove the file by a commit on the data branch) |
| GitHub Actions jobs of the projects' repos: run id, job id, start, end, runner SKU; repo visibility; per-month billing usage of the account (minutes, gross/discount/net per repo name) | GitHub REST API, only on `worktime ci-sync` (token from env, never stored); `data_dir/ci-cache.json`; report section, `<key>-daily.csv` columns `ci_minutes`/`ci_list_usd`, GUI tab "Koszty", section "GitHub Actions" | CI minutes and list price per project, beside GitHub's own bill (ADR-0011) | **no** (never in `schema`, never pushed) | cache rewritten each sync; runs are kept until the file is deleted (a later `--since` never drops history) | GitHub (already the processor of the repos) | delete the cache file and the report files |
| Time intervals of human and agent work, tags, rejected proposals, local paths of repos, transcript content | local `ledger.jsonl` (`day` records), `tags.jsonl`, `rejected.jsonl`, `machine.json` | measuring and audit | **no** | until the person deletes the data directories | none | delete `~/.local/share/worktime`, `~/.local/state/worktime`, `~/.config/worktime` |

## What never leaves the machine

Enforced by `schema.validate` on export (`sync.export_docs`) and again on read (`sync.read_team`): unknown keys, path-like
text (`/home/..`, `C:\..`, `~/`) and non-token strings are rejected. Not exported: prompt text, transcript content,
working-directory and tool paths, raw session ids (only a 12-char hash), probable (`keyword`) evidence, presence data,
session tags, rejected proposals, the interval timestamps inside frozen days, probable activity (browser, mail, calendar). Transcripts are inspected while scanning
and reduced to counts and reason codes (`worktime/sources.py` docstring).

## Processors

| Processor | What it gets | Terms | Region |
|---|---|---|---|
| GitHub (remote of `sync.remote`) | the pushed JSON files above and commit metadata | standard GitHub terms of the owner's plan, private repo (owner decision 2026-11-22) | GitHub default |

Read-only sources the person configures (ADR-0006): their mail provider over IMAP and their calendar's private ICS address; worktime
sends them only the login and the request, nothing from worktime. Before setup writes a data remote and before every push,
worktime asks GitHub's public API anonymously whether that repository is public (`GET /repos/<owner>/<repo>`, no token,
no data; GitHub sees the repository name and the machine's IP); nothing is cached
(GitHub answers 404 also for a repo that does not exist yet) (ADR-0012). The URL is first resolved locally (`git ls-remote --get-url`,
`ssh -G <host>`): both read local config only. No other service receives data: the GUI listens on 127.0.0.1 only (ADR-0001), reports are written locally.

## Rules

- A new pushed field = a row in this table and an entry in `schema.ALLOWED_KEYS` in the same change.
- No raw transcript, prompt text or path in logs, CSV exports, issues or PRs. Fixtures use synthetic data.
- The git token is read from an environment variable and passed through a credential helper; it is never written to files (ADR-0002).

## Deleting a person (data branch)

1. In a clone of the remote, on branch `data`: `git rm -r data/<person>`, commit, push. The current tree no longer contains them.
2. The history still contains every earlier push. A full purge needs a history rewrite and force push of the `data` branch by the
   remote owner; `worktime sync` itself never forces. Every other clone, every backup bundle in `state_dir/backups/`
   (last 8, weekly) and every local `data-repo` keeps the old history until it is re-cloned or deleted.
3. Remove the person from `team.json` (PR) and from `members` in `projects/*.json`.
4. On the person's machine: stop the timers (`systemctl --user disable --now worktime-sync.timer worktime-report.timer`, or
   delete the Task Scheduler task `worktime-sync`) and delete the three local directories listed above.
5. Default retention is indefinite (owner decision 2026-11-22): nothing expires on its own. Steps 1-4 run only when a person
   asks to be removed or leaves. Without step 2, old versions stay in git history; the owner accepts this for a private
   two-person repo. Billing records already issued to a client may still be kept for accounting.

## Legal basis and consent

- Legal basis and retention (decided by Kamil, 2026-11-22): internal record of the two partners' own work, used to bill it (owner decision, not legal advice; no formal legal basis was assessed); data is kept indefinitely, no automatic expiry, only in the private repo. Removal on request = "Deleting a person" above: step 1 removes it from the current tree, step 2 also from history.
- Consent (decided by Kamil, 2026-11-22): the tool is built for both partners; the second person consents by accepting the invitation to the private repo. Before `setup --remote` they are still shown exactly what the table above lists (README onboarding).
- Rights requests (access, erasure): handled by the owner (Kamil) with the steps above.
