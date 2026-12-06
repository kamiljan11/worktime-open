"""Is the git remote that receives the hour data public? (privacy gate for `setup --remote` and every push).

The `data` branch carries per-day hours, manual-entry notes and company names/domains (docs/PRIVACY.md). Pushing it to
a public repository publishes them, which cannot be undone. GitHub answers an anonymous `GET /repos/<owner>/<repo>`
with 200 only for a public repository (404 for private or missing), so no token is needed.

Policy (ADR-0012):
  * GitHub remote, answer 200 -> refused; 404 -> allowed;
  * GitHub remote whose visibility cannot be checked now (rate limit 403/429, 5xx, no network) -> refused for this
    tick: the data stays on the machine and the next tick asks again (a delay, never a leak);
  * the URL is first resolved the way `git push` would: `url.<x>.pushInsteadOf` (longest match) wins, else
    `git ls-remote --get-url` applies `url.<x>.insteadOf`; URLs git already resolved (`remote get-url --push`) are
    taken as they are; and
    `ssh -G <host>` turns an ssh host alias (`work:o/r` with `HostName github.com`) into its real host; both read
    local config only, no network;
  * a remote that still names GitHub in a form we cannot parse -> refused with the URL form to use;
  * any other host (GitLab, own server, a local path) cannot be checked -> allowed; the docs say so.
Nothing is cached: GitHub answers 404 for a private repo and for one that does not exist yet, so a cached 'private'
would let the first push into a repo created public a minute later. One anonymous API call per push (60/h limit).
"""

from __future__ import annotations

import http.client
import ipaddress
import os
import re
import shlex
import ssl
import subprocess
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

from . import config as cfg

TIMEOUT_S = 10
API = "https://api.github.com/repos/"
GITHUB_HOSTS = {"github.com", "www.github.com", "ssh.github.com"}

PUBLIC, PRIVATE, UNKNOWN, NOT_GITHUB = "public", "private", "unknown", "not-github"


class PublicRemoteError(RuntimeError):
    """The data remote is public, or a GitHub remote whose visibility cannot be confirmed: do not write hours."""


def _host_and_path(url: str) -> tuple[str, str]:
    from .setup import norm_remote  # setup imports config only; no cycle

    n = norm_remote(url)  # lowercase, scheme and user@ dropped, scp ':' -> '/', '.git' dropped
    host, _, path = n.partition("/")
    parts = path.split("/")
    if len(parts) >= 3 and re.fullmatch(r"\d+", parts[0]):  # 'github.com:443/o/r' became 'github.com/443/o/r'
        path = "/".join(parts[1:])  # 'github.com/12345/r' keeps 12345: an all-digit login is an owner
    return host.split(":", 1)[0], path


# GitHub owner/repo charset (lowercase after norm); a name still ending in .git is never sent to the API
REPO_PATH = re.compile(r"[a-z0-9-]{1,39}/(?!.*\.git$)[a-z0-9._-]{1,100}")


def github_repo(url: str) -> str:
    """'owner/repo' for a GitHub remote (https or ssh, with or without port, www./ssh. host), else ''."""
    host, path = _host_and_path(url)
    path = path.removesuffix(".wiki")  # o/r.wiki is as visible as o/r
    if host not in GITHUB_HOSTS or not REPO_PATH.fullmatch(path):
        return ""
    return path


def _config_cwd() -> str:
    """git reads repo-local config from its working folder: use the data clone (where the push runs), else the
    filesystem root, never the folder the command was started from (its .git/config could rewrite the URL)."""
    clone = cfg.data_dir() / "data-repo"
    return str(clone) if (clone / ".git").exists() else os.path.abspath(os.sep)


