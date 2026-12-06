"""Probable activity sources (ADR-0006): matching drops text, readers never raise, nothing reaches billing/push."""

from __future__ import annotations

import imaplib
import json
import sqlite3
import ssl
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from tests.conftest import SUMMIT_CWD, T0, assistant, slug_of, user, write_session
from worktime import activity, activity_sources, engine, sync
from worktime import config as cfg
from worktime.activity import SOURCE_BROWSER, SOURCE_CALENDAR, SOURCE_MAIL, ActivityMatcher, Hit
from worktime.cli import main

TZ = ZoneInfo("Europe/Warsaw")
DAY = datetime(2026, 11, 21, 9, 0, tzinfo=UTC).timestamp()


def _projects(**over):
    base = {"summit": {"key": "summit", "client": "S", "start": "2026-11-19T00:00:00Z",
                        "keywords": ["summit"], "domains": ["summit2.test", "smmt.test"]},
            "acme": {"key": "acme", "client": "A", "start": "2026-11-01T00:00:00Z", "keywords": ["acme"],
                     "domains": ["acme.com"]}}
    base.update(over)
    return {k: cfg.project_from_dict(v, k) for k, v in base.items()}


M = ActivityMatcher(_projects())


# ----------------------------------------------------------------------------- matching

def test_matcher_domain_subdomain_and_ambiguity():
    assert M.host("mail.summit2.test") == "summit"
    assert M.host("notsummit2.test") is None
    assert M.address("Admin <wsparcie@SUMMIT2.test>".split("<")[1].rstrip(">")) == "summit"
    assert M.text("Summit oferta") == "summit"
    assert M.text("summit vs acme") is None  # two projects -> no guess
    assert M.text("summitia") is None  # whole word only
    assert M.visit("mail.zoho.eu", "Zoho Mail") is None


def test_config_rejects_bad_domain_and_activity_keys(env):
    with pytest.raises(cfg.ConfigError):
        cfg.project_from_dict({"key": "x1", "start": "2026-01-01T00:00:00Z", "domains": ["not a domain"]})
    with pytest.raises(cfg.ConfigError):
        cfg.machine_from_dict({"person": "kamil", "activity": {"browser": "auto"}})
    with pytest.raises(cfg.ConfigError):
        cfg.machine_from_dict({"person": "kamil", "activity": {"mail": [{"host": "h", "user": "u"}]}})
    m = cfg.machine_from_dict({"person": "kamil", "activity": {
        "browser_history": "auto", "mail": [{"host": "imap.zoho.eu", "user": "u@x.pl", "secret_env": "MAIL_PW"}],
        "calendar": [{"url_env": "ICS_URL"}]}})
    assert m.activity.enabled and m.activity.mail[0].folder == "Sent" and m.activity.mail[0].port == 993
    assert cfg.machine_from_dict(cfg.machine_to_dict(m)).activity == m.activity


def test_no_activity_config_is_disabled_windows_default():
    m = cfg.machine_from_dict({"person": "partner"})
    assert not m.activity.enabled
    assert activity_sources.collect(m.activity, _projects(), 0, DAY) == ([], [])


# ----------------------------------------------------------------------------- aggregation

def test_day_seconds_union_and_suggestions():
    hits = [Hit(DAY, 600, "summit", SOURCE_BROWSER), Hit(DAY + 300, 600, "summit", SOURCE_BROWSER),
            Hit(DAY + 600, 900, "summit", SOURCE_MAIL), Hit(DAY + 2000, 900, "summit", SOURCE_MAIL),
            Hit(DAY + 9000, 3600, "summit", SOURCE_CALENDAR)]
    d = activity.day_seconds(hits, TZ)[("summit", "2026-11-21")]
    assert d[SOURCE_BROWSER] == 900 and d[SOURCE_MAIL] == 1800 and d[SOURCE_CALENDAR] == 3600
    assert d["razem"] == 1500 + 900 + 3600  # browser 0-900 and mail 600-1500 overlap once; 2000-2900; calendar
    sug = activity.suggestions(hits)
    assert [(s.type, s.count) for s in sug] == [("praca offline", 2), ("spotkanie", 1)]
    assert sug[0].start == DAY + 600 and sug[0].end == DAY + 2900
    cmd = activity.add_command(sug[0], TZ)
    assert cmd.startswith("worktime add --project summit --date 2026-11-21 --from 10:10 --to 10:48")
    assert '--type "praca offline"' in cmd


# ----------------------------------------------------------------------------- browser history

