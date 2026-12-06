"""The desktop shortcut runs bin/worktime-ui; every `worktime ...` call in it must parse with the current CLI.

Regression: the shortcut kept calling `worktime ui --project summit` after the CLI dropped --project for `ui`,
so clicking the icon started nothing (2026-11-21).
"""

import re
import shlex
from pathlib import Path

import pytest

from worktime.cli import build_parser

SCRIPT = Path(__file__).resolve().parent.parent / "bin" / "worktime-ui"


def _worktime_calls() -> list[list[str]]:
    calls = []
    for line in SCRIPT.read_text(encoding="utf-8").splitlines():
        m = re.search(r"python3 -m worktime (.+?)(?:;|\bthen\b|$)", line)
        if m:
            calls.append(shlex.split(m.group(1)))
    return calls


def test_script_calls_worktime():
    assert _worktime_calls(), "launcher no longer calls the worktime CLI"


@pytest.mark.parametrize("argv", _worktime_calls())
def test_launcher_args_parse(argv):
    build_parser().parse_args(argv)  # SystemExit on unknown args -> test fails
