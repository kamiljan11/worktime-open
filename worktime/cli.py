"""Command line: worktime report|add|start|stop|delete|list|project|tag|attribution|proposal|sync|doctor|setup|ui.

Exit codes: 0 ok, 1 user error (message, no traceback), 2 a data source failed (report still written).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path

from . import config as cfg
from . import manual
from .schema import SCHEMA_VERSION

PROMPT_HINT = "Więcej: worktime <polecenie> --help"


class UserError(Exception):
    pass


def _projects() -> dict[str, cfg.Project]:
    return cfg.load_projects()


def _active(projects: dict[str, cfg.Project]) -> dict[str, cfg.Project]:
    return {k: p for k, p in projects.items() if not p.archived}


def pick_project(name: str | None, projects: dict[str, cfg.Project], write: bool = False) -> cfg.Project:
    """`--project` is required for writes when more than one project is active (brief 15)."""
    active = _active(projects)
    if name:
        if name not in projects:
            raise UserError(f"nieznany projekt {name!r}; znane: {', '.join(sorted(projects)) or '(brak)'}")
        p = projects[name]
        if write and p.archived:
            raise UserError(f"projekt {name} jest zarchiwizowany (zamrożony), nie można dopisywać")
        return p
    if len(active) == 1:
        return next(iter(active.values()))
    raise UserError("podaj --project (aktywnych projektów: " + ", ".join(sorted(active)) + ")")


def _ledger():
    from .engine import ledger_for

    return ledger_for(cfg.load_machine())


def cmd_report(a) -> int:
    from . import engine, report

    projects = _projects()
    if a.project and a.project != "all":
        pick_project(a.project, projects)
    until = None
    if a.until:
        until = datetime.fromisoformat(a.until.replace("Z", "+00:00")).timestamp()
    snap = engine.run(projects=projects, until=until, freeze=not a.no_freeze and until is None)
    keys = [a.project] if a.project and a.project != "all" else sorted(snap.projects)
    act = _activity(snap, until)
    net = _network(snap, until)
    from .ci_sources import ci_cost_for
    from .usage_sources import cost_for

    cost, cost_st = cost_for(snap)
    ci, ci_st = ci_cost_for(snap)
    extra = {"person": snap.person, "statuses": snap.statuses + act["statuses"] + net["statuses"] + cost_st + ci_st,
             "problems": snap.ledger_problems, "activity": act, "network": net, "cost": cost, "ci": ci}
    for key in keys:
        if key not in snap.projects:
            print(f"{key}: ta maszyna ({snap.person}) nie jest członkiem projektu, pomijam")
            continue
        p = snap.projects[key]
        rows = [r for r in snap.rows if not a.since or r.date >= a.since]
        out = Path(a.out) if a.out else cfg.out_dir(snap.machine, p)
        files = report.write_reports(out, p, rows, snap.generated_at, extra)
        t = report.totals(report.billed_rows(rows, key))
        print(f"{p.client}: Ty {report.hm(t.get('human_s', 0))}, agenci {report.hm(t.get('agent_s', 0))}, "
              f"suma {report.hm(t.get('sum_s', 0))}, zegarowo {report.hm(t.get('wallclock_s', 0))} "
              f"(rozliczane: {report.BASIS_LABEL[p.billing_basis]})")
        for f in files:
            print(f"  zapisano {f}")
    if snap.proposals:
        print(f"Propozycja do akceptacji: {len(snap.proposals)} wierszy (worktime proposal list)")
    bad = snap.failed_sources
    for s in bad:
        print(f"BŁĄD źródła {s.name}: {s.detail}", file=sys.stderr)
    for x in snap.ledger_problems:
        print(f"UWAGA rejestr: {x}", file=sys.stderr)
    failed = bool(bad or snap.ledger_problems)
    if until is None and (not a.project or a.project == "all"):
        # only the full daily run (what the timer starts) is a trace for doctor: a manual one-project report must not
        # hide a dead timer on Windows, where there is no systemd unit to ask
        from .doctor import write_report_marker

        write_report_marker(not failed, activity=act["statuses"])
    return 2 if failed else 0


ACTIVITY_DAYS = 35


def _activity(snap, until: float | None) -> dict:
    """Probable activity for the report (ADR-0006): computed at report time, never frozen or pushed."""
    from . import activity, activity_sources

    lo, hi = activity_sources.window(ACTIVITY_DAYS, until or snap.generated_at)
    hits, statuses = activity_sources.collect(snap.machine.activity, snap.projects, lo, hi)
    days: dict = {}
    for key, p in snap.projects.items():  # each project's own timezone decides its local day
        days.update(activity.day_seconds([h for h in hits if h.project == key], p.tz))
    return {"days": days, "suggestions": activity.suggestions(hits), "statuses": statuses}


NETWORK_DAYS = 35


def _network(snap, until: float | None) -> dict:
    """Time lost to the network (ADR-0007): computed at report time from local sources, never frozen or pushed."""
    from . import activity_sources, netloss, netloss_sources

    lo, hi = activity_sources.window(NETWORK_DAYS, until or snap.generated_at)
    gaps, link, probe, statuses = netloss_sources.collect(snap.machine.transcript_roots, lo, hi)
    spans = [netloss.WorkSpan(s.session, s.target, s.lo, s.hi) for s in snap.spans if s.target in snap.projects]
    present = _present(snap, lo, hi)
    days = netloss.day_seconds(gaps, link, probe, spans, {k: p.tz for k, p in snap.projects.items()}, present)
    return {"days": days, "statuses": statuses}


def _present(snap, lo: float, hi: float):
    """Presence slots (person at an awake machine) or None without a presence source; same rule as billing."""
    from .measure import presence_slots
    from .sources import read_presence

    samples, st = read_presence(snap.machine.presence_db)
    if st.status != "ok":
        return None
    rules = next(iter(snap.projects.values())).rules if snap.projects else cfg.rules_mod.RULES
    return presence_slots([x for x in samples if lo <= x[0] <= hi], rules)


CI_DAYS = 30


def cmd_ci_sync(a) -> int:
    """Fetch GitHub Actions jobs of the projects' repos (and extra --repo) into the local cache (ADR-0011)."""
    from datetime import timedelta

    from . import ci_cost, ci_sources

    projects = _projects()
    repos = sorted(set(ci_cost.repo_projects(projects)) | {r for x in a.repo or [] if (r := ci_cost.repo_of(x))})
    if not repos:
        print("Żaden projekt nie ma pola `repos` z github.com/właściciel/nazwa (i brak --repo).", file=sys.stderr)
        return 2
    token = ci_sources.token_from_env(cfg.load_machine().sync.secret_name)
    if not token:
        print("Brak tokenu GitHub w zmiennej środowiskowej (sync.secret_name, GITHUB_TOKEN albo GH_TOKEN).",
              file=sys.stderr)
        return 2
    starts = [p.start.date() for p in projects.values() if ci_cost.repo_projects({p.key: p})]
    today = datetime.now(UTC).date()  # UTC like the cache and the run listing
    since = date.fromisoformat(a.since) if a.since else min([*starts, today - timedelta(days=CI_DAYS)])
    statuses = ci_sources.run_sync(repos, since, ci_sources.github_http(token))
    for s in statuses:
        print(f"{s.name}: {s.status} {s.detail}", file=sys.stderr if s.status == "error" else sys.stdout)
    _print_ci_window(a.days)
    return 1 if any(s.status == "error" for s in statuses) else 0


