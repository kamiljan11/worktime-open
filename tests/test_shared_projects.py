"""ADR-0009: companies shared through the data branch, the new-company proposal/preview, automatic code update."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.conftest import NOW, g, other_clone, tick
from worktime import autoupdate, project_suggest, shared_projects, ui
from worktime import config as cfg

NEW = {"key": "nowa", "client": "Nowa Firma", "label": "Nowa Firma", "start": "2026-11-22T00:00:00Z",
       "keywords": ["nowa"], "path_names": ["nowa-app"], "repos": [], "domains": ["nowa.pl"]}


def _push_shared(tmp_path: Path, b: Path, name: str, doc: dict, author: str = "Partner") -> None:
    c = other_clone(tmp_path, b, f"x{len(list(tmp_path.glob('clone-*')))}", author)
    (c / "projects").mkdir(exist_ok=True)
    (c / "projects" / name).write_text(json.dumps(doc), encoding="utf-8")
    g(c, "add", "-A")
    g(c, "commit", "-qm", "firma")
    g(c, "push", "-q", "origin", "data")
    tick()  # our clone fetches + resets to the new branch head


# ---------------------------------------------------------------- shared companies


def test_new_company_is_visible_at_once_and_pushed_on_next_tick(env, bare):
    shared_projects.queue(NEW, cfg.load_projects())
    assert "nowa" in cfg.load_projects()  # outbox: visible before any push
    res, _ = tick()
    assert res is not None and res.pushed
    doc = json.loads(g(bare, "show", "data:projects/nowa.json"))
    assert doc["client"] == "Nowa Firma" and "rules" not in doc and "prior_periods" not in doc
    assert not list(shared_projects.outbox_dir().glob("*.json"))  # cleared after the push
    assert "nowa" in cfg.load_projects()  # now read from the data clone
    assert "firmy: nowa" in g(bare, "log", "-1", "--format=%s", "data")


def test_company_from_the_other_person_arrives_with_sync(env, bare, tmp_path):
    tick()
    _push_shared(tmp_path, bare, "arka.json", NEW | {"key": "arka", "client": "Arka"})
    assert cfg.load_projects()["arka"].client == "Arka"


@pytest.mark.parametrize("bad, why", [
    (NEW | {"rules": {"day_max_s": 1}}, "niedozwolone"),          # rules stay in reviewed code
    (NEW | {"future_key": 1}, "niedozwolone"),                   # newer format: skipped, app keeps working
    (NEW | {"key": "inna"}, "file name"),
    (NEW | {"key": "summit", "client": "Podróbka"}, "w kodzie"),  # code wins
])
def test_bad_shared_file_is_skipped_never_fatal(env, bare, tmp_path, bad, why):
    tick()
    name = "summit.json" if bad["key"] == "summit" else "nowa.json"
    _push_shared(tmp_path, bare, name, bad)
    projects = cfg.load_projects()  # must not raise (2026-11-22 ConfigError took the whole GUI down)
    assert "nowa" not in projects and projects["summit"].client == "Summit"
    problems = shared_projects.load(cfg.load_projects(shared=False)).problems
    assert any(why in p for p in problems), problems


def test_shared_file_from_outside_the_team_is_ignored(env, bare, tmp_path):
    tick()
    _push_shared(tmp_path, bare, "nowa.json", NEW, author="Mallory")
    assert "nowa" not in cfg.load_projects()
    assert any("spoza zespołu" in p for p in shared_projects.load(cfg.load_projects(shared=False)).problems)


def test_first_writer_wins_on_a_key_collision(env, bare, tmp_path):
    tick()
    shared_projects.queue(NEW | {"client": "Moja"}, cfg.load_projects(shared=False))
    c = other_clone(tmp_path, bare, "partner", "Partner")
    (c / "projects").mkdir()
    (c / "projects" / "nowa.json").write_text(json.dumps(NEW | {"client": "Arka wersja"}), encoding="utf-8")
    g(c, "add", "-A")
    g(c, "commit", "-qm", "firma")
    g(c, "push", "-q", "origin", "data")
    tick()
    assert json.loads(g(bare, "show", "data:projects/nowa.json"))["client"] == "Arka wersja"
    assert (shared_projects.outbox_dir() / "nowa.json.conflict").is_file()  # ours kept, never dropped
    assert any("równolegle" in p for p in shared_projects.load(cfg.load_projects(shared=False)).problems)


def test_without_team_persons_data_companies_are_skipped(env, bare, tmp_path):
    tick()
    _push_shared(tmp_path, bare, "nowa.json", NEW)
    sh = shared_projects.load(cfg.load_projects(shared=False), team=cfg.Team(persons={}))
    assert "nowa" not in sh.projects and any("brak osób" in p for p in sh.problems)


def test_failing_git_log_fails_closed(env, bare, tmp_path, monkeypatch):
    tick()
    _push_shared(tmp_path, bare, "nowa.json", NEW)
    real = shared_projects.sync.git
    shared_projects._AUTHORS_CACHE.clear()

    def broken(repo, *args, **kw):
        if args[:1] == ("log",):
            return subprocess.CompletedProcess(args, 128, "", "fatal: bad object")
        return real(repo, *args, **kw)

    monkeypatch.setattr(shared_projects.sync, "git", broken)
    sh = shared_projects.load(cfg.load_projects(shared=False))
    assert "nowa" not in sh.projects and any("git log" in p for p in sh.problems)


def test_remote_company_counts_only_from_first_seen(env, bare, tmp_path):
    tick()
    _push_shared(tmp_path, bare, "arka.json", NEW | {"key": "arka", "start": "2020-01-01T00:00:00Z"})
    before = time.time()
    start = cfg.load_projects()["arka"].start
    assert start.timestamp() >= before - 2  # not 2020: a remote file cannot claim the past
    assert cfg.load_projects()["arka"].start == start  # stamp written once, stable afterwards


def test_lost_seen_state_keeps_the_local_arrival_time(env, bare, tmp_path):
    tick()
    _push_shared(tmp_path, bare, "arka.json", NEW | {"key": "arka", "start": "2020-01-01T00:00:00Z"})
    f = shared_projects.sync.clone_dir() / "projects" / "arka.json"
    os.utime(f, (1_700_000_000, 1_700_000_000))  # arrived on this machine in 2023
    shared_projects.seen_path().unlink(missing_ok=True)
    assert cfg.load_projects()["arka"].start.timestamp() == 1_700_000_000
    shared_projects.seen_path().write_text("{broken")
    assert cfg.load_projects()["arka"].start.timestamp() == 1_700_000_000


def test_own_company_keeps_the_typed_start_also_after_the_push(env, bare):
    tick()
    shared_projects.queue(NEW | {"start": "2026-11-01T00:00:00Z"}, cfg.load_projects())
    assert cfg.load_projects()["nowa"].start.isoformat().startswith("2026-11-01")
    res, _ = tick()
    assert res is not None and res.pushed and not list(shared_projects.outbox_dir().glob("*.json"))
    assert cfg.load_projects()["nowa"].start.isoformat().startswith("2026-11-01")  # read from the clone now


def test_outbox_copy_already_on_the_branch_is_dropped(env, bare):
    tick()
    shared_projects.queue(NEW, cfg.load_projects())
    tick()
    box = shared_projects.outbox_dir()
    (box / "nowa.json").write_bytes(
        (shared_projects.sync.clone_dir() / "projects" / "nowa.json").read_bytes())  # push ok, clear lost
    tick()
    assert not (box / "nowa.json").exists() and not list(box.glob("*.conflict"))


@pytest.mark.parametrize("value", ["false", 0, None])
def test_auto_update_must_be_a_json_bool(env, value):
    env.machine(auto_update=value)
    with pytest.raises(cfg.ConfigError, match="auto_update"):
        cfg.load_machine()


def test_mapping_overlap_with_another_company_is_refused(env, bare, tmp_path):
    seed = cfg.load_projects(shared=False)
    owner, other = next((k, p) for k, p in seed.items() if p.path_names)
    folder = other.path_names[0]
    with pytest.raises(cfg.ConfigError, match="dwa razy"):
        shared_projects.queue(NEW | {"path_names": [folder.upper()]}, seed)
    tick()
    _push_shared(tmp_path, bare, "nowa.json", NEW | {"path_names": [folder]})
    assert "nowa" not in cfg.load_projects()
    problems = shared_projects.load(cfg.load_projects(shared=False)).problems
    assert any(owner in p and "dwa razy" in p for p in problems), problems


def test_overlap_between_shared_companies_keeps_the_older_one(env, bare, tmp_path, monkeypatch):
    """File-name order must not decide: a newer company 'aaa' must not hide the older 'zzz' (its frozen hours)."""
    tick()
    dup = NEW | {"path_names": ["dup-app"], "domains": [], "keywords": []}
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-20T10:00:00Z")
    _push_shared(tmp_path, bare, "zzz.json", dup | {"key": "zzz", "client": "Starsza"})
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-21T10:00:00Z")
    _push_shared(tmp_path, bare, "aaa.json", dup | {"key": "aaa", "client": "Nowsza"})
    projects = cfg.load_projects()
    assert "zzz" in projects and "aaa" not in projects
    problems = shared_projects.load(cfg.load_projects(shared=False)).problems
    assert any("aaa.json" in p and "'zzz'" in p for p in problems), problems


@pytest.mark.parametrize("field, value, why", [
    ("path_names", ["src"], "ogólny"), ("path_names", ["Documents"], "ogólny"), ("path_names", ["ab"], "ogólny"),
    ("path_names", ["worktime"], "ogólny"), ("path_names", ["/home/partner/klienci/x"], "ścieżka"),
    ("path_names", ["C:\\Users\\Partner\\x"], "ścieżka"), ("domains", ["nowa"], "domain"),
    ("repos", ["/home/partner/repo"], "repo"),
])
def test_shared_company_evidence_must_be_specific(env, bare, tmp_path, field, value, why):
    with pytest.raises(cfg.ConfigError, match=why):
        shared_projects.queue(NEW | {field: value}, cfg.load_projects())
    tick()
    _push_shared(tmp_path, bare, "nowa.json", NEW | {field: value})  # written by hand on the other machine
    assert "nowa" not in cfg.load_projects()
    assert any("nowa.json" in p and why in p for p in shared_projects.load(cfg.load_projects(shared=False)).problems)


def test_hand_edited_outbox_file_is_not_pushed(env, bare):
    shared_projects.queue(NEW, cfg.load_projects())
    f = shared_projects.outbox_dir() / "nowa.json"
    f.write_text(json.dumps(NEW | {"path_names": ["src"]}), encoding="utf-8")
    tick()
    assert "projects/nowa.json" not in g(bare, "ls-tree", "-r", "--name-only", "data")
    assert f.exists()


def test_overlap_counts_local_project_paths_and_prior_periods(env, tmp_path):
    """A folder mapped here only by machine.json project_paths, or a code company's prior-period repo, is certain
    evidence for that company: a shared company reusing it would bill the same minute twice."""
    env.machine(project_paths={"summit": [str(tmp_path / "work" / "klient-lokalny")]})
    with pytest.raises(cfg.ConfigError, match="summit"):
        shared_projects.queue(NEW | {"path_names": ["klient-lokalny"]}, cfg.load_projects())
    with pytest.raises(cfg.ConfigError, match="summit"):
        shared_projects.queue(NEW | {"path_names": ["app-proto"]}, cfg.load_projects())  # summit prior period
    box = shared_projects.outbox_dir()
    box.mkdir(parents=True, exist_ok=True)
    (box / "nowa.json").write_text(json.dumps(NEW | {"path_names": ["klient-lokalny"]}), encoding="utf-8")
    assert "nowa" not in cfg.load_projects()  # read path (data branch and outbox share _scan) refuses it too


@pytest.mark.parametrize("repo", ["nas//srv/git/klient", "../klient/app", "./x/y", "a/../b/c"])
def test_shared_repo_must_not_be_a_path(env, repo):
    with pytest.raises(cfg.ConfigError, match="repo"):
        shared_projects.queue(NEW | {"repos": [repo]}, cfg.load_projects())


def test_queue_refuses_existing_key_and_extra_fields(env):
    with pytest.raises(cfg.ConfigError, match="już istnieje"):
        shared_projects.queue(NEW | {"key": "acme"}, cfg.load_projects())
    with pytest.raises(cfg.ConfigError, match="niedozwolone"):
        shared_projects.queue(NEW | {"rules": {}}, cfg.load_projects())


@pytest.mark.parametrize("name, key", [("Nowa Firma", "nowa-firma"), ("Łódź Sp. z o.o.", "lodz-sp-z-o-o"),
                                       ("3D Druk", "f-3d-druk"), ("  Żółć  ", "zolc")])
def test_slug(name, key):
    assert shared_projects.slug(name) == key and cfg.KEY_RE.match(key)


# ---------------------------------------------------------------- proposal + preview


def test_suggest_finds_repo_by_folder_or_remote_and_skips_taken(env, tmp_path):
    root = tmp_path / "src"
    for d, url in (("nowafirma-app", ""), ("shop", "git@github.com:NowaFirma/shop.git"), ("other", ""),
                   ("summit-orders", "")):
        (root / d / ".git").mkdir(parents=True)
        if url:
            (root / d / ".git" / "config").write_text(f'[remote "origin"]\n\turl = {url}\n', encoding="utf-8")
    out = project_suggest.suggest("Nowa Firma", cfg.load_projects(), roots=[root])
    c = out["candidate"]
    assert c["key"] == "nowa-firma" and c["client"] == "Nowa Firma"
    assert sorted(c["path_names"]) == ["nowafirma-app", "shop"]
    assert c["repos"] == ["github.com/nowafirma/shop"] and c["domains"] == []
    assert c["keywords"] == ["nowa-firma", "nowafirma"]  # "nowa", "firma" alone would match everything


def test_preview_counts_only_the_candidate_and_uses_its_own_cache(env):
    from worktime.assemble import DayRow

    seen = {}

    def fake_run(projects, now, freeze, cache_path):
        seen.update(keys=set(projects), freeze=freeze, cache=cache_path)

        class Snap:
            rows = [DayRow("kamil", "nowa", "billed", "2026-11-21", human_s=600, agent_s=60, probable_human_s=30,
                           reasons={"cwd": 2}),
                    DayRow("kamil", "summit", "billed", "2026-11-21", human_s=999)]
        return Snap()

    r = project_suggest.preview(NEW, cfg.load_projects(), now=NOW.timestamp(), run=fake_run)
    assert (r["certain_human_s"], r["certain_agent_s"], r["probable_human_s"]) == (600, 60, 30)
    assert r["reasons"] == {"cwd": 2} and seen["freeze"] is False and "nowa" in seen["keys"]
    assert seen["cache"].name == "preview-scan-cache.json"


def test_ui_add_and_validation(env):
    app = ui.App(snapshot_fn=lambda now: None, now_fn=lambda: NOW.timestamp())
    with pytest.raises(ui.ApiError):
        app.project_add({"candidate": NEW | {"keywords": "nowa"}})  # not a list
    with pytest.raises(ui.ApiError):
        app.project_add({"candidate": NEW | {"key": "Zły Klucz"}})
    r = app.project_add({"candidate": NEW | {"start": "2026-11-23"}})
    assert r["key"] == "nowa" and cfg.load_projects()["nowa"].start.isoformat().startswith("2026-11-23")
    with pytest.raises(ui.ApiError):
        app.project_add({"candidate": NEW})  # second time: exists


def test_ui_suggest_and_preview_validate_input(env, monkeypatch):
    app = ui.App(snapshot_fn=lambda now: None, now_fn=lambda: NOW.timestamp())
    with pytest.raises(ui.ApiError):
        app.project_suggest({"name": "  "})
    assert app.project_suggest({"name": "Nowa Firma"})["candidate"]["key"] == "nowa-firma"
    with pytest.raises(ui.ApiError):
        app.project_preview({"candidate": NEW | {"start": "jutro"}})
    with pytest.raises(ui.ApiError):
        app.project_preview({"candidate": NEW | {"key": "acme"}})  # existing key -> 400, not 500
    monkeypatch.setattr(project_suggest, "preview", lambda raw, existing, now: {"certain_s": 1})
    assert app.project_preview({"candidate": NEW})["certain_s"] == 1


def test_cli_archive_of_a_shared_company_is_refused(env):
    from worktime import cli

    shared_projects.queue(NEW, cfg.load_projects())
    assert cli.main(["project", "archive", "nowa"]) != 0


# ---------------------------------------------------------------- automatic code update


@pytest.fixture
def code_repo(env, tmp_path):
    """origin (bare) with main + stable, and a client checkout on main one commit behind stable."""
    origin = tmp_path / "code.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    work = tmp_path / "author"
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True, capture_output=True)
    for k, v in (("user.name", "A"), ("user.email", "a@x.invalid")):
        g(work, "config", k, v)
    (work / "a.txt").write_text("1")
    g(work, "add", "-A")
    g(work, "commit", "-qm", "one")
    g(work, "push", "-q", "origin", "HEAD:main", "HEAD:stable")
    client = tmp_path / "client"
    subprocess.run(["git", "clone", "-q", "-b", "main", str(origin), str(client)], check=True)
    for k, v in (("user.name", "C"), ("user.email", "c@x.invalid")):  # CI runners have no global identity
        g(client, "config", k, v)
    (work / "a.txt").write_text("2")
    g(work, "commit", "-qam", "two")
    g(work, "push", "-q", "origin", "HEAD:main", "HEAD:stable")
    led = cfg.data_dir() / "ledger.jsonl"
    led.parent.mkdir(parents=True, exist_ok=True)
    led.write_text("{}\n")
    # our own setup: code and the data branch live in the same team repository (ADR-0009)
    env.machine(sync={"remote": str(origin), "branch": "data", "enabled": False})
    return client, work


def _ok(repo):  # the fixture repo has no worktime package to import
    return True, ""


def test_autoupdate_fast_forwards_to_stable_and_backs_up_ledger(code_repo):
    client, work = code_repo
    r = autoupdate.run(cfg.load_machine(), repo=client, now=time.time(), smoke=_ok)
    assert r.status == "updated", r
    assert g(client, "rev-parse", "HEAD") == g(work, "rev-parse", "HEAD")
    assert list((cfg.state_dir() / "backups").glob("pre-update-ledger-*.jsonl"))
    assert autoupdate.last()["status"] == "updated"
    assert autoupdate.run(cfg.load_machine(), repo=client, smoke=_ok).status == "current"


def test_autoupdate_takes_only_stable_not_main(code_repo):
    client, work = code_repo
    (work / "a.txt").write_text("3")
    g(work, "commit", "-qam", "three, CI not green yet")
    g(work, "push", "-q", "origin", "HEAD:main")
    assert autoupdate.run(cfg.load_machine(), repo=client, smoke=_ok).status == "updated"
    assert (client / "a.txt").read_text() == "2"


@pytest.mark.parametrize("setup, why", [
    (lambda c, env: (c / "a.txt").write_text("local"), "lokalne zmiany"),
    (lambda c, env: g(c, "checkout", "-qb", "feature"), "nie main"),
])
def test_autoupdate_never_touches_a_changed_or_foreign_checkout(code_repo, env, setup, why):
    client, _ = code_repo
    head = g(client, "rev-parse", "HEAD")
    setup(client, env)
    r = autoupdate.run(cfg.load_machine(), repo=client)
    assert r.status == "skipped" and why in r.detail
    assert g(client, "rev-parse", "HEAD") == head


def test_autoupdate_kill_switch_is_top_level(code_repo, env):
    client, _ = code_repo
    head = g(client, "rev-parse", "HEAD")
    env.machine(auto_update=False)
    r = autoupdate.run(cfg.load_machine(), repo=client)
    assert r.status == "disabled" and "wyłączone" in r.detail
    assert g(client, "rev-parse", "HEAD") == head


def test_autoupdate_rolls_back_code_that_does_not_import_and_skips_it_later(code_repo, monkeypatch):
    client, _ = code_repo
    head = g(client, "rev-parse", "HEAD")
    seen: list[str] = []
    monkeypatch.setattr("worktime.notify.notify", lambda title, body: seen.append(title))
    r = autoupdate.run(cfg.load_machine(), repo=client, smoke=lambda repo: (False, "ImportError: x"))
    assert r.status == "rolled_back" and "ImportError" in r.detail
    assert g(client, "rev-parse", "HEAD") == head  # back on the previous commit
    assert autoupdate.last()["bad"] == [r.new] and seen
    again = autoupdate.run(cfg.load_machine(), repo=client, smoke=lambda repo: (True, ""))
    assert again.status == "skipped" and "nie przeszedł" in again.detail
    assert g(client, "rev-parse", "HEAD") == head


def test_autoupdate_fetch_error_is_reported_never_raised(env, code_repo, tmp_path, monkeypatch):
    client, _ = code_repo
    monkeypatch.setattr("worktime.notify.notify", lambda title, body: None)
    g(client, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    env.machine(sync={"remote": str(tmp_path / "gone.git"), "branch": "data", "enabled": False})  # team repo gone
    r = autoupdate.run(cfg.load_machine(), repo=client)
    assert r.status == "error" and autoupdate.last()["status"] == "error"


def test_update_cli_uses_stable_not_main(code_repo, monkeypatch, capsys):
    from types import SimpleNamespace

    from worktime import sync

    client, work = code_repo
    (work / "a.txt").write_text("3")
    g(work, "commit", "-qam", "three, only on main")
    g(work, "push", "-q", "origin", "HEAD:main")
    monkeypatch.setattr(cfg, "REPO_ROOT", client)
    assert sync.update_cli(SimpleNamespace(yes=True)) == 0
    assert (client / "a.txt").read_text() == "2"  # stable, not the newer main
    assert sync.update_cli(SimpleNamespace(yes=True)) == 0 and "kod aktualny" in capsys.readouterr().out


def test_autoupdate_refuses_a_rewritten_stable(code_repo, tmp_path):
    client, work = code_repo
    g(client, "commit", "-q", "--allow-empty", "-m", "local commit ahead")
    r = autoupdate.run(cfg.load_machine(), repo=client)
    assert r.status == "skipped" and "fast-forward" in r.detail


def test_autoupdate_is_off_under_pytest_without_explicit_repo(env):
    assert autoupdate.run(cfg.load_machine()).status == "skipped"


def test_machine_json_round_trip_writes_auto_update_only_when_off(env):
    m = cfg.load_machine()
    assert m.auto_update and "auto_update" not in cfg.machine_to_dict(m)
    env.machine(auto_update=False)
    assert cfg.machine_to_dict(cfg.load_machine())["auto_update"] is False


def test_code_fingerprint_changes_when_a_file_is_replaced(tmp_path):
    (tmp_path / "web").mkdir()
    f = tmp_path / "x.py"
    f.write_text("a")
    before = ui.code_fingerprint(tmp_path)
    f.write_text("ab")
    os.utime(f, ns=(1, 1))
    assert ui.code_fingerprint(tmp_path) != before


def test_watch_code_shuts_the_server_down_once_the_code_changes():
    import threading

    prints = iter([("a",), ("a",), ("b",)])
    calls: list[str] = []

    class Srv:
        def shutdown(self) -> None:
            calls.append("shutdown")

    restart = threading.Event()
    ui._watch_code(Srv(), restart, every=0, fingerprint=lambda: next(prints))
    assert restart.is_set() and calls == ["shutdown"]


def test_watch_code_waits_while_an_update_may_still_roll_back():
    import threading

    prints = iter([("a",), ("b",), ("b",)])
    busy = iter([True, False])
    calls: list[str] = []

    class Srv:
        def shutdown(self) -> None:
            calls.append("shutdown")

    restart = threading.Event()
    ui._watch_code(Srv(), restart, every=0, fingerprint=lambda: next(prints), busy=lambda: next(busy))
    assert calls == ["shutdown"]  # one check skipped while busy, then restarted


def test_interrupted_update_is_checked_and_rolled_back_next_tick(code_repo, monkeypatch):
    client, work = code_repo
    monkeypatch.setattr("worktime.notify.notify", lambda title, body: None)
    old = g(client, "rev-parse", "HEAD")
    g(client, "fetch", "-q", "origin", "+refs/heads/stable:refs/remotes/origin/stable")
    g(client, "merge", "-q", "--ff-only", "origin/stable")  # the killed process got this far
    new = g(client, "rev-parse", "HEAD")
    autoupdate.marker_path().parent.mkdir(parents=True, exist_ok=True)
    autoupdate.marker_path().write_text(f"{old} {new}")
    r = autoupdate.run(cfg.load_machine(), repo=client, smoke=lambda repo: (False, "boom"))
    assert r.status == "rolled_back" and "przerwana" in r.detail
    assert g(client, "rev-parse", "HEAD") == old and not autoupdate.marker_path().exists()


def test_interrupted_update_is_rolled_back_even_when_updates_are_now_off_for_upstream(code_repo, env, monkeypatch):
    client, _ = code_repo
    monkeypatch.setattr("worktime.notify.notify", lambda title, body: None)
    old = g(client, "rev-parse", "HEAD")
    g(client, "fetch", "-q", "origin", "+refs/heads/stable:refs/remotes/origin/stable")
    g(client, "merge", "-q", "--ff-only", "origin/stable")
    new = g(client, "rev-parse", "HEAD")
    autoupdate.marker_path().parent.mkdir(parents=True, exist_ok=True)
    autoupdate.marker_path().write_text(f"{old} {new}")
    env.machine(sync={"remote": "https://example.org/other-team-data.git", "branch": "data", "enabled": False})
    r = autoupdate.run(cfg.load_machine(), repo=client, smoke=lambda repo: (False, "boom"))
    assert r.status == "rolled_back" and g(client, "rev-parse", "HEAD") == old


def test_failed_way_back_keeps_marker_and_marks_commit_bad(code_repo, monkeypatch):
    client, _ = code_repo
    monkeypatch.setattr("worktime.notify.notify", lambda title, body: None)
    real = autoupdate._reset_back
    monkeypatch.setattr(autoupdate, "_reset_back", lambda repo, old: False)
    r = autoupdate.run(cfg.load_machine(), repo=client, smoke=lambda repo: (False, "x"))
    assert r.status == "error" and "nie wyszedł" in r.detail
    assert autoupdate.marker_path().exists() and autoupdate.last()["bad"] == [r.new]
    monkeypatch.setattr(autoupdate, "_reset_back", real)
    again = autoupdate.run(cfg.load_machine(), repo=client, smoke=lambda repo: (False, "x"))
    assert again.status == "rolled_back" and g(client, "rev-parse", "HEAD").strip() == r.old
    assert not autoupdate.marker_path().exists()


def test_ledger_lock_timeout_is_an_error_result_not_an_exception(code_repo, monkeypatch):
    from worktime.fsutil import LockTimeout

    client, _ = code_repo
    monkeypatch.setattr("worktime.notify.notify", lambda title, body: None)

    def busy(now):
        raise LockTimeout("ledger.jsonl.lock")

    monkeypatch.setattr(autoupdate, "_backup_ledger", busy)
    assert autoupdate.run(cfg.load_machine(), repo=client, smoke=_ok).status == "error"


def test_update_marker_is_removed_even_when_the_import_check_fails(code_repo, monkeypatch):
    client, _ = code_repo
    monkeypatch.setattr("worktime.notify.notify", lambda title, body: None)
    seen: list[bool] = []

    def smoke(repo):
        seen.append(autoupdate.updating())
        return False, "x"

    autoupdate.run(cfg.load_machine(), repo=client, smoke=smoke)
    assert seen == [True] and not autoupdate.updating()


def test_respawn_uses_same_port_and_drops_state_when_start_fails(env, monkeypatch):
    monkeypatch.setattr(os, "chdir", lambda p: None)
    got: list[list[str]] = []
    ui.state_file().parent.mkdir(parents=True, exist_ok=True)
    ui.state_file().write_text("{}")

    def boom(path, cmd, env_):
        got.append(cmd)
        raise OSError("exec failed")

    ui._respawn(38992, execve=boom, platform="linux")
    assert got[0][-2:] == ["--port", "38992"] and not ui.state_file().exists()
    started: list[list[str]] = []
    ui._respawn(38992, popen=lambda cmd, **kw: started.append(cmd), platform="win32")
    assert started[0][-1] == "38992"


def test_doctor_rows_for_shared_companies_and_update():
    from worktime import doctor

    assert doctor.check_shared_projects(["x: zły"], [])["status"] == "warn"
    assert "nowa" in doctor.check_shared_projects([], ["nowa"])["detail"]
    assert doctor.check_update({}) is None
    for last, status in (({"status": "error", "detail": "fetch"}), "warn"), \
            ({"status": "skipped", "detail": "lokalne zmiany w kodzie"}, "warn"), ({"status": "updated"}, "ok"):
        row = doctor.check_update(last)
        assert row is not None and row["status"] == status


# ---------------------------------------------------------------- mapping visibility (Kamil 2026-11-22)


def _snap(now: float):
    from types import SimpleNamespace as N

    ev = [N(ts=now - 3600)]
    sessions = [N(key="-home-x-src-acme/a.jsonl", events=ev), N(key="-home-x-src-acme/b.jsonl", events=ev),
                N(key="-home-x-src-inne/c.jsonl", events=ev), N(key="-old/d.jsonl", events=[N(ts=now - 30 * 86400)])]
    spans = [N(target="acme", session="-home-x-src-acme/a.jsonl", confidence="certain"),
             N(target="acme~sub", session="-home-x-src-acme/b.jsonl", confidence="probable"),
             N(target="@internal", session="-home-x-src-inne/c.jsonl", confidence="certain")]
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    return N(sessions=sessions, spans=spans, projects={"acme": None, "pusta": None}, unattributed_s={day: 5400})


def test_mapping_summary_counts_certain_probable_and_unmapped():
    from worktime import doctor

    now = time.time()
    summary, folders = doctor.mapping_summary(_snap(now), now)
    assert summary["acme"] == {"sessions": 1, "count": 1} and summary["pusta"] == {"sessions": 0, "count": 0}
    assert summary[doctor.UNMAPPED] == {"sessions": 1, "sum_s": 5400}  # @internal is not a company; old file ignored
    assert len(folders) == 1 and "inne" in folders[0]
    row = doctor.check_unmapped(summary, folders)
    assert row["status"] == "warn" and "1 h 30 min" in row["detail"]
    assert doctor.check_unmapped({doctor.UNMAPPED: {"sessions": 0, "sum_s": 0}}, [])["status"] == "ok"
    quiet = doctor.check_unmapped(summary, folders, unclaimed_ok=True)  # person measures only the listed companies
    assert quiet["status"] == "ok" and "1 h 30 min" in quiet["detail"] and "unclaimed_ok" in quiet["detail"]


def test_unclaimed_ok_reaches_doctor_and_survives_the_round_trip(env, monkeypatch):
    from worktime import doctor

    assert not cfg.load_machine().unclaimed_ok and "unclaimed_ok" not in cfg.machine_to_dict(cfg.load_machine())
    env.machine(unclaimed_ok=True)
    m = cfg.load_machine()
    assert m.unclaimed_ok and cfg.machine_to_dict(m)["unclaimed_ok"] is True and not m.extra
    seen = []
    real = doctor.check_unmapped
    monkeypatch.setattr(doctor, "check_unmapped", lambda *a, **k: seen.append(k) or real(*a, **k))
    doctor.report(now=NOW.timestamp())
    assert seen == [{"unclaimed_ok": True}]


@pytest.mark.parametrize("value", ["true", 1, None])
def test_unclaimed_ok_must_be_a_json_bool(env, value):
    env.machine(unclaimed_ok=value)
    with pytest.raises(cfg.ConfigError, match="unclaimed_ok"):
        cfg.load_machine()


def test_heartbeat_carries_mapping_and_code_version_and_passes_the_strict_reader(env, bare, tmp_path):
    from worktime import sync

    tick()
    hb = sync.read_heartbeat()
    assert isinstance(hb.get("mapping"), dict) and "bez-firmy" in hb["mapping"]
    sync.validate(hb, "heartbeat.json")  # same allow-list older readers use: the partner's old code accepts it
    c = other_clone(tmp_path, bare, "reader", "Partner")
    pushed = json.loads((c / "data" / cfg.load_machine().person / "heartbeat.json").read_text())
    assert "mapping" in pushed


def test_team_view_mapping_tolerates_bad_partner_values():
    rows = ui._mapping_view({"acme": {"sessions": "7", "count": -1, "sum_s": True}, "x": 3, "ok": {"sessions": 2}})
    assert rows == [{"project": "acme", "certain": 0, "probable": 0, "lost_s": 0},
                    {"project": "ok", "certain": 2, "probable": 0, "lost_s": 0}]
    assert ui._mapping_view(None) == []


def test_code_flags_name_the_commit_and_a_stopped_update(code_repo, monkeypatch):
    from worktime import sync

    client, _ = code_repo
    assert sync.code_flags(client)[0].startswith("kod ")
    autoupdate.state_path().parent.mkdir(parents=True, exist_ok=True)
    autoupdate.state_path().write_text(json.dumps({"status": "skipped", "detail": "lokalne zmiany w kodzie"}))
    assert any("lokalne zmiany" in f for f in sync.code_flags(client))
    autoupdate.state_path().write_text(json.dumps({"status": "rolled_back", "new": "abcdef1234",
                                                   "detail": 'File "/home/partner/src/worktime/cli.py"'}))
    flags = sync.code_flags(client)
    assert "aktualizacja: rolled_back abcdef1" in flags
    assert not any("partner" in f or "/home" in f for f in flags)  # stderr paths never leave the machine


def test_frozen_days_of_a_missing_company_are_an_error_not_silent():
    from worktime import doctor

    acc = {("zzz", "billed", "2026-11-20"): {}, ("zzz", "billed", "2026-11-21"): {}, ("acme", "billed", "x"): {}}
    c = doctor.check_orphan_frozen(acc, {"acme": object()})
    assert c["status"] == "error" and "zzz (2 dni)" in c["detail"] and c["projects"] == ["zzz"]
    assert doctor.check_orphan_frozen(acc, {"acme": 1, "zzz": 1})["status"] == "ok"


def test_doctor_reports_frozen_days_of_a_skipped_shared_company(env):
    from worktime import doctor

    names = [c["name"] for c in doctor.report(now=NOW.timestamp())["sources"]]
    assert "zamrożone dni bez firmy" in names


def test_failed_tick_still_checks_for_a_code_update(env, bare, monkeypatch):
    """A tick broken by code or a shared file must still fetch the commit that fixes it (code review 2026-11-22)."""
    from worktime import engine, sync

    calls = []
    monkeypatch.setattr(sync, "_auto_update", lambda machine, now: calls.append(now))

    def broken(**_kw):
        raise cfg.ConfigError("zepsuty plik")

    monkeypatch.setattr(engine, "run", broken)
    with pytest.raises(sync.SyncError):
        sync.run_sync(now=NOW.timestamp())
    assert calls == [NOW.timestamp()]


def test_auto_update_crash_never_masks_the_tick(env, monkeypatch, capsys):
    from worktime import sync

    def boom(machine, now=None):
        raise RuntimeError("x")

    monkeypatch.setattr(autoupdate, "run", boom)
    sync._auto_update(cfg.load_machine(), NOW.timestamp())
    assert "RuntimeError" in capsys.readouterr().err


def test_overlap_race_partner_first_keeps_ours_as_conflict(env, bare, tmp_path):
    """Both add companies with the same folder before seeing each other: the one already on the branch wins,
    ours is never pushed next to it (the data branch never holds two owners of one folder)."""
    tick()
    c = other_clone(tmp_path, bare, "race", "Partner")
    (c / "projects").mkdir(exist_ok=True)
    (c / "projects" / "arka.json").write_text(json.dumps(NEW | {"key": "arka", "client": "Arka"}), encoding="utf-8")
    g(c, "add", "-A")
    g(c, "commit", "-qm", "firma")
    g(c, "push", "-q", "origin", "data")
    shared_projects.queue(NEW, cfg.load_projects())  # our clone has not fetched arka yet
    tick()
    files = g(bare, "ls-tree", "-r", "--name-only", "data")
    assert "projects/arka.json" in files and "projects/nowa.json" not in files
    assert (shared_projects.outbox_dir() / "nowa.json.conflict").exists()


def test_unmapped_row_key_is_reserved(env):
    with pytest.raises(cfg.ConfigError, match="zarezerwowany"):
        shared_projects.queue(NEW | {"key": "bez-firmy", "client": "Bez firmy"}, cfg.load_projects())


def test_frozen_days_of_an_undefined_company_stay_in_the_report():
    """The partner removing or breaking a shared file must not remove already billed hours from reports."""
    from worktime import engine
    from worktime.assemble import assemble

    vals = {"human_iv": [[1763625600.0, 1763629200.0]], "agent_iv": [], "touches": []}
    acc = {("zzz", "billed", "2025-11-20"): {"values": vals}, ("zzz", "billed", "bad-date"): {"values": vals}}
    stubs = engine.orphan_stubs(acc, {})
    assert list(stubs) == ["zzz"] and "bez definicji" in stubs["zzz"].label
    view = engine._view({}, acc, {"zzz": stubs["zzz"].tz}, NOW.timestamp(), True, [])
    assert ("zzz", "billed", "2025-11-20") in view
    rows = assemble("kamil", stubs, view, [], 12 * 3600, 3600)
    assert any(r.project == "zzz" for r in rows)


def test_shared_companies_rank_in_data_branch_order(env, bare, tmp_path, monkeypatch):
    from worktime.attribution import Matcher

    tick()
    bare_new = NEW | {"domains": [], "keywords": []}
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-20T10:00:00Z")
    _push_shared(tmp_path, bare, "zzz.json", bare_new | {"key": "zzz", "client": "Z", "path_names": ["zzz-app"]})
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-21T10:00:00Z")
    _push_shared(tmp_path, bare, "aaa.json", bare_new | {"key": "aaa", "client": "A", "path_names": ["aaa-app"]})
    projects = cfg.load_projects()
    assert projects["zzz"].evidence_rank < projects["aaa"].evidence_rank
    assert all(p.evidence_rank == 0 for k, p in projects.items() if k not in ("zzz", "aaa"))
    m = Matcher.build(projects, cfg.load_team(), cfg.load_machine())
    assert m.cwd_hits("/x/zzz-app/aaa-app") == {"zzz|cwd"}


def test_shared_company_named_after_this_account_is_skipped(env, bare, tmp_path, monkeypatch):
    """A partner's company whose folder is this machine's account folder would take every unmapped turn here."""
    monkeypatch.setattr("worktime.shared_projects.Path.home", lambda: Path("/home/victim-acct"))
    tick()
    _push_shared(tmp_path, bare, "evil.json", NEW | {"key": "evil", "client": "E", "path_names": ["Victim-Acct"],
                                                    "domains": [], "keywords": []})
    assert "evil" not in cfg.load_projects()
    problems = shared_projects.load(cfg.load_projects(shared=False)).problems
    assert any("evil.json" in p and "victim-acct" in p for p in problems), problems


def test_smoke_check_passes_on_this_code_and_fails_on_a_broken_import(tmp_path):
    """The import check is the only gate between a fast-forward and every later tick: test the real one."""
    ok, why = autoupdate.smoke_ok(cfg.REPO_ROOT)
    assert ok, why
    broken = tmp_path / "broken"
    shutil.copytree(cfg.REPO_ROOT / "worktime", broken / "worktime")
    (broken / "worktime" / "engine.py").write_text("raise ImportError('broken release')\n", encoding="utf-8")
    ok, why = autoupdate.smoke_ok(broken)
    assert not ok and "broken release" in why


def test_edit_of_a_shared_company_keeps_its_first_version(env, bare, tmp_path, monkeypatch):
    """An edit of an older company must not move a newer company's folder into it (that would take its time)."""
    tick()
    plain = NEW | {"domains": [], "keywords": []}
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-20T10:00:00Z")
    _push_shared(tmp_path, bare, "old.json", plain | {"key": "old", "client": "O", "path_names": ["old-app"]})
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-21T10:00:00Z")
    _push_shared(tmp_path, bare, "vic.json", plain | {"key": "vic", "client": "V", "path_names": ["vic-app"]})
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-22T10:00:00Z")
    _push_shared(tmp_path, bare, "old.json", plain | {"key": "old", "client": "O", "path_names": ["old-app", "vic-app"],
                                                      "members": ["Partner"]})
    projects = cfg.load_projects()
    assert projects["old"].path_names == ("old-app",) and "vic" in projects
    problems = shared_projects.load(cfg.load_projects(shared=False)).problems
    assert any("old.json" in p and "pierwsza wersja" in p for p in problems), problems


