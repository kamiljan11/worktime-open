# ADR-0008 — A client domain as an action target is certain evidence in a turn whose prompt names the project (session refs and supervision rejected)

Date: 2026-11-22 | Status: accepted (client domain) / rejected (session references, supervision time) | Door: two-way | Review: 2026-12-06

**Context:** Kamil 2026-11-22: "licznik czasu musi byc jak najbardziej automatyczny". On 2026-11-21 Summit had X h
certain human time and X h probable-only time (never billed). The orchestrator runs many projects in one session
(cwd `~/.claude`), so a turn has no project `cwd`. Plan step 3.11 named three directions: (1) new certain reasons in a turn
with the person's own prompt (repo API URL, a message to a session whose cwd is in the repo), (2) supervision time:
presence while the project's agent works after a certain prompt, (3) keyword alone stays probable. Serves priority 1
(every billed hour traceable) from `docs/ARCHITECTURE.md › Cel architektury`. Design: `docs/designs/2026-11-22-auto-attribution.md`.

**Criteria:** (a) no false certain time (the corpus test `test_corpus_has_no_false_certain_and_probable_precision` stays
exact); (b) one human minute = one project; (c) measured gain on the real days 21.11 and 22.11, not expected gain;
(d) cost of use: no rule without a measured effect.

**Measurement** (laptop, temp `WORKTIME_DATA`/`WORKTIME_CONFIG`, live `machine.json` untouched, `engine.run(freeze=False,
until=2026-11-22 15:00 Europe/Warsaw)`, main 9b8b751 vs this branch; method under the table):

| option | 21.11 certain human | 21.11 probable human | 22.11 certain human | 22.11 probable human | verdict |
|---|---|---|---|---|---|
| main (before) | 3678 s | 4085 s | 1500 s | 0 s | — |
| 1d any tool input (first version, review 155405 major) | 9445 s (+5767 s) | 0 s | 1500 s (=) | 0 s | narrowed: a note or subagent prompt is a mention |
| 1a repo slug in an API call (`gh --repo`, `repos/<owner>/<repo>`) | — | — | — | — | already `tool_path` via `path_names`; regression test only |
| 1b message / notes of a session whose cwd is in the repo | +0 s | +0 s | +0 s | +861 s (new probable noise) | **rejected** |
| 2 supervision, cap N min / N min | +0 s / +0 s | 0 | +0 s / +0 s | 0 | **rejected** |
| 1d client domain as an action target, any turn with a prompt (review version) | 6384 s (+2706 s) | 1899 s | 1500 s (=) | 0 s | narrowed: prompt injection (Kamil 2026-11-22: not accepted) |
| **1d client domain as an action target, turn whose prompt names the project** | **5312 s (+1634 s)** | **2450 s** | 1500 s (=) | 0 s | **accepted** |

Why 1b gives nothing: the orchestrator turns that message the Summit sessions already call `gh` on `<owner>/summit-orders`
(`tool_path`); the 21.11 morning planning session `local_4ccadfad…` runs in a scratch workspace, not in the repo, so its id
maps to no project (its title is a hint, not evidence). Why 2 gives nothing: after each of the 6 certain Summit prompts on
21-22.11 the next prompt for something else came after 0.1-N min, and the existing presence extension
(`presence_extend_max_s`, N min) already covers what supervision would add before that next prompt.
Where the X h came from: 21.11 08:43-10:05 in the orchestrator, the requirements mail for Summit's IT: `dig smmt.test`
(08:51), two persona reviews (Agent) naming `system.smmt.test` (09:32, 09:37), a note (Write) with `app.smmt.test` (09:40) and
the webmail reply to `@summit2.test` (10:05). Only keywords were evidence before.
With action tools only, the certain blocks are 08:38:28-09:05:42 (around `dig`) and 09:56:43-10:14:35 (around the webmail reply);
09:05-09:56 had only Agent/Write hits and stays probable. With the prompt-names-the-project condition the webmail reply block
(09:56-10:14) is probable too: that turn's prompt did not name Summit (2450 s probable left; 20.11 unchanged). The certain gain includes the presence extension
(`presence_extend_max_s`, FIXLIST 34) that probable prompt blocks never get. 20.11 (+426 s) is the same mail thread: domain
hits at 11:06-11:34 and 14:15-14:51 (webmail tools, unchanged by the narrowing).
Reproduce: on a temp copy of the data dir, `engine.run(freeze=False, until=<cutoff>)` with the main checkout and with this
branch on `sys.path`, then compare `Snapshot.rows` for the day (`human_s`, `probable_human_s`).