def _print_ci_window(days: int) -> None:
    """Minutes and list price per repo for the last `days` days, straight from the cache (also repos of no project)."""
    from collections import defaultdict
    from datetime import timedelta

    from . import ci_cost, ci_sources

    pricing = ci_cost.load_pricing()
    lo = (datetime.now(UTC) - timedelta(days=days)).timestamp()
    per: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    for j in ci_sources.jobs_of(ci_sources.load_cache()):
        if j.completed >= lo:
            usd = ci_cost.job_usd(pricing, j)
            row = per[j.repo]
            row[0] += ci_cost.job_minutes(j)
            row[1] += usd or 0.0
            row[2] += ci_cost.job_minutes(j) if usd is None else 0
    for repo, (m, usd, unpriced) in sorted(per.items()):
        extra = f", bez ceny {unpriced:.0f} min" if unpriced else ""
        print(f"ostatnie {days} dni {repo}: {m:.0f} min, cena listowa {ci_cost.fmt_usd(usd)}{extra}")


def cmd_net_probe(a) -> int:
    """One connectivity sample for the "stracone przez sieć" report section (Linux timer every 5 min)."""
    from . import netloss_sources
    from .fsutil import LockTimeout

    ok = netloss_sources.probe_once()
    try:
        netloss_sources.record_probe(ok)
    except LockTimeout:
        print("sonda: log zajęty przez inny proces, próbka pominięta", file=sys.stderr)
        return 1
    if not a.quiet:
        print("sieć OK" if ok else "sieć: brak połączenia z API")
    return 0


