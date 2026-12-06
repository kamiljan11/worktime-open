"""Use by people outside the original team: data never to a public repo, no silent code from an upstream,
a real scheduler on macOS and an error (not a fake success) where no scheduler exists."""

from __future__ import annotations

import plistlib
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.conftest import g, tick
from worktime import autoupdate, remote_check, setup, sync
from worktime import config as cfg
from worktime.cli import main

# ---------------------------------------------------------------- remote visibility


@pytest.mark.parametrize("url,repo", [
    ("https://github.com/Owner/Repo.git", "owner/repo"),
    ("git@github.com:owner/repo.git", "owner/repo"),
    ("ssh://git@github.com/owner/repo", "owner/repo"),
    ("https://gitlab.com/owner/repo.git", ""),
    ("/srv/git/data.git", ""),
    ("https://github.com/owner", ""),
    ("https://github.com:443/o/r.git", "o/r"),
    ("ssh://git@ssh.github.com:443/o/r.git", "o/r"),
    ("https://www.github.com/o/r", "o/r"),
    ("github-work:o/r.git", ""),
])
def test_github_repo_only_for_github_owner_repo(url, repo):
    assert remote_check.github_repo(url) == repo


def test_visibility_maps_status_and_asks_every_time(env):
    calls = []

    def fetch(url):
        calls.append(url)
        return {"https://api.github.com/repos/o/pub": 200, "https://api.github.com/repos/o/priv": 404}.get(url, 503)

    assert remote_check.visibility("https://github.com/o/pub", fetch) == "public"
    assert remote_check.visibility("https://github.com/o/priv.git", fetch) == "private"
    assert remote_check.visibility("https://github.com/o/flaky", fetch) == "unknown"
    assert remote_check.visibility("https://github.com/o/priv", fetch) == "private"
    assert len(calls) == 4  # nothing cached


def test_repo_created_public_after_a_404_is_refused_at_once(env):
    answers = iter([404, 200])  # 'not there yet' (404), then created public
    remote_check.refuse_public("https://github.com/o/new", lambda url: next(answers))
    with pytest.raises(remote_check.PublicRemoteError):
        remote_check.refuse_public("https://github.com/o/new", lambda url: next(answers))


def test_public_answer_is_not_cached_so_a_repo_made_private_works_at_once(env):
    answers = iter([200, 404])
    with pytest.raises(remote_check.PublicRemoteError):
        remote_check.refuse_public("https://github.com/o/r", lambda url: next(answers), now=0.0)
    remote_check.refuse_public("https://github.com/o/r", lambda url: next(answers), now=60.0)  # made private: ok


def _fake_config(outputs):
    return lambda cmd: outputs.get(tuple(cmd[:2]), "")


@pytest.mark.parametrize("url", ["work:o/public-repo.git", "git@work:o/public-repo.git",
                                 "ssh://git@work/o/public-repo"])
def test_ssh_alias_of_github_is_resolved_and_checked(env, monkeypatch, url):
    monkeypatch.setattr(remote_check, "_local_config", _fake_config({("ssh", "-G"): "user git\nhostname github.com\n"}))
    with pytest.raises(remote_check.PublicRemoteError, match="o/public-repo jest PUBLICZNE"):
        remote_check.refuse_public(url, lambda u: 200 if u.endswith("/o/public-repo") else 404)


def test_insteadof_rewrite_is_resolved_and_checked(env, monkeypatch):
    monkeypatch.setattr(remote_check, "_local_config",
                        _fake_config({("git", "ls-remote"): "https://github.com/o/public-repo.git\n"}))
    with pytest.raises(remote_check.PublicRemoteError, match="PUBLICZNE"):
        remote_check.refuse_public("gh:o/public-repo", lambda u: 200)


def test_real_other_ssh_host_and_windows_path_stay_unchecked(env, monkeypatch):
    monkeypatch.setattr(remote_check, "_local_config", _fake_config({("ssh", "-G"): "hostname git.example.org\n"}))
    calls = []
    remote_check.refuse_public("git@git.example.org:o/r.git", lambda u: calls.append(u) or 200)
    monkeypatch.setattr(remote_check.sys, "platform", "win32")  # a drive path is local only where git says so
    assert remote_check._ssh_host_and_path("C:\\data\\repo.git") == ("", "")
    assert calls == []


@pytest.mark.parametrize("url", ["https://github.com/o/r?x=1", "https://github.com/o/r%2f..",
                                 "https://github.com/o/r/x"])
def test_odd_github_paths_are_not_sent_to_the_api(url):
    assert remote_check.github_repo(url) == ""


@pytest.mark.parametrize("fetch", [lambda url: 403, lambda url: 429, lambda url: 502])
def test_github_remote_that_cannot_be_checked_is_refused_for_now(env, fetch):
    with pytest.raises(remote_check.PublicRemoteError, match="nie da się teraz sprawdzić"):
        remote_check.refuse_public("https://github.com/o/r", fetch)


def test_network_error_on_a_github_remote_is_refused_not_passed(env):
    def boom(url):
        raise OSError("offline")

    with pytest.raises(remote_check.PublicRemoteError, match="dane czekają"):
        remote_check.refuse_public("https://github.com/o/r", boom)


