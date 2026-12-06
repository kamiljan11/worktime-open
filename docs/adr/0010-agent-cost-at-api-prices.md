# ADR-0010 — Agent work at API prices and as a share of the weekly limit: shown, never billed, never pushed

Date: 2026-11-23 | Status: accepted (Kamil 2026-11-23, relayed by the orchestrator session) | Door: two-way | Review: 2026-12-07

**Context:** the agents run on the Claude subscription. Kamil asked what the Summit project would cost on the paid API and
which share of the weekly limit it uses; the orchestrator computed it once by hand (2026-11-23: ~$X API-equivalent, ~$X per
~X % of the weekly limit). Kamil wants this visible permanently, per project and day, in worktime. Serves priority 1 (every number
traceable to its source) and 2 (local data) from `docs/ARCHITECTURE.md › Cel architektury`.

**Criteria:** (a) billed hours, frozen days and pushed files do not change; (b) the dollar amount is attributed exactly like
time, so cost and hours of a project describe the same work; (c) prices and the limit factor are data the owner edits, not code;
(d) stdlib, no new daemon, no network call.

| Criterion (weight %) | Nothing | Report-time section from transcript `usage` + `pricing.json` | Usage/Cost Admin API |
|---|---|---|---|
| Visibility (35) | 1 | 4: per project, day, week; unpriced messages counted | 3: API keys only, not the subscription |
| Billing integrity (30) | 5 | 5: separate section and CSV columns, nothing frozen | 5 |
| Same attribution as time (20) | 1 | 5: the same `attribution` spans | 1: no per-project link |
| Simplicity (15) | 5 | 4: 2 modules + 1 JSON file | 2: admin key, network |
| **Weighted sum** | 2.8 | 4.5 | 3.0 |

**Decision:** at report time (`worktime report`, GUI tab "Koszty" (named "Koszt agentów" until 2026-11-28), the GUI's download of the daily CSV / Markdown report) `usage_sources` reads every assistant
line with `message.usage` (input, output, cache read, cache write split by TTL) and keeps one record per `message.id` (a message
is written once per content block, and resumed sessions copy earlier messages; each id counts once, on the copy whose session's spans hold it, certain before probable; never by file mtime, which moved old days' cost when an old transcript got a new line, 2026-11-28). `cost` prices it
with `pricing.json` (USD/MTok per model id, a date suffix is ignored; a cache write without the TTL split is priced as X h, the
Claude Code default) and puts it on the project whose **certain** span contains the message's timestamp (probable apart, internal
and unattributed nowhere; several certain projects split it evenly, money is never counted twice). Periods are the same as for
time (billed, prior periods, before). Share of the weekly limit = USD / `weekly_limit.usd_per_weekly_pct`, labelled
"~X% tyg. limitu (szac.)"; the limit week starts at `reset_weekday`/`reset_hour_utc` (Friday 03:00 UTC). Unknown models,
`<synthetic>` messages and fast mode are not priced and are shown as "Bez ceny: N wiadomości".

Output: columns `api_usd`, `weekly_limit_pct_est` at the end of `<key>-daily.csv` (billed days; TOTAL = sum of the rows shown, so a day without a row is in the report's "rozliczany" figure but not in the CSV TOTAL), a
report section "Koszt agentów w cenach API (porównanie, NIE rachunek)", GUI endpoint `/api/cost`. Nothing is frozen, pushed or
added to billed values. Export to the data branch is **not built**: privacy default is local, and the other person's cost is
not needed yet (if it is: allowlist in `schema.py` + a `machine.json` flag defaulting to off, new ADR).

**Considered alternatives:** extending `sources.Scanner` (one pass, but changes the hashed scan cache and the hot path of
billing); `claude` cost-state lines in the transcript (not per message, absent in subagent files); one global price per token
(Fable 5.2 costs 2x Opus 5.5 — a third of Summit's agent messages in the main session were Fable).

**Execution:** real run 2026-11-23 on the laptop (temp data dir, live checkout untouched): N files, N messages, usage
read in 11 s cold, Summit $X all periods (Opus 5.5 $X Fable 5.2 $X Sonnet 5.5 $X), billed $X, current
week $X = ~X % (est.). The orchestrator's $X used another split (and Opus prices for Fable: $X with that
assumption). Rollback: revert the PR; `usage-cache.json` in the data dir can be deleted.

**Recurring cost:** 0 (local reads of the transcripts; no network call, no API key).

**Consequences:** the factor $X per 1 % comes from one 8-hour window shared with other projects; re-measure and edit
`pricing.json` when the limit or plan changes. Prices are list prices at `as_of`; a price change = edit the file (no code).
