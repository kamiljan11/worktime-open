"""`worktime doctor`: is the measurement trustworthy on THIS machine? (FIXLIST 6, 18, 28)

Checks, each with a status ok | warn | error and a Polish explanation:
  * every source: found, readable, how many files/events/sessions in the last 7 days, newest event;
  * mapping: per project, how many sessions carry certain/probable evidence (0 with recent activity = suspect);
  * canary: a bundled transcript with known answer runs through the real scanner + rules (catches a format
    change of the client: if the canary passes but real data shows 0, the mapping is wrong, not the parser);
  * commit holes: commits with no measured time around them (report flag "dziura w pomiarze");
  * heartbeat / last sync, ledger chain;
  * freshness: presence sample < 15 min while the person is active, daily report < 26 h (systemd result on Linux),
    project days with only probable time, proposals waiting > 3 days (design 2026-11-21).
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from . import config as cfg
from .attribution import Matcher, Target
from .measure import BILLED, PersonInput, measure
from .schema import SCHEMA_VERSION
from .sources import Scanner

CANARY_DIR = Path(__file__).resolve().parent / "canary"
CANARY_EXPECTED = {"human_s": 300, "agent_s": 360, "probable_human_s": 300}
WEEK = 7 * 86400
PRESENCE_MAX_AGE_S = 15 * 60
REPORT_MAX_AGE_S = 26 * 3600
PROPOSAL_MAX_AGE_S = 3 * 86400
PROBABLE_ONLY_DAYS = 14
REPORT_UNIT = "worktime-report.service"


def canary() -> dict:
    """Run the bundled transcript through the real scanner + rules; compare with the known answer."""
    p = cfg.project_from_dict({"key": "canary", "client": "Canary", "start": "2026-01-01T00:00:00Z",
                               "path_names": ["canary-repo"], "keywords": ["canary"]}, "canary")
    m = Matcher([Target("canary", ("canary-repo",), ("canary",), ())])
    lo, hi = datetime(2025, 1, 1, tzinfo=UTC).timestamp(), datetime(2027, 1, 1, tzinfo=UTC).timestamp()
    sessions, _ = Scanner(m, lo, hi, None).scan((CANARY_DIR,))
    res = measure({"canary": p}, PersonInput(sessions, {}, now=hi))
    got = {"human_s": 0, "agent_s": 0, "probable_human_s": 0}
    for k, meas in res.measurements.items():
        if k[1] == BILLED:
            got["human_s"] += meas.human_s
            got["agent_s"] += meas.agent_s
            got["probable_human_s"] += meas.probable_human_s
    return {"name": "canary", "expected": CANARY_EXPECTED, "got": got, "passed": got == CANARY_EXPECTED}


def _check(name: str, status: str, detail: str, **extra) -> dict:
    return {"name": name, "status": status, "detail": detail, **extra}


def _age(now: float, ts: float) -> str:
    mins = int((now - ts) // 60)
    return f"{mins} min" if mins < 120 else f"{mins // 60} h"


def last_presence_ts(db: Path) -> float | None:
    """Newest sample time in presence.db (read-only). Raises sqlite3.Error / OSError on a broken file."""
    con = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT MAX(ts) FROM samples").fetchone()
    finally:
        con.close()
    return float(row[0]) if row and row[0] is not None else None


def check_presence(db: Path | None, last_activity: float | None, now: float, reader=last_presence_ts) -> dict:
    """Presence sampler alive? Only an error while the person is active (transcript event in the last 15 min)."""
    name = "obecność (świeżość)"
    if db is None:
        return _check(name, "ok", "nie skonfigurowano (źródło opcjonalne)")
    if not db.is_file():
        return _check(name, "error", "skonfigurowana baza obecności nie istnieje")
    try:
        last = reader(db)
    except (sqlite3.Error, OSError, ValueError) as exc:
        return _check(name, "error", f"nie mogę odczytać bazy obecności ({type(exc).__name__})")
    active = last_activity is not None and now - last_activity <= PRESENCE_MAX_AGE_S
    if last is None:
        return _check(name, "error" if active else "warn", "baza obecności jest pusta")
    age = now - last
    if age <= PRESENCE_MAX_AGE_S:
        return _check(name, "ok", f"ostatnia próbka {_age(now, last)} temu", age_s=int(age))
    if active:
        return _check(name, "error", f"brak próbki od {_age(now, last)} mimo aktywności - sprawdź timer obecności",
                      age_s=int(age))
    return _check(name, "ok", f"ostatnia próbka {_age(now, last)} temu (brak aktywności)", age_s=int(age))


def report_marker_path() -> Path:
    return cfg.state_dir() / "report-last.json"


def write_report_marker(ok: bool, now: float | None = None, activity: list | None = None) -> None:
    """Called by `worktime report`: the cross-platform trace that a report ran (Windows has no systemd).

    `activity` = SourceStatus of the probable activity sources; only name + status are kept (fixed phrases), so the
    doctor can warn about a source that stopped working without the report failing (ADR-0006: never billed)."""
    from .fsutil import atomic_write, canonical

    now = now or time.time()
    doc = {"at": datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "ok": bool(ok),
           "activity": [{"name": s.name, "status": s.status} for s in activity or []]}
    try:
        atomic_write(report_marker_path(), canonical(doc))
    except OSError:
        pass  # a missing trace is reported by the doctor, it must never fail the report itself


def systemd_unit_state(unit: str = REPORT_UNIT) -> dict | None:
    """{'result': 'success', 'exit_ts': 1795246837.0} of a user unit, or None when systemd is not there."""
    if sys.platform != "linux" or not shutil.which("systemctl"):
        return None
    try:
        out = subprocess.run(["systemctl", "--user", "show", unit, "-p", "Result", "-p", "ExecMainExitTimestamp",
                              "--timestamp=unix"], capture_output=True, text=True, timeout=10, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    vals = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    exit_raw = vals.get("ExecMainExitTimestamp", "").lstrip("@")
    return {"result": vals.get("Result", ""), "exit_ts": float(exit_raw) if exit_raw.isdigit() else None}


def _read_marker(path: Path) -> dict | None:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def check_daily_report(now: float, marker: dict | None, unit: dict | None) -> dict:
    """Did a report run in the last 26 h, and did the scheduled unit finish with success (Linux)?"""
    name = "raport dzienny"
    times = []
    if unit:  # Linux: the scheduled unit decides; a manual report must not hide a dead (or never started) timer
        if unit.get("exit_ts"):
            times.append(float(unit["exit_ts"]))
    elif marker and isinstance(marker.get("at"), str):
        try:
            times.append(datetime.fromisoformat(marker["at"].replace("Z", "+00:00")).timestamp())
        except ValueError:
            pass
    if unit and unit.get("result") not in ("success", ""):
        return _check(name, "error",
                      f"{REPORT_UNIT}: wynik {unit['result']} - zobacz journalctl --user -u {REPORT_UNIT}")
    if marker and marker.get("ok") is False:
        return _check(name, "error", "ostatni raport zakończył się błędem źródła lub rejestru")
    if not times:
        return _check(name, "warn", "brak śladu uruchomienia raportu (worktime report)")
    last = max(times)
    if now - last > REPORT_MAX_AGE_S:
        if not unit:  # no scheduled unit here (Windows): a stale manual trace is a hint, not a broken timer
            return _check(name, "warn", f"ostatni pełny raport {_age(now, last)} temu (nic go tu nie planuje)",
                          age_s=int(now - last))
        return _check(name, "error", f"ostatni raport {_age(now, last)} temu (limit 26 h)", age_s=int(now - last))
    return _check(name, "ok", f"ostatni raport {_age(now, last)} temu", age_s=int(now - last))


def check_activity_sources(marker: dict | None) -> dict | None:
    """Probable activity sources that were configured but did not read in the last report; None = none configured."""
    srcs = [s for s in (marker or {}).get("activity") or [] if isinstance(s, dict)]
    if not srcs:
        return None
    bad = [f"{s.get('name')} ({s.get('status')})" for s in srcs if s.get("status") != "ok"]
    if not bad:
        return _check("aktywność (źródła)", "ok", f"{len(srcs)} źródeł czytanych w ostatnim raporcie")
    return _check("aktywność (źródła)", "warn",
                  f"nie działa: {', '.join(bad)} - worktime suggest pokaże szczegóły; czas pewny bez zmian")


def check_config_extra(extra: dict) -> dict | None:
    """Top-level machine.json keys this version does not know: from a newer worktime or a typo. Kept, not used."""
    if not extra:
        return None
    return _check("konfiguracja", "warn", f"nieznane klucze w machine.json: {', '.join(sorted(extra))} "
                  "- nowsza wersja worktime (worktime update) albo literówka; ta wersja je pomija")


def check_hidden_projects(hidden: list[str]) -> dict | None:
    """Own <config>/projects/ replaces the repo's folder as a whole: companies only in the repo must not vanish
    silently (data review 2026-12-05)."""
    if not hidden:
        return None
    return _check("firmy z repo", "warn", f"pominięte, bo masz własny folder projects/: {', '.join(hidden)} - "
                  "skopiuj potrzebne pliki do własnego folderu albo go usuń")


def check_shared_projects(problems: list[str], pending: list[str]) -> dict:
    """ADR-0009: bad shared company files are skipped, so they must be visible here."""
    if problems:
        return _check("firmy wspólne", "warn", "; ".join(problems)[:400])
    return _check("firmy wspólne", "ok", f"czeka na wysłanie: {', '.join(pending)}" if pending else "bez problemów")


def check_orphan_frozen(accepted_keys, projects) -> dict:
    """Frozen (billed) days of a company that is no longer defined (a shared company skipped or edited away, a code
    project removed) stay in the ledger but drop out of every report: that must never be silent."""
    lost: dict[str, int] = {}
    for key in accepted_keys:
        if key[0] not in projects:
            lost[key[0]] = lost.get(key[0], 0) + 1
    if not lost:
        return _check("zamrożone dni bez firmy", "ok", "brak")
    names = ", ".join(f"{k} ({n} dni)" for k, n in sorted(lost.items()))
    return _check("zamrożone dni bez firmy", "error", f"{names}: godziny są w ledgerze, ale nie ma ich w raporcie - "
                  "przywróć definicję firmy (zob. firmy wspólne)", projects=sorted(lost))


def check_update(last: dict) -> dict | None:
    """Last automatic code update (autoupdate.py). None = never ran (sync disabled or first tick pending)."""
    if not last:
        return None
    st, detail = str(last.get("status")), str(last.get("detail", ""))
    if st in ("updated", "current"):
        return _check("aktualizacja kodu", "ok", "zaktualizowano" if st == "updated" else "kod aktualny")
    if st == "disabled":
        return _check("aktualizacja kodu", "ok", detail)
    # error, rolled_back, skipped (other branch, local changes, no stable, not fast-forward): this machine is not
    # getting new code; silence here would leave it on old code for weeks (ops review 2026-11-22)
    return _check("aktualizacja kodu", "warn", f"{'nie udała się' if st == 'error' else 'wstrzymana'}: {detail}")


def check_probable_only(rows, today: str | dict[str, str], days: int = PROBABLE_ONLY_DAYS) -> dict:
    """Finished billed-period days (today excluded: still in progress) where a project has probable time but no
    certain time: mapping gap or missing tag. `today` = one local date, or one per project (its own timezone)."""
    from datetime import date, timedelta

    def window(project: str) -> tuple[str, str] | None:
        t = today if isinstance(today, str) else today.get(project)
        return ((date.fromisoformat(t) - timedelta(days=days)).isoformat(), t) if t else None

    hits = set()
    for r in rows:
        w = window(r.project)
        if (w and r.period == BILLED and w[0] <= r.date < w[1] and r.human_s + r.agent_s == 0
                and r.probable_human_s + r.probable_agent_s > 0):
            hits.add(f"{r.project} {r.date}")
    hits = sorted(hits)
    if not hits:
        return _check("dni tylko prawdopodobne", "ok", f"brak (ostatnie {days} dni)")
    return _check("dni tylko prawdopodobne", "warn",
                  f"{len(hits)}: {', '.join(hits[:5])} - przypisz sesje (worktime tag) albo dopisz wpis",
                  days=hits)


def check_proposals(proposals, seen: dict[str, float], now: float) -> dict:
    """Proposal rows nobody accepted or rejected for more than 3 days."""
    old = [p for p in proposals if now - seen.get(p.id, now) > PROPOSAL_MAX_AGE_S]
    if not old:
        return _check("propozycje czekają", "ok", f"{len(proposals)} w propozycji, żadna > 3 dni")
    return _check("propozycje czekają", "warn",
                  f"{len(old)} wierszy czeka > 3 dni - worktime proposal list", count=len(old))


UNMAPPED = "bez-firmy"  # key in the heartbeat mapping: sessions no company claimed


def _slug_label(session_key: str) -> str:
    """Transcript folder (the encoded working directory) without the encoded home prefix, for local display only."""
    slug = session_key.split("/", 1)[0]
    home = str(Path.home()).replace("\\", "-").replace("/", "-").replace(":", "-")
    return slug[len(home):].lstrip("-") or slug if slug.startswith(home) else slug.lstrip("-")


def mapping_summary(snap, now: float, days: int = 7) -> tuple[dict[str, dict], list[str]]:
    """Last `days`: per company the transcript files with certain / probable evidence, and the files no company
    claimed with the person's unattributed time. Second value: the unclaimed folders (local only, never pushed)."""
    since = now - days * 86400
    recent = {s.key for s in snap.sessions if s.events and s.events[-1].ts >= since}
    out: dict[str, dict] = {k: {"sessions": 0, "count": 0} for k in snap.projects}
    claimed: set[str] = set()
    seen: dict[str, tuple[set, set]] = {}
    for sp in snap.spans:
        key = sp.target.split("~")[0]
        if key.startswith("@") or sp.session not in recent:
            continue
        claimed.add(sp.session)
        c, p = seen.setdefault(key, (set(), set()))
        (c if sp.confidence == "certain" else p).add(sp.session)
    for key, (c, p) in seen.items():
        out[key] = {"sessions": len(c), "count": len(p - c)}  # sessions = certain, count = probable only
    unclaimed = sorted(recent - claimed)
    first_day = datetime.fromtimestamp(since).date().isoformat()
    lost = sum(v for d, v in snap.unattributed_s.items() if d >= first_day)
    out[UNMAPPED] = {"sessions": len(unclaimed), "sum_s": int(lost)}
    folders: dict[str, int] = {}
    for k in unclaimed:
        folders[_slug_label(k)] = folders.get(_slug_label(k), 0) + 1
    return out, [f for f, _ in sorted(folders.items(), key=lambda x: -x[1])]


