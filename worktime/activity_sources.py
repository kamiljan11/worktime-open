"""Readers of probable activity (ADR-0006): browser history, sent-mail headers, calendar (ICS).

Imperative shell around `activity.py`. Every reader is optional, read-only and returns `(hits, SourceStatus)`;
it never raises. Status `detail` is a fixed phrase or an exception CLASS name, never exception text (which could
carry a title, URL or address). Sensitive text is matched in memory and dropped right away.
"""

from __future__ import annotations

import email.utils
import http.client
import imaplib
import os
import shutil
import sqlite3
import ssl
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.parser import BytesHeaderParser
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .activity import (
    EVENT_MAX_S,
    MAIL_LEAD_S,
    SOURCE_BROWSER,
    SOURCE_CALENDAR,
    SOURCE_MAIL,
    ActivityMatcher,
    Hit,
    clamp_visit,
)
from .sources import SourceStatus

NET_TIMEOUT_S = 20
MAX_MAILS = 500
MAX_ICS_BYTES = 5 * 1024 * 1024
CHROME_EPOCH_S = 11644473600  # Chromium time = microseconds since 1601-01-01
BROWSERS = ("BraveSoftware/Brave-Browser", "google-chrome", "chromium", "microsoft-edge")
WIN_BROWSERS = ("BraveSoftware/Brave-Browser", "Google/Chrome", "Microsoft/Edge", "Chromium")
# macOS folder names differ from Linux ones (~/Library/Application Support/<name>); Safari/Firefox are not read
MAC_BROWSERS = ("BraveSoftware/Brave-Browser", "Google/Chrome", "Microsoft Edge", "Chromium")


# ----------------------------------------------------------------------------- browser history

def default_history_files(home: Path | None = None) -> list[Path]:
    """Chromium-family History files of this OS user (all profiles). Snap Brave keeps its own config dir."""
    home = home or Path.home()
    bases: list[Path] = []
    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
        bases = [local / b / "User Data" for b in WIN_BROWSERS]
    elif sys.platform == "darwin":
        bases = [home / "Library" / "Application Support" / b for b in MAC_BROWSERS]
    else:
        bases = [home / ".config" / b for b in BROWSERS]
        bases.append(home / "snap" / "brave" / "current" / ".config" / "BraveSoftware" / "Brave-Browser")
    out = []
    for b in bases:
        if b.is_dir():
            out += sorted(p / "History" for p in b.iterdir()
                          if p.is_dir() and (p.name == "Default" or p.name.startswith("Profile ")) and
                          (p / "History").is_file())
    return out


def _history_rows(copy: Path, lo: float, hi: float) -> list[tuple[int, str, str, int]]:
    con = sqlite3.connect(f"{copy.as_uri()}?mode=ro", uri=True)
    try:
        return con.execute(
            "SELECT v.visit_time, u.url, u.title, v.visit_duration FROM visits v JOIN urls u ON u.id = v.url "
            "WHERE v.visit_time >= ? AND v.visit_time <= ?",
            (int((lo + CHROME_EPOCH_S) * 1e6), int((hi + CHROME_EPOCH_S) * 1e6))).fetchall()
    finally:
        con.close()


def _host(url: str | None) -> str | None:
    """Host of a History URL; None for a malformed one (e.g. a broken IPv6 literal) instead of crashing the report."""
    try:
        return urlsplit(url or "").hostname
    except ValueError:
        return None


def read_browser(files: list[Path], matcher: ActivityMatcher, lo: float, hi: float) -> tuple[list[Hit], SourceStatus]:
    """Copy each History (the browser keeps it locked/open), read the copy read-only, delete it in `finally`."""
    name = "aktywność:przeglądarka"
    if not files:
        return [], SourceStatus(name, "unavailable", "nie skonfigurowano albo brak przeglądarki")
    hits: list[Hit] = []
    errors = 0
    tmp = Path(tempfile.mkdtemp(prefix="worktime-hist-"))  # mkdtemp = 0700
    try:
        for i, f in enumerate(files):
            copy = tmp / f"h{i}.db"
            try:
                shutil.copyfile(f, copy)
                rows = _history_rows(copy, lo, hi)
            except (OSError, sqlite3.Error):
                errors += 1
                continue
            for vt, url, title, dur in rows:
                key = matcher.visit(_host(url), title)
                if key:
                    hits.append(Hit(vt / 1e6 - CHROME_EPOCH_S, clamp_visit((dur or 0) / 1e6), key, SOURCE_BROWSER))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if errors == len(files):
        return [], SourceStatus(name, "error", "nie można odczytać historii")
    return hits, SourceStatus(name, "ok", f"{errors} plików nieczytelnych" if errors else "", len(hits))


# ----------------------------------------------------------------------------- sent mail (IMAP headers)

