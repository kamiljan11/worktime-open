"""GitHub Actions minutes at list price (ADR-0011): SKUs, rounding, sync cache, billing, attribution, report, GUI.

No network: every GitHub response comes from tests/fixtures/github through a fake `Http`.
"""

from __future__ import annotations

import csv
import http.client
import io
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from tests.conftest import NOW, PROJECTS, SUMMIT_CWD, T0, assistant, slug_of, user, write_session
from tests.helpers import run
from worktime import ci_cost, ci_sources, cli, report, ui
from worktime.ci_cost import SELF_HOSTED, UNPRICED, Job
from worktime.config import ConfigError, project_from_dict

FIX = Path(__file__).parent / "fixtures" / "github"
API = ci_sources.API
PR = ci_cost.load_pricing()  # the real price file must parse
SINCE = date(2026, 11, 19)


def ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


class FakeGitHub:
    """Routes a URL to a fixture file; records every URL asked."""

    def __init__(self, routes: dict[str, tuple[int, str]] | None = None):
        self.calls: list[str] = []
        self.routes = {f"{API}/repos/x/summit-orders": (200, "repo.json"),
                       "/actions/runs?created=2026-11-18..2026-11-22": (200, "runs.json"),
                       "/actions/runs/101/jobs?filter=all": (200, "jobs-101.json"),
                       "/actions/runs/102/jobs?filter=all": (200, "jobs-102.json"),
                       f"{API}/users/x/settings/billing/usage?year=2026&month=11": (200, "billing-2026-11.json")}
        self.routes |= routes or {}

    def __call__(self, url: str) -> tuple[int, bytes, str]:
        self.calls.append(url)
        for frag, (status, name) in self.routes.items():
            if url == frag or (frag.startswith("/") and frag in url):
                return status, (FIX / name).read_bytes() if name else b"", ""
        return 404, b"", ""


def projects(**over) -> dict:
    out = {}
    for k, d in PROJECTS.items():
        out[k] = project_from_dict(d | over.get(k, {}), f"{k}.json")
    return out


def synced(tmp_path: Path, http: FakeGitHub | None = None) -> tuple[Path, list]:
    path = tmp_path / "ci-cache.json"
    st = ci_sources.run_sync(["x/summit-orders"], SINCE, http or FakeGitHub(), path, NOW.timestamp())
    return path, st


# ----------------------------------------------------------------------------- pure rules

@pytest.mark.parametrize(("labels", "group", "sku"), [
    (["ubuntu-latest"], "GitHub Actions", "actions_linux"),
    (["ubuntu-24.04-arm"], "GitHub Actions", "actions_linux_arm"),
    (["ubuntu-slim"], None, "actions_linux_slim"),
    (["windows-latest"], "GitHub Actions", "actions_windows"),
    (["windows-11-arm"], "GitHub Actions", "actions_windows_arm"),
    (["macos-15"], "GitHub Actions", "actions_macos"),
    (["macos-15-xlarge"], "GitHub Actions", UNPRICED),  # larger runner: not guessed
    (["ubuntu-24.04-16core"], "GitHub Actions", UNPRICED),
    (["ubuntu-latest"], "Larger runners", UNPRICED),  # a group alone is not proof of self-hosted
    (["self-hosted", "linux"], "Default", SELF_HOSTED),
    (["ubuntu-latest", "gpu"], "GitHub Actions", UNPRICED),
])
def test_sku_of(labels, group, sku):
    assert ci_cost.sku_of(labels, group) == sku


def test_job_rounds_up_per_job_and_prices_by_sku():
    j = Job("x/r", 1, 0.0, 121.0, "actions_windows")
    assert ci_cost.job_minutes(j) == 3 and ci_cost.job_usd(PR, j) == pytest.approx(0.03)
    assert ci_cost.job_minutes(Job("x/r", 2, 5.0, 5.0, "actions_linux")) == 0  # skipped job: never ran
    assert ci_cost.job_usd(PR, Job("x/r", 3, 0.0, 60.0, "actions_linux", private=False)) == 0.0  # public = free
    assert ci_cost.job_usd(PR, Job("x/r", 4, 0.0, 600.0, SELF_HOSTED)) == 0.0
    assert ci_cost.job_usd(PR, Job("x/r", 5, 0.0, 60.0, UNPRICED)) is None


