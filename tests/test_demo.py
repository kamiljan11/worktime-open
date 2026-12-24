"""The README's first run: sample sessions give both invented clients some hours."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_demo_reports_hours_for_both_clients(tmp_path, monkeypatch):
    for var in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(var, str(tmp_path))
    done = subprocess.run([sys.executable, str(ROOT / "examples" / "demo" / "run.py")],
                          capture_output=True, text=True, encoding="utf-8", timeout=120, check=False)
    assert done.returncode == 0, done.stderr
    for client in ("Acme", "Harbor"):
        line = re.search(rf"^{client}: .*suma (\d+):(\d\d)", done.stdout, re.M)
        assert line, done.stdout
        assert int(line[1]) * 60 + int(line[2]) > 0
    assert (tmp_path / "worktime-demo" / "data" / "reports" / "acme" / "acme-report.md").is_file()
