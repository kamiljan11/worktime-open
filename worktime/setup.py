"""`worktime setup --person <key>`: one command that makes this machine count for that person (brief 16-18).

Idempotent: running it again keeps existing machine.json values and only fills what is missing.
Steps (each printed; `--dry-run` prints them without doing anything):
  1. machine.json: person, machine id, onboarded_at (first setup only), git authors from team.json,
     local checkouts of every project the person is a member of (auto-detected by folder name / git remote);
  2. backfill: measures the past (from the project start) and stores it as a PROPOSAL - nothing is billed until
     the person accepts it in the UI tab "Propozycja do akceptacji" or with `worktime proposal accept`;
  3. desktop shortcut "Czas pracy" (Linux .desktop, Windows .lnk -> Edge app window; none on macOS);
  4. watchdog: systemd user timers (Linux) / Task Scheduler task (Windows) / launchd agents (macOS),
     every 15 min + daily report. Linux without systemd: setup fails and says how to schedule by hand
     (docs/PORTING.md); it never reports success without a scheduler.
Uninstall: see RUNBOOK.md ("Odinstalowanie").
"""

from __future__ import annotations

import json
import os
import plistlib
import re
import shlex
import shutil
import socket
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

from . import config as cfg
from .fsutil import atomic_write
from .schema import SCHEMA_VERSION

SKIP_DIRS = {"node_modules", ".git", ".venv", "venv", "__pycache__", ".cache", "AppData", "Library", ".local",
             "snap", ".npm", ".cargo", "dist", "build", ".claude"}
MAX_DEPTH = 4
UNITS = ("worktime-sync.service", "worktime-sync.timer", "worktime-report.service", "worktime-report.timer",
         "worktime-net.service", "worktime-net.timer", "worktime-failure.service")
_URL_RE = re.compile(r"url\s*=\s*(\S+)")
_ORIGIN_RE = re.compile(r'\[remote\s+"origin"\]([^\[]*)')  # the origin section; other remotes are forks/mirrors


def default_scan_roots() -> list[Path]:
    home = Path.home()
    cands = [home / "src", home / "code", home / "projects", home / "Documents", home / "source" / "repos",
             home / "repos", home / "dev", home]
    return [p for p in cands if p.is_dir()]


def _walk(root: Path, depth: int = 0) -> Iterator[Path]:
    if depth > MAX_DEPTH:
        return
    try:
        children = sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink())
    except OSError:
        return
    for c in children:
        if c.name in SKIP_DIRS or (c.name.startswith(".") and c.name != ".git"):
            continue
        yield c
        yield from _walk(c, depth + 1)


def _remote_url(repo: Path) -> str:
    try:
        text = (repo / ".git" / "config").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    sec = _ORIGIN_RE.search(text)
    m = _URL_RE.search(sec.group(1) if sec else text)
    return norm_remote(m.group(1)) if m else ""


def norm_remote(url: str) -> str:
    """git@github.com:o/r.git, https://github.com/o/r -> github.com/o/r (case-insensitive compare)."""
    u = url.strip().lower().split("://", 1)[-1]
    u = u.split("@", 1)[-1] if "@" in u.split("/", 1)[0] else u
    u = u.replace(":", "/", 1)
    while True:  # 'o/r.git/', 'o/r/' and 'o/r.git' all mean o/r to git
        v = u.rstrip("/").removesuffix(".git")
        if v == u:
            return u
        u = v


def detect_paths(projects: dict[str, cfg.Project], roots: list[Path]) -> dict[str, list[str]]:
    """Folders that are a project's checkout: exact folder name in path_names, or a git remote in repos."""
    out: dict[str, list[str]] = {}
    want: dict[str, tuple[set[str], set[str]]] = {}
    for p in projects.values():
        want[p.key] = ({n.lower() for n in p.path_names}, {norm_remote(r) for r in p.repos})
        for per in p.prior_periods:
            if per.path_names:
                want[f"{p.key}~{per.key}"] = ({n.lower() for n in per.path_names}, set())
    seen: set[Path] = set()
    for root in roots:
        for d in _walk(root):
            if d in seen or not (d / ".git").exists():
                continue
            seen.add(d)
            url = _remote_url(d)
            for key, (names, repos) in want.items():
                if d.name.lower() in names or (url and url in repos):  # exact: o/app != o/app-old
                    out.setdefault(key, [])
                    if str(d) not in out[key]:
                        out[key].append(str(d))
    return out