def test_github_host_alias_is_refused_with_the_url_to_use(env):
    with pytest.raises(remote_check.PublicRemoteError, match="git@github.com:<owner>/<repo>.git"):
        remote_check.refuse_public("github-work:o/r.git", lambda url: 404)


def test_other_hosts_cannot_be_checked_and_pass(env):
    calls = []
    remote_check.refuse_public("https://gitlab.com/o/r.git", lambda url: calls.append(url) or 200)
    remote_check.refuse_public("/srv/git/data.git", lambda url: calls.append(url) or 200)
    assert calls == []


def test_refuse_public_names_the_repo_and_the_fix(env):
    with pytest.raises(remote_check.PublicRemoteError, match="o/pub.*PUBLICZNE.*PRYWATNE"):
        remote_check.refuse_public("https://github.com/o/pub", lambda url: 200)


def test_setup_refuses_a_public_data_remote_before_writing_anything(env, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(remote_check, "_http_status", lambda url: 200)
    before = (tmp_path / "config" / "machine.json").read_text(encoding="utf-8")
    rc = main(["setup", "--person", "kamil", "--scan-root", str(tmp_path / "none"), "--no-shortcut",
               "--no-schedule", "--remote", "https://github.com/kamiljan11/worktime-open.git"])
    assert rc == 2
    assert "PUBLICZNE" in capsys.readouterr().err
    assert (tmp_path / "config" / "machine.json").read_text(encoding="utf-8") == before


def test_sync_refuses_to_push_hours_to_a_public_repo(env, bare, monkeypatch):
    monkeypatch.setattr(remote_check, "github_repo", lambda url: "o/pub")  # the local bare repo poses as public
    monkeypatch.setattr(remote_check, "_http_status", lambda url: 200)
    with pytest.raises(sync.SyncError, match="PUBLICZNE"):
        tick()
    assert "data" not in g(bare, "branch", "--list", "data")


# ---------------------------------------------------------------- code updates from an upstream


@pytest.fixture
def upstream_repo(env, tmp_path):
    """A stranger's checkout of the public upstream: stable is one commit ahead, data goes elsewhere."""
    origin = tmp_path / "upstream.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    work = tmp_path / "maint"
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True, capture_output=True)
    for k, v in (("user.name", "M"), ("user.email", "m@x.invalid")):
        g(work, "config", k, v)
    (work / "a.txt").write_text("1")
    g(work, "add", "-A")
    g(work, "commit", "-qm", "one")
    g(work, "push", "-q", "origin", "HEAD:main", "HEAD:stable")
    client = tmp_path / "stranger"
    subprocess.run(["git", "clone", "-q", "-b", "main", str(origin), str(client)], check=True)
    (work / "a.txt").write_text("2")
    g(work, "commit", "-qam", "two")
    g(work, "push", "-q", "origin", "HEAD:main", "HEAD:stable")
    (cfg.data_dir()).mkdir(parents=True, exist_ok=True)
    (cfg.data_dir() / "ledger.jsonl").write_text("{}\n")
    return client


def _ok(repo):
    return True, ""


def test_upstream_code_is_not_auto_applied_by_default(env, upstream_repo):
    env.machine(sync={"remote": "https://github.com/stranger/own-data.git", "branch": "data", "enabled": False})
    head = g(upstream_repo, "rev-parse", "HEAD")
    r = autoupdate.run(cfg.load_machine(), repo=upstream_repo, now=time.time(), smoke=_ok)
    assert r.status == "disabled" and "upstream" in r.detail and "auto_update" in r.detail  # doctor: ok, not warn
    assert g(upstream_repo, "rev-parse", "HEAD") == head


def test_upstream_code_is_applied_after_explicit_opt_in(env, upstream_repo):
    env.machine(auto_update=True)  # solo person, no data remote at all
    r = autoupdate.run(cfg.load_machine(), repo=upstream_repo, now=time.time(), smoke=_ok)
    assert r.status == "updated", r


def test_explicit_auto_update_true_survives_a_round_trip(env):
    env.machine(auto_update=True)
    m = cfg.load_machine()
    assert m.auto_update and m.auto_update_upstream
    assert cfg.machine_to_dict(m)["auto_update"] is True


def test_setup_auto_update_flag_writes_the_opt_in(env, tmp_path):
    rc = main(["setup", "--person", "kamil", "--scan-root", str(tmp_path / "none"), "--no-shortcut",
               "--no-schedule", "--auto-update"])
    assert rc == 0
    assert cfg.load_machine().auto_update_upstream


def test_solo_opt_in_runs_update_without_a_data_remote(env, monkeypatch):
    calls = []
    monkeypatch.setattr(sync, "_auto_update", lambda machine, now: calls.append(now))
    env.machine(auto_update=True)
    tick()
    assert calls, "explicit auto_update: true must update even with sync off"
    calls.clear()
    env.machine()
    tick()
    assert not calls, "no remote and no opt-in: no network, no update"


# ---------------------------------------------------------------- scheduler per OS