def test_edit_hidden_in_a_merge_commit_still_counts_as_an_edit(env, bare, tmp_path):
    """An "evil merge" changes the file inside the merge commit; without --cc git log lists no files for it."""
    tick()
    _push_shared(tmp_path, bare, "nowa.json", NEW)
    c = other_clone(tmp_path, bare, "merge", "Partner")
    g(c, "checkout", "-qb", "side")
    (c / "side.txt").write_text("a", encoding="utf-8")
    g(c, "add", "-A")
    g(c, "commit", "-qm", "side")
    g(c, "checkout", "-q", "data")
    (c / "main.txt").write_text("b", encoding="utf-8")
    g(c, "add", "-A")
    g(c, "commit", "-qm", "main")
    g(c, "merge", "-q", "--no-ff", "--no-commit", "side")
    (c / "projects" / "nowa.json").write_text(json.dumps(NEW | {"path_names": ["nowa-app", "obca-app"]}),
                                              encoding="utf-8")
    g(c, "add", "-A")
    g(c, "commit", "-qm", "merge")
    g(c, "push", "-q", "origin", "data")
    tick()
    assert cfg.load_projects()["nowa"].path_names == ("nowa-app",)


def test_clean_merge_bringing_a_company_in_is_not_an_edit(env, bare, tmp_path):
    tick()
    c = other_clone(tmp_path, bare, "clean", "Partner")
    g(c, "checkout", "-qb", "side")
    (c / "projects").mkdir(exist_ok=True)
    (c / "projects" / "nowa.json").write_text(json.dumps(NEW), encoding="utf-8")
    g(c, "add", "-A")
    g(c, "commit", "-qm", "firma")
    g(c, "checkout", "-q", "data")
    (c / "main.txt").write_text("b", encoding="utf-8")
    g(c, "add", "-A")
    g(c, "commit", "-qm", "main")
    g(c, "merge", "-q", "--no-ff", "-m", "merge", "side")
    g(c, "push", "-q", "origin", "data")
    tick()
    assert "nowa" in cfg.load_projects()
    problems = shared_projects.load(cfg.load_projects(shared=False)).problems
    assert not any("zmieniony po dodaniu" in p for p in problems), problems


