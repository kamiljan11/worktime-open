"""Onboarding (`worktime setup`), watchdog units/task, `worktime doctor` (brief 16-18, FIXLIST 6, 18, 22)."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.conftest import NOW, SUMMIT_CWD, T0, assistant, slug_of, write_session
from worktime import config as cfg
from worktime import doctor, setup
from worktime.cli import main


def _repo(root: Path, name: str, url: str = "") -> Path:
    d = root / name
    (d / ".git").mkdir(parents=True)
    if url:
        (d / ".git" / "config").write_text(f'[remote "origin"]\n\turl = {url}\n')
    return d


def test_detect_paths_by_folder_name_and_remote(env, tmp_path):
    a = _repo(tmp_path / "scan" / "work", "summit-orders")
    b = _repo(tmp_path / "scan" / "other", "renamed-clone", "git@github.com:x/summit-orders.git")
    _repo(tmp_path / "scan", "backup-of-summit-orders-old")  # name contains it, not equal: not a checkout
    found = setup.detect_paths(cfg.load_projects(), [tmp_path / "scan"])
    assert sorted(found["summit"]) == sorted([str(a), str(b)])


def test_build_machine_idempotent_and_keeps_owner_null_onboarding(env):
    team, projects = cfg.load_team(), cfg.load_projects()
    now = datetime(2026, 11, 25, tzinfo=UTC)
    first = setup.build_machine("partner", None, team, projects, {"summit": ["/w/s"], "acme": ["/w/a"]}, {}, "",
                                now)
    assert first["onboarded_at"] == "2026-11-25T00:00:00Z"
    assert "acme" not in first["project_paths"]  # not a member
    again = setup.build_machine("partner", first, team, projects, {"summit": ["/w/s"]}, {}, "",
                                now + timedelta(days=3))
    assert again == first
    owner = setup.build_machine("kamil", {"person": "kamil", "onboarded_at": None}, team, projects, {}, {}, "", now)
    assert owner["onboarded_at"] is None
    with pytest.raises(cfg.ConfigError):
        setup.build_machine("kamil", first, team, projects, {}, {}, "", now)  # other person's machine
    with pytest.raises(cfg.ConfigError):
        setup.build_machine("nobody", None, team, projects, {}, {}, "", now)


def test_setup_cli_writes_machine_and_backfill_is_a_proposal(env, tmp_path, capsys):
    cfg.machine_path().unlink()
    write_session(env.root, slug_of(SUMMIT_CWD), "s.jsonl", [assistant(T0), assistant(T0 + timedelta(minutes=5))])
    rc = main(["setup", "--person", "partner", "--scan-root", str(tmp_path / "none"), "--no-shortcut",
               "--no-schedule"])
    assert rc == 0
    m = json.loads(cfg.machine_path().read_text())
    assert m["person"] == "partner" and m["onboarded_at"]
    assert "dni do akceptacji" in capsys.readouterr().out


def test_linux_units_use_running_python_and_every_15_min(env):
    units = setup.unit_texts(Path("/r"), "/opt/py/bin/python3", "bridge run --")
    assert "ExecStart=bridge run -- /opt/py/bin/python3 -m worktime sync" in units["worktime-sync.service"]
    assert "OnCalendar=*:0/15" in units["worktime-sync.timer"] and "Persistent=true" in units["worktime-sync.timer"]
    assert "--project all" in units["worktime-report.service"]
    # the same wrapper injects secrets for the report's optional IMAP/ICS activity sources (ADR-0006)
    assert "ExecStart=bridge run -- /opt/py/bin/python3 -m worktime report" in units["worktime-report.service"]
    assert "OnFailure=worktime-failure.service" in units["worktime-sync.service"]


def test_windows_plan_task_and_lnk(env, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    steps = setup.plan(False, False)
    text = " ".join(" ".join(c or []) for _, c, _, _ in steps)
    # the shortcut runs python -m worktime ui --open (bin/worktime-ui.cmd never existed in the repo)
    assert "Czas pracy.lnk" in text and "Arguments='-m worktime ui --open'" in text
    assert "-StartWhenAvailable" in text and "-AllowStartIfOnBatteries" in text and "Minutes 15" in text
    assert all(p is None for _, _, p, _ in steps)  # nothing written as files on Windows


def test_dry_run_changes_nothing(env, tmp_path, capsys):
    before = cfg.machine_path().read_text()
    rc = main(["setup", "--person", "kamil", "--scan-root", str(tmp_path / "none"), "--dry-run"])
    assert rc == 0 and cfg.machine_path().read_text() == before
    assert "[plan]" in capsys.readouterr().out


def test_canary_passes_with_real_rules():
    c = doctor.canary()
    assert c["passed"], c


def test_doctor_reports_missing_source_and_mapping(env, tmp_path):
    env.machine(transcript_roots=[str(tmp_path / "nope")])
    rep = doctor.report(now=NOW.timestamp())
    names = {c["name"]: c for c in rep["sources"]}
    assert names["transkrypty"]["status"] == "error"
    assert rep["status"] == "error" and names["kanarek"]["status"] == "ok"


def test_doctor_json_cli(env, capsys):
    write_session(env.root, slug_of(SUMMIT_CWD), "s.jsonl", [assistant(datetime.now(UTC))])
    main(["doctor", "--json"])
    rep = json.loads(capsys.readouterr().out)
    assert any(c["name"] == "mapowanie summit" for c in rep["sources"])


@pytest.mark.skipif(sys.platform == "win32", reason=".desktop and systemd files are generated on Linux only")
def test_generated_files_survive_spaces_and_quotes_in_paths():
    """A profile path with a space or an apostrophe must not break the shortcut, units or PowerShell script."""
    import shlex

    d = setup.desktop_entry(Path("/home/a b/wt"))
    assert 'Exec="/home/a b/wt/bin/worktime-ui"' in d
    u = setup.unit_texts(Path("/home/a b/wt"), "/opt/my py/python3")["worktime-sync.service"]
    assert 'Environment="PYTHONPATH=/home/a b/wt"' in u
    exec_line = next(x for x in u.splitlines() if x.startswith("ExecStart="))
    assert shlex.split(exec_line.split("=", 1)[1])[0] == "/opt/my py/python3"


def test_powershell_scripts_escape_apostrophes():
    """Windows profile path like C:\\Users\\O'Neil must not end the PowerShell string literal."""
    repo = Path("C:/Users/O'Neil/wt")
    ps = setup.lnk_script(repo, Path("C:/Users/O'Neil/Desktop"), "C:/Py/pythonw.exe")
    assert f"'{str(repo).replace(chr(39), chr(39) * 2)}'" in ps and "O'Neil" not in ps.replace("O''Neil", "")
    task = setup.windows_task_script(repo, "C:/Py/python.exe")
    assert f"-WorkingDirectory '{str(repo).replace(chr(39), chr(39) * 2)}'" in task