def _local_config(cmd: list[str]) -> str | None:
    """stdout of a git/ssh command that only reads local config; None when the tool is missing, times out or fails
    (callers then fail closed). `git config` exit 1 = nothing set, which is an answer ('')."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_S, stdin=subprocess.DEVNULL,
                           cwd=_config_cwd())
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode == 1 and cmd[:2] == ["git", "config"]:
        return ""
    return p.stdout if p.returncode == 0 else None


SSH_SCHEMES = {"ssh", "git+ssh", "ssh+git"}
WEB_SCHEMES = {"https", "http", "git", "ftp", "ftps"}


def _authority_host(authority: str) -> str:
    """'user@[host:port]', 'user@host:port', '[host]' -> 'host'."""
    a = authority
    for _ in range(2):  # '[user@host:port]' and 'user@[host]:port'
        if a.startswith("["):
            a = a[1:].split("]", 1)[0]
        a = a.rsplit("@", 1)[-1]
    return a if _is_ip(a) else a.split(":", 1)[0]  # '[2606:50c0::153]' is an IPv6 address, not host:port


def transport(url: str) -> tuple[str, str, str]:
    """(kind, host, path) as git reads the URL. kind: ssh | web | local | other (a form we do not know: refused).

    ssh covers ssh://, git+ssh://, ssh+git:// (also with [host] / [host:port]) and scp-like [user@]host:path,
    [user@host]:path and [host:port]:path; git runs ssh with the bare host (an alias in ~/.ssh/config) for all."""
    u = url.strip()
    m = re.match(r"([A-Za-z][A-Za-z0-9+.-]*)://(.*)", u, re.S)
    if m:
        scheme, rest = m.group(1).lower(), m.group(2)
        if scheme == "file":
            return "local", "", rest
        authority, _, path = rest.partition("/")
        host = _authority_host(authority)
        if not host.isascii():  # an internationalised host could be any domain, GitHub included
            return "other", "", ""
        if scheme in SSH_SCHEMES:
            return ("other", "", "") if not host or host.startswith("-") else ("ssh", host, path)
        if scheme in WEB_SCHEMES:
            return "web", host.lower(), path
        return "other", "", ""
    if re.match(r"[A-Za-z][A-Za-z0-9+.-]*::", u):  # transport helper (ext::, persistent-https::, ...)
        return "other", "", ""
    colon = _scp_colon(u)
    if colon != -1:
        authority, path = u[:colon], u[colon + 1:]
        host = _authority_host(authority)
        if sys.platform == "win32" and len(authority) == 1 and authority.isalpha():  # C:\data: a drive path,
            return "local", "", u  # on Windows only (git's has_dos_drive_prefix); 'g:o/r' elsewhere = ssh alias 'g'
        if not host or host.startswith("-"):  # '-x' would be read by ssh as an option
            return "other", "", ""
        return "ssh", host, path
    return "local", "", u


def _scp_colon(u: str) -> int:
    """Index of the ':' that makes `u` an scp-like ssh URL ([user@]host:path, '[host:port]:path'), else -1."""
    bracket = u.find("[")
    colon = u.find(":")
    if bracket != -1 and (colon == -1 or bracket < colon):  # '[host:port]:path': the separator follows ']'
        colon = u.find(":", u.find("]")) if u.find("]") != -1 else -1
    slash = u.find("/")
    return colon if colon != -1 and (slash == -1 or colon < slash) else -1  # git: ':' before the first '/'


def _ssh_login(url: str) -> tuple[str, str] | None:
    """('user@host' or 'host', port) exactly as git hands them to ssh, so `ssh -G` sees what the connection sees
    (`Match user` / `Match originalhost` blocks); None for a user or port ssh would read otherwise."""
    u = url.strip()
    m = re.match(r"([A-Za-z][A-Za-z0-9+.-]*)://(.*)", u, re.S)
    authority = m.group(2).partition("/")[0] if m else u[:max(_scp_colon(u), 0)]
    host = _authority_host(authority)
    flat = authority.replace("[", "").replace("]", "")
    user = flat.rsplit("@", 1)[0] if "@" in flat else ""
    after = flat.rsplit("@", 1)[-1]
    port = after.split(":", 1)[1] if ":" in after and not _is_ip(host) else ""
    if (port and not port.isdigit()) or user.startswith("-") or any(c.isspace() or c == "@" for c in user):
        return None
    return (f"{user}@{host}" if user else host), port


def _ssh_host_and_path(url: str) -> tuple[str, str]:
    """('host', 'path') of an ssh remote in any form git accepts, else ('', '')."""
    kind, host, path = transport(url)
    return (host, path) if kind == "ssh" else ("", "")


def _ssh_command() -> list[str]:
    """The ssh git really runs: GIT_SSH_COMMAND, core.sshCommand or GIT_SSH (their -F / -o options count), else ssh."""
    configured = _local_config(["git", "config", "--get", "core.sshCommand"])
    if configured is None:
        return []  # cannot tell which ssh git runs: nobody can say the host is not GitHub
    custom = os.environ.get("GIT_SSH_COMMAND") or configured.strip()
    if custom:
        try:
            return shlex.split(custom)
        except ValueError:
            return []
    return [os.environ["GIT_SSH"]] if os.environ.get("GIT_SSH") else ["ssh"]


def _ssh_options(url: str) -> dict[str, str]:
    """`ssh -G` for the user, host and port git connects with, run by the ssh git really runs (first value per
    lowercase key); {} when ssh cannot say."""
    cmd, login = _ssh_command(), _ssh_login(url)
    if not cmd or login is None:
        return {}
    dest, port = login
    out: dict[str, str] = {}
    for line in (_local_config([*cmd, "-G", *(["-p", port] if port else []), dest]) or "").splitlines():
        key, _, value = line.partition(" ")
        out.setdefault(key.lower(), value.strip())
    return out


def ssh_hostname(url: str) -> str:
    """The host an ssh remote really connects to ('' when ssh cannot tell us: then nobody can say it is not GitHub)."""
    return _ssh_options(url).get("hostname", "").lower().rstrip(".")


def _ssh_proxied(url: str) -> bool:
    """A ProxyCommand / ProxyJump decides where the connection really ends: we cannot see it."""
    opts = _ssh_options(url)
    return any(opts.get(k, "none").lower() not in ("", "none") for k in ("proxycommand", "proxyjump"))


def _is_ip(host: str) -> bool:
    """IPv4/IPv6, also the integer, hex and octal forms curl and git accept ('2130706433', '0x8c52f6a5', '0177.1')."""
    h = host.strip("[]").lower()
    try:
        ipaddress.ip_address(h)
    except ValueError:
        return bool(re.fullmatch(r"(0x[0-9a-f]+|\d+)(\.(0x[0-9a-f]+|\d+)){0,3}", h))
    return True


AMBIGUOUS = "worktime-ambiguous::"  # 'X::' = a git remote helper form: transport() says 'other', so UNKNOWN


def _structure(url: str) -> str:
    """The characters that split a URL into user, host, port and path, in order."""
    return "".join(c for c in url if c in "/:@?#[]\\" or c.isspace())


def _push_rewrite(url: str) -> str | None:
    """`url` rewritten by the longest matching `url.<base>.pushInsteadOf` of the data clone's config, else None.
    git applies pushInsteadOf (not insteadOf) when it pushes to a URL with no explicit pushurl."""
    out = _local_config(["git", "config", "-z", "--get-regexp", r"^url\..*\.pushinsteadof$"])
    if out is None:
        raise OSError("git config unreadable")
    best: tuple[str, str] | None = None  # (prefix, base)
    for entry in filter(None, out.split("\0")):
        key, _, prefix = entry.partition("\n")
        base = key[len("url."):-len(".pushinsteadof")]
        if prefix and url.startswith(prefix) and (best is None or len(prefix) > len(best[0])):
            best = (prefix, base)
    return None if best is None else best[1] + url[len(best[0]):]


def effective_url(url: str, push: bool = False, resolved: bool = False) -> str:
    """The URL git and ssh would really use: insteadOf rewrites applied (pushInsteadOf first when `push`), an ssh
    alias of GitHub mapped to github.com. `resolved`: git already rewrote it (`remote get-url --push`): no rewrite."""
    if url.startswith("-"):  # never passed to git/ssh as an option; refuse_public rejects it
        return url
    try:
        pushed = None if resolved or not push else _push_rewrite(url)
    except OSError:
        return AMBIGUOUS + url  # git's rewrite rules cannot be read now: where the push goes is unknown, refused
    if resolved:
        rewritten = url
    elif pushed is not None:
        rewritten = pushed
    else:
        fetched = _local_config(["git", "ls-remote", "--get-url", url])
        if fetched is None:
            return AMBIGUOUS + url
        rewritten = fetched.strip() or url
    # git (curl) decodes %xx in host and path: 'https://%67ithub.com/o/%72' is github.com/o/r
    decoded = urllib.parse.unquote(rewritten)
    if _structure(decoded) != _structure(rewritten):
        # '%2F' in a password decodes to a '/' that would end the host early ('user:p%2Fw@github.com' read as host
        # 'user'); git keeps it encoded. Such a URL is read two ways: a form we cannot check, refused.
        return AMBIGUOUS + rewritten
    rewritten = decoded
    # fullwidth / compatibility letters fold to ASCII the way IDNA does ('ｇｉｔｈｕｂ.com' is github.com)
    rewritten = unicodedata.normalize("NFKC", rewritten)
    host, path = _ssh_host_and_path(rewritten)
    if not host or host.lower() in GITHUB_HOSTS:
        return rewritten
    if ssh_hostname(rewritten) in GITHUB_HOSTS:
        return f"git@github.com:{path.lstrip('/')}"
    return rewritten


def _ssh_target_unknown(url: str) -> bool:
    """An ssh remote whose real host we cannot name (ssh gives no HostName) or that is an IP address (GitHub's own
    addresses would pass as 'not GitHub'): refused like any remote we cannot check."""
    host, _ = _ssh_host_and_path(url)
    if not host or host.lower() in GITHUB_HOSTS:
        return False
    real = ssh_hostname(url)
    # an alias of another GitHub host (gist.github.com, ...) is GitHub we cannot check, never "not GitHub"
    return (not real or _is_ip(real) or _is_ip(host) or ("github" in real and real not in GITHUB_HOSTS)
            or _ssh_proxied(url))


def looks_like_github(url: str) -> bool:
    """A remote that names GitHub but is not in a form github_repo() understands (e.g. an ssh host alias)."""
    if github_repo(url):
        return False
    kind, host, _ = transport(url)
    return "github" in host.lower() if kind in ("ssh", "web") else "github" in url.lower()


def _https_only_opener() -> urllib.request.OpenerDirector:
    """An opener that speaks only HTTPS with certificate checks: no file://, ftp:// or plain http handlers."""
    opener = urllib.request.OpenerDirector()
    for handler in (urllib.request.HTTPSHandler(context=ssl.create_default_context()),
                    urllib.request.HTTPErrorProcessor(), urllib.request.HTTPDefaultErrorHandler()):
        opener.add_handler(handler)
    return opener