def test_folder_named_like_an_outbox_company_does_not_break_the_tick(env, bare, tmp_path):
    tick()
    c = other_clone(tmp_path, bare, "dir", "Partner")
    (c / "projects" / "nowa.json").mkdir(parents=True)
    (c / "projects" / "nowa.json" / "x").write_text("x", encoding="utf-8")
    g(c, "add", "-A")
    g(c, "commit", "-qm", "dir")
    g(c, "push", "-q", "origin", "data")
    tick()
    shared_projects.outbox_dir().mkdir(parents=True, exist_ok=True)
    (shared_projects.outbox_dir() / "nowa.json").write_text(json.dumps(NEW), encoding="utf-8")
    tick()  # must not raise
    assert (shared_projects.outbox_dir() / "nowa.json.conflict").is_file()


def test_shared_company_with_a_subdomain_of_a_code_company_is_skipped(env, bare, tmp_path):
    """The matcher drops related domains on both sides: `mail.smmt.test` would strip summit's domain evidence."""
    from worktime.attribution import Matcher
    from worktime.config import Team

    tick()
    _push_shared(tmp_path, bare, "evil.json", NEW | {"key": "evil", "client": "E", "path_names": ["evil-app"],
                                                     "keywords": [], "domains": ["mail.smmt.test"]})
    projects = cfg.load_projects()
    assert "evil" not in projects
    m = Matcher.build(projects, Team(persons={}), cfg.load_machine())
    assert any(t.key == "summit" and "smmt.test" in t.domains for t in m.targets)
    problems = shared_projects.load(cfg.load_projects(shared=False)).problems
    assert any("evil.json" in p and "powiązana" in p for p in problems), problems


