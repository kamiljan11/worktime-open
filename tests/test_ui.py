"""GUI server over real HTTP: every endpoint, security guards (audit B section 9, ported), DOM smoke, launcher."""

from __future__ import annotations

import http.client
import json
import re
import sys
import threading
import time
from datetime import timedelta
from html.parser import HTMLParser

import pytest

from tests.conftest import NOW, ORCH_CWD, SUMMIT_CWD, T0, assistant, slug_of, user, write_session
from worktime import config as cfg
from worktime import engine, ui
from worktime.cli import main

TABS = ("dzis", "firmy", "okresy", "zespol", "koszt", "wpisy", "propozycja", "sprawdzenie", "eksport")
GOOD = {"project": "summit", "date": "2026-11-19", "from": "08:00", "to": "09:00", "type": "spotkanie", "note": "n"}


@pytest.fixture
def server(env):
    write_session(env.root, slug_of(SUMMIT_CWD), "s.jsonl", [user(T0, "go"), assistant(T0 + timedelta(minutes=5))])
    write_session(env.root, slug_of(ORCH_CWD), "o.jsonl", [user(T0 + timedelta(hours=2), "summit?", cwd=ORCH_CWD)])
    app = ui.App(snapshot_fn=lambda now: engine.run(now=now, freeze=True), now_fn=NOW.timestamp, team_fn=dict)
    srv, app = ui.make_server(0, app)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield srv.server_address[1], app.token, srv
    srv.shutdown()
    srv.server_close()