@pytest.mark.skipif(sys.platform == "win32", reason="launchd plists hold macOS paths")
def test_launchd_plists_have_the_same_schedule_as_systemd():
    plists = {n: plistlib.loads(b) for n, b in setup.launchd_plists(Path("/r e p"), "/usr/bin/python3").items()}
    assert set(plists) == {f"local.worktime.{n}.plist" for n in ("sync", "report", "net")}
    s = plists["local.worktime.sync.plist"]
    assert s["ProgramArguments"] == ["/usr/bin/python3", "-m", "worktime", "sync"] and s["StartInterval"] == 900
    assert s["WorkingDirectory"] == "/r e p" and s["EnvironmentVariables"] == {"PYTHONPATH": "/r e p"}
    assert plists["local.worktime.report.plist"]["StartCalendarInterval"] == {"Hour": 23, "Minute": 50}
    assert plists["local.worktime.net.plist"]["StartInterval"] == 300


@pytest.mark.skipif(sys.platform == "win32", reason="launchd plists hold macOS paths")
def test_launchd_load_quotes_the_path():
    cmd = setup.launchd_load_cmd(Path("/Users/o'neil/Library/LaunchAgents/local.worktime.sync.plist"))
    assert cmd[:2] == ["sh", "-c"]
    assert "bootout \"gui/$(id -u)/local.worktime.sync\"" in cmd[2]
    assert "'/Users/o'\"'\"'neil/Library/LaunchAgents/local.worktime.sync.plist'" in cmd[2]