def cmd_suggest(a) -> int:
    """Manual-entry suggestions from sent mail and calendar (nothing is added; copy a line to accept it)."""
    from . import activity, engine

    snap = engine.run(projects=_projects(), freeze=False)
    act = _activity(snap, None)
    for s in act["statuses"]:
        if s.status != "ok":
            print(f"źródło {s.name}: {s.status} {s.detail}")
    rows = [s for s in act["suggestions"] if not a.project or s.project == a.project]
    if a.since:
        rows = [s for s in rows if datetime.fromtimestamp(s.start, snap.projects[s.project].tz)
                .date().isoformat() >= a.since]
    for s in rows:
        print(activity.add_command(s, snap.projects[s.project].tz))
    if not rows:
        print("brak propozycji")
    return 0


def _positive(v: str) -> int:
    """argparse type: a whole number of days > 0."""
    try:
        n = int(v)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"nie jest liczbą całkowitą: {v!r}") from exc
    if n <= 0:
        raise argparse.ArgumentTypeError(f"musi być > 0: {n}")
    return n


def _iso_date(v: str) -> str:
    """argparse type: a real calendar date (a typo must not silently filter everything out)."""
    try:
        return date.fromisoformat(v).isoformat()
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"nie jest datą RRRR-MM-DD: {v!r}") from exc


def _tz(project: cfg.Project):
    return project.tz


def cmd_add(a) -> int:
    p = pick_project(a.project, _projects(), write=True)
    day = date.fromisoformat(a.date) if a.date else None
    created = manual.add(_ledger(), p.key, a.note, day, a.frm, a.to, p.tz, a.source, entry_type=a.entry_type or "",
                         hours=a.hours, confirmed_overlap=a.confirm_overlap)
    print("dodano" if created else "taki wpis już jest, nic nie dodano")
    return 0


def cmd_start(a) -> int:
    p = pick_project(a.project, _projects(), write=True)
    manual.start_timer(cfg.data_dir() / "active.json", p.key, a.note)
    print(f"start: {p.client}")
    return 0


def cmd_stop(a) -> int:
    projects = _projects()
    st = manual.timer_state(cfg.data_dir() / "active.json")
    key = a.project or (st or {}).get("project")
    p = pick_project(key, projects)
    created = manual.stop_timer(cfg.data_dir() / "active.json", _ledger(), p.tz, a.project, to=a.to,
                                discard=a.discard)
    print("odrzucono licznik" if a.discard else ("zapisano wpis" if created else "taki wpis już był"))
    return 0


def cmd_delete(a) -> int:
    ok = manual.delete_entry(_ledger(), a.id, a.reason)
    if not ok:
        raise UserError(f"nie ma aktywnego wpisu {a.id}")
    print("usunięto (zostaje ślad w rejestrze)")
    return 0


def cmd_list(a) -> int:
    for e in manual.entries(_ledger().rows(), a.project):
        print(f"{e.id}  {e.project}  {e.start:%Y-%m-%d %H:%M}Z-{e.end:%H:%M}Z  {e.seconds / 3600:.2f} h  "
              f"{e.type}  {e.note}  ({e.author}, {e.created_at})")
    return 0