def test_pricing_is_strict():
    with pytest.raises(ConfigError, match="schema_version"):
        ci_cost.pricing_from_dict({"skus": {"a": 1}})
    with pytest.raises(ConfigError, match="skus.actions_linux"):
        ci_cost.pricing_from_dict({"schema_version": 1, "skus": {"actions_linux": "0.006"}})
    with pytest.raises(ConfigError, match="non-empty"):
        ci_cost.pricing_from_dict({"schema_version": 1, "skus": {}})
    assert PR.skus["actions_linux"] == pytest.approx(0.006) and PR.as_of and PR.source


@pytest.mark.parametrize(("frag", "repo"), [
    ("github.com/example-owner/Worktime", "example-owner/worktime"), ("https://github.com/a/b.git", "a/b"),
    ("git@github.com:a/b", "a/b"), ("gitlab.com/a/b", None), ("github.com/a", None), ("github.com/a/b/c", None),
])
def test_repo_of(frag, repo):
    assert ci_cost.repo_of(frag) == repo


# ----------------------------------------------------------------------------- sync (fake GitHub)

def test_sync_reads_all_attempts_skips_unfinished_and_caches(tmp_path):
    http = FakeGitHub()
    path, st = synced(tmp_path, http)
    assert [s.status for s in st] == ["ok", "ok"], st
    assert any("filter=all" in u for u in http.calls)  # re-run attempts are billed too
    assert not any("/runs/103/" in u for u in http.calls)  # in progress: not read, not cached
    cache = json.loads(path.read_text(encoding="utf-8"))
    entry = cache["repos"]["x/summit-orders"]
    assert set(entry["runs"]) == {"101", "102"} and entry["private"] is True
    jobs = ci_sources.jobs_of(cache)
    assert len(jobs) == 6 and {j.sku for j in jobs} == {"actions_linux", "actions_windows", SELF_HOSTED, UNPRICED}
    raw = path.read_text(encoding="utf-8")
    assert "Build" not in raw and "Quality Gate" not in raw  # no job or workflow names leave the module


def test_second_sync_reuses_finished_runs_and_rereads_a_rerun(tmp_path):
    path, _ = synced(tmp_path)
    again = FakeGitHub()
    ci_sources.run_sync(["x/summit-orders"], SINCE, again, path, NOW.timestamp())
    assert not any("/jobs" in u for u in again.calls)
    runs = json.loads((FIX / "runs.json").read_text(encoding="utf-8"))
    runs["workflow_runs"][0]["run_attempt"] = 3  # someone re-ran run 101
    (tmp_path / "runs3.json").write_text(json.dumps(runs), encoding="utf-8")
    rerun = FakeGitHub({"/actions/runs?created=2026-11-18..2026-11-22": (200, str(tmp_path / "runs3.json"))})
    ci_sources.run_sync(["x/summit-orders"], SINCE, rerun, path, NOW.timestamp())
    assert [u for u in rerun.calls if "/jobs" in u] == [f"{API}/repos/x/summit-orders/actions/runs/101/jobs"
                                                         "?filter=all&per_page=100"]


def test_failed_repo_keeps_previous_cache(tmp_path):
    path, _ = synced(tmp_path)
    down = FakeGitHub({f"{API}/repos/x/summit-orders": (502, "")})
    st = ci_sources.run_sync(["x/summit-orders"], SINCE, down, path, NOW.timestamp())
    assert st[0].status == "error" and "poprzedni stan" in st[0].detail
    assert len(ci_sources.jobs_of(ci_sources.load_cache(path))) == 6


def test_bad_repo_name_is_refused_before_any_request(tmp_path):
    http = FakeGitHub()
    st = ci_sources.run_sync(["x/../../user"], SINCE, http, tmp_path / "c.json", NOW.timestamp())
    assert st[0].status == "error" and not [u for u in http.calls if "/repos/" in u]


def test_pagination_follows_next_and_token_never_leaves_api_host():
    pages = {"https://api.github.com/a": (b'{"jobs":[{"id":1}]}', '<https://api.github.com/b>; rel="next"'),
             "https://api.github.com/b": (b'{"jobs":[{"id":2}]}', "")}
    got = ci_sources._pages(lambda u: (200, *pages[u]), "https://api.github.com/a", "jobs")
    assert [j["id"] for j in got] == [1, 2]
    with pytest.raises(ci_sources.CiError, match="unexpected URL"):
        ci_sources.github_http("t")("https://evil.example/x")