def check_unmapped(summary: dict[str, dict], folders: list[str], unclaimed_ok: bool = False) -> dict:
    """`unclaimed_ok` (machine.json): the person measures only the listed companies, so time outside them is
    expected and shown as ok; the hours stay in the detail, so client work that lost its mapping is still visible."""
    u = summary.get(UNMAPPED, {})
    n, lost = int(u.get("sessions", 0)), int(u.get("sum_s", 0))
    if not n and not lost:
        return _check("bez firmy (7 dni)", "ok", "każda sesja ma firmę")
    where = f": {', '.join(folders[:5])}" if folders else ""
    amount = f"{n} plików sesji, {lost // 3600} h {lost % 3600 // 60} min Twojego czasu bez firmy{where}"
    if unclaimed_ok:
        return _check("bez firmy (7 dni)", "ok", f"{amount} - nie mierzone (machine.json unclaimed_ok); "
                      "praca dla firmy w tej liście = przypisz sesję (worktime tag)", count=n)
    return _check("bez firmy (7 dni)", "warn", f"{amount} - dodaj firmę (Firmy › Dodaj firmę) albo przypisz sesję "
                  "(worktime tag); mierzysz tylko wpisane firmy = machine.json \"unclaimed_ok\": true", count=n)


def report(snap=None, now: float | None = None) -> dict:
    from . import engine, sync

    now = now or time.time()
    snap = snap or engine.run(now=now, freeze=False)
    checks: list[dict] = []
    for root in snap.machine.transcript_roots:
        if not Path(root).is_dir():
            checks.append(_check("transkrypty", "error", f"nie znaleziono katalogu źródła ({Path(root).name})"))
    recent = [s for s in snap.sessions if s.events and s.events[-1].ts >= now - WEEK]
    events_7d = sum(1 for s in recent for e in s.events if e.ts >= now - WEEK)
    newest = max((s.events[-1].ts for s in snap.sessions if s.events), default=None)
    st = "ok" if recent else "warn"
    checks.append(_check("transkrypty (7 dni)", st, f"{len(recent)} sesji, {events_7d} zdarzeń"
                         + ("" if recent else " - brak aktywności, sprawdź ścieżkę"),
                         sessions_7d=len(recent), events_7d=events_7d,
                         newest_event=datetime.fromtimestamp(newest, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                         if newest else None))
    for s in snap.statuses:
        if s.status != "ok":
            checks.append(_check(f"źródło {s.name}", "error" if s.status == "error" else "warn", s.detail))
    mapping: dict[str, dict] = {}
    for sp in snap.spans:
        key = sp.target.split("~")[0]
        if key.startswith("@"):
            continue
        d = mapping.setdefault(key, {"certain": set(), "probable": set()})
        d["certain" if sp.confidence == "certain" else "probable"].add(sp.session)
    for key in snap.projects:
        d = mapping.get(key, {"certain": set(), "probable": set()})
        c, pr = len(d["certain"]), len(d["probable"])
        st = "ok" if c else ("warn" if recent else "ok")
        checks.append(_check(f"mapowanie {key}", st, f"{c} plików sesji pewnych, {pr} prawdopodobnych"
                             + ("" if c else " - brak pewnych: sprawdź project_paths / path_names"),
                             count=c))
    checks.append(check_unmapped(*mapping_summary(snap, now), unclaimed_ok=snap.machine.unclaimed_ok))
    holes = [f for r in snap.rows if r.period == BILLED for f in r.flags if f.startswith("dziura")]
    checks.append(_check("dziury (commity bez czasu)", "warn" if holes else "ok",
                         f"{len(holes)} dni z dziurą" if holes else "brak"))
    can = canary()
    checks.append(_check("kanarek", "ok" if can["passed"] else "error",
                         "parser i reguły dają znany wynik" if can["passed"]
                         else f"oczekiwano {can['expected']}, jest {can['got']} - format transkryptu się zmienił?"))
    checks.append(_check("rejestr", "error" if snap.ledger_problems else "ok",
                         "; ".join(snap.ledger_problems[:3]) or "łańcuch spójny"))
    hb = sync.read_heartbeat()
    if hb:
        age = now - datetime.fromisoformat(str(hb.get("last_run_at", "1970-01-01T00:00:00Z"))
                                           .replace("Z", "+00:00")).timestamp()
        bad = not hb.get("ok") or age > 2 * 3600
        checks.append(_check("strażnik (heartbeat)", "error" if bad else "ok",
                             f"ostatnio {hb.get('last_run_at')}" + (f", błąd: {hb.get('error')}" if hb.get("error")
                                                                     else "")))
    else:
        checks.append(_check("strażnik (heartbeat)", "warn", "jeszcze nie uruchomiony (worktime sync)"))
    from .store import load_seen

    last_act = max((s.events[-1].ts for s in snap.sessions if s.events), default=None)
    checks.append(check_presence(snap.machine.presence_db, last_act, now))
    marker = _read_marker(report_marker_path())
    unit = systemd_unit_state()
    if unit is not None or marker is not None:  # Windows schedules no daily report (only sync): nothing to watch
        checks.append(check_daily_report(now, marker, unit))
    checks += [c for c in (check_activity_sources(marker), check_config_extra(snap.machine.extra),
                           check_hidden_projects(cfg.hidden_repo_projects())) if c]
    from . import autoupdate, shared_projects

    shared = shared_projects.load(cfg.load_projects(shared=False))
    checks.append(check_shared_projects(shared.problems, shared.pending))
    from .store import accepted_days

    checks.append(check_orphan_frozen(accepted_days(engine.ledger_for(snap.machine).rows()), snap.projects))
    upd = check_update(autoupdate.last())
    if upd:
        checks.append(upd)
    checks.append(check_probable_only(snap.rows, {k: datetime.fromtimestamp(now, p.tz).date().isoformat()
                                                  for k, p in snap.projects.items()}))
    checks.append(check_proposals(snap.proposals, load_seen(cfg.data_dir()), now))
    worst = "error" if any(c["status"] == "error" for c in checks) else (
        "warn" if any(c["status"] == "warn" for c in checks) else "ok")
    return {"schema_version": SCHEMA_VERSION, "person": snap.person, "machine_id": snap.machine.machine_id,
            "generated_at": datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "status": worst,
            "sources": checks, "canary": can, "platform": sys.platform,
            "python": f"{sys.version_info.major}.{sys.version_info.minor}"}


def run_cli(a) -> int:
    rep = report()
    if getattr(a, "json", False):
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    else:
        mark = {"ok": "OK  ", "warn": "UWAGA", "error": "BŁĄD"}
        for c in rep["sources"]:
            print(f"{mark[c['status']]} {c['name']}: {c['detail']}")
        print(f"wynik: {rep['status']}")
    return {"ok": 0, "warn": 0, "error": 2}[rep["status"]]