def _parse_paths(items: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for it in items:
        key, sep, path = it.partition("=")
        if not sep or not key or not path:
            raise cfg.ConfigError(f"--project-path oczekuje KLUCZ=ŚCIEŻKA, jest {it!r}")
        out.setdefault(key, []).append(str(Path(path).expanduser().resolve()))
    return out


def build_machine(person: str, existing: dict | None, team: cfg.Team, projects: dict[str, cfg.Project],
                  detected: dict[str, list[str]], explicit: dict[str, list[str]], remote: str,
                  now: datetime, auto_update: bool = False) -> dict:
    if person not in team.persons:
        raise cfg.ConfigError(f"osoby {person!r} nie ma w team.json (znane: {', '.join(sorted(team.persons))}); "
                              "dodaj siebie do team.json › persons (wzór: examples/team.json, AGENTS.md)")
    m = dict(existing or {})
    if m.get("person") and m["person"] != person:
        raise cfg.ConfigError(f"ta maszyna jest już skonfigurowana dla {m['person']!r}; zmiana osoby = "
                              "usuń machine.json świadomie (RUNBOOK)")
    m.update({"schema_version": SCHEMA_VERSION, "person": person})
    m.setdefault("machine_id", f"{person}-{socket.gethostname()}".lower())
    if existing is None:  # first setup: the past becomes a proposal; an existing file keeps its value (even null)
        m["onboarded_at"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    m.setdefault("git_authors", list(team.persons[person].git_authors))
    paths = {k: list(v) for k, v in (m.get("project_paths") or {}).items()}
    mine = {k for k, p in projects.items() if not p.members or person in p.members}
    for key, vals in [*detected.items(), *explicit.items()]:
        if key.split("~")[0] not in mine:
            continue
        cur = paths.setdefault(key, [])
        cur += [v for v in vals if v not in cur]
    m["project_paths"] = paths
    sync = dict(m.get("sync") or {})
    if remote:
        sync["remote"] = remote
    sync.setdefault("branch", "data")
    sync.setdefault("enabled", bool(sync.get("remote")))
    m["sync"] = sync
    if auto_update:
        m["auto_update"] = True  # explicit: also from an upstream that is not the team's repo (autoupdate.py)
    cfg.machine_from_dict(m)  # validate before writing
    return m


# ---------------------------------------------------------------- shortcut + scheduler


def python_exe() -> str:
    """The interpreter that runs now (resolved at install time, not /usr/bin/python3 hardcoded; FIXLIST 22)."""
    exe = sys.executable
    if sys.platform == "win32" and exe.lower().endswith("python.exe"):
        w = Path(exe).with_name("pythonw.exe")
        if w.is_file():
            return str(w)
    return exe


def _desktop_arg(path: Path) -> str:
    """Quoted argument for a .desktop Exec= line (freedesktop Desktop Entry spec, "Exec key")."""
    q = str(path)
    for ch in ("\\", '"', "`", "$"):
        q = q.replace(ch, "\\" + ch)
    # the string-level escape (\\ -> \\\\) applies before the quoting rule, so the backslashes are doubled again
    return f'"{q}"'.replace("\\", "\\\\").replace("%", "%%")


def _systemd_arg(value: str) -> str:
    """Double-quoted word for systemd Environment=/ExecStart= (systemd.syntax quoting); plain words stay as is."""
    if not any(c.isspace() or c in '"\'\\' for c in value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _ps_str(value: object) -> str:
    """PowerShell single-quoted string literal ('' escapes a quote, e.g. a profile path like O'Neil)."""
    return "'" + str(value).replace("'", "''") + "'"


def desktop_entry(repo: Path) -> str:
    return (
        "[Desktop Entry]\nType=Application\nName=Czas pracy\n"
        "Comment=Godziny Twoje i agentów per firma, wpisy ręczne, propozycje (lokalnie)\n"
        f"Exec={_desktop_arg(repo / 'bin' / 'worktime-ui')}\n"
        "Icon=appointment-soon\nTerminal=false\nCategories=Office;\n"
        "Actions=stop;\n\n[Desktop Action stop]\nName=Zatrzymaj serwer\n"
        f"Exec={_desktop_arg(repo / 'bin' / 'worktime-ui')} stop\n"
    )


def lnk_script(repo: Path, desktop: Path, python: str | None = None) -> str:
    """Windows shortcut straight to pythonw.exe -m worktime ui --open (no console window, no .cmd wrapper:
    `-m` puts the working directory = repo on sys.path, and the launcher passes PYTHONPATH to the server)."""
    target = python or python_exe()
    return (
        f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut({_ps_str(desktop / 'Czas pracy.lnk')});"
        f"$s.TargetPath={_ps_str(target)};$s.Arguments='-m worktime ui --open';"
        f"$s.WorkingDirectory={_ps_str(repo)};$s.WindowStyle=7;"
        "$s.IconLocation='shell32.dll,265';$s.Description='Czas pracy';$s.Save()"
    )


def wrapper_words(wrapper: str) -> str:
    """Wrapper command (e.g. a secret bridge) as ExecStart words: `~` expanded (systemd does not), each word quoted,
    `%` (specifier) and `$` (variable) doubled so systemd passes them literally. Empty string = no wrapper.
    Raises ValueError on unbalanced quotes or control characters such as a newline, which would end ExecStart= and
    start a new unit directive (run_cli turns it into an error message)."""
    if any(ord(c) < 32 or ord(c) == 127 for c in wrapper):
        raise ValueError("control character (e.g. newline) not allowed")
    words = [os.path.expanduser(w) for w in shlex.split(wrapper)]
    return " ".join(_systemd_arg(w).replace("%", "%%").replace("$", "$$") for w in words)


def unit_texts(repo: Path, python: str, wrapper: str = "") -> dict[str, str]:
    pre = f"{wrapper_words(wrapper)} " if wrapper.strip() else ""
    env = f"Environment={_systemd_arg(f'PYTHONPATH={repo}')}\nWorkingDirectory={repo}\n"
    python = _systemd_arg(python)
    return {
        "worktime-sync.service": (
            "[Unit]\nDescription=worktime: count, freeze finished days, sync (watchdog)\n"
            "OnFailure=worktime-failure.service\n\n[Service]\nType=oneshot\n" + env
            + f"ExecStart={pre}{python} -m worktime sync\nTimeoutStartSec=900\n"),
        "worktime-sync.timer": (
            "[Unit]\nDescription=worktime watchdog every 15 min\n\n[Timer]\nOnCalendar=*:0/15\n"
            "Persistent=true\nRandomizedDelaySec=60\n\n[Install]\nWantedBy=timers.target\n"),
        "worktime-report.service": (
            "[Unit]\nDescription=worktime daily report (all projects)\nOnFailure=worktime-failure.service\n\n"
            "[Service]\nType=oneshot\n" + env
            + f"ExecStart={pre}{python} -m worktime report --project all\nTimeoutStartSec=900\n"),
        "worktime-report.timer": (
            "[Unit]\nDescription=worktime daily report at 23:50\n\n[Timer]\nOnCalendar=*-*-* 23:50:00\n"
            "Persistent=true\n\n[Install]\nWantedBy=timers.target\n"),
        # connectivity probe for the "stracone przez sieć" section (ADR-0007); a failed probe is data, not a failure
        "worktime-net.service": (
            "[Unit]\nDescription=worktime connectivity probe\n\n[Service]\nType=oneshot\n" + env
            + f"ExecStart={pre}{python} -m worktime net-probe --quiet\nTimeoutStartSec=30\n"),
        "worktime-net.timer": (
            "[Unit]\nDescription=worktime connectivity probe every 5 min\n\n[Timer]\nOnCalendar=*:0/5\n"
            "Persistent=false\n\n[Install]\nWantedBy=timers.target\n"),
        "worktime-failure.service": (
            "[Unit]\nDescription=worktime failure notification\n\n[Service]\nType=oneshot\n"
            "ExecStart=-/usr/bin/notify-send -a \"Czas pracy\" \"Czas pracy: błąd\" "
            "\"Strażnik nie zadziałał - otwórz Czas pracy > Zespół\"\n"),
    }


LAUNCHD_LABEL = "local.worktime"
LAUNCHD_JOBS = (("sync", ["-m", "worktime", "sync"], {"StartInterval": 900}),
                ("report", ["-m", "worktime", "report", "--project", "all"],
                 {"StartCalendarInterval": {"Hour": 23, "Minute": 50}}),
                ("net", ["-m", "worktime", "net-probe", "--quiet"], {"StartInterval": 300}))


def launchd_plists(repo: Path, python: str) -> dict[str, bytes]:
    """macOS per-user LaunchAgents (launchd.plist(5)): same schedule as the systemd timers.
    Generated with plistlib, so no value is ever spliced into XML by hand."""
    logs = Path.home() / "Library" / "Logs"  # exists on every macOS account; launchd does not create folders
    out = {}
    for name, args, when in LAUNCHD_JOBS:
        label = f"{LAUNCHD_LABEL}.{name}"
        doc = {"Label": label, "ProgramArguments": [python, *args], "WorkingDirectory": str(repo),
               "EnvironmentVariables": {"PYTHONPATH": str(repo)}, "RunAtLoad": name == "sync",
               "StandardOutPath": str(logs / f"worktime-{name}.log"),
               "StandardErrorPath": str(logs / f"worktime-{name}.log"), **when}
        out[f"{label}.plist"] = plistlib.dumps(doc)
    return out


def launchd_load_cmd(plist: Path) -> list[str]:
    """Idempotent (re)load: bootout of a job that is not loaded fails, so it is allowed to; bootstrap must work."""
    label = plist.stem
    q = shlex.quote(str(plist))
    return ["sh", "-c", f'launchctl bootout "gui/$(id -u)/{label}" 2>/dev/null; '
                        f'launchctl bootstrap "gui/$(id -u)" {q}']


def windows_task_script(repo: Path, python: str) -> str:
    """Per-user Task Scheduler task: every 15 min, start when available (after sleep), allowed on battery."""
    return (
        f"$a=New-ScheduledTaskAction -Execute {_ps_str(python)} -Argument '-m worktime sync'"
        f" -WorkingDirectory {_ps_str(repo)};"
        "$t=New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 15);"
        "$d=New-ScheduledTaskTrigger -Daily -At 23:50;"
        "$s=New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries"
        " -ExecutionTimeLimit (New-TimeSpan -Minutes 15) -MultipleInstances IgnoreNew;"
        "Register-ScheduledTask -TaskName 'worktime-sync' -Action $a -Trigger $t,$d -Settings $s -Force"
        " -Description 'Czas pracy: liczenie i synchronizacja' | Out-Null"
    )


def _desktop_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"
    try:
        out = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True, timeout=5).stdout.strip()
        if out:
            return Path(out)
    except (OSError, subprocess.SubprocessError):
        pass
    return Path.home() / "Desktop"


def tz_available(name: str = "Europe/Warsaw") -> bool:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        ZoneInfo(name)
        return True
    except ZoneInfoNotFoundError:
        return False


def plan(no_shortcut: bool, no_schedule: bool, wrapper: str = "") -> list[tuple[str, list[str] | None, Path | None,
                                                                              str | None]]:
    """(description, command, file to write, content). Pure: used for --dry-run and by apply()."""
    repo = cfg.REPO_ROOT
    py = python_exe()
    steps: list[tuple[str, list[str] | None, Path | None, str | None]] = []
    if not tz_available():
        # Windows has no system tz database; `tzdata` is the PyPI package from the CPython core team (PEP 615)
        steps.append(("baza stref czasowych (pip install --user tzdata)",
                      [py, "-m", "pip", "install", "--user", "--quiet", "tzdata"], None, None))
    if not no_shortcut:
        desk = _desktop_dir()
        if sys.platform == "darwin":
            pass  # no .desktop on macOS; the window opens with `python3 -m worktime ui --open` (README › macOS)
        elif sys.platform == "win32":
            steps.append(("skrót na pulpicie „Czas pracy” (.lnk)",
                          ["powershell", "-NoProfile", "-NonInteractive", "-Command", lnk_script(repo, desk, py)],
                          None, None))
        else:
            entry = desktop_entry(repo)
            apps = Path.home() / ".local" / "share" / "applications" / "worktime.desktop"
            steps.append(("menu aplikacji: worktime.desktop", None, apps, entry))
            if desk.is_dir():
                steps.append(("skrót na pulpicie „Czas pracy”", None, desk / "worktime.desktop", entry))
                steps.append(("zaufany skrót (GNOME)", ["gio", "set", str(desk / "worktime.desktop"),
                                                       "metadata::trusted", "true"], None, None))
    if not no_schedule:
        if sys.platform == "win32":
            steps.append(("Harmonogram zadań: worktime-sync co 15 min + 23:50",
                          ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                           windows_task_script(repo, py)], None, None))
        elif sys.platform == "darwin":
            adir = Path.home() / "Library" / "LaunchAgents"
            for name, data in launchd_plists(repo, py).items():
                steps.append((f"launchd {name}", None, adir / name, data.decode("utf-8")))
            for name in launchd_plists(repo, py):
                steps.append((f"launchctl bootstrap {name}", launchd_load_cmd(adir / name), None, None))
        else:
            udir = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd" / "user"
            for name, text in unit_texts(repo, py, wrapper).items():
                steps.append((f"jednostka systemd {name}", None, udir / name, text))
            steps.append(("systemctl --user daemon-reload", ["systemctl", "--user", "daemon-reload"], None, None))
            steps.append(("włącz timery", ["systemctl", "--user", "enable", "--now", "worktime-sync.timer",
                                          "worktime-report.timer", "worktime-net.timer"], None, None))
    return steps


# a scheduler is not optional: without it nothing counts after today, so its absence must fail setup
REQUIRED_TOOLS = {
    "systemctl": "ten system nie ma systemd: zaplanuj `python3 -m worktime sync` co 15 min i "
                 "`report --project all` o 23:50 sam (cron, docs/PORTING.md), potem setup z --no-schedule",
    "sh": "brak powłoki sh",
}


def apply(steps, dry: bool) -> list[str]:
    out = []
    for desc, cmd, path, content in steps:
        if dry:
            out.append(f"[plan] {desc}" + (f": {path}" if path else ""))
            continue
        if path is not None and content is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, content)
            if path.suffix == ".desktop":
                path.chmod(0o755)
        if cmd:
            exe = shutil.which(cmd[0])
            if not exe and cmd[0] in REQUIRED_TOOLS:
                out.append(f"[BŁĄD] {desc}: brak {cmd[0]} - {REQUIRED_TOOLS[cmd[0]]}")
                continue
            if not exe:
                out.append(f"[pominięto] {desc}: brak {cmd[0]}")
                continue
            try:
                p = subprocess.run([exe, *cmd[1:]], capture_output=True, text=True, timeout=120)
            except (OSError, subprocess.TimeoutExpired) as exc:
                out.append(f"[BŁĄD] {desc}: {exc}")
                continue
            if p.returncode != 0:
                out.append(f"[BŁĄD] {desc}: {(p.stderr or p.stdout).strip()[-200:]}")
                continue
        out.append(f"[ok] {desc}")
    return out