def test_macos_plan_uses_launchd_and_no_desktop_file(env, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    steps = setup.plan(no_shortcut=False, no_schedule=False)
    descs = [d for d, *_ in steps]
    assert not any("desktop" in d or "systemd" in d for d in descs)
    assert sum(d.startswith("launchd ") for d in descs) == 3
    assert sum(d.startswith("launchctl bootstrap") for d in descs) == 3


def test_missing_systemd_is_an_error_not_a_skip(monkeypatch):
    monkeypatch.setattr(setup.shutil, "which", lambda name: None)
    lines = setup.apply([("systemctl --user daemon-reload", ["systemctl", "--user", "daemon-reload"], None, None),
                         ("zaufany skrót (GNOME)", ["gio", "set", "x"], None, None)], dry=False)
    assert lines[0].startswith("[BŁĄD]") and "PORTING" in lines[0]
    assert lines[1].startswith("[pominięto]")  # optional tools stay optional


def test_unknown_person_error_says_how_to_add_yourself(env, tmp_path, capsys):
    assert main(["setup", "--person", "ola", "--scan-root", str(tmp_path / "none"), "--dry-run"]) != 0
    assert "examples/team.json" in capsys.readouterr().err


# ---------------------------------------------------------------- own config outside the code checkout


def test_own_config_dir_wins_over_the_repo_files(env, tmp_path, monkeypatch):
    import json

    monkeypatch.delenv("WORKTIME_PROJECTS")
    own = cfg.config_dir()
    (own / "projects").mkdir(parents=True)
    (own / "team.json").write_text(json.dumps({"schema_version": 1, "persons": {"ola": {"name": "Ola"}}}),
                                   encoding="utf-8")
    proj = json.loads((Path(cfg.REPO_ROOT) / "examples" / "projects" / "acme.json").read_text(encoding="utf-8"))
    proj["members"] = ["ola"]
    (own / "projects" / "acme.json").write_text(json.dumps(proj), encoding="utf-8")
    assert cfg.projects_dir() == own / "projects" and cfg.team_path() == own / "team.json"
    assert set(cfg.load_team().persons) == {"ola"}
    assert set(cfg.load_projects(shared=False)) == {"acme"}


def test_without_own_config_the_repo_files_are_used(env, monkeypatch):
    monkeypatch.delenv("WORKTIME_PROJECTS")
    assert cfg.projects_dir() == cfg.REPO_ROOT / "projects"
    assert cfg.team_path() == cfg.REPO_ROOT / "team.json"


def test_examples_are_valid_config():
    import json

    team = cfg.load_team(cfg.REPO_ROOT / "examples" / "team.json")
    assert team.persons
    for f in (cfg.REPO_ROOT / "examples" / "projects").glob("*.json"):
        p = cfg.project_from_dict(json.loads(f.read_text(encoding="utf-8")), f.name)
        assert p.key == f.stem and set(p.members) <= set(team.persons)


# ---------------------------------------------------------------- sources per OS


@pytest.mark.parametrize("folder", ["Google/Chrome", "Microsoft Edge", "Chromium", "BraveSoftware/Brave-Browser"])
def test_macos_browser_history_uses_macos_folder_names(tmp_path, monkeypatch, folder):
    from worktime import activity_sources

    monkeypatch.setattr(sys, "platform", "darwin")
    prof = tmp_path / "Library" / "Application Support" / folder / "Default"
    prof.mkdir(parents=True)
    (prof / "History").write_bytes(b"")
    assert activity_sources.default_history_files(tmp_path) == [prof / "History"]


def test_session_metadata_folder_per_os(env, monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    for plat, part in (("darwin", "Library/Application Support/Claude"), ("linux", ".config/Claude"),
                       ("win32", "Roaming/Claude")):
        monkeypatch.setattr(sys, "platform", plat)
        assert cfg.default_session_meta_roots()[0].as_posix().endswith(part + "/claude-code-sessions"), plat


def test_own_projects_without_own_team_keep_the_repo_team(env, monkeypatch):
    monkeypatch.delenv("WORKTIME_PROJECTS")
    (cfg.config_dir() / "projects").mkdir(parents=True)
    assert cfg.projects_dir() == cfg.REPO_ROOT / "projects"  # an empty own folder hides nothing
    (cfg.config_dir() / "projects" / "acme.json").write_text("{}", encoding="utf-8")
    assert cfg.projects_dir() == cfg.config_dir() / "projects"
    assert cfg.team_path() == cfg.REPO_ROOT / "team.json"


# ---------------------------------------------------------------- review run 3: override, option-like URLs, push URL


def test_override_lets_only_an_unverifiable_remote_through(env, monkeypatch):
    monkeypatch.setenv(remote_check.OVERRIDE_ENV, "1")
    warning = remote_check.refuse_public("https://github.com/o/r", lambda url: 503)
    assert "nie sprawdzono" in warning
    with pytest.raises(remote_check.PublicRemoteError, match="PUBLICZNE"):
        remote_check.refuse_public("https://github.com/o/pub", lambda url: 200)
    assert remote_check.refuse_public("https://github.com/o/priv", lambda url: 404) == ""


def test_without_override_the_refusal_names_the_escape_hatch(env):
    with pytest.raises(remote_check.PublicRemoteError, match=remote_check.OVERRIDE_ENV):
        remote_check.refuse_public("https://github.com/o/r", lambda url: 503)


@pytest.mark.parametrize("url", ["-oProxyCommand=id:o/r", " -o:o/r"])
def test_option_like_remote_is_refused_and_never_passed_to_git_or_ssh(env, monkeypatch, url):
    seen = []
    monkeypatch.setattr(remote_check, "_local_config", lambda cmd: seen.append(cmd) or "")
    with pytest.raises(remote_check.PublicRemoteError, match="nie może zaczynać się od"):
        remote_check.refuse_public(url, lambda u: 404)
    assert seen == []


def test_sync_checks_the_push_url_git_really_uses(env, bare, monkeypatch):
    tick()  # first push to the private local repo creates the clone
    clone = sync.ensure_clone(cfg.load_machine().sync)
    g(clone, "config", "remote.origin.pushurl", "https://github.com/o/pub.git")
    monkeypatch.setattr(remote_check, "_http_status", lambda url: 200 if url.endswith("/o/pub") else 404)
    with pytest.raises(sync.SyncError, match="push idzie pod https://github.com/o/pub.git.*PUBLICZNE"):
        tick()


def test_update_is_skipped_when_the_code_checkout_has_no_origin(env, upstream_repo):
    env.machine(auto_update=True)
    g(upstream_repo, "remote", "remove", "origin")
    r = autoupdate.run(cfg.load_machine(), repo=upstream_repo, now=time.time(), smoke=_ok)
    assert r.status == "skipped" and "origin" in r.detail


# ---------------------------------------------------------------- review run 4


@pytest.mark.parametrize("url", ["https://github.com/o/pub.git/", "git@github.com:o/pub.git/",
                                 "https://github.com/o/pub/", "ssh://git@github.com/o/pub.git//"])
def test_trailing_slash_forms_ask_about_the_real_repo(env, url):
    asked = []
    with pytest.raises(remote_check.PublicRemoteError, match="PUBLICZNE"):
        remote_check.refuse_public(url, lambda u: asked.append(u) or (200 if u.endswith("/repos/o/pub") else 404))
    assert asked == ["https://api.github.com/repos/o/pub"]


def test_a_repo_name_still_ending_in_git_is_never_sent_to_the_api():
    assert remote_check.github_repo("https://github.com/o/pub.git.git") == "o/pub"
    assert not remote_check.REPO_PATH.fullmatch("o/x.git")


def test_tokens_in_urls_never_reach_messages(env, monkeypatch):
    token_url = "https://x:" + "secret" + "123@github.com/o/r.git"
    with pytest.raises(remote_check.PublicRemoteError) as exc:
        remote_check.refuse_public(token_url, lambda u: 503)
    assert "secret123" not in str(exc.value)
    monkeypatch.setenv(remote_check.OVERRIDE_ENV, "1")
    assert "secret123" not in remote_check.refuse_public(token_url, lambda u: 503)
    assert remote_check.redact("https://user:tok@host/o/r") == "https://***@host/o/r"
    assert remote_check.redact("git@github.com:o/r.git") == "git@github.com:o/r.git"


def test_option_like_ssh_url_host_is_never_passed_to_ssh(env, monkeypatch):
    seen = []
    monkeypatch.setattr(remote_check, "_local_config", lambda cmd: seen.append(cmd) or "")
    remote_check.effective_url("ssh://-oProxyCommand=id/o/r")
    assert not any(c[0] == "ssh" for c in seen)


def test_alias_to_github_fqdn_with_root_dot_is_checked(env, monkeypatch):
    monkeypatch.setattr(remote_check, "_local_config", _fake_config({("ssh", "-G"): "hostname github.com.\n"}))
    with pytest.raises(remote_check.PublicRemoteError, match="PUBLICZNE"):
        remote_check.refuse_public("work:o/pub.git", lambda u: 200)


@pytest.mark.parametrize("url", ["git+ssh://git@work/o/pub.git", "ssh+git://work/o/pub.git", "[git@work]:o/pub.git",
                                 "[work]:o/pub.git", "[work:22]:o/pub.git", "ssh://[work]/o/pub.git",
                                 "ssh://git@[work]:22/o/pub.git", "git@[work]:o/pub.git"])
def test_every_ssh_form_git_accepts_resolves_the_alias(env, monkeypatch, url):
    monkeypatch.setattr(remote_check, "_local_config", _fake_config({("ssh", "-G"): "hostname github.com\n"}))
    with pytest.raises(remote_check.PublicRemoteError, match="o/pub jest PUBLICZNE"):
        remote_check.refuse_public(url, lambda u: 200 if u.endswith("/o/pub") else 404)


@pytest.mark.parametrize("url", ["ext::ssh -x work %S o/r", "persistent-https::github.com/o/r", "svn://x/o/r"])
def test_url_forms_we_cannot_read_are_refused(env, url):
    calls = []
    with pytest.raises(remote_check.PublicRemoteError, match="nie rozpoznaję"):
        remote_check.refuse_public(url, lambda u: calls.append(u) or 404)
    assert calls == []


def test_wiki_remote_is_checked_as_its_repo(env):
    with pytest.raises(remote_check.PublicRemoteError, match="o/pub jest PUBLICZNE"):
        remote_check.refuse_public("https://github.com/o/pub.wiki.git", lambda u: 200 if u.endswith("/o/pub") else 404)


def test_all_digit_owner_is_an_owner_not_a_port():
    assert remote_check.github_repo("https://github.com/12345/repo") == "12345/repo"
    assert remote_check.github_repo("git@github.com:12345/repo.git") == "12345/repo"
    assert remote_check.github_repo("https://github.com:443/o/r.git") == "o/r"
    assert remote_check.github_repo("ssh://git@github.com:22/12345/repo") == "12345/repo"


def test_local_folder_named_github_is_not_a_github_remote(env):
    assert remote_check.visibility("/home/u/github/data.git", lambda u: 200) == remote_check.NOT_GITHUB
    assert remote_check.visibility("file:///home/u/github/data.git", lambda u: 200) == remote_check.NOT_GITHUB


@pytest.mark.parametrize("url", ["git@140.82.121.4:o/hours.git", "ssh://git@[2606:50c0:8000::153]/o/hours"])
def test_ssh_remote_by_ip_address_is_refused(env, url):
    with pytest.raises(remote_check.PublicRemoteError, match="adres IP"):
        remote_check.refuse_public(url, lambda u: 404)


def test_ssh_remote_ssh_cannot_resolve_is_refused(env, monkeypatch):
    monkeypatch.setattr(remote_check, "_local_config", lambda cmd: "")
    with pytest.raises(remote_check.PublicRemoteError, match="nie rozpoznaję"):
        remote_check.refuse_public("git@work:o/hours.git", lambda u: 404)


def test_custom_ssh_command_is_used_to_resolve_the_alias(env, monkeypatch):
    seen = []

    def fake(cmd):
        seen.append(cmd)
        return "hostname github.com\n" if cmd[:3] == ["ssh", "-F", "/x/cfg"] and cmd[-2] == "-G" else ""

    monkeypatch.setattr(remote_check, "_local_config", fake)
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -F /x/cfg")
    with pytest.raises(remote_check.PublicRemoteError, match="o/pub jest PUBLICZNE"):
        remote_check.refuse_public("git@work:o/pub.git", lambda u: 200 if u.endswith("/o/pub") else 404)


def test_other_ssh_host_that_resolves_to_a_name_still_passes(env):
    calls = []
    remote_check.refuse_public("git@git.example.org:o/r.git", lambda u: calls.append(u) or 200)
    assert calls == []


@pytest.mark.parametrize("url", ["https://%67ithub.com/o/pub", "https://github.com/o/%70ub.git"])
def test_percent_encoded_github_url_is_decoded_and_checked(env, url):
    with pytest.raises(remote_check.PublicRemoteError, match="o/pub jest PUBLICZNE"):
        remote_check.refuse_public(url, lambda u: 200 if u.endswith("/o/pub") else 404)


def test_ssh_alias_of_another_github_host_is_refused(env, monkeypatch):
    monkeypatch.setattr(remote_check, "_local_config",
                        lambda cmd: "hostname gist.github.com\n" if cmd[-2:-1] == ["-G"] else "")
    with pytest.raises(remote_check.PublicRemoteError, match="nie rozpoznaję"):
        remote_check.refuse_public("gistal:abcdef.git", lambda u: 404)


@pytest.mark.parametrize("url", ["https://140.82.112.3/o/r.git", "http://140.82.112.3/o/r",
                                 "https://[2606:50c0:8000::153]/o/r", "git://140.82.112.3/o/r"])
def test_web_remote_by_ip_address_is_refused(env, url):
    with pytest.raises(remote_check.PublicRemoteError, match="nie rozpoznaję"):
        remote_check.refuse_public(url, lambda u: 404)


@pytest.mark.parametrize("url", ["https://2357393061/o/r", "https://0x8c52f6a5/o/r", "https://0214.0122.0366.0245/o/r"])
def test_integer_hex_and_octal_ip_hosts_are_refused(env, url):
    with pytest.raises(remote_check.PublicRemoteError, match="nie rozpoznaję"):
        remote_check.refuse_public(url, lambda u: 404)


def test_doctor_warns_when_own_projects_hide_the_repos(env, monkeypatch, tmp_path):
    from worktime import doctor

    monkeypatch.delenv("WORKTIME_PROJECTS")
    repo = tmp_path / "code-src"
    (repo / "projects").mkdir(parents=True)
    (repo / "projects" / "old.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(cfg, "REPO_ROOT", repo)
    assert cfg.hidden_repo_projects() == []
    (cfg.config_dir() / "projects").mkdir(parents=True)
    (cfg.config_dir() / "projects" / "new.json").write_text("{}", encoding="utf-8")
    assert cfg.hidden_repo_projects() == ["old"]
    c = doctor.check_hidden_projects(cfg.hidden_repo_projects())
    assert c is not None and c["status"] == "warn" and "old" in c["detail"]
    (cfg.config_dir() / "projects" / "old.json").write_text("{}", encoding="utf-8")  # copied, as doctor advises
    assert cfg.hidden_repo_projects() == []


def test_explicit_projects_env_is_not_reported_as_hiding(env):
    assert cfg.hidden_repo_projects() == []


def test_fullwidth_github_host_is_folded_and_checked(env):
    with pytest.raises(remote_check.PublicRemoteError, match="o/pub jest PUBLICZNE"):
        remote_check.refuse_public("https://\uff47\uff49\uff54\uff48\uff55\uff42.com/o/pub",
                                   lambda u: 200 if u.endswith("/o/pub") else 404)


def test_other_non_ascii_host_is_refused(env):
    with pytest.raises(remote_check.PublicRemoteError, match="nie rozpoznaję"):
        remote_check.refuse_public("https://gith\u00fcb.com/o/r", lambda u: 404)


@pytest.mark.parametrize("extra", ["proxycommand ssh -W github.com:22 jump.example.org\n", "proxyjump github.com\n"])
def test_ssh_alias_through_a_proxy_is_refused(env, monkeypatch, extra):
    monkeypatch.setattr(remote_check, "_local_config",
                        lambda cmd: "hostname example.org\n" + extra if cmd[-2:-1] == ["-G"] else "")
    with pytest.raises(remote_check.PublicRemoteError, match="nie rozpoznaję"):
        remote_check.refuse_public("work:o/r.git", lambda u: 404)


@pytest.mark.parametrize("url", ["g:o/pub", "git@g:o/pub"])
def test_single_letter_ssh_alias_is_resolved_outside_windows(env, monkeypatch, url):
    monkeypatch.setattr(remote_check.sys, "platform", "linux")
    monkeypatch.setattr(remote_check, "_local_config",
                        lambda cmd: "hostname github.com\n" if cmd[-2:-1] == ["-G"] else "")
    with pytest.raises(remote_check.PublicRemoteError, match="o/pub jest PUBLICZNE"):
        remote_check.refuse_public(url, lambda u: 200 if u.endswith("/o/pub") else 404)


def test_drive_path_is_local_only_on_windows(monkeypatch):
    monkeypatch.setattr(remote_check.sys, "platform", "win32")
    assert remote_check.transport("C:\\data\\repo.git")[0] == "local"
    assert remote_check.transport("git@g:o/r")[0] == "ssh"
    monkeypatch.setattr(remote_check.sys, "platform", "linux")
    assert remote_check.transport("g:o/r")[0] == "ssh"


def test_github_in_a_gitlab_path_is_not_github(env):
    calls = []
    remote_check.refuse_public("git@gitlab.com:team/github-mirror.git", lambda u: calls.append(u) or 200)
    assert calls == []


_REAL_LOCAL_CONFIG = remote_check._local_config  # captured before conftest swaps it for a fake


def test_config_of_the_current_folder_does_not_rewrite_the_url(env, tmp_path, monkeypatch):
    other = tmp_path / "other-repo"
    other.mkdir()
    subprocess.run(["git", "-c", "core.hooksPath=", "init", "-q", str(other)], check=True)
    subprocess.run(["git", "-C", str(other), "config", "url.https://gitlab.com/.insteadOf", "https://github.com/"],
                   check=True)
    monkeypatch.chdir(other)
    out = _REAL_LOCAL_CONFIG(["git", "ls-remote", "--get-url", "https://github.com/o/r"])
    assert out in ("https://github.com/o/r\n", None)  # None = no git: effective_url refuses (fail closed)
    clone = cfg.data_dir() / "data-repo"
    subprocess.run(["git", "-c", "core.hooksPath=", "init", "-q", str(clone)], check=True)
    assert remote_check._config_cwd() == str(clone)


_REAL_HTTP_STATUS = remote_check._http_status  # captured before conftest swaps it for a no-network fake


def test_http_lookup_refuses_anything_but_the_github_api():
    for url in ("file:///etc/passwd", "https://example.org/repos/o/r", "https://api.github.com.evil.org/repos/o/r"):
        with pytest.raises(ValueError):
            _REAL_HTTP_STATUS(url)


def _sync_cfg(cmd, cwd=""):
    return cfg.SyncConfig(remote="git@gitlab.com:o/data.git", branch="data", push_command=tuple(cmd), push_cwd=cwd)


@pytest.mark.parametrize("cmd", [
    ["git", "-C", "{repo}", "push", "https://github.com/o/pub.git", "HEAD"],
    ["git", "-C", "{repo}", "push", "-q", "--atomic", "github.com:o/pub", "HEAD"],
])
def test_push_command_to_a_public_github_repo_is_refused(env, monkeypatch, cmd):
    monkeypatch.setattr(remote_check, "_http_status", lambda url: 200 if url.endswith("/o/pub") else 404)
    with pytest.raises(sync.SyncError, match="PUBLICZNE"):
        sync.check_push_command(_sync_cfg(cmd))


def test_push_command_with_remote_placeholder_or_private_target_passes(env, monkeypatch):
    monkeypatch.setattr(remote_check, "_http_status", lambda url: 404)
    assert sync.check_push_command(_sync_cfg(["git", "-C", "{repo}", "push", "{remote}", "HEAD:{branch}"])) == []
    assert sync.check_push_command(_sync_cfg(["git", "-C", "{repo}", "push", "-q", "-u", "{remote}"])) == []
    assert not any(sync.check_push_command(_sync_cfg(["git", "-C", "{repo}", "push", "https://github.com/o/priv"])))
    assert sync.check_push_command(_sync_cfg([])) == []


@pytest.mark.parametrize("cmd,cwd", [
    (["/usr/local/bin/my-push", "{repo}"], ""),
    (["sh", "-c", "git push {remote} HEAD:data && git push -u upstream HEAD:data"], ""),
    (["git", "push", "{remote}", "HEAD"], ""),  # no -C {repo}: config of an unknown folder
    (["git", "-C", "{repo}", "push", "{remote}", "HEAD"], "/srv/other"),  # push_cwd
    (["git", "-c", "url.https://github.com/pub/r.insteadOf={remote}", "-C", "{repo}", "push", "{remote}"], ""),
    (["git", "-C", "{repo}", "-c", "include.path=/tmp/x.cfg", "push", "{remote}"], ""),
    (["git", "-C", "{repo}", "-c", "core.sshCommand=ssh -o HostName=github.com", "push", "git@example.org:o/r"], ""),
    (["git", "--config-env=core.sshCommand=EVIL", "-C", "{repo}", "push", "{remote}"], ""),
    (["git", "-C", "{repo}", "push", "-o", "https://gitlab.com/a/b.git", "https://github.com/o/pub.git"], ""),
    (["git", "-C", "{repo}", "push", "--receive-pack", "x", "{remote}"], ""),
    (["git", "-C", "{repo}", "push", "--repo=https://gitlab.com/a/b.git", "https://github.com/o/pub.git"], ""),
    (["git", "-C", "{repo}", "push", "-q", "backup", "HEAD"], ""),
    (["git", "-C", "{repo}", "push", "$MIRROR"], ""),
    (["git", "-C", "{repo}", "push", "{remote}-public", "HEAD"], ""),
    (["git", "-C", "{repo}", "push", "{remote}/../public-repo", "HEAD"], ""),
    (["git", "-C", "{repo}", "fetch", "{remote}"], ""),
])
def test_unreadable_push_command_is_refused_unless_overridden(env, monkeypatch, cmd, cwd):
    monkeypatch.setattr(remote_check, "_http_status", lambda url: 404)
    with pytest.raises(sync.SyncError, match="nie da się sprawdzić") as exc:
        sync.check_push_command(_sync_cfg(cmd, cwd))
    assert "HostName=github.com" not in str(exc.value) and "EVIL" not in str(exc.value)  # option values not echoed
    monkeypatch.setenv("WORKTIME_UNVERIFIED_REMOTE_OK", "1")
    (w,) = sync.check_push_command(_sync_cfg(cmd, cwd))
    assert "nie sprawdzono" in w


def test_every_pushurl_of_the_data_clone_is_listed(tmp_path):
    d = tmp_path / "clone"
    subprocess.run(["git", "-c", "core.hooksPath=", "init", "-q", str(d)], check=True)
    for args in (["remote", "add", "origin", "git@gitlab.com:t/data.git"],
                 ["remote", "set-url", "--add", "--push", "origin", "git@gitlab.com:t/data.git"],
                 ["remote", "set-url", "--add", "--push", "origin", "https://github.com/o/pub.git"]):
        subprocess.run(["git", "-C", str(d), *args], check=True)
    urls = sync.push_urls(d, cfg.SyncConfig(remote="git@gitlab.com:t/data.git"))
    assert urls == ["git@gitlab.com:t/data.git", "https://github.com/o/pub.git"]


@pytest.mark.parametrize("url", ["https://user:p%2Fw@github.com/o/pub.git", "https://x:a%2fb@github.com/o/pub",
                                 "https://github.com%2Fo%2Fpub@evil.org/x", "https://gith%75b.com%3A443/o/pub"])
def test_percent_escape_that_changes_the_url_structure_is_refused(env, url):
    # never "not GitHub": either the real GitHub target is checked (public -> refused) or the form is unknown
    assert remote_check.visibility(url, lambda u: 200) in (remote_check.PUBLIC, remote_check.UNKNOWN)
    with pytest.raises(remote_check.PublicRemoteError):
        remote_check.refuse_public(url, lambda u: 200)


def test_percent_escaped_letters_are_still_decoded(env):
    with pytest.raises(remote_check.PublicRemoteError, match="o/pub jest PUBLICZNE"):
        remote_check.refuse_public("https://%67ithub.com/o/%70ub", lambda u: 200 if u.endswith("/o/pub") else 404)


@pytest.mark.parametrize("a,b,own", [
    ("https://github.com:443/o/r.git", "git@github.com:o/r.git", True),
    ("https://acme/wt", "https://github.com/acme/wt.git", False),
    ("http://git.example.com/team/wt", "https://git.example.com/team/wt", False),
    ("https://git.example.com/team/wt.git", "https://git.example.com/team/wt", True),
])
def test_same_repo_needs_same_host_and_no_plain_http(a, b, own):
    assert autoupdate.same_repo(a, b) is own


@pytest.mark.parametrize("a", ["ftp://h.example/t/r", "git://h.example/t/r", "http://h.example/t/r"])
def test_team_token_only_over_https_or_ssh(a):
    assert autoupdate.same_repo(a, "https://h.example/t/r") is False


def _clone_with_push_rewrite(monkeypatch):
    monkeypatch.setattr(remote_check, "_local_config", _REAL_LOCAL_CONFIG)
    clone = cfg.data_dir() / "data-repo"
    subprocess.run(["git", "-c", "core.hooksPath=", "init", "-q", str(clone)], check=True)
    for base, prefix in (("https://github.com/o/pub", "https://gitlab.example/x/r"),
                         ("https://github.com/o/other", "https://gitlab.example/")):
        subprocess.run(["git", "-C", str(clone), "config", "--add", f"url.{base}.pushInsteadOf", prefix], check=True)


def test_push_insteadof_to_a_public_repo_is_refused(env, monkeypatch):
    _clone_with_push_rewrite(monkeypatch)
    assert remote_check._push_rewrite("https://gitlab.example/x/r.git") == "https://github.com/o/pub.git"  # longest

    def status(url):
        return 200 if url.endswith("/o/pub") else 404

    with pytest.raises(remote_check.PublicRemoteError, match="o/pub jest PUBLICZNE"):
        remote_check.refuse_public("https://gitlab.example/x/r.git", status)
    monkeypatch.setattr(remote_check, "_http_status", status)
    cmd = ["git", "-C", "{repo}", "push", "https://gitlab.example/x/r.git", "HEAD"]
    with pytest.raises(sync.SyncError, match="PUBLICZNE"):
        sync.check_push_command(_sync_cfg(cmd))


def test_url_git_already_resolved_is_not_rewritten_again(env, monkeypatch):
    _clone_with_push_rewrite(monkeypatch)
    url = "https://gitlab.example/x/r.git"
    assert remote_check.effective_url(url, push=True, resolved=True) == url
    assert remote_check.visibility(url, lambda u: 200, resolved=True) == remote_check.NOT_GITHUB


def test_unreadable_git_config_fails_closed(env, monkeypatch):
    monkeypatch.setattr(remote_check, "_local_config", lambda cmd: None)  # git missing / timed out / failed
    assert remote_check.visibility("https://gitlab.example/x/r.git", lambda u: 404) == remote_check.UNKNOWN
    with pytest.raises(remote_check.PublicRemoteError):
        remote_check.refuse_public("git@gitlab.example:x/r.git", lambda u: 404)


def test_remote_path_placeholder_is_not_taken_as_checked(env, monkeypatch):
    monkeypatch.setattr(remote_check, "_http_status", lambda url: 404)
    with pytest.raises(sync.SyncError, match="nie da się sprawdzić"):
        sync.check_push_command(_sync_cfg(["git", "-C", "{repo}", "push", "{remote_path}", "HEAD"]))


def test_unreadable_push_urls_are_refused(tmp_path):
    d = tmp_path / "clone"
    subprocess.run(["git", "-c", "core.hooksPath=", "init", "-q", str(d)], check=True)  # no origin
    with pytest.raises(sync.SyncError, match="adresów push"):
        sync.push_urls(d, cfg.SyncConfig(remote="git@gitlab.com:t/data.git"))


@pytest.mark.parametrize("url,login", [
    ("git@work:o/r.git", ("git@work", "")),
    ("work:o/r", ("work", "")),
    ("ssh://git@work:2222/o/r", ("git@work", "2222")),
    ("ssh://[git@work:22]/o/r", ("git@work", "22")),
    ("[work:2200]:o/r", ("work", "2200")),
    ("ssh://-oProxyCommand=x@work/o/r", None),
    ("ssh://git@work:x/o/r", None),
])
def test_ssh_login_is_what_git_hands_to_ssh(url, login):
    assert remote_check._ssh_login(url) == login


def test_ssh_alias_matched_on_user_is_resolved_with_the_user(env, monkeypatch):
    seen = []

    def fake(cmd):
        seen.append(cmd)
        if "-G" not in cmd:
            return ""  # git config / ls-remote: nothing set
        return "hostname github.com\n" if cmd[-1] == "git@work" else "hostname work\n"

    monkeypatch.setattr(remote_check, "_local_config", fake)
    assert remote_check.visibility("git@work:o/pub.git", lambda u: 200) == remote_check.PUBLIC
    assert any(c[-1] == "git@work" for c in seen if "-G" in c)
    remote_check.visibility("ssh://git@work:2222/o/pub", lambda u: 200)
    assert any(c[-3:] == ["-p", "2222", "git@work"] for c in seen if "-G" in c)