def test_billing_month_as_reported(tmp_path):
    path, _ = synced(tmp_path)
    m = ci_sources.load_cache(path)["billing"]["x"]["2026-11"]
    assert m["account"]["minutes"] == pytest.approx(6200)  # storage and Copilot are not minutes
    assert m["account"]["gross"] == pytest.approx(37.2012) and m["account"]["net"] == pytest.approx(19.2)
    assert m["repos"]["summit-orders"]["net"] == 0.0 and "" not in m["repos"]  # Copilot item dropped


def test_billing_without_access_is_unavailable_not_zero(tmp_path):
    http = FakeGitHub({f"{API}/users/x/settings/billing/usage?year=2026&month=11": (403, "")})
    path, st = synced(tmp_path, http)
    assert st[-1].status == "unavailable" and "x" in st[-1].detail
    assert ci_sources.load_cache(path)["billing"] == {"x": {}}


# ----------------------------------------------------------------------------- attribution

def test_attribute_per_project_local_day_billed_and_week(tmp_path):
    path, _ = synced(tmp_path)
    res = ci_cost.attribute(ci_sources.jobs_of(ci_sources.load_cache(path)), projects(), PR, NOW.timestamp())
    pc = res.projects["summit"]
    assert pc.minutes == pytest.approx(19)  # 3 + 1 + 5 + 0 (skipped) + 7 (self-hosted) + 3 (larger runner)
    assert pc.usd == pytest.approx(3 * 0.006 + 1 * 0.006 + 5 * 0.010)
    assert pc.unpriced_minutes == pytest.approx(3) and pc.by_sku[SELF_HOSTED] == pytest.approx(7)
    assert pc.billed_usd == pytest.approx(pc.usd) and pc.week_usd == pytest.approx(pc.usd)  # week from Mon 16.11
    # jobs that ended 23:05 UTC on 21.11 belong to 22.11 in Warsaw
    assert set(d for k, d in res.days if k == "summit") == {"2026-11-20", "2026-11-22"}
    assert res.projects["acme"].minutes == 0  # no repos: nothing


def test_shared_repo_splits_and_public_repo_is_free():
    shared = {"acme": {"repos": ["github.com/x/summit-orders"]}}
    jobs = [Job("x/summit-orders", 1, NOW.timestamp() - 3600, NOW.timestamp() - 3000, "actions_linux")]
    res = ci_cost.attribute(jobs, projects(**shared), PR, NOW.timestamp())
    assert res.projects["acme"].usd == pytest.approx(0.03) == pytest.approx(res.projects["summit"].usd)
    assert res.projects["acme"].minutes + res.projects["summit"].minutes == pytest.approx(10)
    pub = [Job("x/summit-orders", 1, NOW.timestamp() - 600, NOW.timestamp() - 300, "actions_linux", private=False)]
    pc = ci_cost.attribute(pub, projects(), PR, NOW.timestamp()).projects["summit"]
    assert pc.usd == 0.0 and pc.minutes == 5 and pc.public_repos == ["x/summit-orders"]


def test_before_start_is_not_billed_and_future_is_dropped():
    start = ts(PROJECTS["summit"]["start"])
    jobs = [Job("x/summit-orders", 1, start - 7200, start - 3600, "actions_linux"),
            Job("x/summit-orders", 2, NOW.timestamp() + 60, NOW.timestamp() + 120, "actions_linux")]
    pc = ci_cost.attribute(jobs, projects(), PR, NOW.timestamp()).projects["summit"]
    assert pc.minutes == 60 and pc.billed_minutes == 0  # before start: shown, not billed
    assert pc.week_minutes == 60  # start (Thu 19.11) is inside the week from Mon 16.11


# ----------------------------------------------------------------------------- report, CLI, GUI

