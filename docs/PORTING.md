# Porting the scheduler to a system setup does not support

`worktime setup` installs a scheduler on Linux with systemd, Windows (Task Scheduler) and macOS (launchd). Everywhere
else it stops with `[BŁĄD] ... brak systemctl` instead of pretending success: without a scheduler nothing is counted,
frozen or synced after today.

What has to run (same on every system; `<repo>` = this checkout, `<python>` = the interpreter that ran setup):

| Job | Command (working directory `<repo>`, env `PYTHONPATH=<repo>`) | When |
|---|---|---|
| watchdog | `<python> -m worktime sync` | every 15 min (also after wake-up if possible) |
| daily report | `<python> -m worktime report --project all` | daily 23:50 |
| network probe (optional) | `<python> -m worktime net-probe --quiet` | every 5 min; skip it if you do not want "stracone przez sieć" |

cron example (Linux without systemd, BSD):

```
*/15 * * * * cd <repo> && PYTHONPATH=<repo> <python> -m worktime sync >> ~/.local/state/worktime/cron.log 2>&1
50 23 * * *  cd <repo> && PYTHONPATH=<repo> <python> -m worktime report --project all >> ~/.local/state/worktime/cron.log 2>&1
```

Then `python3 -m worktime setup --person <key> --no-schedule` (writes `machine.json`, skips the scheduler) and
`python3 -m worktime doctor` (the "strażnik (heartbeat)" line turns OK after the first tick).

Adding real support for a system in code: `worktime/setup.py` › `plan()` picks steps by `sys.platform`; follow the
launchd branch (`launchd_plists`, `launchd_load_cmd`): generate files with a library, never by splicing strings, make
the scheduler command a required tool (`REQUIRED_TOOLS`) so a missing one fails setup, and add tests like
`tests/test_public_ready.py` (plan per platform via `monkeypatch.setattr(sys, "platform", ...)`).
