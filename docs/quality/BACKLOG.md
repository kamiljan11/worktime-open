# Backlog — open decisions and known debt

One place for the `[to confirm]` items in the docs. Close a row with the decision + date, or move it to an ADR.

| id | item | owner | source | status |
|---|---|---|---|---|
| B1 | Consent of the second person to pushing their hour aggregates and manual-entry notes to the private repo | Kamil | docs/PRIVACY.md | decided 2026-11-22 (Kamil): the tool is built for both partners; accepting the repo invitation is the consent, README onboarding still shows what is pushed |
| B2 | Legal basis, retention period, rights-request contact for team data | Kamil | docs/PRIVACY.md | decided 2026-11-22 (Kamil): internal tool of the two partners, kept indefinitely, private repo, requests handled by Kamil |
| B3 | GitHub terms / DPA / region of the plan that holds the private repo | Kamil | docs/PRIVACY.md | accepted 2026-11-22 (Kamil): standard GitHub terms, private repo |
| B4 | Branch protection or signed commits on `data` (author check is by name only, spoofable) | Kamil | pg-review 20261121-092906 security-1 | open |
| B5 | First real run on Windows (CP3) before the second person is left alone | Kamil + Partner | docs/CRITICAL-PATHS.md | open |
| B6 | Retire `install.sh` (Summit-only) now that `setup` installs the same timer | Kamil | `install.sh` (not exported) | open |
| B7 | `ui.py` (~830 lines) mixes view models, HTTP guards and the launcher; split launcher out when it next changes | maintainer | pg-review code-5 | debt |
| B8 | UI strings are Polish in code (no i18n layer); acceptable while both users read Polish | maintainer | pg-review code-6 | debt |
| B9 | `/api/state` re-reads the team clone (git log) once per project; cache per request if the GUI gets slow | maintainer | pg-review code-4 | debt |
| B10 | `pushed.jsonl` is appended after a successful push; a crash in between gives one false "changed outside" flag | maintainer | pg-review data-2 | debt |
| B11 | Attribution code is not part of `rules.version()`; matcher changes surface only as "korekta" rows | maintainer | docs/adr/0004 | open |
| B12 | No ledger repair command; a broken chain is restored from `backups/ledger-*.jsonl` by hand | maintainer | docs/adr/0003 | debt |
| B13 | Window/app focus sampler (plan 3.8): 3 days of app names only, then Kamil decides; council D-2026-11-21-focus-sampler, catfish dissent | Kamil | docs/adr/0006 | open |
| B14 | Activity suggestions count RRULE calendar events once; recurring meetings must be added by hand | maintainer | docs/adr/0006 | debt |
| B15 | Windows has no scheduled daily report (setup registers only `worktime-sync`); doctor skips "raport dzienny" there until a full report ran | maintainer | pg-review 20261122 | open |
| B16 | Network loss: wired Ethernet drops are not seen (wpa_supplicant only); Windows has neither the Wi-Fi source nor the probe timer | maintainer | docs/adr/0007 | open |
| B17 | 2026-12-05 review of ADR-0006: suggested blocks vs manual entries added (`worktime suggest --since`, `worktime list`); < 80 % covered -> decide the focus sampler again | Kamil | docs/adr/0006 | open |
| B18 | ADR-0007 review 2026-12-06: (1) probe value = minutes in "sonda" not already in "Wi-Fi" or "API" on the same days (`worktime report`, <key>-network.csv); under 5 % of "razem" -> drop the probe timer; (2) whether these minutes are shown to a client or subtracted by hand -> then an explicit deduct entry type | Kamil | docs/adr/0007 | open |
| B19 | A billed human block can cover the 5-min lead of an internal (tracker) or unattributed prompt inside it (21.11: up to N min on main, summed per prompt window, +1.5 min with ADR-0008); subtract internal prompt blocks from billed human time | maintainer | docs/adr/0008 | open |
| B20 | 2026-12-06 review of ADR-0008: weekly share of probable human time per project (`<key>-probable.csv`) vs 21.11 baseline X h (X h after); `SHARED_DOMAINS` still complete | Kamil | docs/adr/0008 | open |
| B21 | Tell automated prompts (scheduled task, `claude -p`) from the person's own: today they count as the person's prompt for every certain reason | maintainer | docs/adr/0008 | open |
| B22 | Edit / archive a shared company (data branch) from the GUI; today only by moving it into code `projects/` via PR | maintainer | docs/adr/0009 | open |
| B23 | 2026-12-20 review of ADR-0009: updates applied vs skipped per machine (`state_dir/update.json`), any GUI restart failure (`ui.log`), companies added and their first-week certain hours vs preview | Kamil | docs/adr/0009 | open |
| B24 | Confirm CP11/CP3 on the partner's Windows machine at the first update after merge: `worktime update --yes`, GUI restart on the same port, next update automatic (`update.json` status updated); until then the goal is confirmed on Linux only | Kamil + partner | docs/CRITICAL-PATHS.md CP11 | open |
| B25 | Whether `worktime ci-sync` gets a timer (today by hand only; the first sync of 2 repos, N runs, took ~N min on 2026-11-28); without it the report shows the date of the last sync | Kamil | docs/adr/0011 | open |
| B26 | Token for `ci-sync`: a separate read-only token (Actions read + billing of the owner account) instead of the general one; the exact fine-grained billing permission is not named in the REST docs (checked 2026-11-28) | Kamil | docs/adr/0011, docs/RUNBOOK.md | open |
| B27 | 2026-12-12 review of ADR-0011: CI minutes per project from `report` vs GitHub's billed minutes per repo for the same month (28.11 baseline, different windows: last 30 days summit-orders N min, worktime 598; billed 1-28.11: 8250 and 599); unpriced minutes > 0 -> extend `ci_cost._STANDARD`; the CSV `ci_list_usd` leaves unpriced minutes out (Markdown names them) | Kamil | docs/adr/0011 | open |
| B28 | First real macOS run of `setup` (LaunchAgents load, logs in `~/Library/Logs`, desktop session-title path) and a stranger's onboarding from the public copy by AGENTS.md (CP14) | Kamil | docs/adr/0012 | open |