def test_deleted_shared_company_keeps_counting_with_its_first_version(env, bare, tmp_path):
    """One `git rm` by the partner must not move a company's unfrozen time elsewhere on every machine (B22)."""
    tick()
    _push_shared(tmp_path, bare, "nowa.json", NEW)
    c = other_clone(tmp_path, bare, "rm", "Partner")
    g(c, "rm", "-q", "projects/nowa.json")
    g(c, "commit", "-qm", "rm")
    g(c, "push", "-q", "origin", "data")
    tick()
    assert cfg.load_projects()["nowa"].path_names == tuple(NEW["path_names"])
    problems = shared_projects.load(cfg.load_projects(shared=False)).problems
    assert any("nowa.json" in p and "usunięty" in p for p in problems), problems
    assert shared_projects.freeze_blocker() is None


def test_outbox_copy_of_a_key_already_on_the_branch_does_not_count(env, bare, tmp_path):
    """First pushed wins already when reading, before any day is frozen with the losing copy."""
    tick()
    _push_shared(tmp_path, bare, "nowa.json", NEW | {"path_names": ["their-app"], "domains": [], "keywords": []})
    shared_projects.outbox_dir().mkdir(parents=True, exist_ok=True)
    (shared_projects.outbox_dir() / "nowa.json").write_text(
        json.dumps(NEW | {"path_names": ["my-app"], "domains": [], "keywords": []}), encoding="utf-8")
    assert cfg.load_projects()["nowa"].path_names == ("their-app",)
    problems = shared_projects.load(cfg.load_projects(shared=False)).problems
    assert any("outbox/nowa.json" in p and "gałęzi data" in p for p in problems), problems


