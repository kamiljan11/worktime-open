"""Companies (projects) shared through the `data` branch, so a new company reaches every machine with the next sync
instead of with the next code release (ADR-0009).

Layout on the data branch: `projects/<key>.json`. Rules:
  * the code checkout keeps `projects/*.json` as the seed; a shared file with the same key is ignored (code wins);
  * a shared file may hold only `SHARED_KEYS`: rule overrides and prior periods stay in reviewed code;
  * one bad shared file is skipped and reported (doctor), it never stops the app (2026-11-22: an old server
    rejected the whole config on one unknown key);
  * a new company is written to the local outbox first (visible at once); the next sync tick commits it to the
    data branch and removes it from the outbox after a successful push;
  * a commit that touched `projects/` must name a team person as author (same check as the person folders). This is
    tamper-evidence against mistakes, not a security boundary: git author names are self-declared. The boundary is
    who has write access to the private data repo (ADR-0009);
  * a company from the data branch counts on this machine only from the moment this machine first saw it
    (`state_dir/shared-seen.json`): a remote file cannot claim past, not yet frozen local time. To bill the past,
    the person adds the company on their own machine (outbox), where the typed start is kept.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

from . import config as cfg
from . import sync
from .attribution import related_domain
from .fsutil import atomic_write, file_lock

DIR = "projects"
MAX_FILE = 64_000
SHARED_KEYS = {"schema_version", "key", "client", "label", "start", "end", "archived", "timezone", "members",
               "repos", "path_names", "keywords", "billing_basis", "domains"}


def outbox_dir() -> Path:
    return cfg.state_dir() / "projects-outbox"


def seen_path() -> Path:
    return cfg.state_dir() / "shared-seen.json"


def _read_seen() -> dict:
    """A broken file is moved aside (`.bad`), never silently overwritten: it holds the typed starts of companies
    added here, and `seen_problem` shows it in doctor."""
    try:
        raw = json.loads(seen_path().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return raw
        raise ValueError("not an object")
    except OSError:
        return {}
    except ValueError:
        try:
            seen_path().replace(seen_path().with_name(seen_path().name + ".bad"))
        except OSError:
            pass
        return {}


def seen_problem() -> str | None:
    bad = seen_path().with_name(seen_path().name + ".bad")
    if bad.exists():
        return (f"{bad} był uszkodzony: starty firm wspólnych liczone od czasu pliku w klonie (dla firmy dodanej "
                "tutaj może to być później niż wpisany start); sprawdź i usuń plik .bad")
    return None


def _seen_lock():
    seen_path().parent.mkdir(parents=True, exist_ok=True)
    return file_lock(seen_path().with_name(seen_path().name + ".lock"))


def _mark_own(key: str, start: datetime | None) -> None:
    """A company added on this machine: its typed start is what this machine "saw", so it is kept after the push.
    None drops the entry (our copy lost a key collision: the winner counts from first seen)."""
    with _seen_lock():
        raw = _read_seen()
        if start is None:
            raw.pop(key, None)
        else:
            raw[key] = start.isoformat()
        atomic_write(seen_path(), json.dumps(raw, sort_keys=True) + "\n")


def _first_seen(keys: list[str], folder: Path, now: float | None = None) -> dict[str, datetime]:
    """key -> first time this machine read the company from the data branch (written once per new key; for a
    company added here: its typed start). Without an entry (new key, lost or broken state file) the stamp is the
    modification time of the file in the local clone: git wrote it on this machine when it first arrived, so a lost
    state file does not move the start to "now"."""
    with _seen_lock():
        return _first_seen_locked(keys, folder, now)


def _first_seen_locked(keys: list[str], folder: Path, now: float | None) -> dict[str, datetime]:
    raw = _read_seen()
    out: dict[str, datetime] = {}
    now = now or time.time()
    changed = False
    for k in keys:
        try:
            out[k] = datetime.fromisoformat(str(raw[k]))
            if out[k].tzinfo is None:
                raise ValueError("naive")
        except (KeyError, ValueError):
            try:
                arrived = min(now, (folder / f"{k}.json").stat().st_mtime)
            except OSError:
                arrived = now
            out[k] = datetime.fromtimestamp(arrived, UTC).replace(microsecond=0)
            raw[k] = out[k].isoformat()
            changed = True
    if changed:
        try:
            atomic_write(seen_path(), json.dumps(raw, sort_keys=True) + "\n")
        except OSError:
            pass  # read-only state: recomputed next time from the same file time
    return out


@dataclass
class Shared:
    projects: dict[str, cfg.Project] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)  # keys still in the outbox (not pushed yet)
    unreadable: str = ""  # why a company already on the branch could not be read (then nothing may freeze)


def _read_file(f: Path, where: str) -> cfg.Project:
    if f.is_symlink():
        raise cfg.ConfigError(f"{where}: dowiązanie symboliczne")
    if f.stat().st_size > MAX_FILE:
        raise cfg.ConfigError(f"{where}: plik za duży")
    try:
        text = f.read_text(encoding="utf-8")
    except OSError as exc:
        raise cfg.ConfigError(f"{where}: {exc}") from exc
    return _parse(text, f.stem, where)


def _parse(text: str, stem: str, where: str) -> cfg.Project:
    if len(text.encode("utf-8")) > MAX_FILE:
        raise cfg.ConfigError(f"{where}: plik za duży")
    try:
        d = json.loads(text)
    except ValueError as exc:
        raise cfg.ConfigError(f"{where}: {exc}") from exc
    if not isinstance(d, dict):
        raise cfg.ConfigError(f"{where}: not an object")
    extra = sorted(set(d) - SHARED_KEYS)
    if extra:
        raise cfg.ConfigError(f"{where}: klucze niedozwolone we wspólnej firmie: {', '.join(extra)}")
    p = cfg.project_from_dict(d, where)
    if p.key != stem:
        raise cfg.ConfigError(f"{where}: key {p.key!r} must equal the file name")
    check_evidence(p, where)
    return p


# Folder names that are part of almost every path: as certain evidence they would claim every session
GENERIC_FOLDERS = frozenset({"src", "home", "users", "user", "documents", "dokumenty", "desktop", "pulpit",
                             "downloads", "pobrane", "projects", "projekty", "repos", "repo", "code", "dev", "git",
                             "github", "work", "praca", "tmp", "temp", "app", "apps", "lib", "test", "tests",
                             "docs", "worktime", "worktime-audit", "onedrive", "appdata"})
RESERVED_KEYS = frozenset({"bez-firmy"})  # doctor.UNMAPPED: the heartbeat mapping row for time with no company
_SEP = re.compile(r"[/\\:]")


def check_evidence(p: cfg.Project, where: str) -> None:
    """A shared company's certain evidence must be specific: one folder name (not a path, not a generic or internal
    folder), a repo id (domains: config validates). A path would also leave the machine on the data branch."""
    if p.key in RESERVED_KEYS:
        raise cfg.ConfigError(f"{where}: klucz {p.key!r} jest zarezerwowany")
    for name in p.path_names:
        if _SEP.search(name) or name in (".", ".."):
            raise cfg.ConfigError(f"{where}: folder {name!r} to ścieżka; podaj samą nazwę folderu")
        if len(name) < 3 or name.lower() in GENERIC_FOLDERS:
            raise cfg.ConfigError(f"{where}: folder {name!r} jest zbyt ogólny (pasowałby do prawie każdej sesji)")
    for r in p.repos:
        if "\\" in r or r.startswith(("/", ".")) or ":" in r or "//" in r or "/../" in f"/{r}/":
            raise cfg.ConfigError(f"{where}: repo {r!r} to ścieżka lub adres; podaj host/właściciel/nazwa")


def local_folders() -> dict[str, set[str]]:
    """Folder segments of this machine's `project_paths` per company (lower case). They are certain evidence here
    but never leave the machine, so a shared company must not reuse them either (security review 2026-11-22). The
    home folder's segments count too: a partner's company named after this account would take its unmapped time."""
    try:
        m = cfg.load_machine()
    except (OSError, ValueError, cfg.ConfigError):
        return {HOME_KEY: _segments(Path.home())}
    out: dict[str, set[str]] = {HOME_KEY: _segments(Path.home())}
    for key, paths in m.project_paths.items():
        out[key] = {seg for x in paths for seg in _segments(x)}
    return out


HOME_KEY = "katalog domowy"  # pseudo-owner: an account folder (e.g. 'jan-user') would claim every no-company turn


def _segments(x: object) -> set[str]:
    return {seg.lower() for seg in str(x).replace("\\", "/").split("/") if seg}


def overlap(p: cfg.Project, others: dict[str, cfg.Project], local: dict[str, set[str]] | None = None) -> str | None:
    """A shared company may not reuse another company's folder names (also prior periods and this machine's
    `project_paths`), repo remotes or domains: those are certain evidence and agent time is never split, so the same
    turn would bill twice (keywords stay probable: allowed)."""
    mine = {("folder", x.lower()) for x in p.path_names} | {("repo", x.lower()) for x in p.repos} \
        | {("domena", x.lower()) for x in p.domains}
    for key in sorted(set(others) | set(local or {})):
        if key == p.key:
            continue
        o = others.get(key)
        theirs = {("folder", x) for x in (local or {}).get(key, ())}
        if o is not None:
            theirs |= {("folder", x.lower()) for x in o.path_names} | {("repo", x.lower()) for x in o.repos} \
                | {("domena", x.lower()) for x in o.domains} \
                | {("folder", x.lower()) for pp in o.prior_periods for x in pp.path_names}
        common = sorted(mine & theirs)
        if common:
            kind, value = common[0]
            return f"{kind} {value!r} należy już do firmy {key!r}"
        # a subdomain or parent domain also counts: the matcher drops related domains on BOTH sides
        # (attribution.Matcher.build), so it would strip the other company's evidence too
        for d in p.domains:
            for od in (o.domains if o is not None else ()):
                if related_domain(d.lower(), od.lower()):
                    return f"domena {d.lower()!r} jest powiązana z domeną {od.lower()!r} firmy {key!r}"
    return None


def _scan(folder: Path, label: str, out: Shared, seed: dict[str, cfg.Project], bad_authors: set[str],
          added: dict[str, int] | None = None, local: dict[str, set[str]] | None = None,
          history: dict[str, tuple[int, str, int]] | None = None, clone: Path | None = None) -> list[str]:
    """`added` = key -> commit time that first added the file: on an overlap the older company wins on every
    machine (the history is shared; file-name order would let a newer company hide an older one's hours)."""
    keys: list[str] = []
    if folder.is_symlink() or not (folder.is_dir() or history):  # every company deleted: the folder may be gone
        return keys
    big = 1 << 62  # not committed yet: after every committed file
    present = list(folder.glob("*.json"))
    # a company deleted (or renamed) on the data branch keeps counting with its first version, like an edit (B22):
    # otherwise one `git rm` by the partner would move a company's unfrozen time elsewhere on every machine
    gone = [folder / f"{k}.json" for k in sorted(history or {}) if clone is not None
            and f"{k}.json" not in {f.name for f in present}]
    files = sorted([*present, *gone], key=lambda f: ((added or {}).get(f.stem, big), f.name))
    for f in files:
        where = f"{label}/{f.name}"
        deleted = f in gone
        if f.stem in bad_authors:
            # not a freeze blocker: one foreign commit would stop freezing for everyone forever; doctor names it
            out.problems.append(f"{where}: zmieniony przez kogoś spoza zespołu; pominięto")
            continue
        edited = clone is not None and (deleted or (history or {}).get(f.stem, (0, "", 1))[2] > 1)
        try:
            if edited:  # the current text does not count at all: a broken edit must not drop the company
                if not deleted and f.is_symlink():
                    raise cfg.ConfigError(f"{where}: dowiązanie symboliczne")
                first = _first_version(clone, f.stem) if clone is not None else None
                if first is None:
                    out.unreadable = out.unreadable or f"{where}: pierwszej wersji nie da się odczytać"
                    raise cfg.ConfigError(f"{where}: zmieniony po dodaniu, a pierwszej wersji nie da się odczytać")
                p = _parse(first, f.stem, where)
                out.problems.append(f"{where}: {'usunięty' if deleted else 'zmieniony'} po dodaniu; obowiązuje "
                                    "pierwsza wersja (edycja i usuwanie firm wspólnych nie są obsługiwane, B22)")
            else:
                p = _read_file(f, where)
        except (OSError, cfg.ConfigError) as exc:
            out.problems.append(f"{exc}; pominięto")
            continue
        if p.key in seed:
            out.problems.append(f"{where}: klucz {p.key!r} jest już w kodzie; obowiązuje wersja z kodu")
            continue
        if p.key in out.projects:  # outbox vs data branch: the pushed copy wins already here, before any freeze
            out.problems.append(f"{where}: klucz {p.key!r} jest już na gałęzi data; obowiązuje tamta wersja")
            continue
        clash = overlap(p, {**seed, **out.projects}, local)
        if clash:
            out.problems.append(f"{where}: {clash}; pominięto (ten sam czas liczyłby się dwa razy)")
            continue
        out.projects[p.key] = replace(p, evidence_rank=len(out.projects) + 1)  # older (scanned first) ranks first
        keys.append(p.key)
    return keys


def load(seed: dict[str, cfg.Project], team: cfg.Team | None = None, clone: Path | None = None,
         outbox: Path | None = None) -> Shared:
    """Shared companies from the local data clone plus the not-yet-pushed outbox (a key already on the branch wins)."""
    clone = clone if clone is not None else sync.clone_dir()
    outbox = outbox if outbox is not None else outbox_dir()
    out = Shared()
    if team is None:
        try:
            team = cfg.load_team()
        except (OSError, ValueError, cfg.ConfigError) as exc:
            out.problems.append(f"team.json nieczytelny ({exc}): firmy z gałęzi data pominięte")
            out.unreadable = "team.json nieczytelny"
            team = cfg.Team(persons={})
    local = local_folders()
    folder = clone / DIR
    if not folder.is_symlink() and (any(folder.glob("*.json")) or (_history(clone) or {})):
        bad = _foreign_authors(clone, team)
        if bad is None:  # fail closed: without a team list no author can be checked
            out.problems.append("nie da się sprawdzić autorów (brak osób w team.json albo błąd git log): "
                                "firmy z gałęzi data pominięte")
            out.unreadable = out.unreadable or "nie da się sprawdzić autorów firm wspólnych"
        else:
            history = _history(clone)
            added = None if history is None else {k: t for k, (t, _sha, _n) in history.items()}
            if added is None:
                out.problems.append("błąd git log: przy nakładaniu firm decyduje nazwa pliku, nie kolejność dodania")
                out.unreadable = out.unreadable or "błąd git log na klonie danych"
            remote = _scan(folder, "data/projects", out, seed, bad, added, local, history, clone)
            for k, seen in _first_seen(remote, folder).items():
                if out.projects[k].start < seen:
                    out.projects[k] = replace(out.projects[k], start=seen)
    out.pending = _scan(outbox, "outbox", out, seed, set(), None, local)
    if (why := seen_problem()) is not None:
        out.problems.append(why)
    for f in sorted(outbox.glob("*.conflict")) if outbox.is_dir() else []:
        out.problems.append(f"firma {f.name.split('.')[0]!r} dodana równolegle przez kogoś innego; obowiązuje jego "
                            f"wersja, Twoja leży w {f}")
    return out


def freeze_blocker() -> str | None:
    """Why a company already on the data branch cannot be read now (unreadable team.json, authors not checkable,
    git log failing, first version unreadable). Then no NEW day may be frozen: a skipped company's time would
    freeze under another company, e.g. one whose folder is an ancestor of the skipped one's. Not blocking: a file
    that was never valid (it never counted anywhere) and a file touched by a foreign author (the history is
    permanent, so blocking would stop freezing for good; the file is skipped and doctor reports it)."""
    try:
        seed = cfg.load_projects(shared=False)
    except (OSError, ValueError, cfg.ConfigError) as exc:
        return f"firmy z kodu nieczytelne ({exc})"
    return load(seed).unreadable or None


_AUTHORS_CACHE: dict[tuple[str, int], set[str]] = {}


def _foreign_authors(clone: Path, team: cfg.Team) -> set[str] | None:
    """Keys of shared files that a non-team author ever committed (tamper-evident, like person folders).
    None = cannot check (no team list, or git log failed).
    Cached per clone index state: `load_projects` runs on every GUI request."""
    if not team.persons:
        return None
    if not (clone / ".git").is_dir():
        return set()
    try:
        stamp = (clone / ".git" / "index").stat().st_mtime_ns
    except OSError:
        stamp = 0
    key = (f"{clone}|{sorted(team.persons)}", stamp)
    if key in _AUTHORS_CACHE:
        return _AUTHORS_CACHE[key]
    p = sync.git(clone, "log", "-m", "--format=%an%x09%H", "--name-only", "--", DIR, check=False)  # -m: merges too
    if p.returncode != 0:
        return None  # fail closed: an unreadable history must not mean "every author is fine"
    bad: set[str] = set()
    author = ""
    for line in (p.stdout or "").splitlines():
        if "\t" in line:
            author = line.split("\t", 1)[0]
        elif line.startswith(f"{DIR}/") and line.endswith(".json") and team.person_of_author(author) is None:
            bad.add(Path(line).stem)
    _AUTHORS_CACHE.clear()
    _AUTHORS_CACHE[key] = bad
    return bad


_ADDED_CACHE: dict[tuple[str, int], dict[str, tuple[int, str, int]] | None] = {}


def _history(clone: Path) -> dict[str, tuple[int, str, int]] | None:
    """Key -> (order and sha of the oldest commit that touched projects/<key>.json, number of such commits);
    smaller order = earlier in the shared history.
    Cached per clone index state like `_foreign_authors`."""
    if not (clone / ".git").is_dir():
        return {}
    try:
        stamp = (clone / ".git" / "index").stat().st_mtime_ns
    except OSError:
        stamp = 0
    key = (str(clone), stamp)
    if key in _ADDED_CACHE:
        return _ADDED_CACHE[key]
    # history order, not the committer's clock: a wrong clock (or a rewritten date) must not reorder companies.
    # --cc: a merge lists a file only when it differs from every parent, i.e. an edit made inside the merge itself
    # (without it git lists no files for merges, so such an edit would not count as an edit); a clean merge that
    # only brings a file in from one side lists nothing, so it is not mistaken for an edit
    p = sync.git(clone, "log", "--topo-order", "--cc", "--format=%x09%H", "--name-only", "--", DIR, check=False)
    _ADDED_CACHE.clear()
    if p.returncode != 0:
        _ADDED_CACHE[key] = None
        return None
    out: dict[str, tuple[int, str, int]] = {}
    t, sha = 1, ""
    for line in (p.stdout or "").splitlines():
        if line.startswith("\t"):
            t, sha = t - 1, line[1:].strip()  # newest first: older commits get smaller numbers
        elif line.startswith(f"{DIR}/") and line.endswith(".json") and line.count("/") == 1:  # top level only
            k = Path(line).stem
            # log is newest first: the last write is the oldest commit
            out[k] = (t, sha, out[k][2] + 1 if k in out else 1)
    _ADDED_CACHE[key] = out
    return out


def _first_version(clone: Path, key: str) -> str | None:
    """Text of projects/<key>.json as first pushed. Editing a shared company is not supported (B22): a later edit
    could move another company's folder into an older company and take its time on every machine."""
    h = (_history(clone) or {}).get(key)
    if not h or not h[1]:
        return None
    p = sync.git(clone, "show", f"{h[1]}:{DIR}/{key}.json", check=False)
    return p.stdout if p.returncode == 0 else None


# ---------------------------------------------------------------- write (outbox -> data branch)


_PL = str.maketrans("łŁ", "lL")


def slug(name: str) -> str:
    """Company name -> project key (KEY_RE): ASCII, lower case, dashes."""
    s = unicodedata.normalize("NFKD", name.translate(_PL)).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    if s and not s[0].isalpha():
        s = "f-" + s
    return s[:31].rstrip("-")


def queue(raw: dict, existing: dict[str, cfg.Project]) -> cfg.Project:
    """Validate a new company and put it in the outbox. Raises ConfigError with a user-facing reason."""
    extra = sorted(set(raw) - SHARED_KEYS)
    if extra:
        raise cfg.ConfigError(f"niedozwolone pola: {', '.join(extra)}")
    p = cfg.project_from_dict(raw, str(raw.get("key", "firma")))
    if p.key in existing:
        raise cfg.ConfigError(f"firma {p.key!r} już istnieje")
    check_evidence(p, "nowa firma")
    clash = overlap(p, existing, local_folders())
    if clash:
        raise cfg.ConfigError(f"{clash}: usuń to z nowej firmy (ten sam czas liczyłby się dwa razy)")
    doc = cfg.project_to_dict(p)
    doc.pop("rules", None)
    doc.pop("prior_periods", None)
    doc.pop("data_remote", None)
    d = outbox_dir()
    d.mkdir(parents=True, exist_ok=True)
    _mark_own(p.key, p.start)
    atomic_write(d / f"{p.key}.json", json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    return p


def _branch_projects(folder: Path) -> dict[str, cfg.Project]:
    out: dict[str, cfg.Project] = {}
    for g in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            out[g.stem] = _read_file(g, f"data/projects/{g.name}")
        except (OSError, cfg.ConfigError):
            continue  # a bad branch file is skipped by every reader anyway
    return out


def stage_outbox(clone: Path) -> list[str]:
    """Copy outbox files into the data clone (caller holds sync.lock, clone already reset). Returns staged keys.
    A key already on the branch is not overwritten (first writer wins); a different outbox copy is kept as
    `<key>.json.conflict` and named in doctor, never dropped silently."""
    box = outbox_dir()
    if not box.is_dir():
        return []
    target = clone / DIR
    if target.is_symlink():
        raise sync.SyncError("gałąź data: projects jest dowiązaniem symbolicznym; nic nie zapisano")
    staged = []
    for f in sorted(box.glob("*.json")):
        dst = target / f.name
        if dst.is_symlink():
            continue
        if dst.exists() and not dst.is_file():  # e.g. a folder of that name on the branch: never crash the tick
            f.replace(f.with_name(f.name + ".conflict"))
            _mark_own(f.stem, None)
            continue
        if dst.exists():
            if dst.read_bytes() != f.read_bytes():
                f.replace(f.with_name(f.name + ".conflict"))
                _mark_own(f.stem, None)
            else:
                f.unlink()  # already pushed (e.g. the push succeeded but the clear did not run)
            continue
        try:
            mine = _read_file(f, f"outbox/{f.name}")  # a hand-edited outbox file must not reach the partner
        except (OSError, cfg.ConfigError):
            continue  # stays in the outbox; load() names the problem in doctor
        if overlap(mine, _branch_projects(target)):  # partner pushed an overlapping company first: theirs wins
            f.replace(f.with_name(f.name + ".conflict"))
            _mark_own(f.stem, None)
            continue
        target.mkdir(parents=True, exist_ok=True)
        atomic_write(dst, f.read_text(encoding="utf-8"))
        staged.append(f.stem)
    return staged


def clear_outbox(clone: Path) -> None:
    """After a successful push: drop outbox files that are now on the branch."""
    box = outbox_dir()
    if not box.is_dir():
        return
    for f in box.glob("*.json"):
        dst = clone / DIR / f.name
        if dst.is_file() and not dst.is_symlink() and dst.read_bytes() == f.read_bytes():
            f.unlink()
