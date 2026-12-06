"""Local GUI: a stdlib HTTP server on 127.0.0.1 serving one vanilla HTML/CSS/JS page (worktime/web/).

Security (FIXLIST 11-13, audit B section 9): bound to loopback only; Host header must be 127.0.0.1/localhost with
our port (DNS rebinding); Origin, when sent, must be our own; cross-site fetch metadata refused; every POST needs
the per-process token (`x-token`, embedded in the page, never in a URL); Content-Length validated (missing,
negative, non-numeric or > MAX_BODY -> 400 at once, never a blocked thread); JSON errors 400/404/500, never a
traceback; CSP + X-Frame-Options DENY; refusals logged to state_dir/ui.log (rotating). All assets are local.

Launcher (`worktime ui --open`, used by the desktop shortcut on Linux and Windows): reuse a running server if its
/health answers with the instance id from the state file, otherwise start one detached, then open an app window
(Brave/Chromium --app on Linux, Edge --app on Windows, default browser as a fallback).
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import config as cfg
from . import manual, report
from .assemble import DayRow
from .attribution import INTERNAL, session_hash
from .fsutil import atomic_write

WEB = Path(__file__).resolve().parent / "web"
STATIC = {"/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/static/app.css": ("app.css", "text/css; charset=utf-8")}
MAX_BODY = 16 * 1024
CACHE_S = 60
STALE_S = 2 * 3600

PL_ERRORS = {
    "end_before_start": "Godzina „do” musi być późniejsza niż „od”.",
    "too_short": "Wpis krótszy niż minuta.",
    "too_long": "Wpis dłuższy niż 16 h - podziel go albo popraw godziny.",
    "future": "Ten czas jest w przyszłości.",
    "overlap": "Nakłada się na inny wpis ręczny (także innej firmy).",
    "bad_time": "Zły format godziny, wpisz HH:MM (np. 09:30).",
    "missing_from": "Podaj godzinę „od”.",
    "missing_end": "Dla minionego dnia podaj „do” albo liczbę godzin.",
    "bad_hours": "Liczba godzin musi być większa od 0 i nie większa niż 16.",
    "bad_date": "Zła data, użyj formatu RRRR-MM-DD.",
    "bad_type": "Wybierz typ: spotkanie, telefon albo praca offline.",
    "note_long": "Notatka jest za długa (max 200 znaków).",
    "not_found": "Nie ma takiego wpisu (może już usunięty).",
    "no_timer": "Licznik nie jest uruchomiony.",
    "timer_running": "Licznik już działa - najpierw go zatrzymaj.",
    "timer_other": "Licznik działa dla innej firmy.",
    "timer_too_long": "Licznik działa ponad 16 h - podaj, o której naprawdę skończyłeś.",
    "timer_broken": "Plik licznika jest uszkodzony - odrzuć licznik.",
    "bad_project": "Wybierz firmę.",
    "bad_request": "Złe dane żądania.",
}

log = logging.getLogger("worktime.ui")
PROPOSAL_LOCK_S = 10.0  # wait for a concurrent accept/reject before answering 409


def _setup_log() -> None:
    path = cfg.state_dir() / "ui.log"
    for h in list(log.handlers):
        if isinstance(h, logging.FileHandler) and Path(h.baseFilename) == path.resolve():
            return
        log.removeHandler(h)
        h.close()
    path.parent.mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(h)
    log.setLevel(logging.INFO)


class ApiError(Exception):
    def __init__(self, status: int, code: str, msg: str | None = None):
        super().__init__(msg or code)
        self.status, self.code, self.msg = status, code, msg or PL_ERRORS.get(code, code)


def _hm(s: float) -> str:
    return report.hm(report.minutes(int(s)))


def _row(r: DayRow) -> dict:
    return {"person": r.person, "project": r.project, "period": r.period, "date": r.date, "status": r.status,
            "human_s": r.human_s, "agent_s": r.agent_s, "sum_s": r.sum_s, "wallclock_s": r.wallclock_s,
            "manual_s": r.manual_s, "switching_s": r.switching_s, "agent_session_s": r.agent_session_s,
            "probable_human_s": r.probable_human_s, "probable_agent_s": r.probable_agent_s,
            "commits": r.commits, "reasons": r.reasons, "sessions": r.sessions, "flags": r.flags,
            "billed": r.billed}


def _num(person: str, d: dict, k: str, flags: list) -> int:
    """Seconds from another person's file; one broken value is flagged, never allowed to take down the GUI."""
    v = d.get(k)
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        log.warning("team data of %s: %s=%r is not a number (%s %s)", person, k, v, d.get("project"), d.get("date"))
        if "bad_data" not in flags:
            flags.append("bad_data")
        return 0


def _team_row(person: str, d: dict) -> dict:
    keys = ("project", "period", "date", "status", "commits", "reasons")
    out: dict[str, Any] = {k: d.get(k) for k in keys}
    out["person"] = person
    flags = list(d["flags"]) if isinstance(d.get("flags"), list) else []
    secs = {k: _num(person, d, k, flags) for k in ("human_s", "agent_s", "wallclock_s", "manual_s")}
    out.update(secs)
    out["flags"] = flags
    out["sum_s"] = secs["human_s"] + secs["agent_s"]
    out["billed"] = d.get("period") == "billed" and d.get("status") != "propozycja"
    return out