def _imap_date(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%d-%b-%Y")


def parse_sent_headers(raw: bytes, matcher: ActivityMatcher) -> Hit | None:
    """One message's Date/To/Cc headers -> a mail Hit (the time before sending), or None if no single project."""
    h = BytesHeaderParser().parsebytes(raw)
    try:
        sent = email.utils.parsedate_to_datetime(h.get("Date", ""))
    except (TypeError, ValueError):
        return None
    if sent is None or sent.tzinfo is None:
        return None
    addrs = [a for _, a in email.utils.getaddresses(h.get_all("To", []) + h.get_all("Cc", []))]
    keys = {k for k in (matcher.address(a) for a in addrs) if k}
    if len(keys) != 1:
        return None
    return Hit(sent.timestamp() - MAIL_LEAD_S, MAIL_LEAD_S, keys.pop(), SOURCE_MAIL)


class ImapLike(Protocol):
    """The part of imaplib.IMAP4 the reader uses (lets tests pass a fake server)."""

    def login(self, user: str, password: str) -> Any: ...
    def select(self, mailbox: str, readonly: bool) -> tuple[str, list[Any]]: ...
    def search(self, charset: str | None, *criteria: str) -> tuple[str, list[Any]]: ...
    def fetch(self, message_set: str, message_parts: str) -> tuple[str, list[Any]]: ...
    def logout(self) -> Any: ...


def read_mail(account, matcher: ActivityMatcher, lo: float, hi: float,
              connect: Callable[..., ImapLike] | None = None) -> tuple[list[Hit], SourceStatus]:
    """Header-only fetch (BODY.PEEK: nothing marked read) from the Sent folder; secret from an env var."""
    name = f"aktywność:poczta:{account.host}"
    secret = os.environ.get(account.secret_env)
    if not secret:
        return [], SourceStatus(name, "unavailable", "brak sekretu w zmiennej środowiska")
    try:
        # imaplib's default context does NOT verify the certificate (verify_mode CERT_NONE) -> the app password
        # would go to anyone answering on host:993. Always pass a verifying context.
        con = (connect or imaplib.IMAP4_SSL)(account.host, account.port, ssl_context=ssl.create_default_context(),
                                             timeout=NET_TIMEOUT_S)
    except (OSError, imaplib.IMAP4.error) as exc:  # ssl.SSLError (bad certificate) is an OSError
        return [], SourceStatus(name, "error", type(exc).__name__)
    hits: list[Hit] = []
    try:
        con.login(account.user, secret)
        typ, _ = con.select(f'"{account.folder}"', readonly=True)
        if typ != "OK":
            return [], SourceStatus(name, "error", "brak folderu wysłanych")
        typ, data = con.search(None, "SINCE", _imap_date(lo))
        ids = (data[0] or b"").split()[-MAX_MAILS:] if typ == "OK" and data else []
        if ids:
            typ, parts = con.fetch(b",".join(ids).decode(), "(BODY.PEEK[HEADER.FIELDS (DATE TO CC)])")
            for part in parts if typ == "OK" else []:
                if isinstance(part, tuple) and len(part) > 1:
                    hit = parse_sent_headers(part[1], matcher)
                    if hit and lo <= hit.ts + hit.dur_s <= hi:
                        hits.append(hit)
    except (OSError, ValueError, imaplib.IMAP4.error) as exc:  # ValueError: non-ASCII password (UnicodeEncodeError)
        return [], SourceStatus(name, "error", type(exc).__name__)
    finally:
        try:
            con.logout()
        except (OSError, imaplib.IMAP4.error):
            pass
    return hits, SourceStatus(name, "ok", "", len(hits))


# ----------------------------------------------------------------------------- calendar (ICS)

def _ics_lines(text: str) -> list[str]:
    out: list[str] = []
    for line in text.splitlines():
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]  # RFC 5545 line folding
        else:
            out.append(line)
    return out


class UnknownTimezone(ValueError):
    """A TZID this machine cannot resolve (e.g. Outlook's Windows names): the event is counted, not guessed."""


def _ics_time(prop: str, value: str) -> float | None:
    """DTSTART/DTEND value -> unix time. All-day dates (VALUE=DATE) return None: not a timed meeting.
    No Z and no TZID = floating time (RFC 5545 3.3.5): local time of this machine, not UTC."""
    params = dict(p.split("=", 1) for p in prop.split(";")[1:] if "=" in p)
    if params.get("VALUE") == "DATE" or len(value) == 8:
        return None
    try:
        if value.endswith("Z"):
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC).timestamp()
        naive = datetime.strptime(value, "%Y%m%dT%H%M%S")
    except ValueError:
        return None
    if "TZID" not in params:
        try:
            return naive.astimezone().timestamp()  # naive -> this machine's local zone
        except (ValueError, OverflowError, OSError):  # year 1 / 9999 from an invite: not a real meeting time
            return None
    try:
        zone = ZoneInfo(params["TZID"].strip('"'))
    except (ValueError, KeyError, OSError) as exc:  # ZoneInfoNotFoundError is a KeyError
        raise UnknownTimezone from exc
    try:
        return naive.replace(tzinfo=zone).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


@dataclass
class _Event:
    start: float | None = None
    end: float | None = None
    summary: str = ""
    location: str = ""
    attendees: list[str] = field(default_factory=list)
    bad_tz: bool = False
    approx_start: float | None = None  # only for an event with an unknown TZID