def test_report_section_and_csv_columns(env, tmp_path, monkeypatch):
    path, _ = synced(tmp_path)
    monkeypatch.setattr(ci_sources, "cache_path", lambda: path)
    write_session(env.root, slug_of(SUMMIT_CWD), "s.jsonl",
                  [user(T0, "go"), assistant(T0 + timedelta(minutes=20), end=True)])  # billed row on 2026-11-20
    snap = run()
    res, st = ci_sources.ci_cost_for(snap)
    assert res is not None and st[0].status == "ok"
    md = "\n".join(report.ci_markdown(snap.projects["summit"], res))
    assert "Koszt GitHub Actions" in md and "| rozliczany (od startu) | 19 | $0.07 |" in md
    assert "**netto $19.20**" in md and "repo `x/summit-orders`: 1200 min" in md
    assert "darmowa pula planu" in md and "Bez ceny: 3 min" in md
    rows = list(csv.reader(io.StringIO(report.to_billed_csv(report.billed_rows(snap.rows, "summit"), None, res))))
    i = rows[0].index("ci_minutes")
    assert rows[0][i:] == ["ci_minutes", "ci_list_usd"] and rows[-1][0] == "TOTAL"
    day = next(r for r in rows if r[0] == "2026-11-20")
    assert day[i:] == ["9", "0.07"]  # 3 + 1 + 5 + 0 minutes, $0.018 + $0.006 + $0.05
    assert sum(int(r[i]) for r in rows[1:-1]) == int(rows[-1][i])  # TOTAL = sum of the rows shown
    assert sum(float(r[i + 1]) for r in rows[1:-1]) == pytest.approx(float(rows[-1][i + 1]))
    gap = report.DayRow(**{**day_row_fields(rows, snap), "date": "2026-11-01"})  # before the cache: a gap
    assert report._ci_cells(res, [gap]) == ["", ""]
    acme = report.DayRow(**{**day_row_fields(rows, snap), "project": "acme"})  # project without repos
    assert report._ci_cells(res, [acme]) == ["", ""]
    plain = list(csv.reader(io.StringIO(report.to_billed_csv(report.billed_rows(snap.rows, "summit")))))
    assert plain[-1][i:] == ["", ""]  # no CI data -> empty, never a made-up 0


def day_row_fields(rows, snap) -> dict:
    r = next(x for x in snap.rows if x.project == "summit" and x.date == "2026-11-20")
    return dict(vars(r))


def test_no_cache_means_no_ci_section_and_a_status(env, tmp_path, monkeypatch):
    monkeypatch.setattr(ci_sources, "cache_path", lambda: tmp_path / "missing.json")
    res, st = ci_sources.ci_cost_for(run())
    assert res is None and st[0].status == "unavailable" and "ci-sync" in st[0].detail


def test_billing_unknown_is_marked_uncertain(env, tmp_path, monkeypatch):
    http = FakeGitHub({f"{API}/users/x/settings/billing/usage?year=2026&month=11": (403, "")})
    path, _ = synced(tmp_path, http)
    monkeypatch.setattr(ci_sources, "cache_path", lambda: path)
    snap = run()
    res, _ = ci_sources.ci_cost_for(snap)
    assert res is not None and "[NIEPEWNE" in "\n".join(report.ci_markdown(snap.projects["summit"], res))


