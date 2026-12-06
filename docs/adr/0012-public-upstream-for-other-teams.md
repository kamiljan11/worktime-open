# ADR-0012 — Public upstream for other people and teams: private data, own config, opt-in code updates

Date: 2026-12-05 | Status: accepted (Kamil 2026-12-05: "naprawiaj ... to jest public software", "do uzycia dla innych tez") | Partly supersedes: ADR-0009 › automatic update for every checkout | Door: two-way for the code, one-way for anything published (forks keep it) | Review: 2027-01-05

**Context:** the code is published as the public repository `kamiljan11/worktime-open`, a copy of this private repo made
by `tools/publish_open/publish.py`. An audit on 2026-12-05 (strangers' view, Windows and macOS personas) found:
(1) the README told a second person to point `setup --remote` (the hour data) at the code repository, which in the
public copy is public; (2) no onboarding path for another company: config had to be edited inside the checkout, which
then blocks every update ("lokalne zmiany"); (3) macOS ran the Linux branch and reported success with no scheduler;
(4) the export carried measured hours, money and account details of the original team.
Phase: production · team 2 people + agents · priority: other people can install it safely.

**Criteria:** no way to publish someone's hours by following the docs (privacy first); a stranger's setup survives
updates; no code from someone else runs on a machine without the person asking; no fake success.

**Decision:**
1. **Data remote must not be public.** `setup --remote` and every push ask GitHub anonymously (`GET /repos/o/r`,
   200 = public) and refuse a public repository (`worktime/remote_check.py`). Fail closed on GitHub: a rate limit,
   outage or no network refuses this push (the data waits on the machine, the next tick asks again; a delay, never
   a leak). The URL is resolved the way git and ssh would use it (`git ls-remote --get-url` for `insteadOf`, `ssh -G`
   for host aliases, in every ssh form git accepts) before it is classified; a GitHub URL or a URL form we cannot
   parse (`ext::`, unknown schemes) is refused with the form to use; `o/r.wiki` is checked as `o/r` (the API has no
   wiki endpoint: its 404 would read as private). ssh aliases are resolved with the ssh git really runs
   (`GIT_SSH_COMMAND`, `core.sshCommand`, `GIT_SSH`); an ssh host given as an IP address, or one ssh cannot name, is
   refused (GitHub's own addresses would otherwise pass as "not GitHub"). The team's token is never handed to a
   fetch from an upstream that is not the team's repository; the upstream's code itself still runs with the sync's
   environment (that is what auto-update means), so opting in trusts the upstream owner with it. `sync.push_command` must be exactly `git -C {repo} push
   [value-less flags] <{remote} or a checked address>` with no `push_cwd`; any other form is refused like an unknown remote. Left open, documented: what a custom push script does internally (ssh ProxyCommand / ProxyJump are refused), an HTTP host that redirects to GitHub, a host name whose DNS points at GitHub's addresses. Nothing is cached: 404 also means 'does not exist yet', and a cached 'private' would let a push into a repo created public afterwards.
   Escape hatch for an unverifiable remote only: `WORKTIME_UNVERIFIED_REMOTE_OK=1` (warning in the tick log). The
   push URLs git really uses (`remote get-url --push --all`: every `pushurl` / `pushInsteadOf`) are checked as well;
   `sync.remote` and a `push_command` address are resolved like `git push` (`pushInsteadOf` first, then `insteadOf`). Other hosts (GitLab, own server) cannot be checked and pass; the README says so.
2. **Own config outside the code:** `<config_dir>/team.json` and `<config_dir>/projects/` win over the repo's files
   (`config.projects_dir`, `config.team_path`); the checkout stays clean, so fast-forward updates keep working.
3. **Code updates:** automatic only when the code's `origin` is the team's own repository (`sync.remote`, our setup,
   unchanged) or when the person wrote `"auto_update": true` / ran `setup --auto-update`. A clone of the public
   upstream updates by hand (`worktime update`) by default.
4. **Scheduler per system:** macOS gets LaunchAgents (plistlib); a system without one fails setup with `[BŁĄD]` and
   the cron lines (`docs/PORTING.md`).
5. **Export gate:** the public copy is built only by `tools/publish_open/publish.py`: deny list (names, real domains,
   account folder, secrets), measured numbers redacted in docs, gitleaks (official image, no network), full test suite
   of the copy, built from a clean HEAD (source commit printed). Any failure, a non-UTF-8 file or missing docker
   (unless `--no-gitleaks`) = nothing to publish. Procedure and rollback: RUNBOOK › Publish the public copy. The public `stable` branch moves with `main` of the copy.
6. **Onboarding for agents:** `AGENTS.md` (imported by the public `CLAUDE.md`): ask, write own config, dry run,
   install, check each source per OS with `doctor`.

**Considered alternatives:** one public repo for code and data (rejected: hours of every user public); generating the
config from a CLI wizard (`worktime init`; deferred, AGENTS.md + examples cover it without new code); auto-update from
upstream by default (rejected: unattended third-party code every N min); letting unknown visibility pass (first
version, rejected in review: a rate limit or an unparsable URL form would push hours to a public repo).

**Risks:** visibility check is GitHub-only; a private repo made public is noticed at the next push; a long GitHub
API outage delays pushes (data stays local, nothing is lost). macOS and
Windows schedulers are unit-tested, not yet run on real machines (BACKLOG B5 Windows, B28 macOS). The deny list must grow with every new
client name (owner: whoever adds a client).

**Recurring cost:** one anonymous GitHub API call per push (no cache; about 4/h at the N min tick, within the
60/h anonymous limit); one export run (tests + gitleaks, a few minutes on the laptop) per public release.

**Execution:** PR feat/public-ready; tests `tests/test_public_ready.py`, `tools/publish_open/test_publish.py`.
**Return signal:** a stranger's issue about lost config after an update, a push refused wrongly, or a leak found in
the public repo -> revisit.
