# Macierz obszarow (pg/design.md G)

Kazdy wiersz: DECYZJA (+Dowod: plik/ADR/komenda) / NIE TERAZ (+Sygnal powrotu z liczba) / NIE DOTYCZY (+powod).
Warstwy stack-*: Stack Picker (https://claude.ai/artifact/CaWzJDJ4iikuxtnh2FZooD; kopia ~/.claude/skills/architecture-advisor/assets/stack-picker.html) -> 'Kopiuj wiersze do obszary.md'. Sprawdzenie: node ~/.claude/bin/sd-matrix-lint.js --repo .

| Obszar (id) | Status | Decyzja / uzasadnienie | Dowod | Sygnal powrotu |
|---|---|---|---|---|
| Client / Server Model (client-server) | DECYZJA | lokalny serwer stdlib na 127.0.0.1 + okno przegladarki | docs/adr/0001-local-gui-stdlib-server-browser-app-window.md |  |
| Scaling (scaling) | NIE DOTYCZY | 2 uzytkownikow, kazdy liczy lokalnie swoje logi |  |  |
| Microservices vs Monolith (microservices-monolith) | DECYZJA | jeden pakiet Python (monolit modulowy) | worktime/ |  |
| Load Balancing (load-balancing) | NIE DOTYCZY | brak ruchu sieciowego, 1 proces na maszyne |  |  |
| Kubernetes (kubernetes) | NIE DOTYCZY | aplikacja desktopowa, brak serwera |  |  |
| Docker & Containers (docker-containers) | NIE DOTYCZY | stdlib Python uruchamiany wprost; kontener = zbedny koszt |  |  |
| Linux Fundamentals (linux) | DECYZJA | Linux (systemd user timer) + Windows (Task Scheduler/skrot) | worktime/setup.py |  |
| Databases (databases) | DECYZJA | pliki JSON/JSONL + odczyt ro presence.db (sqlite) | worktime/store.py, worktime/sources.py:389 |  |
| Replication & Sharding (replication-sharding) | NIE DOTYCZY | dane per osoba, sync agregatow przez git |  |  |
| Search (search) | NIE DOTYCZY | brak wyszukiwania; raport liczy z plikow |  |  |
| Geospatial Search (geospatial) | NIE DOTYCZY | brak danych lokalizacji |  |  |
| Stream Processing (stream-processing) | NIE DOTYCZY | przebieg wsadowy (report/sync), brak strumieni |  |  |
| Distributed Consensus (distributed-consensus) | DECYZJA | git jako jedyny wspolny stan; konflikt = reset do remote + odtworzenie z lokalnego ledgera | worktime/sync.py |  |
| Probabilistic Data Structures (probabilistic-ds) | NIE DOTYCZY | male wolumeny, liczenie dokladne |  |  |
| ID Generation at Scale (id-generation) | DECYZJA | id wpisow recznych generowane lokalnie | worktime/manual.py |  |
| CDNs & Edge (cdn-edge) | NIE DOTYCZY | brak publicznego frontu |  |  |
| Object & Blob Storage (object-storage) | NIE DOTYCZY | brak plikow binarnych |  |  |
| Caching (caching) | DECYZJA | zamrozone pomiary dnia (Measurement) zamiast ponownego liczenia | worktime/measure.py |  |
| Consistency vs Availability (CAP) (cap-consistency) | DECYZJA | lokalnie spojne (file_lock), zespol eventual przez git | worktime/fsutil.py, worktime/sync.py |  |
| Queues (queues) | NIE DOTYCZY | brak asynchronicznych zadan |  |  |
| Real-time (real-time) | NIE DOTYCZY | GUI odswiezane na zadanie, brak push |  |  |
| News Feed / Timeline (news-feed) | NIE DOTYCZY | brak feedu |  |  |
| Notification Systems (notifications) | DECYZJA | lokalne powiadomienia desktopowe (notify-send / toast) | worktime/notify.py |  |
| API Design (api-design) | DECYZJA | lokalne JSON API tylko dla wlasnego GUI, token per proces | worktime/ui.py |  |
| Authentication & Authorization (auth) | DECYZJA | brak kont; loopback + Host/Origin + token per proces | docs/adr/0001-local-gui-stdlib-server-browser-app-window.md |  |
| Rate Limiting (rate-limiting) | NIE DOTYCZY | tylko 127.0.0.1, jeden uzytkownik |  |  |
| Concurrency Control (concurrency) | DECYZJA | file_lock na run/manual; atomic_write | worktime/fsutil.py, worktime/engine.py:86 |  |
| Resilience Patterns (resilience) | DECYZJA | timeouty na git subprocess, heartbeat sync | worktime/sync.py |  |
| Idempotency & Retries (idempotency) | DECYZJA | report/sync powtarzalne; ledger z lancuchem hashy | worktime/ledger.py |  |
| Observability (observability) | DECYZJA | logi ui.log/ui.out w state_dir, worktime doctor | worktime/doctor.py |  |
| CI/CD Pipelines (cicd) | DECYZJA | GitHub Actions quality.yml (ruff, pytest) | .github/workflows/quality.yml |  |
| Deployment Strategies (deployment-strategies) | DECYZJA | git pull + worktime update; rollback = poprzedni commit | worktime/cli.py |  |
| Multi-region & DR (multi-region-dr) | NIE TERAZ | kopia = remote git z agregatami + lokalne logi |  | utrata danych u >=1 osoby albo >2 uzytkownikow |
| DNS & Routing (dns-routing) | NIE DOTYCZY | brak domeny |  |  |
| Latency Numbers (latency-numbers) | NIE DOTYCZY | lokalne operacje, raport < 5 s |  |  |
| Networking Fundamentals (networking) | DECYZJA | jedyny ruch wychodzacy = git push/pull do wspolnego remote | worktime/sync.py |  |
| Cloud Building Blocks (cloud-building-blocks) | NIE DOTYCZY | brak chmury poza remote git |  |  |
| Frontend (stack-fe) | DECYZJA | vanilla JS + HTML bez build chain | worktime/web/ |  |
| Styling / UI (stack-ui) | DECYZJA | wlasny CSS w worktime/web | worktime/web/ |  |
| Aplikacja mobilna (stack-mobile) | NIE DOTYCZY | tylko laptopy |  |  |
| Runtime (stack-rt) | DECYZJA | Python 3 stdlib | pyproject.toml |  |
| Compute / Hosting (stack-host) | NIE DOTYCZY | uruchamiane lokalnie |  |  |
| Auth (stack-auth) | NIE DOTYCZY | brak kont uzytkownikow |  |  |
| AI / LLM (stack-ai) | NIE DOTYCZY | brak wywolan LLM; czyta tylko transkrypty |  |  |
| Realtime (stack-rtm) | NIE DOTYCZY | brak realtime |  |  |
| Joby / automatyzacja (stack-jobs) | DECYZJA | systemd user timer 23:50 (Linux), Task Scheduler (Windows) | worktime/setup.py |  |
| Database (stack-db) | DECYZJA | pliki JSON/JSONL | worktime/store.py |  |
| ORM / Data Layer (stack-orm) | NIE DOTYCZY | brak bazy SQL do zapisu |  |  |
| File / Blob Storage (stack-blob) | NIE DOTYCZY | brak plikow binarnych |  |  |
| Search (stack-search) | NIE DOTYCZY | brak wyszukiwania |  |  |
| CMS / Content (stack-cms) | NIE DOTYCZY | brak tresci redakcyjnych; reguly w worktime/rules.py |  |  |
| Monitoring / APM (stack-mon) | NIE TERAZ | doctor + heartbeat zamiast APM |  | 2 ciche porazki sync w miesiacu |
| Product Analytics (stack-pa) | NIE DOTYCZY | 2 uzytkownikow, brak analityki |  |  |
| Web Analytics (stack-wa) | NIE DOTYCZY | brak strony WWW |  |  |
| CI / CD (stack-ci) | DECYZJA | GitHub Actions | .github/workflows/quality.yml |  |
| Sekrety (stack-sec) | DECYZJA | token git z env / credential helper, nie w plikach | worktime/sync.py |  |
| Transactional Email (stack-mail) | NIE DOTYCZY | brak maili |  |  |
| Payments (stack-pay) | NIE DOTYCZY | brak platnosci; faktury poza aplikacja |  |  |
| Faktury / księgowość (stack-inv) | NIE TERAZ | eksport CSV pod fakture recznie |  | >= 2 klientow fakturowanych miesiecznie z eksportu |
| e-ID / podpis (stack-eid) | NIE DOTYCZY | brak podpisu |  |  |
| SMS / głos (stack-sms) | NIE DOTYCZY | brak SMS |  |  |
| Wysyłka (stack-ship) | NIE DOTYCZY | brak wysylki |  |  |