**Decision:** `projects/<key>.json › domains` (added for activity sources in ADR-0006) also feed the transcript matcher:
a tool call whose **target** is a client domain or its subdomain gives the hit `<key>|domain` (`action_hosts.action_hosts`): the host
of the `url` of `WebFetch` or a browser `navigate`; a recipient (`to`/`cc`/`bcc`, `toAddress`, ...) of a mail MCP tool that
sends, replies, forwards or drafts; the target host of a Bash network command (`dig`, `curl`, `wget`, `scp`, `rsync`: every
host argument; `ssh`, `ping`, `host`, `whois`, ...: the first argument only), parsed with `shlex`, so quoted text is not a
command. A client name anywhere else is no evidence: in a query or path of another host, a WebFetch `prompt`, data sent to
another host, a remote command, URL userinfo (`client.tld:x@other`), a mail body, a mail search. Every other tool (Write,
Agent, SendMessage, Grep, plans, artifacts, a new MCP server) gives no domain hit: an unknown tool is a mention by default
(reviews 160416 and 161010 found that a deny-list and then matching the whole input failed open). Like `tool_path` it opens a window [first - w, last + w] in its turn, but it is **certain only in a turn whose own prompt
names the project** (a keyword or path in the person's words, Polish case endings included: "Summitowi";
`PROMPT_CERTAIN_REASONS`). Prompt injection is the reason (Kamil 2026-11-22: not accepted): a fetched page, file or mail
can make the agent act on another client's domain, but it cannot write the person's prompt. In a turn started by another
session's message, or one whose prompt names no project ("odpisz im", "dzialaj"), the hit stays probable. A prompt whose
text still holds an injected tag (`</system-reminder>` quoted inside a sub-session note ends the stripped block early)
names no project (security review 171511).
The person's own text naming a domain stays `keyword`. Ignored for this rule: common shared providers (`SHARED_DOMAINS`:
gmail.com, wp.pl, github.com, ... and their subdomains such as mail.google.com), a bare public suffix (`PUBLIC_SUFFIXES`:
com.pl, co.uk, ...) and a domain that equals, contains or lies under another project's domain. Tracker work stays internal: a turn whose tool input
names `worktime` is internal as a whole, before any domain is looked at.

**Considered alternatives:** 1b (above; would also need a new scan of desktop metadata and a cache bump for zero gain);
2 (above; adds a rule and a new cap for zero gain, and would bill time when the person is at the keyboard doing something
else); making `keyword` certain in a turn with a prompt (rejected: on 21.11 10:06-10:13 tracker work named `summit` in its
report commands, so keywords alone would bill tracker work to the client); per-session auto-tag from the desktop title
(a title is written by a model, not evidence).

**Execution:** branch `feat/auto-attribution`; tests `tests/test_attribution.py` (domain matching, shared/multi-project
domains, repo slugs), `tests/test_measure.py` (prompt rule, cross-session message, tracker turn, no shared minute with another
project). Rollback: remove `domains` from a project file (also turns off ADR-0006 mail/browser matching), or revert the PR.

**Consequences:** days already accepted in the ledger do not change (`store.reconcile` keeps them; a differing recompute is a
"korekta" proposal). The window rule means prompts within N min of a domain hit in the same session become certain, and
prompt blocks merge within `human_gap_s` as before: the 21.11 block is 08:38-10:14. Pre-existing and unchanged: a billed human
block can cover the 5-minute lead of a tracker (internal) or unattributed prompt inside it (21.11: about 1.5 min more at 10:14);
tracked as a follow-up, not fixed here.

**Recurring cost:** 0 (same scan; domains added to the scanner needles, so a few more lines are parsed). One-off: the
scan cache version goes 3 -> 6, so the first run after the update rescans all transcripts once (about 160 s on 7.4 GB: 176 s cold vs 15 s with the cache, laptop).

**Open questions decided (2026-11-22):** Kamil: prompt injection is not accepted (-> the prompt-names-the-project
condition above), the repo stays private (checked: `private: true`); the rest decided by the implementer, cost of use first:
- automated prompts (a scheduled task, `claude -p`) that are not marked as another session's message still count as the
  person's prompt for every certain reason, as before this ADR; with the new condition such a prompt must also name the
  project. Telling automated prompts apart is B21, not this change.
- `PUBLIC_SUFFIXES` stays a hand-kept list, extended with Polish functional and regional domains (`waw.pl`, `biz.pl`,
  ...) and common hosting suffixes; a full Public Suffix List is a 230 kB file to keep current for a handful of clients.
- a mail draft (`create/update/save_draft`) counts: drafting the client's mail is client work.
- the billing effect (20.11 +426 s, 21.11 +1634 s) reaches frozen days only as "korekta" proposals the person accepts.
- cost of use: 0 (local, stdlib, no network, no paid API); one rescan after the update.

**Reversibility:** two-way door for the rule; nothing new is stored. Not free to undo: finished days that are not yet in
the ledger freeze automatically with the new rule, and after a revert they come back only as "korekta" proposals.

**Traps for future self:** a too generic domain now bills, not only suggests: add a new mass provider to `SHARED_DOMAINS`
before listing a client that uses one; never move this rule to the person's text (pasted mail headers would bill).