def _http_status(url: str) -> int:
    """HTTP status of an anonymous GET to the GitHub API; only API URLs are accepted."""
    if not url.startswith(API):
        raise ValueError(f"not a GitHub API URL: {url}")
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "worktime"})
    try:
        with _https_only_opener().open(req, timeout=TIMEOUT_S) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def visibility(url: str, fetch: Callable[[str], int] | None = None, now: float | None = None,
               resolved: bool = False) -> str:
    """public | private | unknown (GitHub, not checkable now) | not-github of the URL a push goes to. Asked anew
    every time (no cache)."""
    url = effective_url(url, push=True, resolved=resolved)
    repo = github_repo(url)
    if not repo:
        kind = transport(url)[0]
        if kind == "other":
            return UNKNOWN  # a URL form we cannot read could reach GitHub: refused, not waved through
        if kind == "local":
            return NOT_GITHUB  # a folder on this machine, even one named .../github/...
        if kind == "ssh" and _ssh_target_unknown(url):
            return UNKNOWN
        if kind == "web" and _is_ip(transport(url)[1]):
            return UNKNOWN  # GitHub's own address in an https/http/git URL is not "not GitHub"
        return UNKNOWN if looks_like_github(url) else NOT_GITHUB
    del now  # kept in the signature for callers; nothing is cached any more
    try:
        status = (fetch or _http_status)(API + repo)  # looked up at call time (tests replace it)
    except (OSError, ValueError, http.client.HTTPException):
        return UNKNOWN
    return PUBLIC if status == 200 else PRIVATE if status == 404 else UNKNOWN