def cmd_project(a) -> int:
    from .fsutil import atomic_write

    projects = _projects()
    d = cfg.projects_dir()
    if a.action == "list":
        for p in projects.values():
            print(f"{p.key:12} {p.client:20} start {p.start:%Y-%m-%d} {'ARCHIWUM' if p.archived else 'aktywny'} "
                  f"członkowie: {', '.join(p.members)}")
    elif a.action == "show":
        p = pick_project(a.key, projects)
        print(json.dumps(cfg.project_to_dict(p), ensure_ascii=False, indent=2))
    elif a.action == "add":
        if not a.key or a.key in projects:
            raise UserError("podaj nowy, nieużywany klucz projektu")
        from . import shared_projects

        raw = {"schema_version": SCHEMA_VERSION, "key": a.key, "client": a.client or a.key,
               "label": a.label or a.key,
               "start": a.start, "members": a.members.split(",") if a.members else [],
               "repos": a.repos.split(",") if a.repos else [], "path_names": a.path_names.split(",")
               if a.path_names else [], "keywords": a.keywords.split(",") if a.keywords else [a.key]}
        p = shared_projects.queue(raw, projects)
        if cfg.load_machine().sync.remote:
            print(f"dodano firmę {p.key}; trafi do zespołu przy najbliższej synchronizacji (gałąź data, ADR-0009)")
        else:
            print(f"dodano firmę {p.key} (tylko na tym komputerze: brak sync.remote)")
    elif a.action == "archive":
        p = pick_project(a.key, projects)
        if not (d / f"{p.key}.json").is_file():
            raise UserError(f"{p.key} jest firmą wspólną (gałąź data): archiwizacja jeszcze nie działa (BACKLOG B22)")
        raw = cfg.project_to_dict(p)
        raw["archived"] = True
        raw["end"] = raw["end"] or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        atomic_write(d / f"{p.key}.json", json.dumps(raw, ensure_ascii=False, indent=2) + "\n")
        print(f"zarchiwizowano {p.key} (koniec {raw['end']})")
    return 0


def cmd_tag(a) -> int:
    from .fsutil import append_line, canonical, file_lock
    from .ledger import now_iso

    projects = _projects()
    if a.target not in projects and a.target not in ("@internal", "none"):
        raise UserError("cel: klucz projektu, @internal albo none")
    path = cfg.data_dir() / "tags.jsonl"
    with file_lock(path.with_name("tags.jsonl.lock")):
        append_line(path, canonical({"session": a.session, "target": a.target, "at": now_iso(),
                                     "by": cfg.load_machine().person}))
    print(f"sesja {a.session} -> {a.target} (lokalnie; zadziała przy następnym liczeniu)")
    return 0


def cmd_attribution(a) -> int:
    from . import engine
    from .attribution import session_hash

    snap = engine.run(freeze=False)
    target = a.project
    per: dict[str, dict] = {}
    by_key = {s.key: s for s in snap.sessions}
    for sp in snap.spans:
        if target and sp.target.split("~")[0] != target:
            continue
        s = by_key[sp.session]
        d = per.setdefault(s.session_id, {"secs": 0.0, "reasons": set(), "conf": set(), "files": set(),
                                          "slug": s.slug, "title": s.title, "first": sp.lo, "last": sp.hi})
        d["secs"] += sp.hi - sp.lo
        d["reasons"] |= set(sp.reasons)
        d["conf"].add(sp.confidence)
        d["files"].add(sp.session)
        d["first"], d["last"] = min(d["first"], sp.lo), max(d["last"], sp.hi)
    top = sorted(per.items(), key=lambda kv: -kv[1]["secs"])[: a.top]
    for sid, d in top:
        print(f"{sid[:8]} ({session_hash(sid)}) {d['secs'] / 3600:6.2f} h okien  {'/'.join(sorted(d['conf']))}  "
              f"powody: {','.join(sorted(d['reasons']))}  {datetime.fromtimestamp(d['first']):%m-%d %H:%M}.."
              f"{datetime.fromtimestamp(d['last']):%m-%d %H:%M}  pliki {len(d['files'])}  {d['slug'][-40:]}"
              + (f"  „{d['title'][:50]}”" if d["title"] else ""))
    return 0


def cmd_proposal(a) -> int:
    from . import engine, store
    from .rules import version

    m = cfg.load_machine()
    rows = store.load_proposal(cfg.data_dir())
    if a.action == "list":
        for r in rows:
            v = r.values
            h = sum(b - x for x, b in v.get("human_iv", [])) / 3600
            ag = sum(b - x for x, b in v.get("agent_iv", [])) / 3600
            print(f"{r.id}  {r.kind:10} {r.project} {r.period:10} {r.date}  Ty {h:.2f} h  agenci {ag:.2f} h  "
                  f"powody {v.get('reasons', {})}")
        print(f"{len(rows)} wierszy")
        return 0
    pick = rows if a.all else [r for r in rows if r.id in set(a.ids)]
    if not pick:
        raise UserError("nic nie wybrano (podaj id albo --all)")
    if a.action == "accept":
        projects = _projects()
        n = store.accept(engine.ledger_for(m), pick, m.person, {k: version(p.rules) for k, p in projects.items()})
        print(f"zaakceptowano {n}")
    else:
        n = store.reject(cfg.data_dir(), pick, m.person)
        print(f"odrzucono {n} (zostają lokalnie jako ślad)")
    store.save_proposal(cfg.data_dir(), [r for r in rows if r not in pick])
    return 0


