#!/usr/bin/env python3
"""Run worktime on the made-up sessions in this folder, without touching your own setup.

    python3 examples/demo/run.py            # hours per client for the two invented clients
    python3 examples/demo/run.py ui --open  # the window (then: run.py ui stop)

Everything it writes goes to <temp folder>/worktime-demo. No scheduler, no config, no network.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

DEMO = Path(__file__).resolve().parent


def demo_env(out: Path) -> dict[str, str]:
    """The whole environment of one demo run: every worktime location points away from the real one."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("WORKTIME_")}
    env.update(WORKTIME_HOME=str(out / "home"), WORKTIME_DATA=str(out / "data"), WORKTIME_STATE=str(out / "state"),
               WORKTIME_CONFIG=str(DEMO / "config"), WORKTIME_TRANSCRIPTS=str(DEMO / "transcripts"),
               WORKTIME_NO_NOTIFY="1")
    return env


def main(argv: list[str]) -> int:
    out = Path(tempfile.gettempdir()) / "worktime-demo"
    command = argv or ["report", "--no-freeze"]
    return subprocess.call([sys.executable, "-m", "worktime", *command], cwd=DEMO.parents[1], env=demo_env(out))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