def _str(body: dict, key: str, required: bool = False, maxlen: int = 200) -> str:
    v = body.get(key)
    if v is None or v == "":
        if required:
            raise ApiError(400, "bad_request", f"Brak pola „{key}”.")
        return ""
    if not isinstance(v, str) or len(v) > maxlen:
        raise ApiError(400, "bad_request", f"Złe pole „{key}”.")
    return v


def _count(v: object) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def _mapping_view(m: object) -> list[dict]:
    """Heartbeat mapping (last 7 days) -> rows for the Zespół tab; a partner on older code has none."""
    if not isinstance(m, dict):
        return []
    rows = []
    for key, v in sorted(m.items()):
        if not isinstance(v, dict):
            continue
        rows.append({"project": key, "certain": _count(v.get("sessions")), "probable": _count(v.get("count")),
                     "lost_s": _count(v.get("sum_s"))})
    return rows


class App:
    """Everything behind the HTTP handler; testable without a socket. `snapshot_fn(now)` returns a Snapshot."""

    def __init__(self, snapshot_fn: Callable[[float], Any] | None = None, now_fn: Callable[[], float] | None = None,
                 team_fn: Callable[[], dict] | None = None, cost_fn: Callable[[Any], tuple] | None = None,
                 ci_fn: Callable[[Any], tuple] | None = None):
        from . import ci_sources, engine, usage_sources

        self.snapshot_fn = snapshot_fn or (lambda now: engine.run(now=now, freeze=True))
        self.cost_fn = cost_fn or usage_sources.cost_for  # snapshot -> (CostResult | None, statuses), ADR-0010
        self._cost: tuple[Any, Any] = (None, None)  # (snapshot it was computed for, result)
        self.ci_fn = ci_fn or ci_sources.ci_cost_for  # snapshot -> (CiResult | None, statuses), ADR-0011; cache only
        self._ci: tuple[Any, Any] = (None, None)  # (snapshot it was computed for, result)
        self.now_fn = now_fn or time.time
        self.team_fn = team_fn or self._team_default
        self.token = secrets.token_urlsafe(32)
        self.instance = uuid.uuid4().hex
        self._snap: Any = None
        self._snap_at = 0.0
        self._lock = threading.Lock()

    # ------------------------------------------------------------ data

    @staticmethod
    def _team_default() -> dict:
        from . import sync

        return sync.read_team(cfg.load_team())

    def snap(self, refresh: bool = False):
        with self._lock:
            now = self.now_fn()
            if refresh or self._snap is None or now - self._snap_at > CACHE_S:
                self._snap = self.snapshot_fn(now)
                self._snap_at = now
            return self._snap

    def invalidate(self) -> None:
        with self._lock:
            self._snap = None

    def _project(self, key: str, write: bool = True) -> cfg.Project:
        snap = self.snap()
        p = snap.projects.get(key)
        if p is None:
            raise ApiError(400, "bad_project")
        if write and p.archived:
            raise ApiError(400, "bad_project", "Firma jest zarchiwizowana - wpisy zamrożone.")
        return p

    def state(self) -> dict:
        snap = self.snap()
        now = self.now_fn()
        projects = [{"key": p.key, "client": p.client, "label": p.label, "billing_basis": p.billing_basis,
                     "basis_label": report.BASIS_LABEL[p.billing_basis], "archived": p.archived,
                     "start": p.start.strftime("%Y-%m-%d"),
                     "periods": [{"key": "billed", "label": "Rozliczany (od startu)", "billed": True},
                                 {"key": "before", "label": "Przed startem (informacyjnie)", "billed": False}]
                     + [{"key": x.key, "label": x.label, "billed": False} for x in p.prior_periods]}
                    for p in snap.projects.values()]
        rows = [_row(r) for r in snap.rows]
        for person, pd in self.team().items():
            if person == snap.person:
                continue
            for key, days in pd.days.items():
                if key in snap.projects:
                    rows += [_team_row(person, d) for d in days if isinstance(d, dict)]
        timer = manual.timer_state(cfg.data_dir() / "active.json")
        return {"person": snap.person, "machine_id": snap.machine.machine_id, "generated_at": snap.generated_at,
                "now": now, "projects": projects, "rows": rows, "today": self.today(snap, now), "timer": timer,
                "statuses": [{"name": s.name, "status": s.status, "detail": s.detail} for s in snap.statuses],
                "problems": snap.ledger_problems, "proposals": len(snap.proposals)}

    def today(self, snap, now: float) -> dict:
        out: dict[str, dict] = {}
        for p in snap.projects.values():
            day = datetime.fromtimestamp(now, UTC).astimezone(p.tz).date().isoformat()
            for r in snap.rows:
                if r.project == p.key and r.date == day and r.period == "billed":
                    d = out.setdefault(r.project, {"date": day, "persons": {}})
                    d["persons"][r.person] = {"human_s": r.human_s, "agent_s": r.agent_s,
                                              "probable_human_s": r.probable_human_s}
            for person, pd in self.team().items():
                if person == snap.person:
                    continue
                for d in pd.days.get(p.key, []):
                    if isinstance(d, dict) and d.get("date") == day and d.get("period") == "billed":
                        out.setdefault(p.key, {"date": day, "persons": {}})["persons"][person] = {
                            "human_s": d.get("human_s", 0), "agent_s": d.get("agent_s", 0)}
        recent = [sp for sp in snap.spans if sp.hi >= now - 15 * 60 and sp.lo <= now]
        recent.sort(key=lambda sp: (sp.confidence != "certain", -sp.hi))
        now_on = None
        if recent:
            sp = recent[0]
            key = sp.target.split("~")[0]
            p = snap.projects.get(key)
            now_on = {"project": key, "client": p.client if p else ("praca nad licznikiem" if key == INTERNAL
                                                                    else key),
                      "confidence": sp.confidence, "reasons": sorted(sp.reasons),
                      "since": sp.lo, "internal": key == INTERNAL}
        return {"projects": out, "now_working": now_on}

    def team(self) -> dict:
        try:
            return self.team_fn()
        except (OSError, ValueError):
            log.warning("team data unreadable, Zespół tab shows only this machine", exc_info=True)
            return {}

    def team_view(self) -> dict:
        from . import sync

        snap = self.snap()
        now = self.now_fn()
        persons = []
        team = cfg.load_team()
        others = self.team()
        keys = sorted(set(team.persons) | set(others) | {snap.person})
        for key in keys:
            other = others.get(key)
            hb = sync.read_heartbeat() if key == snap.person else (other.heartbeat if other else {})
            problems = [] if key == snap.person else (others[key].problems if key in others else [])
            last = hb.get("last_run_at")
            try:
                age = now - datetime.fromisoformat(str(last).replace("Z", "+00:00")).timestamp() if last else None
            except ValueError:
                age = None
            red = age is None or age > STALE_S or hb.get("ok") is False or bool(problems)
            name = team.persons[key].name if key in team.persons else key
            persons.append({"person": key, "name": name, "me": key == snap.person, "last_run_at": last,
                            "last_push_at": hb.get("last_push_at"), "age_s": age, "ok": hb.get("ok"),
                            "error": hb.get("error") or "", "flags": hb.get("flags") or [], "problems": problems,
                            "mapping": _mapping_view(hb.get("mapping")), "red": red})
        return {"persons": persons, "stale_after_s": STALE_S}

    def manual_view(self) -> dict:
        from .engine import ledger_for

        rows = ledger_for(cfg.load_machine()).rows()
        deleted = {r.get("target"): r for r in rows if r.get("kind") == "manual_delete"}
        out = []
        for r in rows:
            if r.get("kind") != "manual_add":
                continue
            d = deleted.get(r.get("id"))
            out.append({"id": r.get("id"), "project": r.get("project"), "from": r.get("from"), "to": r.get("to"),
                        "note": r.get("note", ""), "type": r.get("type", ""), "author": r.get("author", ""),
                        "created_at": r.get("created_at", ""), "deleted": bool(d),
                        "deleted_at": d.get("created_at") if d else None, "deleted_reason": d.get("reason") if d
                        else None, "confirmed_overlap": r.get("confirmed_overlap", False)})
        out.sort(key=lambda e: str(e["from"]), reverse=True)
        return {"entries": [e for e in out if not e["deleted"]], "all": out,
                "types": list(manual.ENTRY_TYPES)}

    def add_manual(self, b: dict) -> dict:
        from .engine import ledger_for

        p = self._project(_str(b, "project", required=True, maxlen=40))
        raw_date = _str(b, "date", required=True, maxlen=10)
        try:
            day = date.fromisoformat(raw_date)
        except ValueError as exc:
            raise ApiError(400, "bad_date") from exc
        etype = _str(b, "type", maxlen=20)
        if etype and etype not in manual.ENTRY_TYPES:
            raise ApiError(400, "bad_type")
        hours_raw = b.get("hours")
        hours: float | None = None
        if hours_raw not in (None, ""):
            try:
                hours = float(hours_raw) if isinstance(hours_raw, int | float | str) else None
            except ValueError:
                hours = None
            if hours is None or hours != hours:
                raise ApiError(400, "bad_hours")
        note = _str(b, "note", maxlen=10_000)
        now = datetime.fromtimestamp(self.now_fn(), UTC)
        created = manual.add(ledger_for(cfg.load_machine()), p.key, note, day, _str(b, "from", maxlen=5) or None,
                             _str(b, "to", maxlen=5) or None, p.tz, "manual-ui", now=now, entry_type=etype,
                             hours=hours, confirmed_overlap=bool(b.get("confirm_overlap")))
        self.invalidate()
        return {"ok": True, "created": created,
                "message": "Dodano wpis." if created else "Taki wpis już jest - nic nie dodano."}

    def delete_manual(self, b: dict) -> dict:
        from .engine import ledger_for

        eid = b.get("id")
        if not isinstance(eid, str) or not eid or len(eid) > 64:
            raise ApiError(404, "not_found")
        reason = _str(b, "reason", maxlen=200)
        if not manual.delete_entry(ledger_for(cfg.load_machine()), eid, reason):
            raise ApiError(404, "not_found")
        self.invalidate()
        return {"ok": True, "message": "Usunięto (ślad zostaje w rejestrze)."}

    def timer_start(self, b: dict) -> dict:
        p = self._project(_str(b, "project", required=True, maxlen=40))
        manual.start_timer(cfg.data_dir() / "active.json", p.key, _str(b, "note", maxlen=200),
                           now=datetime.fromtimestamp(self.now_fn(), UTC))
        return {"ok": True, "message": f"Licznik ruszył: {p.client}."}

    def timer_stop(self, b: dict) -> dict:
        from .engine import ledger_for

        st = manual.timer_state(cfg.data_dir() / "active.json")
        if not st:
            raise ApiError(400, "no_timer")
        p = self._project(str(st.get("project", "")), write=False)
        discard = bool(b.get("discard"))
        created = manual.stop_timer(cfg.data_dir() / "active.json", ledger_for(cfg.load_machine()), p.tz,
                                    now=datetime.fromtimestamp(self.now_fn(), UTC),
                                    to=_str(b, "to", maxlen=5) or None, discard=discard)
        self.invalidate()
        return {"ok": True, "message": "Licznik odrzucony." if discard else
                ("Zapisano wpis." if created else "Taki wpis już był.")}

    def proposal_view(self) -> dict:
        from . import store

        rows = store.load_proposal(cfg.data_dir())
        out = []
        for r in rows:
            v = r.values
            h, ag = store.iv_seconds(v, "human_iv"), store.iv_seconds(v, "agent_iv")
            old = r.old_values or {}
            out.append({"id": r.id, "kind": r.kind, "project": r.project, "period": r.period, "date": r.date,
                        "human_s": int(h), "agent_s": int(ag), "reasons": v.get("reasons", {}),
                        "commits": v.get("commits", 0), "sessions": len(v.get("sessions", [])),
                        "probable_human_s": v.get("probable_human_s", 0),
                        "old_human_s": store.iv_seconds(old, "human_iv") if old else None,
                        "old_agent_s": store.iv_seconds(old, "agent_iv") if old else None})
        from .engine import ledger_for

        history = store.acceptance_history(ledger_for(cfg.load_machine()).rows(), rows)
        return {"rows": out, "history": history}

    def proposal_act(self, b: dict, accept: bool) -> dict:
        from .fsutil import LockTimeout, file_lock

        # ThreadingHTTPServer: a double click or a second window must not pick the same rows twice
        try:
            with file_lock(cfg.data_dir() / "proposal.lock", timeout=PROPOSAL_LOCK_S):
                n = self._proposal_act_locked(b, accept)
        except LockTimeout as exc:
            raise ApiError(409, "busy", "Propozycja jest właśnie zapisywana, spróbuj za chwilę.") from exc
        self.invalidate()
        return {"ok": True, "message": f"{'Zaakceptowano' if accept else 'Odrzucono'}: {n}."}

    def _proposal_act_locked(self, b: dict, accept: bool) -> int:
        from . import store
        from .engine import ledger_for
        from .rules import version

        rows = store.load_proposal(cfg.data_dir())
        ids = b.get("ids")
        if b.get("all"):
            pick = rows
        elif isinstance(ids, list) and all(isinstance(i, str) for i in ids) and ids:
            want = set(ids)
            pick = [r for r in rows if r.id in want]
        else:
            raise ApiError(400, "bad_request", "Wybierz wiersze.")
        if not pick:
            raise ApiError(404, "not_found", "Tych wierszy już nie ma w propozycji (odśwież).")
        m = cfg.load_machine()
        if accept:
            projects = cfg.load_projects()
            n = store.accept(ledger_for(m), pick, m.person, {k: version(p.rules) for k, p in projects.items()})
        else:
            n = store.reject(cfg.data_dir(), pick, m.person)
        store.save_proposal(cfg.data_dir(), [r for r in rows if r not in pick])
        return n

    # ------------------------------------------------------------ new company (ADR-0009)

    @staticmethod
    def _strlist(b: dict, key: str, maxn: int = 20, maxlen: int = 120) -> list[str]:
        v = b.get(key, [])
        if v is None:
            return []
        if (not isinstance(v, list) or len(v) > maxn
                or not all(isinstance(x, str) and 0 < len(x.strip()) <= maxlen for x in v)):
            raise ApiError(400, "bad_request", f"Złe pole „{key}”.")
        return [x.strip() for x in v]

    def _candidate(self, b: dict) -> dict:
        c = b.get("candidate")
        if not isinstance(c, dict):
            raise ApiError(400, "bad_request", "Brak danych firmy.")
        start = _str(c, "start", maxlen=20) or datetime.fromtimestamp(self.now_fn(), UTC).strftime("%Y-%m-%d")
        try:
            day = date.fromisoformat(start[:10])
        except ValueError as exc:
            raise ApiError(400, "bad_date") from exc
        return {"key": _str(c, "key", True, 31), "client": _str(c, "client", True, 80),
                "label": _str(c, "label", maxlen=120) or _str(c, "client", True, 80),
                "start": f"{day.isoformat()}T00:00:00Z", "keywords": self._strlist(c, "keywords"),
                "path_names": self._strlist(c, "path_names"), "repos": self._strlist(c, "repos"),
                "domains": self._strlist(c, "domains")}

    def project_suggest(self, b: dict) -> dict:
        from . import project_suggest

        name = _str(b, "name", True, 80).strip()
        if not name:
            raise ApiError(400, "bad_request", "Podaj nazwę firmy.")
        return project_suggest.suggest(name, cfg.load_projects())

    def project_preview(self, b: dict) -> dict:
        from . import project_suggest

        try:
            return project_suggest.preview(self._candidate(b), cfg.load_projects(), now=self.now_fn())
        except cfg.ConfigError as exc:
            raise ApiError(400, "bad_project", str(exc)) from exc

    def project_add(self, b: dict) -> dict:
        from . import shared_projects

        try:
            p = shared_projects.queue(self._candidate(b), cfg.load_projects())
        except cfg.ConfigError as exc:
            raise ApiError(400, "bad_project", str(exc)) from exc
        self.invalidate()
        return {"ok": True, "key": p.key,
                "note": "Zapisano. Wspólnik zobaczy firmę po najbliższej synchronizacji (do 15 min)."}

    def doctor_view(self) -> dict:
        from . import doctor

        rep = doctor.report(self.snap(), now=self.now_fn())
        flags = [{"project": r.project, "date": r.date, "flag": f} for r in self.snap().rows for f in r.flags]
        return rep | {"flags": flags}

    def evidence(self, q: dict[str, str]) -> dict:
        snap = self.snap()
        key = q.get("project", "")
        day = q.get("date", "")
        p = snap.projects.get(key)
        if p is None:
            raise ApiError(400, "bad_project")
        try:
            d0 = datetime.combine(date.fromisoformat(day), datetime.min.time(), tzinfo=p.tz)
        except ValueError as exc:
            raise ApiError(400, "bad_date") from exc
        lo, hi = d0.timestamp(), (d0 + timedelta(days=1)).timestamp()
        by_key = {s.key: s for s in snap.sessions}
        out = []
        for sp in snap.spans:
            if sp.hi < lo or sp.lo > hi:
                continue
            tgt = sp.target.split("~")[0]
            if tgt != key and not (tgt == INTERNAL and q.get("internal")):
                continue
            s = by_key.get(sp.session)
            out.append({"session": session_hash(s.session_id) if s else "", "title": (s.title if s else "")[:80],
                        "target": sp.target, "confidence": sp.confidence, "reasons": sorted(sp.reasons),
                        "from": max(sp.lo, lo), "to": min(sp.hi, hi), "seconds": int(min(sp.hi, hi) -
                                                                                   max(sp.lo, lo))})
        out.sort(key=lambda e: e["from"])
        return {"project": key, "date": day, "intervals": out,
                "targets": sorted(snap.projects) + [INTERNAL, "none"]}

    def tag(self, b: dict) -> dict:
        """Move a whole session (by its short hash) to a project / internal / none (FIXLIST 31)."""
        from .fsutil import append_line, canonical, file_lock
        from .ledger import now_iso

        snap = self.snap()
        h = _str(b, "session", required=True, maxlen=12)
        target = _str(b, "target", required=True, maxlen=40)
        if target not in snap.projects and target not in (INTERNAL, "none"):
            raise ApiError(400, "bad_project")
        sids = {s.session_id for s in snap.sessions if session_hash(s.session_id) == h}
        if not sids:
            raise ApiError(404, "not_found", "Nie ma takiej sesji.")
        path = cfg.data_dir() / "tags.jsonl"
        with file_lock(path.with_name("tags.jsonl.lock")):
            for sid in sids:
                append_line(path, canonical({"session": sid, "target": target, "at": now_iso(), "by": snap.person}))
        self.invalidate()
        return {"ok": True, "message": "Sesja przeniesiona (przeliczy się teraz)."}

    def cost(self, snap) -> tuple[Any, list]:
        """Cost of the current snapshot, computed once per snapshot (reads every changed transcript)."""
        with self._lock:
            if self._cost[0] is not snap:
                self._cost = (snap, self.cost_fn(snap))
            return self._cost[1]

    def cost_view(self) -> dict:
        from . import cost as cost_mod

        snap = self.snap()
        res, statuses = self.cost(snap)
        st = [{"name": s.name, "status": s.status, "detail": s.detail} for s in statuses]
        if res is None:
            return {"ok": False, "statuses": st, "projects": []}
        pr = res.pricing
        projects = []
        for key, p in snap.projects.items():
            pc = res.projects.get(key) or cost_mod.ProjectCost()
            days = [{"date": d, "period": per, "usd": round(dc.usd, 4), "pct": round(cost_mod.weekly_pct(pr, dc.usd), 3),
                     "probable_usd": round(dc.probable_usd, 4), "messages": dc.messages, "unpriced": dc.unpriced}
                    for (k, per, d), dc in sorted(res.days.items(), key=lambda x: (x[0][2], x[0][1])) if k == key]
            projects.append({"key": key, "client": p.client, "usd": round(pc.usd, 4), "billed_usd": round(pc.billed_usd, 4),
                             "week_usd": round(pc.week_usd, 4), "probable_usd": round(pc.probable_usd, 4),
                             "pct": round(cost_mod.weekly_pct(pr, pc.usd), 3),
                             "billed_pct": round(cost_mod.weekly_pct(pr, pc.billed_usd), 3),
                             "week_pct": round(cost_mod.weekly_pct(pr, pc.week_usd), 3),
                             "messages": pc.messages, "unpriced": pc.unpriced, "unpriced_models": pc.unpriced_models,
                             "days": days})
        return {"ok": True, "statuses": st, "projects": projects, "week_start": res.week_start,
                "pricing": {"source": pr.source, "as_of": pr.as_of, "usd_per_weekly_pct": pr.usd_per_weekly_pct,
                            "limit_source": pr.limit_source}}

    def ci(self, snap) -> tuple[Any, list]:
        """CI cost of the current snapshot, read once per snapshot (parses the whole cache file)."""
        with self._lock:
            if self._ci[0] is not snap:
                self._ci = (snap, self.ci_fn(snap))
            return self._ci[1]

    def ci_view(self) -> dict:
        """GitHub Actions minutes and list price per project (ADR-0011), from the local cache: no network here."""
        snap = self.snap()
        res, statuses = self.ci(snap)
        st = [{"name": s.name, "status": s.status, "detail": s.detail} for s in statuses]
        if res is None:
            return {"ok": False, "statuses": st, "projects": []}
        from .ci_cost import CiProject

        projects = []
        for key, p in snap.projects.items():
            pc = res.projects.get(key) or CiProject()
            projects.append({"key": key, "client": p.client, "has_repos": bool(p.repos),
                             "minutes": round(pc.minutes), "usd": round(pc.usd, 4),
                             "billed_minutes": round(pc.billed_minutes), "billed_usd": round(pc.billed_usd, 4),
                             "week_minutes": round(pc.week_minutes), "week_usd": round(pc.week_usd, 4),
                             "unpriced_minutes": round(pc.unpriced_minutes), "public_repos": pc.public_repos,
                             "repos": {k: round(v) for k, v in pc.repos.items()},
                             "covered": list(res.covered[key]) if key in res.covered else None})
        billing = {o: {m: x.get("account", {}) for m, x in months.items()}
                   for o, months in res.billing.items() if isinstance(months, dict)}
        return {"ok": True, "statuses": st, "projects": projects, "billing": billing, "synced_at": res.synced_at,
                "since": res.since, "pricing": {"source": res.pricing.source, "as_of": res.pricing.as_of,
                                                "included_usd": res.pricing.included_usd}}

    def export(self, q: dict[str, str]) -> tuple[bytes, str, str]:
        snap = self.snap()
        p = snap.projects.get(q.get("project", ""))
        if p is None:
            raise ApiError(400, "bad_project")
        period = q.get("period", "billed")
        if period not in {"billed", "probable", "before"} | {x.key for x in p.prior_periods}:
            raise ApiError(400, "bad_request", "Nieznany okres.")  # also keeps CR/LF out of Content-Disposition
        fmt = q.get("format", "csv")
        if fmt not in ("csv", "md"):
            raise ApiError(400, "bad_request", "Format: csv albo md.")
        rows = [r for r in snap.rows if r.project == p.key]
        if fmt == "md":
            text = report.to_markdown(p, rows, snap.generated_at, {"person": snap.person, "cost": self.cost(snap)[0],
                                                                    "ci": self.ci(snap)[0]})
            return text.encode("utf-8"), "text/markdown; charset=utf-8", f"{p.key}-raport.md"
        if period == "billed":
            text = report.to_billed_csv(report.billed_rows(rows, p.key), self.cost(snap)[0], self.ci(snap)[0])
        elif period == "probable":
            text = report.to_probable_csv(rows, p.key)
        else:
            text = report.to_prior_csv([r for r in rows if r.period == period], p)
        return text.encode("utf-8"), "text/csv; charset=utf-8", f"{p.key}-{period}.csv"