def _history(path, rows):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT)")
    con.execute("CREATE TABLE visits (id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER, visit_duration INTEGER)")
    for i, (url, title, ts, dur) in enumerate(rows, 1):
        con.execute("INSERT INTO urls VALUES (?,?,?)", (i, url, title))
        con.execute("INSERT INTO visits VALUES (?,?,?,?)",
                    (i, i, int((ts + activity_sources.CHROME_EPOCH_S) * 1e6), int(dur * 1e6)))
    con.commit()
    con.close()
    return path


def test_browser_reads_copy_matches_and_deletes_copy(tmp_path, monkeypatch):
    h = _history(tmp_path / "History", [
        ("https://portal.smmt.test/x?secret=1", "Panel", DAY, 0),
        ("https://mail.zoho.eu/zm/", "Re: Summit wymagania IT", DAY + 60, 2000),
        ("https://example.com/", "private stuff", DAY + 120, 30),
        ("https://acme.com/", "Acme", DAY - 10 * 86400, 30)])  # outside the window
    made = []
    real = activity_sources.tempfile.mkdtemp
    monkeypatch.setattr(activity_sources.tempfile, "mkdtemp", lambda **kw: made.append(real(**kw)) or made[-1])
    hits, st = activity_sources.read_browser([h], M, DAY - 3600, DAY + 3600)
    assert st.status == "ok" and st.count == 2
    assert [(x.project, x.dur_s) for x in hits] == [("summit", 60), ("summit", 900)]
    assert all(not (tmp_path / p).exists() for p in made) and made


def test_browser_malformed_url_is_skipped_not_a_crash(tmp_path):
    h = _history(tmp_path / "History", [
        ("http://[::1/broken", "Summit", DAY, 0),  # urlsplit raises ValueError on this
        ("https://portal.smmt.test/", "Panel", DAY + 60, 0)])
    hits, st = activity_sources.read_browser([h], M, DAY - 3600, DAY + 3600)
    assert st.status == "ok" and [x.project for x in hits] == ["summit", "summit"]


def test_browser_unreadable_is_error_not_exception(tmp_path):
    bad = tmp_path / "History"
    bad.write_text("garbage")
    hits, st = activity_sources.read_browser([bad, tmp_path / "missing"], M, 0, DAY)
    assert hits == [] and st.status == "error" and "garbage" not in st.detail
    assert activity_sources.read_browser([], M, 0, DAY)[1].status == "unavailable"


def test_default_history_files_finds_profiles(tmp_path, monkeypatch):
    monkeypatch.setattr(activity_sources.sys, "platform", "linux")
    for prof in ("Default", "Profile 1", "System Profile"):
        d = tmp_path / "snap/brave/current/.config/BraveSoftware/Brave-Browser" / prof
        d.mkdir(parents=True)
        (d / "History").write_bytes(b"")
    names = [p.parent.name for p in activity_sources.default_history_files(tmp_path)]
    assert names == ["Default", "Profile 1"]


# ----------------------------------------------------------------------------- mail

HDR = (b"Date: Sat, 21 Nov 2026 10:30:00 +0100\r\nTo: IT <wsparcie@summit2.test>\r\n"
       b"Cc: someone@gmail.com\r\n\r\n")


def test_parse_sent_headers():
    h = activity_sources.parse_sent_headers(HDR, M)
    assert h and h.project == "summit" and h.ts + h.dur_s == datetime(2026, 11, 21, 9, 30, tzinfo=UTC).timestamp()
    both = HDR.replace(b"someone@gmail.com", b"x@acme.com")
    assert activity_sources.parse_sent_headers(both, M) is None  # two clients in one mail -> no guess
    assert activity_sources.parse_sent_headers(b"To: a@summit2.test\r\n\r\n", M) is None  # no date


class FakeImap:
    def __init__(self, host: str, port: int, *, ssl_context: ssl.SSLContext, timeout: float):
        # the password must only ever go over a verified TLS connection (imaplib's default does not verify)
        assert ssl_context.verify_mode == ssl.CERT_REQUIRED and ssl_context.check_hostname
        self.calls: list[tuple[str, str]] = []

    def login(self, user: str, password: str) -> None:
        self.calls.append(("login", user))

    def select(self, mailbox: str, readonly: bool) -> tuple[str, list[Any]]:
        assert readonly is True
        return "OK", [b"3"]

    def search(self, charset: str | None, *criteria: str) -> tuple[str, list[Any]]:
        return "OK", [b"1 2"]

    def fetch(self, message_set: str, message_parts: str) -> tuple[str, list[Any]]:
        assert "BODY.PEEK" in message_parts and "DATE TO CC" in message_parts  # headers only, nothing marked read
        return "OK", [(b"1 (BODY[...]", HDR), b")", (b"2 (BODY[...]", b"To: x@other.org\r\n\r\n"), b")"]

    def logout(self) -> None:
        pass


