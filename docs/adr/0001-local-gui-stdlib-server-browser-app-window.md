# ADR-0001 — Local GUI: stdlib HTTP server on loopback + browser app window

Date: 2026-11-21 | Status: accepted | Doors: two-way | Review: 2027-02-21

**Context:** worktime is a CLI that counts human and agent hours per project for client billing. Two users (Linux laptop,
Windows laptop) need a clickable app: today's hours, companies, periods, manual entries, proposal, export. Before this
change there was only the CLI and a Markdown/CSV report. Phase: early production, 2 users, 1 maintainer, local data only.

**Criteria:**
- one person maintains it, no build toolchain (Python stdlib only, as the rest of the repo);
- works the same on Linux and Windows from one desktop shortcut;
- data never leaves the machine (billing data of clients);
- the UI must not be reachable by other hosts or by a web page in the user's browser (DNS rebinding, CSRF).

**Veto (step 0):** any option that needs a hosted backend or sends hours data off the machine is out (criterion 3).

**Matrix** (weights set before scoring):

| criterion | weight | A: stdlib HTTP on 127.0.0.1 + `--app` window | B: desktop toolkit (Tkinter) | C: Electron / Tauri |
|---|---|---|---|---|
| 1 maintainer, no build chain | 40 % | 5: stdlib + vanilla JS, no npm/cargo | 4: stdlib, but layout code in Python is slow to change | 1: separate toolchain, signing, updates |
| same on Linux and Windows | 25 % | 4: Brave/Chromium on Linux, Edge on Windows, default browser fallback | 3: works, looks dated, HiDPI issues on Windows | 5: one bundle per OS |
| local only, no exposure | 35 % | 3: needs loopback bind + Host/Origin checks + per-process token (done in `worktime/ui.py`) | 5: no socket at all | 4: no open port by default |
| **weighted** | | **4.05** | 4.10 | 3.05 |
| cost | | ~0, already in repo | rewrite of 8 tabs | new stack, installer per OS |

**Decision:** A. B scores about the same but would mean rewriting the existing 8-tab web UI in Tkinter and a worse UI on
Windows; the extra exposure of A is closed by the controls below.

**Rejected alternatives:** B (Tkinter): no open port, but a full rewrite for a dated look; C (Electron/Tauri): vetoed by the
one-maintainer criterion. "Do nothing" (CLI only): the second user does not use a terminal.

**Consequences / costs:**
- a local port is open while the app runs: bound to 127.0.0.1 only, Host header must be `127.0.0.1|localhost:<port>`,
  Origin checked, every POST needs the per-process token, Content-Length validated, CSP + `X-Frame-Options: DENY`;
- the app window depends on an installed Chromium-family browser; without one it opens in the default browser;
- the desktop shortcut must call `worktime ui --open`; a stale launcher broke it once (2026-11-21), now guarded by
  `tests/test_launcher.py`.

**Rollback:** delete the shortcut; the CLI and reports keep working without the UI.