def test_setup_installs_tzdata_when_zoneinfo_missing(env, monkeypatch):
    """Windows ships no tz database: setup must add tzdata before anything uses Europe/Warsaw."""
    monkeypatch.setattr(setup, "tz_available", lambda name="Europe/Warsaw": False)
    steps = setup.plan(True, True)
    cmd = steps[0][1] if steps else None
    assert cmd is not None and cmd[-1] == "tzdata" and "pip" in cmd
    monkeypatch.setattr(setup, "tz_available", lambda name="Europe/Warsaw": True)
    assert setup.plan(True, True) == []


def test_detect_paths_remote_must_match_exactly(env, tmp_path):
    """github.com/x/summit-orders-old is another repo: its hours must not go to the summit client."""
    _repo(tmp_path / "scan", "fork", "git@github.com:x/summit-orders-old.git")
    assert "summit" not in setup.detect_paths(cfg.load_projects(), [tmp_path / "scan"])


def test_apply_reports_failed_and_timed_out_steps(monkeypatch):
    """A failing or hanging step ends as [BŁĄD], never as [ok] (setup then exits 2)."""
    def boom(*a, **k):
        raise subprocess.TimeoutExpired(cmd="schtasks", timeout=120)

    monkeypatch.setattr(setup.shutil, "which", lambda name: "/bin/" + name)
    monkeypatch.setattr(setup.subprocess, "run", boom)
    out = setup.apply([("watchdog", ["schtasks"], None, None)], False)
    assert out[0].startswith("[BŁĄD] watchdog")


def test_remote_url_prefers_origin(tmp_path):
    d = tmp_path / "r"
    (d / ".git").mkdir(parents=True)
    (d / ".git" / "config").write_text('[remote "upstream"]\n\turl = git@github.com:x/other.git\n'
                                       '[remote "origin"]\n\turl = https://github.com/x/summit-orders.git\n')
    assert setup._remote_url(d) == "github.com/x/summit-orders"


@pytest.mark.skipif(sys.platform == "win32", reason="systemd units are Linux-only")
def test_sync_wrapper_expands_home_and_quotes(monkeypatch):
    monkeypatch.setenv("HOME", "/home/x y")
    bridge = "python3 ~/infisical/infisical_bridge.py run --secrets GITHUB_Token --"
    u = setup.unit_texts(Path("/r"), "/usr/bin/python3", bridge)["worktime-sync.service"]
    assert ('ExecStart=python3 "/home/x y/infisical/infisical_bridge.py" run --secrets GITHUB_Token -- '
            "/usr/bin/python3 -m worktime sync") in u
    assert "~" not in u
    assert setup.wrapper_words("a 50%") == "a 50%%"
    assert setup.wrapper_words("x$HOME") == "x$$HOME"
    assert setup.unit_texts(Path("/r"), "/usr/bin/python3", "  ")["worktime-sync.service"].count(
        "ExecStart=/usr/bin/python3 -m worktime sync") == 1
    for bad in ('a "b', 'a "b\nExecStartPre=/bin/x" c'):
        with pytest.raises(ValueError):
            setup.wrapper_words(bad)


def test_setup_rejects_bad_sync_wrapper_before_writing(env, capsys):
    before = cfg.machine_path().read_bytes()
    assert main(["setup", "--person", "kamil", "--yes", "--sync-wrapper", 'a "b']) == 2
    assert "--sync-wrapper" in capsys.readouterr().err
    assert cfg.machine_path().read_bytes() == before