OVERRIDE_ENV = "WORKTIME_UNVERIFIED_REMOTE_OK"


def redact(url: str) -> str:
    """The URL with any user:token@ part replaced, safe for logs, notices and the pushed heartbeat."""
    return re.sub(r"(?<=://)[^/@\s]+@", "***@", url)


def refuse_public(url: str, fetch: Callable[[str], int] | None = None, now: float | None = None,
                  resolved: bool = False) -> str:
    """Raise PublicRemoteError unless the data remote may receive hours. Returns '' or a warning to show.

    `WORKTIME_UNVERIFIED_REMOTE_OK=1` lets an UNVERIFIABLE GitHub remote through (API down for days, a host form we
    cannot parse); it never lets a remote that GitHub reports as public through."""
    if url.strip().startswith("-"):
        raise PublicRemoteError(f"adres repo danych {redact(url)!r} nie może zaczynać się od '-'.")
    v = visibility(url, fetch, now, resolved)
    url = redact(effective_url(url, push=True, resolved=resolved))
    if v == UNKNOWN and os.environ.get(OVERRIDE_ENV) == "1":
        return (f"UWAGA: nie sprawdzono, czy repo danych {url!r} jest prywatne; wysłano na Twoje ryzyko "
                f"({OVERRIDE_ENV}=1).")
    if v == PUBLIC:
        raise PublicRemoteError(
            f"repo danych {github_repo(url)} jest PUBLICZNE: godziny, notatki i firmy byłyby widoczne dla wszystkich. "
            "Użyj własnego PRYWATNEGO repo (README › Team sync) albo zmień jego widoczność na private.")
    if v == UNKNOWN and not github_repo(url):
        raise PublicRemoteError(
            f"nie rozpoznaję adresu repo danych {url!r} (alias hosta, adres IP albo ssh bez HostName?): nie da się "
            "sprawdzić, czy jest prywatne. "
            "Podaj adres w postaci https://github.com/<owner>/<repo>.git albo git@github.com:<owner>/<repo>.git "
            f"(albo, gdy wiesz, że jest prywatne: {OVERRIDE_ENV}=1).")
    if v == UNKNOWN:
        raise PublicRemoteError(
            f"nie da się teraz sprawdzić, czy repo danych {github_repo(url)} jest prywatne (limit/awaria GitHub API "
            "albo brak sieci); nic nie wysłano, dane czekają na tym komputerze, następna próba przy kolejnym liczeniu. "
            f"Wiesz, że repo jest prywatne, a API długo nie odpowiada: {OVERRIDE_ENV}=1.")
    return ""
