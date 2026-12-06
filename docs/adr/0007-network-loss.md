# ADR-0007 — Time lost to the network ("stracone przez sieć"): shown, never billed, never subtracted

Date: 2026-11-22 | Status: accepted (plan step 3.10, Kamil 2026-11-21) | Door: two-way | Review: 2026-12-06

**Context:** on 2026-11-21 the laptop Wi-Fi dropped repeatedly and Claude Code requests failed ("Connection dropped
(ECONNRESET)", "Can't reach the API ... (EAI_AGAIN)"). Kamil: "te godziny pracy tez liczmy co tracimy przez polaczenie nie
stabilne". worktime counts an open session as work, so time spent waiting for the network is inside the billed hours and
nobody can see how much. Serves priority 1 (every billed hour traceable) and 2 (local data) from `docs/ARCHITECTURE.md ›
Cel architektury`. Design: `docs/designs/2026-11-22-network-loss.md`.

**Criteria:** (a) the billed hours, frozen days and pushed files must not change; (b) only local data, nothing new leaves the
machine; (c) stdlib, no new daemon; (d) numbers must be explainable to a client if Kamil decides to show them.

| Criterion (weight %) | Nothing | Report section from transcripts + journald + probe | Subtract automatically from billed time |
|---|---|---|---|
| Visibility (35) | 1 | 4: three sources, human vs agents | 4 |
| Billing integrity (35) | 5 | 5: separate section, invariant test | 1: every frozen day becomes a korekta; upper bounds would cut real work |
| Simplicity (20) | 5 | 4: 2 modules + one 5-min timer | 3 |
| Windows parity (10) | 5 | 3: API gaps everywhere; Wi-Fi/probe Linux only | 3 |
| **Weighted sum** | 3.6 | 4.3 | 2.6 |

**Decision:** at report time worktime computes, per project and day, (1) API gaps: a network-class API error in a transcript
(final `isApiErrorMessage` line or a `system/api_error` retry line) until the next real reply of that file, capped at N min,
minus the file's median reply time; main-session files = "Ty", subagent files = "agenci"; (2) Wi-Fi down (wpa_supplicant
DISCONNECTED -> CONNECTED, journald); (3) failed `worktime net-probe` samples (DNS + TCP + verified TLS to
api.anthropic.com, Linux timer every 5 min). Wi-Fi and probe count only inside that project's Claude Code spans AND inside
presence slots (person at an awake machine); human API gaps are also gated by presence; agent gaps are not. The result is a
report section "Stracone przez sieć (NIE wliczone, NIE odjęte)" and `<key>-network.csv`. Nothing is frozen, billed, pushed or
subtracted.

**Considered alternatives:** probe inside bsm-presence (plan text; another repo, worktime would depend on bsm-bot's schema);
marking API errors in the billing scanner (touches hashed frozen measurements); NetworkManager state lines (18 vs 20 events on
21.11, needs NM); counting link drops inside spans without presence (2026-11-16: X h "lost" were suspends, which also drop
Wi-Fi while a session span stays open).

**Execution:** real run 2026-11-22 on the laptop (temp config, live machine.json untouched), Summit: 21.11 API Ty 0:29, agenci
0:02, Wi-Fi 0:03, razem 0:34; 14-20.11 between 0:01 and 0:21 per day. Cold read of 35 days (~7 GB of transcripts, 14 s) is done once,
then a per-file cache (`netloss-cache.json`, mtime + size) makes the section cost ~0.3 s. Rollback: revert the PR; the probe
timer is removed with `systemctl --user disable --now worktime-net.timer`.

**Consequences:** every number is an upper bound (the gap includes the person noticing and re-prompting); an error after which
the session was closed is not counted; overlapping waits of two agents count twice in "agenci" but once in "razem"; a laptop
without presence counts link/probe over whole spans (status shows it). Wired Ethernet drops are not seen (wpa_supplicant only).

**Recurring cost:** 0 (local reads; one TLS handshake every 5 min).

**Reversibility:** two-way; stored data = `net-probe.jsonl` (ts, ok; pruned daily to 60 days) and a cache of (error time, gap) per file.

**Traps for future self:** transcript key order differs per line type (assistant lines carry `message` before `type`), so
never parse by key position; byte pre-checks must not include quotes/colons (tests write JSON with spaces). The orchestrator's
reference numbers for 21.11 (16 events / N min) were taken mid-day and did not match `No response from API` retries.

**Revisit:**
- Probe value (BACKLOG B18): the probe is the only source that sees a DNS/route failure with the link up when no Claude
  session is waiting (2026-11-22 14:15:52 UTC: sync failed on DNS for github.com, wpa_supplicant and NetworkManager logged
  nothing). At the 2026-12-06 review count the minutes only the probe saw; under 5 % of "razem" -> remove the timer.
- Signal: if Kamil shows these minutes to a client or starts subtracting them by hand twice, decide an explicit
  "deduct" action (manual entry type) instead of a report-only number.
- Fitness function: `tests/test_netloss.py::test_network_loss_never_changes_billing_or_push`.