def run_cli(a) -> int:
    from . import engine

    wrapper = getattr(a, "sync_wrapper", "") or ""
    try:
        wrapper_words(wrapper)
    except ValueError as exc:
        print(f"błąd: --sync-wrapper: {exc}", file=sys.stderr)
        return 2
    team = cfg.load_team()
    projects = cfg.load_projects()
    path = cfg.machine_path()
    existing = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    roots = [Path(r).expanduser() for r in a.scan_root] or default_scan_roots()
    detected = detect_paths(projects, roots)
    m = build_machine(a.person, existing, team, projects, detected, _parse_paths(a.project_path), a.remote,
                      datetime.now(UTC), getattr(a, "auto_update", False))
    if a.remote:  # before anything is written: hours must never go to a public repository
        from . import remote_check

        try:
            warning = remote_check.refuse_public(a.remote)
            if warning:
                print(warning, file=sys.stderr)
        except remote_check.PublicRemoteError as exc:
            print(f"błąd: {exc}", file=sys.stderr)
            return 2
    dry = getattr(a, "dry_run", False)
    print(f"osoba: {a.person}, maszyna: {m['machine_id']}, start liczenia na tej maszynie: "
          f"{m.get('onboarded_at') or 'od startu projektu (właściciel)'}")
    for k, v in m["project_paths"].items():
        print(f"  {k}: {', '.join(v)}")
    missing = [k for k, p in projects.items() if (not p.members or a.person in p.members) and not p.archived
               and k not in m["project_paths"]]
    for k in missing:
        print(f"  UWAGA {k}: nie znaleziono lokalnego repo - podaj --project-path {k}=ŚCIEŻKA "
              "(bez tego liczone są tylko sesje z nazwą folderu projektu)")
    if not dry:
        atomic_write(path, json.dumps(m, ensure_ascii=False, indent=2) + "\n")
        print(f"zapisano {path}")
        snap = engine.run(freeze=True)
        n = len([p for p in snap.proposals if p.kind == "propozycja"])
        print(f"przeszła praca: {n} dni do akceptacji (okno Czas pracy > Propozycja do akceptacji)")
    lines = apply(plan(a.no_shortcut, a.no_schedule, wrapper), dry)
    for line in lines:
        print(line)
    failed = [x for x in lines if x.startswith("[BŁĄD]")]
    if failed:  # e.g. the watchdog was not registered: setup must not look successful
        print(f"setup niekompletny: {len(failed)} krok(ów) z błędem, popraw i uruchom ponownie", file=sys.stderr)
        return 2
    return 0