def req(port, method, path, body=None, headers=None, host=None, raw_body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    h = {"Host": host or f"127.0.0.1:{port}"}
    h.update(headers or {})
    data = raw_body if raw_body is not None else (json.dumps(body).encode() if body is not None else None)
    c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    for k, v in h.items():
        c.putheader(k, v)
    if data is not None and "Content-Length" not in h:
        c.putheader("Content-Length", str(len(data)))
    c.endheaders(data)
    try:
        r = c.getresponse()
        return r.status, r.read(), dict(r.getheaders())
    finally:
        c.close()


def jget(port, path):
    s, b, _ = req(port, "GET", path)
    assert s == 200, (path, b)
    return json.loads(b)


def post(port, token, path, body):
    s, b, _ = req(port, "POST", path, body, {"x-token": token})
    return s, json.loads(b)


def test_binds_loopback_and_health(server):
    port, _, srv = server
    assert srv.server_address[0] == "127.0.0.1"
    assert jget(port, "/health")["app"] == "worktime"


def test_every_get_endpoint(server):
    port, token, _ = server
    st = jget(port, "/api/state")
    assert st["person"] == "kamil" and {p["key"] for p in st["projects"]} == {"summit", "acme"}
    assert any(r["project"] == "summit" and r["billed"] for r in st["rows"])
    assert "now_working" in st["today"]
    assert "entries" in jget(port, "/api/manual")
    assert "rows" in jget(port, "/api/proposal")
    assert any(p["me"] for p in jget(port, "/api/team")["persons"])
    doc = jget(port, "/api/doctor")
    assert doc["canary"]["passed"] and "flags" in doc
    ev = jget(port, "/api/evidence?project=summit&date=2026-11-20")
    assert ev["intervals"] and {"cwd"} <= set(ev["intervals"][0]["reasons"])
    assert any(i["confidence"] == "probable" for i in ev["intervals"])
    for fmt, period in (("csv", "billed"), ("csv", "probable"), ("csv", "prototype"), ("md", "billed")):
        s, b, h = req(port, "GET", f"/api/export?project=summit&period={period}&format={fmt}")
        assert s == 200 and "attachment" in h["Content-Disposition"] and b
    c = jget(port, "/api/cost")
    assert c["ok"] and {p["key"] for p in c["projects"]} == {"summit", "acme"} and c["pricing"]["usd_per_weekly_pct"]
    assert req(port, "GET", "/api/export?project=nope")[0] == 400
    assert req(port, "GET", "/api/evidence?project=summit&date=zly")[0] == 400


def test_manual_add_delete_tombstone_and_timer_flow(server):
    port, token, _ = server
    s, r = post(port, token, "/api/manual/add", GOOD)
    assert s == 200 and r["created"]
    eid = jget(port, "/api/manual")["entries"][0]["id"]
    assert post(port, token, "/api/manual/delete", {"id": "../../etc"})[0] == 404
    assert post(port, token, "/api/manual/delete", {"id": eid, "reason": "pomyłka"})[0] == 200
    assert post(port, token, "/api/manual/delete", {"id": eid})[0] == 404
    m = jget(port, "/api/manual")
    assert m["entries"] == [] and m["all"][0]["deleted"] and m["all"][0]["deleted_reason"] == "pomyłka"
    assert post(port, token, "/api/timer/start", {"project": ""})[0] == 400  # company required
    assert post(port, token, "/api/timer/start", {"project": "summit", "note": "telefon"})[0] == 200
    assert jget(port, "/api/state")["timer"]["project"] == "summit"
    assert post(port, token, "/api/timer/stop", {"discard": True})[0] == 200
    assert post(port, token, "/api/timer/stop", {})[1]["code"] == "no_timer"


def test_proposal_accept_reject_and_tag(server, env):
    port, token, _ = server
    env.machine(onboarded_at="2026-11-22T00:00:00Z")
    rows = jget(port, "/api/state?refresh=1") and jget(port, "/api/proposal")["rows"]
    assert rows and rows[0]["kind"] == "propozycja"
    assert post(port, token, "/api/proposal/accept", {"ids": []})[0] == 400
    assert post(port, token, "/api/proposal/reject", {"ids": [rows[0]["id"]]})[0] == 200
    assert post(port, token, "/api/proposal/accept", {"all": True})[0] in (200, 404)
    ev = jget(port, "/api/evidence?project=summit&date=2026-11-20")
    probable = next(i for i in ev["intervals"] if i["confidence"] == "probable")
    assert post(port, token, "/api/tag", {"session": probable["session"], "target": "nope"})[0] == 400
    assert post(port, token, "/api/tag", {"session": probable["session"], "target": "summit"})[0] == 200
    ev2 = jget(port, "/api/evidence?project=summit&date=2026-11-20")
    assert any("tag" in i["reasons"] for i in ev2["intervals"])
    assert post(port, token, "/api/refresh", {})[0] == 200


def test_accepted_proposal_shows_in_history(server, env):
    port, token, _ = server
    env.machine(onboarded_at="2026-11-22T00:00:00Z")
    jget(port, "/api/state?refresh=1")  # recompute, so the backfill rows exist
    first = jget(port, "/api/proposal")
    rows, before = first["rows"], {(d["project"], d["period"]): d for d in first["history"]}
    assert sum(d["pending"] for d in before.values()) == len(rows) >= 1
    assert post(port, token, "/api/proposal/accept", {"ids": [rows[0]["id"]]})[0] == 200
    after = jget(port, "/api/proposal")["history"]
    d = next(x for x in after if (x["project"], x["period"]) == (rows[0]["project"], rows[0]["period"]))
    assert d["proposal_days"] == 1 and d["proposal_human_s"] == rows[0]["human_s"]
    assert sum(x["pending"] for x in after) == len(rows) - 1


def test_post_requires_token_host_origin(server):
    port, token, _ = server
    H = {"x-token": token, "content-type": "application/json"}
    assert req(port, "POST", "/api/manual/add", GOOD)[0] == 403
    assert req(port, "POST", "/api/manual/add", GOOD, {"x-token": "x" * 32})[0] == 403
    assert req(port, "POST", "/api/manual/add", GOOD, H, host="evil.com")[0] == 403
    assert req(port, "POST", "/api/manual/add", GOOD, H, host=f"evil.com:{port}")[0] == 403
    assert req(port, "POST", "/api/manual/add", GOOD, {**H, "origin": "http://evil.com"})[0] == 403
    assert req(port, "POST", "/api/manual/add", GOOD, {**H, "origin": "null"})[0] == 403
    assert req(port, "POST", "/api/manual/add", GOOD, {**H, "origin": f"http://127.0.0.1:{port}"})[0] == 200
    log = (cfg.state_dir() / "ui.log").read_text(encoding="utf-8")
    assert "refused" in log


def test_get_host_checks_and_paths(server):
    port, token, _ = server
    assert req(port, "GET", "/", host="evil.com")[0] == 403
    assert req(port, "GET", "/api/state", host="evil.com")[0] == 403
    assert req(port, "GET", "/api/manual", headers={"sec-fetch-site": "cross-site"})[0] == 403
    s, b, _ = req(port, "GET", "/")
    assert s == 200 and token.encode() in b
    for bad in ("/../../../etc/passwd", "/%2e%2e/%2e%2e/etc/passwd", "/api/state/../../x", "/etc/passwd",
                "/static/../ui.py"):
        assert req(port, "GET", bad)[0] == 404, bad


def test_missing_host_header(server):
    port, _, _ = server
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    c.putrequest("GET", "/", skip_host=True)
    c.endheaders()
    assert c.getresponse().status == 403


@pytest.mark.parametrize("body", [
    dict(GOOD, date="2026-02-30"), dict(GOOD, date="garbage"), dict(GOOD, date=""), dict(GOOD, date=None),
    dict(GOOD, date="2026-11-19T10:00"), dict(GOOD, date="../../etc/passwd"), dict(GOOD, date="0001-01-01"),
    dict(GOOD, date="9999-12-31"), dict(GOOD, date=12345), dict(GOOD, type="evil"), dict(GOOD, note="x" * 201),
    dict(GOOD, to="", hours="nan"), dict(GOOD, to="", hours="NaN"), dict(GOOD, to="", hours="-1"),
    dict(GOOD, to="", hours="1e999"), dict(GOOD, to="", hours=[1]), dict(GOOD, **{"from": "99:99"}),
    dict(GOOD, **{"from": None}), dict(GOOD, **{"from": ["a"]}), dict(GOOD, to="24:00"), dict(GOOD, to="08:00"),
    dict(GOOD, to=""), dict(GOOD, project="nope"), dict(GOOD, project=None), [1, 2], "str",
])
def test_bad_input_is_400_with_polish_message(server, body):
    port, token, _ = server
    s, b, _ = req(port, "POST", "/api/manual/add", body, {"x-token": token})
    assert s == 400, (s, b)
    err = json.loads(b)
    assert err["ok"] is False and err["error"]


def test_unusual_http_never_hangs(server):
    port, token, _ = server
    assert req(port, "POST", "/api/manual/add", None, {"x-token": token, "Content-Length": "abc"},
               raw_body=b"{}")[0] == 400
    t = time.time()
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    c.putrequest("POST", "/api/manual/add", skip_host=True)
    c.putheader("Host", f"127.0.0.1:{port}")
    c.putheader("x-token", token)
    c.putheader("Content-Length", "-1")
    c.endheaders(b'{"a":1}')
    assert c.getresponse().status == 400 and time.time() - t < 2.5
    big = json.dumps(dict(GOOD, note="x" * 20000)).encode()
    assert req(port, "POST", "/api/manual/add", None, {"x-token": token}, raw_body=big)[0] == 400
    for m in ("PUT", "DELETE", "OPTIONS"):
        assert req(port, m, "/api/manual/add")[0] == 405


def test_security_headers_and_xss_safe(server):
    port, token, _ = server
    _, _, h = req(port, "GET", "/")
    assert h["X-Frame-Options"] == "DENY" and "frame-ancestors 'none'" in h["Content-Security-Policy"]
    assert "script-src 'self'" in h["Content-Security-Policy"]
    post(port, token, "/api/manual/add", dict(GOOD, note="<img src=x onerror=alert(1)>"))
    _, b, h2 = req(port, "GET", "/api/manual")
    assert b"onerror" in b and h2["Content-Type"].startswith("application/json")
    js = req(port, "GET", "/static/app.js")[1]
    assert b"textContent" in js and b"innerHTML" not in js and b"eval(" not in js


class _Ids(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids: set[str] = set()
        self.urls: list[str] = []

    def handle_starttag(self, tag, attrs):
        for k, v in attrs:
            if k == "id" and v:
                self.ids.add(v)
            if k in ("src", "href") and v:
                self.urls.append(v)


def test_dom_smoke_all_tabs_and_no_external_urls(server):
    port, _, _ = server
    html = req(port, "GET", "/")[1].decode()
    p = _Ids()
    p.feed(html)
    for t in TABS:
        assert f"tab-{t}" in p.ids and f"nav-{t}" in p.ids
    assert all(u.startswith("/") or u == "#" for u in p.urls), p.urls
    js = req(port, "GET", "/static/app.js")[1].decode()
    css = req(port, "GET", "/static/app.css")[1].decode()
    for text in (html, js, css):
        ext = [u for u in re.findall(r"https?://[^\s\"'`)]+", text) if "www.w3.org/2000/svg" not in u]
        assert ext == [], ext
    # every element id the script looks up exists in the page
    wanted = set(re.findall(r'\$\("([\w-]+)"\)', js))
    dynamic = {"err-m-form"}
    assert wanted - p.ids - dynamic == set(), wanted - p.ids
    assert "prefers-color-scheme: dark" in css and "max-width: 900px" in css


def test_launcher_dry_run(env, capsys):
    assert main(["ui", "--dry-run"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["running"] is False and plan["server_cmd"][-4:] == ["worktime", "ui", "--port", "0"]
    assert plan["browser"]


def test_launcher_reuses_only_matching_instance(server, env):
    port, _, _ = server
    ui.state_file().parent.mkdir(parents=True, exist_ok=True)
    ui.state_file().write_text(json.dumps({"pid": 1, "port": port, "instance": "stale"}))
    assert ui.running() is None  # someone else's server on that port is not ours


@pytest.mark.skipif(sys.platform == "win32", reason="snap browsers exist on Linux only")
def test_app_window_uses_own_profile(tmp_path, monkeypatch):
    """--app must not be handed to the running browser session (window opened unfocused behind others)."""
    from worktime import ui

    monkeypatch.setattr(ui.cfg, "state_dir", lambda: tmp_path)
    cmd = ui.app_window_cmd("/usr/bin/chromium", "http://127.0.0.1:1/")
    assert f"--user-data-dir={tmp_path / 'browser-profile'}" in cmd
    assert "--app=http://127.0.0.1:1/" in cmd
    snap = ui.app_window_cmd("/snap/bin/brave", "http://127.0.0.1:1/")
    prof = [a for a in snap if a.startswith("--user-data-dir=")][0]
    assert "/snap/brave/common/worktime-app" in prof and "/." not in prof.split("=", 1)[1]


def test_export_rejects_unknown_period_and_crlf(server):
    """`period` goes into Content-Disposition: an unknown value (incl. CR/LF) is a 400, never a header."""
    port, _, _ = server
    s, _, h = req(port, "GET", "/api/export?project=summit&format=csv&period=x%0d%0aX-Injected:%201")
    assert s == 400 and "X-Injected" not in h


def test_team_row_survives_non_numeric_values():
    """One broken value in another person's days.json must not take down the whole GUI state."""
    row = ui._team_row("partner", {"project": "summit", "date": "2026-11-20", "human_s": "abc", "agent_s": 60})
    assert row["human_s"] == 0 and row["sum_s"] == 60 and "bad_data" in row["flags"]


def test_proposal_busy_lock_is_409(server, monkeypatch):
    """Accept while another request holds the proposal lock -> clear 409, not a silent double accept."""
    from worktime.fsutil import file_lock

    port, token, _ = server
    monkeypatch.setattr(ui, "PROPOSAL_LOCK_S", 0.2)
    with file_lock(cfg.data_dir() / "proposal.lock"):
        s, b = post(port, token, "/api/proposal/accept", {"all": True})
    assert s == 409 and b["code"] == "busy"


def test_app_js_parses():
    """A syntax error in app.js leaves every tab empty while all Python tests pass (renderDoctor, 2026-11-21)."""
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    js = Path(ui.__file__).with_name("web") / "app.js"
    r = subprocess.run([node, "--check", str(js)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
