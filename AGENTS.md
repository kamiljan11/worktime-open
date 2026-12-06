# Setting up worktime for a new person or company (for AI coding agents)

You are helping someone install worktime on their own machine. Follow these steps in order. Ask, do not guess:
every value below changes how their hours are billed. Write only into the person's config folder and the scheduler
that `setup` itself installs; never edit files inside this repository for one person's setup (it would block updates).

## 1. Ask (one short round, then confirm back)

1. Name of the person and a short key (lowercase, `^[a-z][a-z0-9-]{1,30}$`, e.g. `ola`). Their git author name(s)
   as in `git log` of their client repos, and their GitHub login (optional).
2. Their clients: for each one a key (same rule), a display name, the date counting should start, and the names of the
   folders they work in for that client (e.g. `acme-shop`). Optional: the client's git remote(s) (`github.com/o/r`),
   e-mail/web domains, extra keywords people write in prompts. A folder name alone is enough to start.
   How they bill: `human` (only the person's time), `sum` (person + agents) or `wallclock` (elapsed time). Ask; do
   not pick for them. The start date of each client: ask (counting starts there).
3. Alone or a team? Alone: no `--remote`, and nothing leaves the machine (`docs/PRIVACY.md`). If a team: every
   member's key, name and git author name(s) exactly as in `git log` (commits are matched by these), and the URL of
   a **private** repository they all can write to. Never a public repository and never this code repository's upstream (worktime refuses a public GitHub
   repository; hours, notes and client names would be published).
4. Operating system (check it yourself: `python3 -c "import sys; print(sys.platform)"`) and Python version (3.11+).
   On Windows use `py` or `python` wherever this file says `python3` (`python3` may open the Microsoft Store stub).
   Their time zone (IANA name, e.g. `Europe/Oslo`): every project file gets it as `timezone`; it decides where a
   day starts, and the default is `Europe/Warsaw`, so always write it. Windows may need `pip install --user tzdata`
   (setup does it, network).
5. Should code updates from the upstream apply by themselves (`--auto-update`) or stay manual (`worktime update`)?
   Default: manual. Explain: automatic means new code from the upstream runs on their machine every 15 minutes.

## 2. Write their config (outside the repo)