# ---------------------------------------------------------------- HTTP


class Handler(BaseHTTPRequestHandler):
    server_version = "worktime"
    sys_version = ""
    app: App
    port: int

    def log_message(self, format: str, *args: Any) -> None:
        return

    # ---- guards

    def _refuse(self, status: int, why: str) -> None:
        log.warning("refused %s %s: %s", self.command, self.path[:100], why)
        self._json(status, {"ok": False, "code": "forbidden" if status == 403 else "bad_request", "error": why})

    def _host_ok(self) -> bool:
        host = self.headers.get("Host", "")
        return host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}")

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if origin is not None and origin not in (f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"):
            return False
        return self.headers.get("Sec-Fetch-Site", "same-origin") in ("same-origin", "none")

    def _headers(self, status: int, ctype: str, length: int, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def _json(self, status: int, obj: Any) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def _body(self) -> dict:
        raw = self.headers.get("Content-Length")
        if raw is None or not raw.isdigit():
            raise ApiError(400, "bad_request", "Brak albo zła długość treści.")
        n = int(raw)
        if n > MAX_BODY:
            raise ApiError(400, "bad_request", "Za duże żądanie.")
        data = self.rfile.read(n) if n else b"{}"
        try:
            obj = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ApiError(400, "bad_request", "Treść nie jest JSON.") from exc
        if not isinstance(obj, dict):
            raise ApiError(400, "bad_request", "Treść musi być obiektem JSON.")
        return obj

    # ---- verbs

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._method_not_allowed()

    def do_DELETE(self) -> None:
        self._method_not_allowed()

    def do_OPTIONS(self) -> None:
        self._method_not_allowed()

    def _method_not_allowed(self) -> None:
        if not self._host_ok():
            self._refuse(403, "zły nagłówek Host")
            return
        self.close_connection = True
        self._json(405, {"ok": False, "code": "method", "error": "Metoda niedozwolona."})

    def _dispatch(self, method: str) -> None:
        if not self._host_ok():
            self.close_connection = True
            self._refuse(403, "zły nagłówek Host")
            return
        if not self._origin_ok():
            self.close_connection = True
            self._refuse(403, "obce pochodzenie żądania")
            return
        url = urlparse(self.path)
        path = url.path
        try:
            if method == "POST":
                if not secrets.compare_digest(self.headers.get("x-token", ""), self.app.token):
                    self.close_connection = True
                    self._refuse(403, "brak lub zły token")
                    return
                self._json(200, self._post(path, self._body()))
                return
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            if path in ("/", "/index.html"):
                html = (WEB / "index.html").read_text(encoding="utf-8").replace("@TOKEN@", self.app.token) \
                    .replace("@INSTANCE@", self.app.instance)
                body = html.encode("utf-8")
                self._headers(200, "text/html; charset=utf-8", len(body))
                self.wfile.write(body)
            elif path in STATIC:
                name, ctype = STATIC[path]
                body = (WEB / name).read_bytes()
                self._headers(200, ctype, len(body))
                self.wfile.write(body)
            elif path == "/health":
                self._json(200, {"ok": True, "app": "worktime", "instance": self.app.instance})
            elif path == "/api/export":
                data, ctype, fname = self.app.export(q)
                fname = re.sub(r"[^A-Za-z0-9._-]", "_", fname)  # header value: never CR/LF or quotes
                self._headers(200, ctype, len(data), {"Content-Disposition": f'attachment; filename="{fname}"'})
                self.wfile.write(data)
            else:
                self._json(200, self._get(path, q))
        except ApiError as exc:
            if exc.status >= 400 and method == "POST":
                self.close_connection = True
            self._json(exc.status, {"ok": False, "code": exc.code, "error": exc.msg})
        except manual.ManualError as exc:
            self._json(400, {"ok": False, "code": exc.code, "error": PL_ERRORS.get(exc.code, str(exc))})
        except Exception as exc:  # last line of defence: JSON 500, details only in the log
            log.exception("error %s %s", method, path)
            self._json(500, {"ok": False, "code": "internal", "error": f"Błąd wewnętrzny: {type(exc).__name__}"})

    def _get(self, path: str, q: dict[str, str]) -> Any:
        a = self.app
        if path == "/api/state":
            if q.get("refresh"):
                a.invalidate()
            return a.state()
        routes: dict[str, Callable[[], Any]] = {
            "/api/manual": a.manual_view, "/api/proposal": a.proposal_view, "/api/team": a.team_view,
            "/api/doctor": a.doctor_view, "/api/evidence": lambda: a.evidence(q), "/api/cost": a.cost_view, "/api/ci-cost": a.ci_view,
        }
        if path not in routes:
            raise ApiError(404, "not_found", "Nie ma takiej strony.")
        return routes[path]()

    def _post(self, path: str, b: dict) -> Any:
        a = self.app
        routes: dict[str, Callable[[], Any]] = {
            "/api/manual/add": lambda: a.add_manual(b), "/api/manual/delete": lambda: a.delete_manual(b),
            "/api/timer/start": lambda: a.timer_start(b), "/api/timer/stop": lambda: a.timer_stop(b),
            "/api/proposal/accept": lambda: a.proposal_act(b, True),
            "/api/proposal/reject": lambda: a.proposal_act(b, False),
            "/api/tag": lambda: a.tag(b),
            "/api/project/suggest": lambda: a.project_suggest(b),
            "/api/project/preview": lambda: a.project_preview(b),
            "/api/project/add": lambda: a.project_add(b), "/api/refresh": lambda: (a.invalidate(), {"ok": True})[1],
            "/api/shutdown": lambda: (threading.Thread(target=self.server.shutdown, daemon=True).start(),
                                      {"ok": True})[1],
        }
        if path not in routes:
            raise ApiError(404, "not_found", "Nie ma takiej akcji.")
        return routes[path]()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    timeout = 5


def make_server(port: int = 0, app: App | None = None) -> tuple[Server, App]:
    _setup_log()
    app = app or App()
    handler = type("BoundHandler", (Handler,), {"app": app, "port": 0})
    srv = Server(("127.0.0.1", port), handler)
    handler.port = srv.server_address[1]
    handler.timeout = 5  # a client that never sends its body cannot hold a thread forever
    return srv, app


# ---------------------------------------------------------------- launcher


def state_file() -> Path:
    return cfg.state_dir() / "ui.json"


CODE_CHECK_S = 30


def code_fingerprint(root: Path | None = None) -> tuple:
    """Size and mtime of every code and page file: changes when `git merge --ff-only` (auto-update, ADR-0009) or a
    manual update replaces the code under a running server (2026-11-22: a server from the day before served
    yesterday's code and failed on today's project file)."""
    root = root or Path(__file__).resolve().parent
    out = []
    for f in sorted([*root.glob("*.py"), *(root / "web").glob("*")]):
        try:
            st = f.stat()
        except OSError:
            continue
        out.append((f.name, st.st_size, st.st_mtime_ns))
    return tuple(out)


def _watch_code(srv: Any, restart: threading.Event, every: float = CODE_CHECK_S,
                fingerprint: Callable[[], tuple] = code_fingerprint,
                busy: Callable[[], bool] | None = None) -> None:
    from . import autoupdate

    busy = busy or autoupdate.updating
    first = fingerprint()
    while not restart.wait(every):
        if busy():  # an update is between fast-forward and import check: it may still roll back
            continue
        if fingerprint() != first:
            log.info("kod zmieniony na dysku: restart serwera")
            restart.set()
            srv.shutdown()


def _respawn(port: int, execve: Callable[..., Any] = os.execve, popen: Callable[..., Any] = subprocess.Popen,
             platform: str = sys.platform) -> None:
    """Start the new code on the same port, so the open window only reloads (app.js compares the instance).
    If the new code cannot even be started, the state file is removed: the desktop icon then starts a fresh
    server instead of trusting a dead one, and the page shows the offline banner."""
    cmd = server_cmd(port)
    env = dict(os.environ, PYTHONPATH=str(cfg.REPO_ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    try:
        if platform == "win32":
            popen(cmd, cwd=str(cfg.REPO_ROOT), env=env, stdin=subprocess.DEVNULL,
                  creationflags=0x00000008 | 0x00000200 | 0x08000000)
            return
        os.chdir(cfg.REPO_ROOT)
        execve(cmd[0], cmd, env)
    except OSError as exc:
        log.error("restart serwera po aktualizacji nie wyszedł: %s", exc)
        state_file().unlink(missing_ok=True)


def serve(port: int = 0) -> None:
    srv, app = make_server(port)
    atomic_write(state_file(), json.dumps({"pid": os.getpid(), "port": srv.server_address[1],
                                           "instance": app.instance}) + "\n")
    print(f"Czas pracy: http://127.0.0.1:{srv.server_address[1]}/", flush=True)
    restart = threading.Event()
    threading.Thread(target=_watch_code, args=(srv, restart), daemon=True).start()
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
    if restart.is_set():
        _respawn(srv.server_address[1])


def _health(port: int) -> dict | None:
    try:
        c = HTTPConnection("127.0.0.1", port, timeout=2)
        c.request("GET", "/health", headers={"Host": f"127.0.0.1:{port}"})
        r = c.getresponse()
        data = json.loads(r.read().decode("utf-8")) if r.status == 200 else None
        c.close()
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def running() -> dict | None:
    """The state file's server, only if /health answers with the same instance id (no stale-pid confusion)."""
    try:
        st = json.loads(state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(st, dict) or not isinstance(st.get("port"), int):
        return None
    h = _health(st["port"])
    return st if h and h.get("instance") == st.get("instance") else None


def find_browser() -> list[str] | None:
    """App-window capable browser: Edge on Windows, Brave/Chromium/Chrome on Linux. None -> default browser."""
    if sys.platform == "win32":
        cands = [shutil.which("msedge")] + [str(Path(os.environ.get(v, "")) / "Microsoft" / "Edge" / "Application"
                                                / "msedge.exe") for v in ("ProgramFiles(x86)", "ProgramFiles",
                                                                          "LOCALAPPDATA")]
    else:
        cands = [shutil.which(n) for n in ("brave-browser", "brave", "chromium", "chromium-browser",
                                           "google-chrome", "microsoft-edge")]
    for c in cands:
        if c and Path(c).is_file():
            return [c]
    return None


def browser_profile_dir(browser: str) -> Path:
    """Own profile for the app window, so it runs as its own browser process.

    Without it Chromium hands `--app` to the already running browser session; GNOME/Wayland then opens the
    window behind the others (no focus), and clicking the desktop icon looks like it did nothing (2026-11-21).
    A snap browser cannot write to hidden dirs in $HOME, so it gets a dir under ~/snap/<name>/common.
    """
    if browser.startswith("/snap/"):
        return Path.home() / "snap" / Path(browser).name / "common" / "worktime-app"
    return cfg.state_dir() / "browser-profile"


def app_window_cmd(browser: str, url: str) -> list[str]:
    return [browser, f"--app={url}", f"--user-data-dir={browser_profile_dir(browser)}", "--no-first-run",
            "--no-default-browser-check", "--window-size=1280,860"]


def server_cmd(port: int = 0) -> list[str]:
    py = sys.executable
    if sys.platform == "win32" and py.lower().endswith("python.exe") and Path(py).with_name("pythonw.exe").is_file():
        py = str(Path(py).with_name("pythonw.exe"))  # no console window
    return [py, "-m", "worktime", "ui", "--port", str(port)]


def _spawn() -> None:
    out = cfg.state_dir() / "ui.out"
    out.parent.mkdir(parents=True, exist_ok=True)
    kw: dict[str, Any] = {}
    if sys.platform == "win32":
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED | NEW_GROUP | NO_WINDOW
    else:
        kw["start_new_session"] = True
    env = dict(os.environ, PYTHONPATH=str(cfg.REPO_ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    with out.open("ab") as fh:
        subprocess.Popen(server_cmd(), cwd=str(cfg.REPO_ROOT), stdout=fh, stderr=fh, stdin=subprocess.DEVNULL,
                         env=env, **kw)


def launch(dry_run: bool = False, wait_s: float = 15.0) -> int:
    st = running()
    browser = find_browser()
    if dry_run:
        print(json.dumps({"running": bool(st), "server_cmd": server_cmd(), "cwd": str(cfg.REPO_ROOT),
                          "browser": browser[0] if browser else "domyślna przeglądarka",
                          "app_window": bool(browser), "state_file": str(state_file()),
                          "url": f"http://127.0.0.1:{st['port']}/" if st else "http://127.0.0.1:<port>/"},
                         ensure_ascii=False, indent=1))
        return 0
    if not st:
        old = None
        try:
            old = json.loads(state_file().read_text(encoding="utf-8")).get("instance")
        except (OSError, ValueError, AttributeError):
            pass
        _spawn()
        t0 = time.time()
        while time.time() - t0 < wait_s:
            st = running()
            if st and st.get("instance") != old:
                break
            time.sleep(0.2)
        if not st:
            from .notify import notify

            notify("Czas pracy", f"Okno nie wystartowało, log: {cfg.state_dir() / 'ui.out'}")
            print(f"błąd: serwer nie wystartował, zobacz {cfg.state_dir() / 'ui.out'}", file=sys.stderr)
            return 1
    url = f"http://127.0.0.1:{st['port']}/"
    if browser:
        subprocess.Popen(app_window_cmd(browser[0], url), stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=sys.platform != "win32")
    else:
        import webbrowser

        webbrowser.open(url)
    print(url)
    return 0


def stop() -> int:
    st = running()
    if not st:
        print("serwer nie działa")
        return 0
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(st["pid"]), "/F"], capture_output=True, check=False)
    else:
        import signal

        try:
            os.kill(int(st["pid"]), signal.SIGTERM)
        except (OSError, ValueError):
            pass
    print("zatrzymano")
    return 0