def test_read_mail_headers_only(monkeypatch):
    acc = cfg.MailAccount("imap.example", "u@x.pl", "WT_MAIL_PW")
    monkeypatch.delenv("WT_MAIL_PW", raising=False)
    assert activity_sources.read_mail(acc, M, 0, 2e9, FakeImap)[1].status == "unavailable"
    monkeypatch.setenv("WT_MAIL_PW", "pw")
    hits, st = activity_sources.read_mail(acc, M, 0, 2e9, FakeImap)
    assert st.status == "ok" and len(hits) == 1 and hits[0].source == SOURCE_MAIL


def test_read_mail_errors_are_classes_only(monkeypatch):
    monkeypatch.setenv("WT_MAIL_PW", "pw")
    acc = cfg.MailAccount("imap.example", "u@x.pl", "WT_MAIL_PW")

    def refuse(*a: Any, **k: Any) -> FakeImap:
        raise OSError("connection to wsparcie@summit2.test refused")

    st = activity_sources.read_mail(acc, M, 0, 2e9, refuse)[1]
    assert st.status == "error" and st.detail == "OSError"

    class BadLogin(FakeImap):
        def login(self, user: str, password: str) -> None:
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED for u@x.pl")

    st = activity_sources.read_mail(acc, M, 0, 2e9, BadLogin)[1]
    assert st.status == "error" and "u@x.pl" not in st.detail

    monkeypatch.setenv("WT_MAIL_PW", "hasło-ź")  # imaplib encodes LOGIN args as ASCII

    class AsciiLogin(FakeImap):
        def login(self, user: str, password: str) -> None:
            password.encode("ascii")

    st = activity_sources.read_mail(acc, M, 0, 2e9, AsciiLogin)[1]
    assert st.status == "error" and st.detail == "UnicodeEncodeError"


def test_read_mail_default_connect_verifies_certificate(monkeypatch):
    """The real default (imaplib.IMAP4_SSL) is called with a verifying context, not imaplib's CERT_NONE default."""
    seen: dict[str, Any] = {}

    def spy(*a: Any, **k: Any) -> FakeImap:
        seen.update(k)
        raise OSError("stop")

    monkeypatch.setenv("WT_MAIL_PW", "pw")
    monkeypatch.setattr(activity_sources.imaplib, "IMAP4_SSL", spy)
    st = activity_sources.read_mail(cfg.MailAccount("imap.example", "u@x.pl", "WT_MAIL_PW"), M, 0, 2e9)[1]
    assert st.detail == "OSError"
    ctx = seen["ssl_context"]
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


# ----------------------------------------------------------------------------- calendar

ICS = """BEGIN:VCALENDAR
BEGIN:VEVENT
DTSTART;TZID=Europe/Warsaw:20261121T140000
DTEND;TZID=Europe/Warsaw:20261121T150000
SUMMARY:Call z IT ws. Summit
END:VEVENT
BEGIN:VEVENT
DTSTART:20261121T160000Z
DTEND:20261121T163000Z
SUMMARY:Spotkanie
ATTENDEE;CN=Admin:mailto:it@summit2.test
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20261121
DTEND;VALUE=DATE:20261122
SUMMARY:Summit all-day
END:VEVENT
BEGIN:VEVENT
DTSTART:20261121T180000Z
DTEND:20261121T190000Z
SUMMARY:Dentist
END:VEVENT
END:VCALENDAR
"""


def test_parse_ics_timed_events_by_keyword_or_attendee():
    hits, unknown_tz = activity_sources.parse_ics(ICS.replace("\n", "\r\n"), M, 0, 2e9)
    assert [(h.project, h.dur_s) for h in hits] == [("summit", 3600), ("summit", 1800)] and unknown_tz == 0
    assert hits[0].ts == datetime(2026, 11, 21, 13, 0, tzinfo=UTC).timestamp()  # TZID=Europe/Warsaw 14:00