def cmd_sync(a) -> int:
    from . import sync

    return sync.run_cli(a)


def cmd_doctor(a) -> int:
    from . import doctor

    return doctor.run_cli(a)


def cmd_setup(a) -> int:
    from . import setup

    return setup.run_cli(a)


def cmd_update(a) -> int:
    from . import sync

    return sync.update_cli(a)


def cmd_ui(a) -> int:
    from . import ui

    if a.action == "stop":
        return ui.stop()
    if a.open or a.dry_run:
        return ui.launch(dry_run=a.dry_run)
    ui.serve(a.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="worktime", description=__doc__, epilog=PROMPT_HINT)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("report", help="policz, zamroź zakończone dni, zapisz CSV + markdown")
    r.add_argument("--project", help="klucz projektu albo all (domyślnie wszystkie)")
    r.add_argument("--since", metavar="YYYY-MM-DD")
    r.add_argument("--until", metavar="ISO", help="stan na chwilę (bez zamrażania; do porównań)")
    r.add_argument("--no-freeze", action="store_true")
    r.add_argument("--out")
    r.set_defaults(fn=cmd_report)
    sg = sub.add_parser("suggest", help="podpowiedzi wpisów z wysłanej poczty i kalendarza (nic nie dopisuje)")
    sg.add_argument("--project")
    sg.add_argument("--since", metavar="YYYY-MM-DD", type=_iso_date)
    sg.set_defaults(fn=cmd_suggest)
    ci = sub.add_parser("ci-sync", help="pobierz minuty GitHub Actions repozytoriów projektów (sieć, token z env)")
    ci.add_argument("--since", type=_iso_date,
                    help="od dnia RRRR-MM-DD (domyślnie najwcześniejszy start projektu z repos, "
                         "co najmniej 30 dni wstecz)")
    ci.add_argument("--repo", action="append", help="dodatkowe repo github.com/właściciel/nazwa (powtarzalne)")
    ci.add_argument("--days", type=_positive, default=CI_DAYS, help="okno podsumowania per repo (dni)")
    ci.set_defaults(fn=cmd_ci_sync)
    npb = sub.add_parser("net-probe", help="jedna próbka łączności z API (timer co 5 min, do sekcji strat sieci)")
    npb.add_argument("--quiet", action="store_true")
    npb.set_defaults(fn=cmd_net_probe)
    a = sub.add_parser("add", help="dopisz przedział ręczny (czas lokalny projektu)")
    a.add_argument("--project")
    a.add_argument("--note", required=True)
    a.add_argument("--date", help="YYYY-MM-DD, domyślnie dziś")
    a.add_argument("--from", dest="frm", required=True, metavar="HH:MM")
    a.add_argument("--to", metavar="HH:MM")
    a.add_argument("--hours", type=float)
    a.add_argument("--type", dest="entry_type", choices=manual.ENTRY_TYPES)
    a.add_argument("--source", default="manual")
    a.add_argument("--confirm-overlap", action="store_true",
                   help="świadomie: wpis wygrywa z zmierzonym czasem innej firmy")
    a.set_defaults(fn=cmd_add)
    s = sub.add_parser("start", help="start licznika ręcznego")
    s.add_argument("--project")
    s.add_argument("--note", default="")
    s.set_defaults(fn=cmd_start)
    s = sub.add_parser("stop", help="zatrzymaj licznik i zapisz wpis")
    s.add_argument("--project")
    s.add_argument("--to", metavar="HH:MM", help="kiedy naprawdę skończyłeś (licznik zapomniany)")
    s.add_argument("--discard", action="store_true", help="odrzuć licznik bez zapisu")
    s.set_defaults(fn=cmd_stop)
    d = sub.add_parser("delete", help="usuń wpis ręczny (ślad zostaje)")
    d.add_argument("id")
    d.add_argument("--reason", default="")
    d.set_defaults(fn=cmd_delete)
    li = sub.add_parser("list", help="lista wpisów ręcznych")
    li.add_argument("--project")
    li.set_defaults(fn=cmd_list)
    pr = sub.add_parser("project", help="projekty (dane w projects/*.json)")
    pr.add_argument("action", choices=("add", "list", "show", "archive"))
    pr.add_argument("key", nargs="?")
    for opt in ("client", "label", "members", "repos", "path_names", "keywords"):
        pr.add_argument(f"--{opt.replace('_', '-')}", dest=opt, help="lista po przecinku" if opt in (
            "members", "repos", "path_names", "keywords") else None)
    pr.add_argument("--start", dest="start", help="początek liczenia z strefą czasu, np. 2026-11-01T00:00:00Z")
    pr.set_defaults(fn=cmd_project)
    t = sub.add_parser("tag", help="przypisz całą sesję do projektu (lokalnie)")
    t.add_argument("session")
    t.add_argument("target")
    t.set_defaults(fn=cmd_tag)
    at = sub.add_parser("attribution", help="sesje z czasem przypisanym do projektu i powody")
    at.add_argument("--project")
    at.add_argument("--top", type=int, default=10)
    at.set_defaults(fn=cmd_attribution)
    pp = sub.add_parser("proposal", help="propozycja do akceptacji (przeszła praca, korekty)")
    pp.add_argument("action", choices=("list", "accept", "reject"))
    pp.add_argument("ids", nargs="*")
    pp.add_argument("--all", action="store_true")
    pp.set_defaults(fn=cmd_proposal)
    sy = sub.add_parser("sync", help="eksport agregatów + wymiana przez gałąź data")
    sy.add_argument("--no-push", action="store_true")
    sy.set_defaults(fn=cmd_sync)
    dc = sub.add_parser("doctor", help="pokrycie źródeł, kanarek, flagi")
    dc.add_argument("--json", action="store_true")
    dc.set_defaults(fn=cmd_doctor)
    su = sub.add_parser("setup", help="konfiguracja tej maszyny dla osoby")
    su.add_argument("--person", required=True)
    su.add_argument("--project-path", action="append", default=[], metavar="KLUCZ=ŚCIEŻKA")
    su.add_argument("--scan-root", action="append", default=[], help="gdzie szukać repo projektów")
    su.add_argument("--remote", default="", help="PRYWATNE repo zespołu na gałąź data (nigdy publiczne)")
    su.add_argument("--auto-update", action="store_true",
                    help="aktualizuj kod sam także z upstreamu (np. publiczne worktime-open), gałąź stable")
    su.add_argument("--yes", action="store_true", help="bez pytań (wartości wykryte automatycznie)")
    su.add_argument("--dry-run", action="store_true", help="pokaż plan, nic nie zmieniaj")
    su.add_argument("--no-shortcut", action="store_true")
    su.add_argument("--no-schedule", action="store_true")
    su.add_argument("--sync-wrapper", default="", help="prefiks komendy strażnika, np. most sekretów")
    su.set_defaults(fn=cmd_setup)
    up = sub.add_parser("update", help="pokaż i zastosuj nowe commity kodu (tylko na żądanie)")
    up.add_argument("--yes", action="store_true")
    up.set_defaults(fn=cmd_update)
    u = sub.add_parser("ui", help="lokalne okno (127.0.0.1)")
    u.add_argument("action", nargs="?", choices=("serve", "stop"), default="serve")
    u.add_argument("--port", type=int, default=0)
    u.add_argument("--open", action="store_true", help="uruchom (albo użyj działającego) i otwórz okno")
    u.add_argument("--dry-run", action="store_true", help="pokaż, co by uruchomił launcher")
    u.set_defaults(fn=cmd_ui)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    t0 = time.time()
    try:
        rc = args.fn(args)
    except (UserError, manual.ManualError, cfg.ConfigError) as exc:
        print(f"błąd: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:  # bad --date / --until format etc.
        print(f"błąd: {exc}", file=sys.stderr)
        return 1
    if args.cmd in ("report", "sync") and time.time() - t0 > 60:
        print(f"(trwało {time.time() - t0:.0f} s)", file=sys.stderr)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
