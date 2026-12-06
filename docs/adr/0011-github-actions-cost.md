# ADR-0011 — GitHub Actions minutes and list price per project: synced on demand, shown, never billed, never pushed

Date: 2026-11-28 | Status: accepted (Kamil 2026-11-23: "no jeszcze dochodzi koszt github actions", planned as a separate PR) | Door: two-way | Review: 2026-12-12

**Context:** ADR-0010 shows what the agents' work would cost on the paid API. The other running cost of a project is CI: every
push and PR runs GitHub Actions (pg-review, Quality Gate with a Windows job). Kamil asked for it next to the agent cost, per
project, day and current week. Serves priority 1 (every number traceable to its source) and 2 (local data) from
`docs/ARCHITECTURE.md › Cel architektury`.

**Criteria:** (a) billed hours, frozen days and pushed files do not change; (b) prices are data with source and date, not code;
(c) the network is touched only when the person asks, never by a report, the GUI or a timer; (d) stdlib only; (e) the list price
and what GitHub actually charged are never mixed.

| Criterion (weight %) | Nothing | Jobs from the REST API into a local cache + `ci-pricing.json` | Billing usage API only |
|---|---|---|---|
| Per project / day / week (35) | 1 | 5: every job, its runner SKU and end time | 3: per repo per day, but only for accounts the token can bill-read |
| Honesty about the bill (25) | 1 | 4: list price + GitHub's own gross/discount/net beside it | 5 |
| Works for any repo token (20) | 5 | 5: `actions:read` | 2: needs the account owner's billing scope |
| Simplicity (20) | 5 | 3: 2 modules, 1 cache, 1 command | 4 |
| **Weighted sum** | 2.6 | 4.4 | 3.5 |

**Decision:** `worktime ci-sync` (the only network path) lists the runs of every repo named in `projects/<key>.json › repos`
(`github.com/owner/name`; other hosts ignored) plus `--repo`, created since the earliest project start or 30 days back (listed
from one day earlier, so a run created the evening before that ends on the first day is counted; a run queued longer is the
known residual), one request per week (GitHub caps a filtered list at N runs; a week that hits it is an error and extends no range). For each finished run it reads
`/runs/{id}/jobs?filter=all` (every attempt: re-runs are billed) and keeps per job only id, start, end and a billing SKU derived
from the `runs-on` label (standard hosted labels only; `self-hosted` = $X; larger runners and unknown labels = "bez ceny", never
guessed). A run is re-read only when its `updated_at|run_attempt` changes. It also reads the account's billing usage per month
(`/users/{owner}` or `/organizations/{owner}/settings/billing/usage`) and keeps, per repo and for the account, minutes and
GitHub's gross / discount / net; a month is asked again on every sync until it is `final` (fetched on or after the 2nd of
the next month), so a running month is never frozen. Each repo records the day range it has fully read (`covered`); a sync
that fails half-way keeps the runs read so far but does not extend that range, and no cached run is ever dropped (a later `--since` never deletes history).
A run still in progress ends the range on the day before it started (its cached older attempt stays until it ends).
Everything goes to `data_dir/ci-cache.json`.

`ci_cost.attribute` (pure) rounds every job up to a whole minute (GitHub's rule), prices it with `ci-pricing.json` (USD per
minute per SKU, `source`, `as_of`), $X for a public repo (minutes still shown), and puts it on the project(s) listing the repo,
on the project-local date of the job's end; a repo listed by n projects counts 1/n for each. A day is a measured value only
inside the intersection of the `covered` ranges (UTC days) of all the project's repos, narrowed to the local days that lie
wholly inside it; outside it the CSV cell is empty, never 0.
USD is a float: it is a list-price estimate at sub-cent rates, not a ledger (rows are rounded to cents, TOTAL = sum of rows). Ranges: everything in the cache,
billed (from the project's `start`), current week (Monday 00:00 in the project's time zone). Output: report section "Koszt GitHub
Actions (minuty i cena listowa)", columns `ci_minutes`, `ci_list_usd` at the end of `<key>-daily.csv`, GUI block under the tab
"Koszty" (`/api/ci-cost`; named "Koszt agentów" until 2026-11-28). The included compute of the plan (a USD amount per month, account-wide) is not split per
project: the section shows GitHub's account totals as reported, or "[NIEPEWNE]" when the token cannot read billing.

**Considered alternatives:** fetching at report time (makes every report and GUI load depend on the network and a token);
`/runs/{id}/timing` (one call per run, but on 2026-11-28 it returned `duration_ms: 0` for every job of a private user-owned
repo, e.g. worktime run 46141084471, so it cannot be the source); OS multipliers (the GitHub docs read 2026-11-28 list a
per-minute price per SKU and no multipliers).

**Execution:** real run 2026-11-28 on the laptop (temp data dir, live checkout untouched), `ci-sync --since 2026-10-29
--repo github.com/<owner>/worktime`: cold, N min 30 s, ~N requests (1 per run, ~1 s each). <owner>/summit-orders
N runs, N jobs; <owner>/worktime N runs, N jobs. Last 30 days at list price: summit-orders N min =
$X, worktime N min = $X. GitHub billing API (same token, account <owner>, plan <plan>): November so far
summit-orders N min, gross $X, net $X; worktime N min, net $X; whole account October N min, gross
$X, discount $X, net $X; November (to 28.11) N min, gross $X, discount $X, net $X. The list
price matches GitHub's gross within 1 % (rounding and the window edge). Rollback: revert the PR; delete `ci-cache.json`.

**Recurring cost:** 0 USD (REST calls within the token's rate limit; ~1 call per new run).

**Consequences:** prices change on GitHub's side: edit `ci-pricing.json` (no code). The cache is as fresh as the last
`ci-sync`; the GUI and report say when that was. Not pushed to the data branch (same privacy default as ADR-0010; the other
person's CI is the same repos, so it is not needed). Not wired to a timer on purpose: Kamil decides whether a daily sync is wanted.
