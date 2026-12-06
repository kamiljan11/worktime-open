# GLOSSARY — domain dictionary (EN in code / PL in the UI)

<!-- Names in code MUST come from here. A new term in a diff = a new row here. The IS column of the template is dropped: the product has no Icelandic UI. -->

| Term in code (EN) | Context (module) | PL (UI) | Meaning / rule |
|---|---|---|---|
| `person` | `config`, `team.json` | osoba | a human who bills time; key like `kamil`; one `machine.json` belongs to exactly one person |
| `project` / `client` | `config` | projekt / firma | a billed engagement, `projects/<key>.json`; `start` = billing start (UTC), `members` = persons who count it |
| `shared company` | `shared_projects` | firma wspólna | a company file on the data branch (`projects/<key>.json`), restricted keys, code files win on the same key (ADR-0009) |
| outbox (`projects-outbox`) | `shared_projects` | (kolejka) | a company added on this machine, visible at once, pushed by the next sync tick, removed after the push; `<key>.json.conflict` = the same key was pushed first by someone else |
| first seen (`shared-seen.json`) | `shared_projects` | — | when this machine first read a company from the data branch; a remote company counts only from then; for an own company = its typed start |
| preview | `project_suggest`, GUI | podgląd godzin | the engine run for the last 7 days with a candidate company, own scan cache, nothing frozen |
| data remote (`sync.remote`) vs code remote (`origin`) | `sync`, `autoupdate` | repo danych / repo kodu | data remote = the team's PRIVATE repo receiving the `data` branch; code remote = where the code checkout updates from; the same repo for the original team, different for a clone of the public copy (ADR-0012) |
| visibility check (`remote_check`) | `remote_check` | — | anonymous GitHub question "is the data remote public?" before setup and every push; public or unverifiable GitHub = refused (ADR-0012) |
| `auto_update` | `machine.json`, `autoupdate` | aktualizacja | explicit `true` = also take code updates from someone else's upstream; absent = only from the team's own repo; `false` = never (ADR-0009, ADR-0012) |
| public copy / export gate | `tools/publish_open` | — | `worktime-open`, built only by `publish.py` from a clean HEAD; deny list, redaction, gitleaks and tests must pass (ADR-0012) |
| `stable` | `autoupdate`, CI | wersja stabilna | branch moved by CI to a green `main` commit from a merged PR (in the public copy: by each release after the owner's export gates); machines fast-forward to it every sync tick when `origin` is the team's own repo or `"auto_update": true` |
| mapping summary (`mapping_summary`, heartbeat `mapping`) | `doctor`, `sync`, GUI Zespół | mapowanie (ostatnie 7 dni) | per company the transcript files with certain / only probable evidence in the last 7 days; counts only, pushed so the partner sees what mapped |
| `bez-firmy` (`UNMAPPED`) | `doctor` | bez firmy | sessions with no company evidence and their time (7 days); the local folder names are shown in Sprawdzenie only, never pushed; a warning unless `machine.json` has top-level `"unclaimed_ok": true` (the person measures only the listed companies: then ok, hours still shown) |
| orphan frozen days | `doctor.check_orphan_frozen` | zamrożone dni bez firmy | billed days in the ledger whose company is no longer defined; hidden from reports, so doctor raises an error |
| `machine` / `machine_id` | `config` | maszyna | one computer of a person; default id `<person>-<hostname>` |
| human time (`human_s`) | `measure` | Ty | time of a person: a genuine prompt covers [p - lead, p], blocks closer than the gap merge (`rules.py`) |
| agent time (`agent_s`) | `measure` | agenci | AI-agent work from transcript events, parallel sessions in union |
| `sum_s` | `assemble` | suma | human + agent; double counts when both work at once |
| `wallclock_s` | `assemble` | zegarowo | union of human and agent intervals = real elapsed time |
| `agent_session_s` | `measure` | czas sesji agentów | sum of each transcript file's own time; shows parallelism |
| `billing_basis` | `config` | podstawa rozliczenia | which number is billed for a project: `sum`, `wallclock` or `human` |
| `certain` / `probable` / `internal` | `attribution` | pewne / prawdopodobne / wewnętrzne | confidence of an attributed span; only certain time is billed, probable is listed separately, internal (work on the tracker) never |
| reason code | `attribution` | powód | why a span belongs to a project: `cwd`, `tool_path`, `tag` (certain), `domain` (certain in a turn whose prompt names the project, ADR-0008), `keyword` (probable) |
| `Target` / `Matcher` | `attribution` | — | project (or `@internal`) with its path names, keywords and local checkouts; extracts evidence |
| turn (segment) / `Span` | `attribution` | tura | window starting at a user message that begins a turn; a span is the time of one turn (or evidence window) for one target |
| `tag` | `cli`, `engine` | oznaczenie sesji | local override: whole session -> project, `@internal` or `none` |
| activity (`Hit`, `ActivityConfig`) | `activity`, `activity_sources` | aktywność poza Claude Code | probable-only time from browser history, sent-mail headers and calendar, matched at report time; never frozen, billed or pushed (ADR-0006) |
| `domains` | `config`, `projects/<key>.json` | domeny | client host suffixes (`smmt.test`); a visit or mail address under one of them belongs to the project; as the target of a Claude Code action (URL host, sent-mail recipient, network command host; `action_hosts.action_hosts`) it is billed evidence (ADR-0008); shared providers and their subdomains (`SHARED_DOMAINS`), bare public suffixes (`PUBLIC_SUFFIXES`) and a domain related to another project's are ignored there; too short a domain claims everybody's traffic |
| suggestion (`Suggestion`) | `activity`, `cli suggest` | podpowiedź wpisu ręcznego | a `worktime add` line built from sent mail / a calendar event; becomes billed only when a person runs it; not a `proposal` (propozycja = backfill/korekta row awaiting accept) |
| `extra` (machine.json) | `config` | nieznane klucze | top-level keys from a newer worktime: kept and written back, shown by `doctor`, otherwise ignored |
| network loss (`ApiGap`, `netloss`) | `netloss`, `netloss_sources` | stracone przez sieć | upper bound of time waiting for the network during work: API error gaps, Wi-Fi down, failed probes; shown, never billed or subtracted (ADR-0007) |
| API gap (`ApiGap`) | `netloss` | przerwa API | network-class API error line in a transcript -> next real reply of the same file, max 30 min, minus that file's median reply time; in the network section "Ty" = main session files and "agenci" = subagent files (not the measured human/agent time above) |
| `net-probe` | `cli`, `worktime-net.timer` | sonda łączności | DNS + TCP + verified TLS handshake to api.anthropic.com every 5 min; stores (ts, ok) |
| presence | `sources` | obecność | samples of laptop use from `presence.db`; may only extend a prompt block |
| manual entry (`manual_add`) | `manual` | wpis ręczny | owner-entered interval; types `spotkanie`, `telefon`, `praca offline`; always counted, one human minute = one project |
| tombstone (`manual_delete`) | `ledger`, `manual` | usunięcie | record that cancels an entry; the entry and the deletion stay in the ledger |
| ledger | `ledger` | rejestr | append-only `ledger.jsonl`; each record has `prev` and `hash` (ADR-0003) |
| frozen / accepted day (`day`) | `store` | zatwierdzony | a finished day's measurement stored in the ledger; never overwritten |
| proposal (`propozycja`) | `store` | propozycja do akceptacji | backfill row for days before onboarding; billed only after the person accepts it |
| correction (`korekta`) | `store` | korekta | recompute of an accepted day that differs (pruned transcript, rule change); needs a decision |
| acceptance history | `store.acceptance_history` | skąd są zatwierdzone dni | per period from the ledger: a day's origin is its first record (`accepted_by` auto = froze by itself, a person = accepted from a proposal); corrections counted with their change of certain hours; nothing new is stored |
| `onboarded_at` | `config`, `setup` | start liczenia na maszynie | first-setup time; days before it become proposals, not automatic hours |
| prior period | `config` | okres przed budową | informational period before billing start; never in billed totals |
| `switching_s` | `assemble` | przełączanie | human minutes moved to another project by the last-touch rule |
| watchdog | `sync`, `setup` | strażnik | the 15-minute timer running `worktime sync` |
| heartbeat | `sync` | heartbeat | `heartbeat.json`: last run/ok/push; a person is red after 2 h without a run (`ui.STALE_S`) |
| data branch / data clone | `sync` | gałąź data | branch `data` of `sync.remote`, cloned separately in `data_dir/data-repo`; folder per person |
| `pushed.jsonl` | `sync` | — | local log of sha256 values of what this person last pushed; basis of the own-folder tamper check |
| canary | `doctor` | kanarek | bundled transcript with a known result; fails when the transcript format or rules change |
| `rules_version` / `tracker_version` | `rules` | — | fingerprint of the effective rules / version of the code; stored with frozen days |
| API-price cost (`api_usd`, `cost.attribute`) | `cost` | koszt API / koszt agentów | what a project's agent messages would cost at list API prices (`pricing.json`); a comparison with the subscription, never billed or pushed (ADR-0010) |
| `weekly_limit_pct_est` / `usd_per_weekly_pct` | `cost`, `pricing.json` | % tyg. limitu (szac.) | estimated share of the weekly subscription limit = USD / measured USD per 1 % |
| limit week (`week_start`) | `cost` | tydzień limitu | from the last `reset_weekday`/`reset_hour_utc` (Friday 03:00 UTC) to now |
| CI list price (`ci_list_usd`, `ci_cost.attribute`) | `ci_cost` | koszt CI / cena listowa | GitHub Actions minutes of a project's repos priced per runner SKU from `ci-pricing.json`; not the bill (ADR-0011) |
| SKU (`actions_linux`, `actions_windows`, ...) | `ci_cost`, `ci-pricing.json` | runner | GitHub's billing unit for a runner type; derived from the job's `runs-on` label |
| included compute / discount | `ci_sources`, report | darmowa pula planu / rabat | the plan's monthly USD allowance (per plan in `ci-pricing.json › included_usd_per_month`) that GitHub subtracts account-wide; shown as GitHub reports it |
| `ci-sync` | `cli`, `ci_sources` | — | the only command that calls the GitHub REST API for CI; fills `ci-cache.json` |
| unpriced message | `cost` | bez ceny | an agent message whose model is not in `pricing.json`, `<synthetic>` or fast mode: counted, not priced |

## Terminy procesu (PG / slownik software house'u) — nie w kodzie produktu, ale w docs, CLAUDE.md i naradach

| Termin | PL | Znaczenie / regula |
|---|---|---|
| `pg.phase` | faza projektu | prototype / poc / mvp / production / maintenance / handoff; prototyp NIE jest produktem; promocja do production = PRR + (repo klienckie) odebrany etap |
| `pg.ownership` | wlasnosc kodu | mas-saas (licencja, kod nasz) / client-transferred (prawa przeniesione) / client-licensed / oss; musi zgadzac sie z LICENSE (R7) |
| `pg.sla` / SEV1-3 | umowa utrzymaniowa / krytycznosc | none / internal / contract; SEV1 = platnosci, logowanie, utrata danych (reakcja w godzinach); SEV2 = funkcja glowna z obejsciem; SEV3 = kosmetyka (RUNBOOK) |
| CR (change request) | zamowienie zmiany | prosba spoza `docs/SCOPE.md`; idzie do wyceny i decyzji klienta ZANIM powstanie kod; „przy okazji" = CR |
| protokol odbioru | acceptance | wiersz w `docs/ACCEPTANCE.md` (etap, URL preview, data, kto odebral); bez niego etap nie jest dostarczony |
| persona / instancja | osoba testowa / kontekst | persona = rola uzytkownika (gosc, biuro, mechanik, klient); instancja = persona x viewport x locale = osobny kontekst przegladarki w `qa-matrix` |
| sciezka krytyczna | critical path | flow, ktorego regresja = SEV1/SEV2; lista w `docs/CRITICAL-PATHS.md` |
| narada (pg-council) / catfish | council / adwokat diabla | decyzja dzialow jako protokol (fakty -> stanowiska -> catfish -> agregacja -> ADR ze sprzeciwem); catfish = rola, ktora ma NIE zgodzic sie z opcja wiodaca |
| dlug (BACKLOG) | dlug technologiczny | swiadomy skrot zapisany w `docs/quality/BACKLOG.md` z odsetkami i terminem splaty; TODO bez wiersza = blok commitu |