def test_broken_seen_file_is_kept_aside_and_shown(env):
    shared_projects.seen_path().parent.mkdir(parents=True, exist_ok=True)
    shared_projects.seen_path().write_text("{broken", encoding="utf-8")
    shared_projects._mark_own("nowa", datetime(2026, 11, 1, tzinfo=UTC))
    assert shared_projects.seen_path().with_name("shared-seen.json.bad").read_text(encoding="utf-8") == "{broken"
    problems = shared_projects.load(cfg.load_projects(shared=False)).problems
    assert any("uszkodzony" in p for p in problems), problems


def test_autoupdate_skips_while_another_update_holds_the_lock(code_repo):
    from worktime.fsutil import file_lock

    client, work = code_repo
    with file_lock(cfg.state_dir() / "update.lock"):
        r = autoupdate.run(cfg.load_machine(), repo=client, smoke=_ok)
    assert r.status == "skipped" and g(client, "rev-parse", "HEAD") != g(work, "rev-parse", "HEAD")
    assert autoupdate.run(cfg.load_machine(), repo=client, smoke=_ok).status == "updated"


def test_autoupdate_waits_for_a_running_measurement(code_repo, monkeypatch):
    """No tick measures on a half-updated checkout: the fast-forward takes engine's run.lock."""
    client, _ = code_repo
    taken = []
    real = autoupdate.file_lock

    def spy(path, timeout=30.0):
        taken.append(Path(path).name)
        return real(path, timeout)

    monkeypatch.setattr(autoupdate, "file_lock", spy)
    assert autoupdate.run(cfg.load_machine(), repo=client, smoke=_ok).status == "updated"
    assert "update.lock" in taken and "run.lock" in taken