def test_ics_floating_time_is_local_and_unknown_tzid_is_counted(monkeypatch):
    import time as _time

    monkeypatch.setenv("TZ", "Europe/Warsaw")
    if hasattr(_time, "tzset"):
        _time.tzset()
    else:
        pytest.skip("no tzset on this platform")
    ics = ICS.replace("DTSTART;TZID=Europe/Warsaw:20261121T140000", "DTSTART:20261121T140000").replace(
        "DTEND;TZID=Europe/Warsaw:20261121T150000", "DTEND:20261121T150000")
    try:
        hits, _ = activity_sources.parse_ics(ics, M, 0, 2e9)
        assert hits[0].ts == datetime(2026, 11, 21, 13, 0, tzinfo=UTC).timestamp()  # 14:00 Warsaw, not 14:00 UTC
        outlook = ICS.replace("TZID=Europe/Warsaw", 'TZID="W. Europe Standard Time"')
        hits, unknown_tz = activity_sources.parse_ics(outlook, M, 0, 2e9)
        assert unknown_tz == 1 and [h.dur_s for h in hits] == [1800]  # the meeting is not silently dropped
    finally:
        monkeypatch.delenv("TZ")
        _time.tzset()


def test_read_calendar_reports_unknown_timezone_in_status(monkeypatch):
    monkeypatch.setenv("WT_ICS", "https://cal.example/x.ics")
    outlook = ICS.replace("TZID=Europe/Warsaw", 'TZID="W. Europe Standard Time"')
    hits, st = activity_sources.read_calendar("WT_ICS", M, 0, 2e9, fetch=lambda u: outlook)
    assert st.status == "ok" and "1 wydarzeń pominięto" in st.detail and len(hits) == 1
    late = datetime(2027, 6, 1, tzinfo=UTC).timestamp()  # report window far from the event: not counted
    assert activity_sources.parse_ics(outlook, M, late, late + 86400)[1] == 0


def test_read_calendar_env_and_https_only(monkeypatch):
    monkeypatch.delenv("WT_ICS", raising=False)
    assert activity_sources.read_calendar("WT_ICS", M, 0, 2e9)[1].status == "unavailable"
    monkeypatch.setenv("WT_ICS", "http://plain.example/cal.ics")
    assert activity_sources.read_calendar("WT_ICS", M, 0, 2e9)[1].status == "error"
    monkeypatch.setenv("WT_ICS", "file:///tmp/cal.ics")  # https only, also for local files
    assert activity_sources.read_calendar("WT_ICS", M, 0, 2e9, fetch=lambda u: ICS)[1].status == "error"
    monkeypatch.setenv("WT_ICS", "https://cal.example/x.ics")
    hits, st = activity_sources.read_calendar("WT_ICS", M, 0, 2e9, fetch=lambda u: ICS)
    assert st.status == "ok" and len(hits) == 2

    def boom(u):
        raise OSError("timeout for https://cal.example/secret-token")

    st = activity_sources.read_calendar("WT_ICS", M, 0, 2e9, fetch=boom)[1]
    assert st.detail == "OSError"


# ----------------------------------------------------------------------------- invariants (G3)

def test_activity_never_changes_billing_or_push(env, tmp_path):
    """Same transcripts with and without activity sources: the report's billed/probable CSVs and the pushed docs are
    byte-identical, while the activity source demonstrably matched (otherwise this test would prove nothing)."""
    pdir = env.base / "repo" / "projects"
    d = json.loads((pdir / "summit.json").read_text(encoding="utf-8"))
    d["domains"] = ["smmt.test"]
    (pdir / "summit.json").write_text(json.dumps(d), encoding="utf-8")
    write_session(env.root, slug_of(SUMMIT_CWD), "s.jsonl",
                  [user(T0, "zrob to"), assistant(T0.replace(minute=5), end=True)])
    hist = _history(tmp_path / "History", [("https://smmt.test/x", "S", T0.timestamp() + 3600, 600)])
    now = T0.timestamp() + 86400

    def run(tag: str) -> tuple[dict, dict]:
        out = tmp_path / tag
        assert main(["report", "--project", "summit", "--out", str(out), "--no-freeze"]) == 0
        files = {f.name: f.read_bytes() for f in out.iterdir() if f.name != "summit-report.md"}
        docs = sync.export_docs(engine.run(now=now, freeze=False), [], now)
        docs.get("heartbeat.json", {}).pop("generated_at", None)
        return files, docs

    off_files, off_docs = run("off")
    env.machine(activity={"browser_history": [str(hist)]})
    on_files, on_docs = run("on")
    act_off, act = off_files.pop("summit-activity.csv").decode(), on_files.pop("summit-activity.csv").decode()
    assert len(act_off.splitlines()) == 1 and "0.17" in act  # the visit matched: 10 min of browser activity
    assert len(on_files["summit-daily.csv"].splitlines()) > 1  # there is a billed row to protect
    assert off_files == on_files  # daily (billed), probable, prior CSVs unchanged
    assert json.dumps(off_docs, sort_keys=True) == json.dumps(on_docs, sort_keys=True)
    assert "smmt.test" not in json.dumps(on_docs)