def test_cli_ci_sync_needs_a_token(env, monkeypatch, capsys):
    for k in ("GITHUB_Token", "GITHUB_TOKEN", "GH_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    assert cli.main(["ci-sync"]) == 2 and "Brak tokenu" in capsys.readouterr().err


def test_cli_ci_sync_default_since_is_earliest_start_or_30_days(env, monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(ci_sources, "cache_path", lambda: tmp_path / "c.json")
    seen = {}
    monkeypatch.setattr(ci_sources, "run_sync", lambda repos, since, http, path=None, now=None:
                        seen.update(repos=repos, since=since) or [])
    assert cli.main(["ci-sync", "--repo", "github.com/X/Other"]) == 0
    today = datetime.now(UTC).date()
    assert seen["repos"] == ["x/other", "x/summit-orders"]
    assert seen["since"] == min(date(2026, 11, 19), today - timedelta(days=cli.CI_DAYS))


def test_cli_ci_sync_fetches_and_prints_window(env, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(ci_sources, "github_http", lambda token: FakeGitHub())
    monkeypatch.setattr(ci_sources, "cache_path", lambda: tmp_path / "c.json")
    monkeypatch.setattr(ci_sources, "run_sync", lambda repos, since, http, path=None, now=None:
                        _real_run_sync(repos, SINCE, http, tmp_path / "c.json", NOW.timestamp()))
    code = cli.main(["ci-sync", "--days", "9999"])
    out = capsys.readouterr().out
    assert code == 0 and "x/summit-orders: 19 min, cena listowa $0.07, bez ceny 3 min" in out


_real_run_sync = ci_sources.run_sync


def test_gui_ci_view(env, tmp_path):
    path, _ = synced(tmp_path)
    app = ui.App(snapshot_fn=lambda now: run(), now_fn=lambda: NOW.timestamp(),
                 ci_fn=lambda snap: ci_sources.ci_cost_for(snap, path))
    v = app.ci_view()
    st = next(p for p in v["projects"] if p["key"] == "summit")
    assert v["ok"] and st["minutes"] == 19 and st["has_repos"] and v["billing"]["x"]["2026-11"]["net"] == 19.2
    empty = ui.App(snapshot_fn=lambda now: run(), now_fn=lambda: NOW.timestamp(), ci_fn=lambda s: (None, []))
    assert empty.ci_view()["ok"] is False


def test_week_starts_monday_in_project_time_zone():
    p = projects()["summit"]
    wk = datetime.fromtimestamp(ci_cost.week_start(p, NOW.timestamp()), UTC).astimezone(p.tz)
    assert (wk.weekday(), wk.hour, wk.date().isoformat()) == (0, 0, "2026-11-16")


# ----------------------------------------------------------------------------- review fixes (pg-review 2026-11-28)

def test_later_since_keeps_older_cached_runs(tmp_path):
    path, _ = synced(tmp_path)
    later = FakeGitHub({"/actions/runs?created=2026-11-21..2026-11-22": (200, str(tmp_path / "empty.json"))})
    (tmp_path / "empty.json").write_text('{"workflow_runs": []}', encoding="utf-8")
    ci_sources.run_sync(["x/summit-orders"], date(2026, 11, 22), later, path, NOW.timestamp())
    cache = ci_sources.load_cache(path)
    assert "101" in cache["repos"]["x/summit-orders"]["runs"]  # ended 20.11, before the new since: kept
    assert ci_sources.coverage(cache)["x/summit-orders"] == ("2026-11-19", "2026-11-22")  # never narrows


def test_failure_half_way_keeps_what_was_read(tmp_path):
    http = FakeGitHub({"/actions/runs/102/jobs?filter=all": (429, "")})
    path, st = synced(tmp_path, http)
    assert st[0].status == "error" and "częściowo" in st[0].detail
    runs = ci_sources.load_cache(path)["repos"]["x/summit-orders"]["runs"]
    assert set(runs) == {"101"}  # run 101 was read before the failure and is saved
    again = FakeGitHub()
    ci_sources.run_sync(["x/summit-orders"], SINCE, again, path, NOW.timestamp())
    assert [u for u in again.calls if "/jobs" in u] == [f"{API}/repos/x/summit-orders/actions/runs/102/jobs"
                                                        "?filter=all&per_page=100"]


def test_failed_billing_month_keeps_cached_months(tmp_path):
    old = {"x": {"2026-10": {"account": {"net": 1.0}, "repos": {}}, "2026-11": {"account": {"net": 2.0}, "repos": {}}}}
    http = FakeGitHub({f"{API}/users/x/settings/billing/usage?year=2026&month=11": (500, "")})
    out, missing = ci_sources.sync_billing(http, ["x"], date(2026, 10, 1), date(2026, 11, 22), old)
    assert missing == ["x"] and out["x"] == old["x"]


def test_redirect_off_api_host_is_refused_and_network_errors_are_ci_errors(monkeypatch):
    h = ci_sources._SameHostRedirect()
    with pytest.raises(ci_sources.CiError, match="redirect"):
        h.redirect_request(ci_sources.urllib.request.Request(f"{API}/x"), io.BytesIO(), 302, "Found",
                           http.client.HTTPMessage(), "https://evil.example/steal")

    class Boom:
        def open(self, req, timeout):
            assert req.get_header("Authorization") == "Bearer t" and timeout == ci_sources.TIMEOUT_S
            raise ci_sources.urllib.error.URLError("down")

    monkeypatch.setattr(ci_sources.urllib.request, "build_opener", lambda *a: Boom())
    with pytest.raises(ci_sources.CiError, match="network: URLError"):
        ci_sources.github_http("t")(f"{API}/repos/x/y")


def test_partial_sync_does_not_extend_coverage(tmp_path):
    http = FakeGitHub({"/actions/runs/102/jobs?filter=all": (429, "")})
    path, _ = synced(tmp_path, http)
    assert "x/summit-orders" not in ci_sources.coverage(ci_sources.load_cache(path))  # unread days = gap
    res = ci_cost.attribute([], projects(), PR, NOW.timestamp(), repo_coverage={})
    assert not res.has_data("summit", "2026-11-22")


def test_repo_added_later_is_a_gap_until_synced():
    two = projects(summit={"repos": ["github.com/x/summit-orders", "github.com/x/web"]})
    cov = {"x/summit-orders": ("2026-01-01", "2026-11-22")}
    res = ci_cost.attribute([], two, PR, NOW.timestamp(), repo_coverage=cov)
    assert not res.has_data("summit", "2026-11-20")  # x/web never read: no measured 0
    cov["x/web"] = ("2026-11-01", "2026-11-22")
    res = ci_cost.attribute([], two, PR, NOW.timestamp(), repo_coverage=cov)
    assert res.has_data("summit", "2026-11-20") and not res.has_data("summit", "2026-10-31")


def test_coverage_joins_only_touching_ranges():
    old = {"covered": ["2026-11-01", "2026-11-10"]}
    assert ci_sources._covered(old, date(2026, 11, 11), date(2026, 11, 20)) == ["2026-11-01", "2026-11-20"]
    assert ci_sources._covered(old, date(2026, 11, 15), date(2026, 11, 20)) == ["2026-11-15", "2026-11-20"]


def test_running_month_is_fetched_again_until_final(tmp_path):
    path, _ = synced(tmp_path)
    nov = ci_sources.load_cache(path)["billing"]["x"]["2026-11"]
    assert nov["final"] is False and nov["fetched"] == "2026-11-22"
    http = FakeGitHub()
    out, _ = ci_sources.sync_billing(http, ["x"], date(2026, 11, 1), date(2026, 12, 5),
                                     ci_sources.load_cache(path)["billing"])
    assert any("month=11" in u for u in http.calls) and out["x"]["2026-11"]["final"] is True
    again = FakeGitHub()
    ci_sources.sync_billing(again, ["x"], date(2026, 11, 1), date(2026, 12, 5), out)
    assert not any("month=11" in u for u in again.calls)  # final: asked once


def test_later_since_never_drops_a_cached_run(tmp_path):
    lo = ts("2026-11-10T00:00:00Z")
    old = {"private": True, "covered": ["2026-11-01", "2026-11-20"],
           "runs": {"7": {"sig": "s", "jobs": [[1, lo + 60, lo + 1860, "actions_linux"]]}}}  # queued over midnight
    http = FakeGitHub({"/actions/runs?created=": (200, "")})
    res = ci_sources.sync_repo(lambda u: (200, b'{"workflow_runs": []}', "") if "/actions/runs?" in u else http(u),
                               "x/summit-orders", date(2026, 11, 10), date(2026, 11, 20), old)
    assert "7" in res.entry["runs"] and res.entry["covered"] == ["2026-11-01", "2026-11-20"]


def test_listing_looks_one_day_back_for_runs_ending_on_the_first_day(tmp_path):
    http = FakeGitHub()
    synced(tmp_path, http)
    assert any("created=2026-11-18..2026-11-22" in u for u in http.calls)  # since = 19.11


@pytest.mark.parametrize("frag", ["github.com/../user", "github.com/x/..", "github.com/./x"])
def test_dot_segments_are_not_repos(frag):
    assert ci_cost.repo_of(frag) is None
    r = frag.removeprefix("github.com/")
    assert not ci_sources._REPO_RE.match(r)


def test_unreadable_cache_rows_are_counted(env, tmp_path):
    path, _ = synced(tmp_path)
    cache = json.loads(path.read_text(encoding="utf-8"))
    cache["repos"]["x/summit-orders"]["runs"]["101"]["jobs"].append(["bad"])
    path.write_text(json.dumps(cache), encoding="utf-8")
    _, st = ci_sources.ci_cost_for(run(), path)
    assert "1 nieczytelnych" in st[0].detail


def test_ci_never_changes_billed_columns(env, tmp_path):
    path, _ = synced(tmp_path)
    write_session(env.root, slug_of(SUMMIT_CWD), "s.jsonl",
                  [user(T0, "go"), assistant(T0 + timedelta(minutes=20), end=True)])
    snap = run()
    res, _ = ci_sources.ci_cost_for(snap, path)
    rows = report.billed_rows(snap.rows, "summit")
    with_ci = list(csv.reader(io.StringIO(report.to_billed_csv(rows, None, res))))
    without = list(csv.reader(io.StringIO(report.to_billed_csv(rows))))
    i = with_ci[0].index("ci_minutes")
    assert [r[:i] for r in with_ci] == [r[:i] for r in without]  # hours, flags, cost: identical with CI on/off


def test_gui_reads_the_cache_once_per_snapshot(env, tmp_path):
    path, _ = synced(tmp_path)
    calls = []
    snap = run()
    app = ui.App(snapshot_fn=lambda now: snap, now_fn=lambda: NOW.timestamp(),
                 ci_fn=lambda s: calls.append(1) or ci_sources.ci_cost_for(s, path))
    app.ci_view()
    app.ci_view()
    assert len(calls) == 1


# ----------------------------------------------------------------------------- r3 review fixes

def test_capped_week_keeps_runs_and_does_not_extend_coverage(tmp_path, monkeypatch):
    monkeypatch.setattr(ci_sources, "RUN_PAGE_CAP", 3)  # the fixture week lists 3 runs = "hit the cap"
    path, st = synced(tmp_path)
    assert st[0].status == "error" and "limit API" in st[0].detail
    cache = ci_sources.load_cache(path)
    assert "x/summit-orders" not in ci_sources.coverage(cache)  # runs past the cap were never listed
    assert len(ci_sources.jobs_of(cache)) == 6  # what was read is kept


def test_run_in_progress_bounds_coverage_and_keeps_cached_attempt(tmp_path):
    path, _ = synced(tmp_path)
    cache = ci_sources.load_cache(path)
    assert ci_sources.coverage(cache)["x/summit-orders"] == ("2026-11-19", "2026-11-21")  # 103 started 22.11
    runs = json.loads((FIX / "runs.json").read_text(encoding="utf-8"))
    runs["workflow_runs"][0]["status"] = "in_progress"  # 101 re-run: a new attempt is running now
    (tmp_path / "runs-open.json").write_text(json.dumps(runs), encoding="utf-8")
    again = FakeGitHub({"/actions/runs?created=2026-11-18..2026-11-22": (200, str(tmp_path / "runs-open.json"))})
    ci_sources.run_sync(["x/summit-orders"], SINCE, again, path, NOW.timestamp())
    cache = ci_sources.load_cache(path)
    assert "101" in cache["repos"]["x/summit-orders"]["runs"]  # the finished attempt stays until the new one ends
    assert ci_sources.coverage(cache)["x/summit-orders"] == ("2026-11-19", "2026-11-21")


def test_billing_with_a_non_number_is_an_error_not_a_crash(tmp_path):
    bad = json.loads((FIX / "billing-2026-11.json").read_text(encoding="utf-8"))
    bad["usageItems"][0]["netAmount"] = "n/a"
    (tmp_path / "bad.json").write_text(json.dumps(bad), encoding="utf-8")
    http = FakeGitHub({f"{API}/users/x/settings/billing/usage?year=2026&month=11": (200, str(tmp_path / "bad.json"))})
    _, st = synced(tmp_path, http)
    assert st[0].status == "ok" and st[1].status == "error" and "not a number" in st[1].detail


@pytest.mark.parametrize(("tz", "rng"), [
    ("UTC", ("2026-11-01", "2026-11-22")),
    ("Europe/Warsaw", ("2026-11-02", "2026-11-22")),  # local 1.11 began 31.10 23:00 UTC: partly unread
    ("America/New_York", ("2026-11-01", "2026-11-21")),  # local 22.11 ends 23.11 05:00 UTC: partly unread
])
def test_coverage_is_whole_local_days(tz, rng):
    p = projects(summit={"timezone": tz})
    res = ci_cost.attribute([], p, PR, NOW.timestamp(), repo_coverage={"x/summit-orders": ("2026-11-01",
                                                                                           "2026-11-22")})
    assert res.covered["summit"] == rng


@pytest.mark.parametrize("args", [["ci-sync", "--days", "0"], ["ci-sync", "--since", "2026-13-01"]])
def test_ci_sync_rejects_bad_arguments(args, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(args)
    assert e.value.code == 2


def test_coverage_never_bridges_a_gap_before_the_old_range():
    old = {"covered": ["2026-11-19", "2026-11-21"]}
    assert ci_sources._covered(old, date(2026, 11, 1), date(2026, 11, 4)) == ["2026-11-01", "2026-11-04"]
    assert ci_sources._covered(old, date(2026, 11, 1), date(2026, 11, 18)) == ["2026-11-01", "2026-11-21"]