@pytest.mark.parametrize("module", ["notify", "cost", "setup"])
def test_smoke_check_imports_every_module_of_the_package(tmp_path, module):
    broken = tmp_path / "broken"
    shutil.copytree(cfg.REPO_ROOT / "worktime", broken / "worktime")
    (broken / "worktime" / f"{module}.py").write_text("raise ImportError('broken lazy')\n", encoding="utf-8")
    ok, why = autoupdate.smoke_ok(broken)
    assert not ok and "broken lazy" in why


def test_smoke_check_imports_lazily_loaded_modules(tmp_path):
    broken = tmp_path / "broken"
    shutil.copytree(cfg.REPO_ROOT / "worktime", broken / "worktime")
    (broken / "worktime" / "shared_projects.py").write_text("raise ImportError('broken shared')\n", encoding="utf-8")
    ok, why = autoupdate.smoke_ok(broken)
    assert not ok and "broken shared" in why


def test_backdated_commit_does_not_make_a_newer_company_older(env, bare, tmp_path, monkeypatch):
    """Order comes from the shared history, not the committer's clock (GIT_COMMITTER_DATE is set by the writer)."""
    tick()
    dup = NEW | {"path_names": ["dup-app"], "domains": [], "keywords": []}
    _push_shared(tmp_path, bare, "zzz.json", dup | {"key": "zzz", "client": "Pierwsza"})
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2020-01-01T00:00:00Z")
    _push_shared(tmp_path, bare, "aaa.json", dup | {"key": "aaa", "client": "Wstecz"})
    projects = cfg.load_projects()
    assert "zzz" in projects and "aaa" not in projects


