# ADR-0006 — Probable activity sources outside Claude Code (browser, sent mail, calendar; focus sampler deferred)

Date: 2026-11-21 | Status: accepted (browser, mail, calendar; Kamil 2026-11-21 decision 3.0 = option C) / deferred (focus sampler, plan 3.8) | Door: two-way | Review: 2026-12-05

**Context:** worktime measures Claude Code transcripts, git and a GNOME idle sample. Work in other apps is invisible: on
2026-11-20/21 the Summit IT e-mail (webmail in Brave, sent 21.11) showed only as keyword-based probable time. Phase: production,
2 persons (Linux + Windows), billing per client. Serves priorities 1 (every billed hour traceable) and 2 (privacy, local data)
from `docs/ARCHITECTURE.md › Cel architektury`. Design: `docs/designs/2026-11-21-probable-sources.md`.

**Criteria:** (a) nothing new can become billed or leave the machine; (b) window titles, URLs, subjects and addresses are
sensitive and must not be stored; (c) stdlib only, maintained by 1 person; (d) every source optional (Windows has none by default).

**Veto (step 0):** any option that stores raw titles/URLs on disk (council option B: blocker from security, ops, product, code).

Weight profile: regulated (personal data of the persons using the tool).

| Criterion (weight %) | Nothing (status quo) | Browser + IMAP + ICS at report time | + focus sampler (extension + 60 s poll) | comment |
|---|---|---|---|---|
| Visibility of non-terminal work (35) | 1: webmail day invisible | 3: visits + sent time; 21.11 mail found (0:15 + suggestion) | 3: webmail titles do not name the client (0/22 in History) | catfish blocker on the sampler |
| Privacy (30) | 5 | 4: text matched in memory, History copy deleted, header-only IMAP | 2: new D-Bus channel exposing every native title to any session process | security |
| Simplicity / 1 maintainer (20) | 5 | 4: 2 stdlib modules, no daemon | 2: GNOME extension + timer + setup step, Linux only | ops, code |
| Windows parity (15) | 5 | 4: Chromium history auto-detect works on Windows, IMAP/ICS everywhere | 2: Linux only | |
| **Weighted sum** | 3.6 | 3.65 | 2.4 | |

**Decision:** We read Chromium-family browser history (copy, read-only), IMAP Sent headers (Date/To/Cc only) and private ICS
calendars at report time, match them against `projects/<key>.json › keywords` and the new `domains`, keep only
(start, duration, project, source), show them in a separate report section and `<key>-activity.csv`, and turn sent mail and
calendar events into `worktime add` suggestions. Nothing is frozen, billed or pushed. The focus sampler is NOT built in this
change: pg-council `D-2026-11-21-focus-sampler` reached consensus on option A (D-Bus extension + 60 s poll) with confidence
0.6-0.8, but catfish showed that the motivating case (webmail) has no client name in the title and that focus without idle
gating counts away time. Approver Kamil decided 2026-11-21 (decision 3.0): option C now, sampler later after 3 days of
app names only (plan 3.8, BACKLOG B13). No slot is reserved in code; the sampler brings its own format and config key.

**Council positions (D-2026-11-21-focus-sampler, run dir `~/.cache/pg-council-20261121-093436`):** code A 0.8 · ops A 0.72 ·
security A 0.65 (conditions: caller check or allowlist, 0600 db, constant error details) · product A 0.6 (do cheap sources first,
evaluate after 2 weeks). **Dissent (catfish, kept as is):** "A drops the title at sample time, yet webmail titles in Brave do not
contain the client, so for exactly the case that motivates the decision A will write NULL forever."

**Considered alternatives:** ActivityWatch (daemon, stores raw titles/URLs forever, extra install for Windows); feeding activity
into `Measurement.probable_human_s` (hashed frozen values -> every accepted day becomes a korekta, couples a sensitive optional
source to billing); Gmail/webmail REST APIs (OAuth apps, not stdlib; IMAP gives the same timestamp).

**Execution:** first real run 2026-11-21 on the laptop: browser N matched visits in 35 days, webmail Sent 2 matched mails
(19.11, 21.11), suggestion for 21.11 09:50-10:05. Rollback: remove `activity` from `machine.json`; code revert = one PR.

**Consequences:** visit duration is an estimate (1-N min per visit, Chromium often records 0); a mail suggests a N min block
before sending; RRULE events count only once; a text naming two projects is ignored rather than guessed. The report timer needs
the mail/ICS secrets in its environment: `setup --sync-wrapper` now wraps the report unit as well.

**Recurring cost:** 0 (local reads; one IMAP login per report).

**Reversibility:** two-way door; nothing stored except `report-last.json` (time, ok, source name + status).

**Forward compatibility (incident 2026-11-21):** an unknown top-level `machine.json` key no longer stops worktime: it is
kept in `Machine.extra`, written back, and `doctor` warns `konfiguracja`; known blocks stay strict; `activity` is written
only when on. Design §11, `tests/test_config_compat.py`. Do not enable `activity` on a machine still running PR #1.

**Traps for future self:** never put a source `detail` from exception text (it can contain an address or URL) — classes only,
tested; `domains` match the host suffix, so a too-short domain (e.g. a shared mail provider) would claim everybody's mail.

**Amendment 2026-11-22 (ADR-0008):** `domains` now also make transcript time **certain** when a client domain is the
target of an action in a turn whose prompt names the project; a too generic domain bills, not only suggests.

**Revisit:**
- Signal: after 2 weeks compare suggested blocks vs manual entries actually added; if browser+mail cover < 80 % of the confirmed
  non-terminal minutes, decide the sampler (with idle gating) again. Data, no telemetry needed: accepted suggestions are
  ledger entries with `source=suggestion` and a note ending `(podpowiedź: poczta|kalendarz)` (`worktime list --project summit`), all non-terminal work = every manual entry;
  offered blocks = `worktime suggest --since <date>`. Owner of the 2026-12-05 review: Kamil (Claude session runs the count).
- Fitness function: `tests/test_activity.py::test_activity_never_changes_billing_or_push`.