def test_report_writes_activity_section_and_csv(env, tmp_path, capsys):
    pdir = env.base / "repo" / "projects"
    d = json.loads((pdir / "summit.json").read_text(encoding="utf-8"))
    d["domains"] = ["smmt.test"]
    (pdir / "summit.json").write_text(json.dumps(d), encoding="utf-8")
    write_session(env.root, slug_of(SUMMIT_CWD), "s.jsonl", [user(T0, "x"), assistant(T0, end=True)])
    hist = _history(tmp_path / "History", [("https://smmt.test/a", "secret title", T0.timestamp() + 3600, 600)])
    env.machine(activity={"browser_history": [str(hist)]})
    out = tmp_path / "out"
    assert main(["report", "--project", "summit", "--out", str(out), "--no-freeze"]) == 0
    md = (out / "summit-report.md").read_text(encoding="utf-8")
    assert "Aktywność poza Claude Code" in md and "| 2026-11-20 |" in md and "0:10" in md
    assert "secret title" not in md and "smmt.test/a" not in md
    csv_rows = (out / "summit-activity.csv").read_text(encoding="utf-8").splitlines()
    assert csv_rows[1] == "2026-11-20,0.17,0.00,0.00,0.17"


def test_suggest_cli_prints_add_lines(env, monkeypatch, capsys):
    monkeypatch.setattr(activity_sources, "collect", lambda *a: ([Hit(DAY, 900, "summit", SOURCE_MAIL)], []))
    assert main(["suggest", "--project", "summit"]) == 0
    assert "worktime add --project summit --date 2026-11-21" in capsys.readouterr().out


def test_imap_folder_with_quote_is_refused():
    with pytest.raises(cfg.ConfigError, match="folder"):
        cfg.machine_from_dict({"person": "kamil", "activity": {"mail": [
            {"host": "h", "user": "u", "secret_env": "E", "folder": 'Sent" X'}]}})


def test_ics_redirect_off_https_is_refused():
    import io
    import urllib.error
    import urllib.request
    from http.client import HTTPMessage

    h = activity_sources._HttpsOnlyRedirect()
    req = urllib.request.Request("https://cal.example/x.ics")
    fp, hdrs = io.BytesIO(), HTTPMessage()
    with pytest.raises(urllib.error.URLError):
        h.redirect_request(req, fp, 302, "Found", hdrs, "http://cal.example/x.ics")
    assert h.redirect_request(req, fp, 302, "Found", hdrs, "https://cal2.example/x.ics") is not None


def test_suggest_since_must_be_a_date(env, capsys):
    with pytest.raises(SystemExit):
        main(["suggest", "--since", "2026-13-01"])
    assert "RRRR-MM-DD" in capsys.readouterr().err


def test_ics_request_names_itself(monkeypatch):
    """Some calendar hosts behind a WAF drop the default Python-urllib agent."""
    seen = {}

    class Opener:
        def open(self, req, timeout):
            seen["ua"], seen["timeout"] = req.get_header("User-agent"), timeout
            return None

    monkeypatch.setattr(activity_sources.urllib.request, "build_opener", lambda *h: Opener())
    activity_sources._open_ics("https://cal.example/x.ics")
    assert seen == {"ua": "worktime-calendar/1", "timeout": activity_sources.NET_TIMEOUT_S}


def test_invite_with_an_impossible_date_does_not_stop_the_report(monkeypatch):
    """Anybody who sends an invite controls the feed: year 0001 floating time raised ValueError (review 2026-11-22)."""
    monkeypatch.setenv("WT_ICS", "https://cal.example/x.ics")
    bad = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART:00010101T000000\r\nDTEND:00010101T010000\r\n"
           "SUMMARY:Summit\r\nEND:VEVENT\r\nBEGIN:VEVENT\r\nDTSTART;TZID=Europe/Warsaw:99991231T235959\r\n"
           "DTEND;TZID=Europe/Warsaw:99991231T235959\r\nSUMMARY:Summit\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    hits, st = activity_sources.read_calendar("WT_ICS", M, 0, 2e9, fetch=lambda u: bad + ICS)
    assert st.status == "ok" and [h.dur_s for h in hits] == [3600, 1800]


def test_event_with_duration_instead_of_dtend_is_counted_as_skipped():
    ics = "BEGIN:VEVENT\r\nDTSTART:20261121T100000Z\r\nDURATION:PT1H\r\nSUMMARY:Summit review\r\nEND:VEVENT\r\n"
    assert activity_sources.parse_ics(ics, M, 0, 2e9) == ([], 1)