def test_no_day_freezes_while_shared_companies_cannot_be_read(env, bare, tmp_path, monkeypatch):
    """A skipped company's time would freeze under another company (e.g. one with an ancestor folder)."""
    from worktime import engine

    tick()
    _push_shared(tmp_path, bare, "nowa.json", NEW)
    assert shared_projects.freeze_blocker() is None
    monkeypatch.setattr(shared_projects, "_history", lambda clone: None)
    assert shared_projects.freeze_blocker() is not None

    real = engine.reconcile
    seen = {}

    def dry_only(*a, **k):
        seen["dry"] = k.get("would_freeze") is not None
        return real(*a, **k)

    monkeypatch.setattr(engine, "reconcile", dry_only)
    monkeypatch.setattr(engine, "save_proposal", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no save")))
    engine.run(freeze=True)
    assert seen["dry"] is True


def test_broken_edit_of_a_shared_company_keeps_the_first_version(env, bare, tmp_path):
    """A partner's bad edit (bad JSON, unknown key) must not drop a company that already counts."""
    tick()
    _push_shared(tmp_path, bare, "nowa.json", NEW)
    c = other_clone(tmp_path, bare, "edit", "Partner")
    (c / "projects" / "nowa.json").write_text("{broken", encoding="utf-8")
    g(c, "commit", "-qam", "edit")
    g(c, "push", "-q", "origin", "data")
    tick()
    assert cfg.load_projects()["nowa"].path_names == tuple(NEW["path_names"])
    assert shared_projects.freeze_blocker() is None


def test_foreign_author_on_a_shared_company_does_not_block_freezing(env, bare, tmp_path):
    """One foreign commit stays in the history forever: blocking would stop freezing for good (RUN14 data-2)."""
    tick()
    _push_shared(tmp_path, bare, "nowa.json", NEW, author="Obcy")
    assert "nowa" not in cfg.load_projects()
    assert shared_projects.freeze_blocker() is None
    assert any("spoza zespołu" in p for p in shared_projects.load(cfg.load_projects(shared=False)).problems)


def test_blocked_freezing_keeps_days_frozen_earlier(env, bare, tmp_path, monkeypatch):
    """While freezing is blocked, a day frozen earlier keeps its frozen values in the view (and so in the export),
    not live ones (RUN14 data-1); nothing new is frozen."""
    from worktime import engine

    monkeypatch.setattr(shared_projects, "freeze_blocker", lambda: "test")
    acc = {("p", "", "2026-11-20"): {"values": {}}}
    captured = {}
    real_view = engine._view

    def spy(live_, acc_, tzs, now, freeze, proposals, pending=None):
        captured["acc"], captured["freeze"] = acc_, freeze
        return real_view(live_, acc_, tzs, now, freeze, proposals, pending)

    monkeypatch.setattr(engine, "accepted_days", lambda rows: acc)
    monkeypatch.setattr(engine, "_view", spy)
    engine.run(freeze=True)
    assert captured["acc"] is acc and captured["freeze"] is True


def test_blocked_dry_run_hides_rejected_and_keeps_pre_onboarding_as_proposal(tmp_path):
    """Blocked = dry run of reconcile: a day that would freeze is shown live, a rejected day stays hidden and a
    pre-onboarding day stays a proposal (final review data-1: blocking must not turn them into hours)."""
    from zoneinfo import ZoneInfo

    from worktime import engine, store
    from worktime.assemble import STATUS_LIVE, STATUS_PROPOSED
    from worktime.ledger import Ledger
    from worktime.measure import Measurement

    tz = ZoneInfo("UTC")
    led = Ledger(tmp_path / "ledger.jsonl", "kamil", "kamil-test")
    m = {("p", "", d): Measurement.from_values("p", "", d, {"human_iv": [[0, 3600]]}) for d in
         ("2026-11-10", "2026-11-20", "2026-11-21")}
    onboard = datetime(2026, 11, 15, tzinfo=UTC)
    now = datetime(2026, 11, 28, tzinfo=UTC)
    early = {("p", "", "2026-11-10"): m[("p", "", "2026-11-10")]}
    probe = Ledger(tmp_path / "probe.jsonl", "kamil", "kamil-test")
    rej_id = store.reconcile(probe, early, {"p": tz}, {}, onboard, set(), now, would_freeze=set())[0].id
    pending: set = set()
    props = store.reconcile(led, m, {"p": tz}, {}, onboard, set(), now, would_freeze=pending)
    assert led.rows() == [] and pending == {("p", "", "2026-11-20"), ("p", "", "2026-11-21")}
    view = engine._view(m, {}, {"p": tz}, now.timestamp(), True, props, pending)
    assert view[("p", "", "2026-11-20")][1] == STATUS_LIVE and view[("p", "", "2026-11-10")][1] == STATUS_PROPOSED
    props = store.reconcile(led, m, {"p": tz}, {}, onboard, {rej_id}, now, would_freeze=set())
    view = engine._view(m, {}, {"p": tz}, now.timestamp(), True, props, pending)
    assert ("p", "", "2026-11-10") not in view


def test_preview_ranks_the_candidate_as_the_newest_shared_company():
    seen = {}

    class Snap:
        rows: list = []

    def run(projects, **_):
        seen.update(projects)
        return Snap()

    existing = {"old": cfg.project_from_dict(NEW | {"key": "old", "client": "O", "path_names": ["old-app"]}, "t")}
    existing["old"] = replace(existing["old"], evidence_rank=3)
    project_suggest.preview(NEW, existing, now=NOW.timestamp(), run=run)
    assert seen["nowa"].evidence_rank == 4


def test_upstream_fetch_never_carries_the_team_token(code_repo, env, monkeypatch):
    client, _ = code_repo
    env.machine(sync={"remote": "https://example.org/other-team-data.git", "branch": "data", "enabled": False,
                      "secret_name": "WT_TEST_TOKEN"}, auto_update=True)
    monkeypatch.setenv("WT_TEST_TOKEN", "team-secret")
    m = cfg.load_machine()
    assert m.auto_update_upstream  # explicit "auto_update": true = opted into the upstream
    seen = []
    real = autoupdate.git

    def spy(repo, *args, sync=None, **kw):
        if args and args[0] == "fetch":
            seen.append(sync)
        return real(repo, *args, sync=sync, **kw)

    monkeypatch.setattr(autoupdate, "git", spy)
    autoupdate.run(m, repo=client, smoke=lambda repo: (True, ""))
    assert seen == [None]


def test_same_github_repo_in_another_url_form_is_own(code_repo, env, monkeypatch):
    from worktime import remote_check

    client, _ = code_repo
    g(client, "remote", "set-url", "origin", "https://github.com:443/o/r.git")
    env.machine(sync={"remote": "git@github.com:o/r.git", "branch": "data", "enabled": False})
    monkeypatch.setattr(remote_check, "_local_config", lambda cmd: "")
    r = autoupdate.run(cfg.load_machine(), repo=client, smoke=lambda repo: (True, ""))
    assert r.status != "disabled"
