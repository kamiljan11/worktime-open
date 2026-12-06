"""Forward compatibility of machine.json (incident 2026-11-21, ADR-0006 › Zgodność w przód).

A newer worktime (a branch or a later release) may add a top-level key to machine.json. An older worktime on the same
machine must keep working: it ignores the key, writes it back unchanged, and the doctor shows it. Typos inside known
blocks and a newer `schema_version` stay hard errors.
"""

from __future__ import annotations

import json

import pytest

from tests.conftest import NOW
from worktime import config as cfg
from worktime import doctor
from worktime.cli import main

# The top-level keys PR #1 (the version installed on 2026-11-21) accepts: everything this branch knows minus `activity`.
PR1_MACHINE_KEYS = cfg.MACHINE_KEYS - {"activity"}


def test_unknown_top_level_key_is_kept_not_an_error():
    m = cfg.machine_from_dict({"person": "kamil", "focus": {"db": "x"}, "future_flag": True})
    assert m.person == "kamil" and m.extra == {"focus": {"db": "x"}, "future_flag": True}
    back = cfg.machine_to_dict(m)
    assert back["focus"] == {"db": "x"} and back["future_flag"] is True  # an older rewrite does not delete them
    assert cfg.machine_from_dict(back).extra == m.extra


def test_typo_inside_a_known_block_is_still_an_error():
    with pytest.raises(cfg.ConfigError, match="unknown key"):
        cfg.machine_from_dict({"person": "kamil", "sync": {"remotee": "x"}})
    with pytest.raises(cfg.ConfigError, match="unknown key"):
        cfg.machine_from_dict({"person": "kamil", "activity": {"mails": []}})


def test_newer_schema_version_is_still_refused():
    with pytest.raises(cfg.ConfigError, match="schema_version"):
        cfg.machine_from_dict({"schema_version": 2, "person": "kamil"})


def test_writing_without_activity_adds_no_key_the_older_version_rejects():
    """The incident: this branch must not write a key PR #1 refuses unless the person turned the feature on."""
    m = cfg.machine_from_dict({"person": "kamil"})
    d = cfg.machine_to_dict(m)
    assert "activity" not in d
    assert set(d) <= PR1_MACHINE_KEYS


def test_doctor_and_report_run_with_a_key_from_a_newer_version(env, tmp_path):
    env.machine(focus_sampler={"interval_s": 60})
    rep = doctor.report(now=NOW.timestamp())
    conf = [c for c in rep["sources"] if c["name"] == "konfiguracja"]
    assert conf and conf[0]["status"] == "warn" and "focus_sampler" in conf[0]["detail"]
    assert main(["report", "--project", "summit", "--out", str(tmp_path / "out"), "--no-freeze"]) == 0
    written = json.loads((tmp_path / "config" / "machine.json").read_text(encoding="utf-8"))
    assert written["focus_sampler"] == {"interval_s": 60}


def test_project_without_domains_is_written_without_the_key():
    """`project add/archive` rewrites project files; without domains they stay readable by the version before them."""
    p = cfg.project_from_dict({"key": "acme", "client": "Acme", "start": "2026-11-01T00:00:00Z"}, "acme.json")
    assert "domains" not in cfg.project_to_dict(p)
    q = cfg.project_from_dict({**cfg.project_to_dict(p), "domains": ["acme.com"]}, "acme.json")
    assert cfg.project_to_dict(q)["domains"] == ["acme.com"]