def parse_ics(text: str, matcher: ActivityMatcher, lo: float, hi: float) -> tuple[list[Hit], int]:
    """Timed VEVENTs whose summary/location names exactly one project or whose attendees are on its domain.
    Recurring rules (RRULE) are not expanded: only the first occurrence counts (documented limit).
    Returns (hits, project events skipped: unknown TZID or a start with no usable DTEND, e.g. the DURATION form)
    so the skip is visible, not silent."""
    hits: list[Hit] = []
    skipped = 0
    ev: _Event | None = None
    for line in _ics_lines(text):
        if line == "BEGIN:VEVENT":
            ev = _Event()
            continue
        if ev is None or ":" not in line:
            continue
        if line == "END:VEVENT":
            key = matcher.text(f"{ev.summary} {ev.location}") or matcher.one_of(
                {k for k in (matcher.address(a) for a in ev.attendees) if k})
            if key and ev.bad_tz:  # only project events in the report window count; other events stay invisible
                if ev.approx_start is not None and lo - 86400 <= ev.approx_start <= hi + 86400:
                    skipped += 1
            elif key and ev.start is not None and lo <= ev.start <= hi:
                if ev.end is not None and ev.end > ev.start:
                    hits.append(Hit(ev.start, int(min(ev.end - ev.start, EVENT_MAX_S)), key, SOURCE_CALENDAR))
                else:
                    skipped += 1
            ev = None
            continue
        prop, value = line.split(":", 1)
        base = prop.split(";", 1)[0].upper()
        if base in ("DTSTART", "DTEND"):
            try:
                t = _ics_time(prop, value)
            except UnknownTimezone:
                ev.bad_tz, t = True, None
                if base == "DTSTART":  # wall time read as UTC: off by < 14 h, enough to keep the count in the window
                    ev.approx_start = datetime.strptime(value, "%Y%m%dT%H%M%S").replace(tzinfo=UTC).timestamp()
            if base == "DTSTART":
                ev.start = t
            else:
                ev.end = t
        elif base == "SUMMARY":
            ev.summary = value
        elif base == "LOCATION":
            ev.location = value
        elif base == "ATTENDEE" and value.lower().startswith("mailto:"):
            ev.attendees.append(value[7:])
    return hits, skipped


class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """A private calendar URL carries a secret token; never follow a redirect off https."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise urllib.error.URLError("redirect off https refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_ics(url: str):
    """https only, and no redirect off https."""
    req = urllib.request.Request(url, headers={"User-Agent": "worktime-calendar/1"})  # some WAFs drop Python-urllib
    return urllib.request.build_opener(_HttpsOnlyRedirect).open(req, timeout=NET_TIMEOUT_S)


def read_calendar(url_env: str, matcher: ActivityMatcher, lo: float, hi: float,
                  fetch=None) -> tuple[list[Hit], SourceStatus]:
    name = f"aktywność:kalendarz:{url_env}"
    url = os.environ.get(url_env)
    if not url:
        return [], SourceStatus(name, "unavailable", "brak adresu w zmiennej środowiska")
    if not url.startswith("https://"):
        return [], SourceStatus(name, "error", "adres kalendarza musi być https")
    try:
        if fetch is not None:
            text = fetch(url)
        else:
            with _open_ics(url) as r:  # scheme checked above: https only
                text = r.read(MAX_ICS_BYTES).decode("utf-8", errors="replace")
        hits, skipped = parse_ics(text, matcher, lo, hi)  # feed text comes from invites: never let it stop a report
    except (OSError, ValueError, OverflowError, http.client.HTTPException) as exc:  # HTTPException: IncompleteRead
        return [], SourceStatus(name, "error", type(exc).__name__)
    return hits, SourceStatus(name, "ok", f"{skipped} wydarzeń pominięto (nieznana strefa czasu lub brak DTEND)"
                              if skipped else "", len(hits))


# ----------------------------------------------------------------------------- all

def collect(activity, projects: dict, lo: float, hi: float) -> tuple[list[Hit], list[SourceStatus]]:
    """Every configured source; nothing configured -> no hits and no statuses (Windows default)."""
    if not activity.enabled:
        return [], []
    matcher = ActivityMatcher(projects)
    hits: list[Hit] = []
    statuses: list[SourceStatus] = []

    def add(res: tuple[list[Hit], SourceStatus]) -> None:
        hits.extend(res[0])
        statuses.append(res[1])

    if activity.browser_history:
        files = default_history_files() if activity.browser_history == ("auto",) else [
            Path(p).expanduser() for p in activity.browser_history]
        add(read_browser(files, matcher, lo, hi))
    for acc in activity.mail:
        add(read_mail(acc, matcher, lo, hi))
    for env in activity.calendar_url_envs:
        add(read_calendar(env, matcher, lo, hi))
    return hits, statuses


def window(days: int, now: float) -> tuple[float, float]:
    return (datetime.fromtimestamp(now, UTC) - timedelta(days=days)).timestamp(), now