Config folder: `~/.config/worktime/` (Windows: `%USERPROFILE%\.config\worktime\`; `WORKTIME_CONFIG` overrides it).

- `team.json`: start from `examples/team.json`; one entry per person under `persons`.
- `projects/<key>.json`: one file per client, start from `examples/projects/acme.json`. The file name must equal `key`;
  `start` is UTC with a zone (`2026-11-01T00:00:00Z`); `members` lists person keys (empty = everyone);
  `billing_basis` is `sum` (person + agents), `wallclock` (elapsed time) or `human` (person only); see README
  "Output per day".
- Unknown keys are refused on purpose. Field rules are the validators in `worktime/config.py`
  (`project_from_dict`, `load_team`); read them instead of inventing fields.

Validate before going on: `python3 -m worktime project list` (run in the code folder) must list every client
without an error.

A team: write `team.json` and `projects/` once, then give every member the same files for their own
`~/.config/worktime/` (a shared drive, the team chat, or a separate private config repository each member clones
and copies from; never the code checkout and never the `data` branch). `team.json` does not
travel by itself; a member missing from it, or with wrong `git_authors`, is refused when the others read their data.
Companies added later in the window (Firmy › Dodaj firmę) or with `project add` do travel through the data branch.

## 3. Dry run, show it, then install

1. `python3 -m worktime setup --person <key> --dry-run [--remote <private URL>] [--auto-update]`
2. Show the person the plan and README "What `setup` installs" (scheduler per system, the 5-minute connectivity
   probe to `api.anthropic.com`, the desktop shortcut). For a team, show `docs/PRIVACY.md` "Personal data we process".
3. Run the same command without `--dry-run`. It must end without `[BŁĄD]` lines and with exit code 0. When the
   dry run says a client's folder was not found, add `--project-path <key>=<full path of the folder>` (repeat it per
   client), e.g. Windows `--project-path acme=C:\\Users\\ola\\code\\acme-shop`.
4. Past days come in as a proposal: `python3 -m worktime proposal list`, then (with the person's OK)
   `python3 -m worktime proposal accept --all`; nothing is billed before that.

Per system:

| System | What setup does | What you may need to do |
|---|---|---|
| Linux + systemd | user timers | nothing |
| Windows | Task Scheduler task + `.lnk` shortcut | nothing; no daily-report timer: `worktime report` runs on demand |
| macOS | LaunchAgents `local.worktime.{sync,report,net}` | first run on a real Mac: check `launchctl list \| grep worktime` and `~/Library/Logs/worktime-{sync,report,net}.log`; git credentials for `--remote` come from the Keychain helper (sign in once with `git fetch <URL>`) |
| other (no systemd) | stops with an error | follow `docs/PORTING.md`, then `setup ... --no-schedule` |

## 4. Sources on this machine: check each one, enable only what works

Hours come from Claude Code itself; everything else adds evidence or "probable" time that is shown but never billed.
For each row: check the path on THIS machine, tell the person what you found, enable optional ones only with their OK
(they read browser history and mail headers). Settings go in `machine.json` (README "Activity outside Claude Code").

| Source | Linux | macOS | Windows | How to check / enable |
|---|---|---|---|---|
| Claude Code transcripts (required) | `~/.claude/projects` | same | `%USERPROFILE%\.claude\projects` | must exist and hold `*.jsonl`; elsewhere: `machine.json` › `transcript_roots` |
| Desktop app session titles | `~/.config/Claude/claude-code-sessions` | `~/Library/Application Support/Claude/claude-code-sessions` | `%APPDATA%\Claude\claude-code-sessions` | optional; missing folder = doctor UWAGA only; other path: `session_meta_roots`. macOS and Windows paths are not yet confirmed on real machines: report what you find |
| Git commits of client repos | local checkouts | same | same | `setup` finds them by folder name or remote; otherwise `--project-path KEY=PATH` |
| Browser history (Chromium family) | `~/.config/{BraveSoftware/Brave-Browser,google-chrome,chromium,microsoft-edge}`, snap Brave | `~/Library/Application Support/{BraveSoftware/Brave-Browser,Google/Chrome,Microsoft Edge,Chromium}` | `%LOCALAPPDATA%\{BraveSoftware\Brave-Browser,Google\Chrome,Microsoft\Edge,Chromium}\User Data` | `"browser_history": "auto"`; Firefox and Safari are not read (say so) |
| Sent mail (headers only, IMAP) | any | any | any | `"mail": [...]` with the password in an env variable named by `secret_env`, never in the file. Scheduled runs get that variable only on Linux (`setup --sync-wrapper`); on macOS/Windows it works in runs started where the variable is set |
| Calendar (private ICS URL) | any | any | any | `"calendar": [{"url_env": "..."}]`, URL in an env variable; same scheduling limit as mail |
| Presence database | optional, external | — | — | only if they already run a presence logger writing the expected SQLite (`presence_db`); otherwise leave it out |
| Network-loss probe | timer every 5 min | LaunchAgent every 5 min | not scheduled | installed by `setup`; tell them it contacts `api.anthropic.com` |

After enabling: `python3 -m worktime doctor` lists every source with `OK`, `UWAGA` (missing optional) or `BŁĄD`.
Fix every `BŁĄD`; explain every `UWAGA` to the person instead of hiding it.

## 5. Check that hours land on the right client

- `python3 -m worktime doctor`: no `BŁĄD` lines. "transkrypty: 0 sesji" means no Claude Code sessions in the last 7
  days or a different transcript folder (`machine.json` › `transcript_roots`).
- `python3 -m worktime attribution`: each session with its client and the reason (`cwd`, `tool_path`, `prompt`...).
  A session in the wrong place: fix `path_names` / `repos` of that client, not the session.
- `python3 -m worktime report`: hours per client. `python3 -m worktime ui --open`: the window (texts are Polish;
  `docs/GLOSSARY.md` translates them).

Undo: `docs/RUNBOOK.md` › "Uninstall" removes the scheduler entries per system; the config folder stays theirs.

## Do not

- Do not push the `data` branch anywhere public, do not put tokens in any file (env variable named in
  `sync.secret_name`, or git's credential helper).
- Do not set `WORKTIME_UNVERIFIED_REMOTE_OK=1` to get past a refusal: it is the person's own decision, only when they
  know the repository is private and GitHub's API cannot be reached for a long time.
- Do not edit `worktime/` code to fit one person; if something is missing for their system, say so and point to
  `docs/PORTING.md`.
- Do not change files in `docs/adr/`; they record the original team's decisions.
