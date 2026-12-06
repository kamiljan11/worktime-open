"""Which hosts a Claude Code tool call acts on (ADR-0008): the evidence behind the `domain` reason code.

Only an action towards a host counts: the host of a fetched or opened URL, a recipient of a mail that is sent, the
target host of a network command. Everything is an allow-list, so a note, a plan, a subagent prompt, a search, a mail
search, an unknown option or a new tool gives no host (a missed host only leaves time probable). A client name
elsewhere in the input (a query or path of another host, a prompt field, data, a header, a remote command, a heredoc
note) is never a target. Pure functions, no I/O.
"""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass
from email.utils import getaddresses
from urllib.parse import urlsplit

URL_TOOLS = ("WebFetch",)
URL_TOOL_SUFFIXES = ("__navigate", "__browser_navigate")
MAIL_SERVER_RE = re.compile(r"^mcp__(?:(?!__).)*mail(?:(?!__).)*__", re.I)  # zoho-mail, gmail-multi, claude_ai_Gmail
MAIL_SEND_WORDS = frozenset({"send", "reply", "forward"})
MAIL_DRAFT_WORDS = frozenset({"create", "update", "save"})  # with "draft"
# reads, searches and account settings (Zoho `...Self` / `...Admin`): never a sent mail
MAIL_READ_WORDS = frozenset({"list", "get", "search", "read", "find", "fetch", "add", "remove", "resend", "self",
                             "admin"})
_NAME_WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")  # send_mail, getForwardingRules, ZohoMail
RECIPIENT_KEY_RE = re.compile(r"^(?:to|cc|bcc)(?:_?address(?:es)?)?$|^recipients?$", re.I)
HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$")

WRAPPERS = frozenset({"sudo", "env", "time", "nice", "nohup", "command", "exec"})
_ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_OPERATORS = frozenset(";&|()")
_REDIRECTS = frozenset("<>&0123456789")  # >, >>, 2>, &>, <
_HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)\s*\\?['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?")  # <<EOF, <<-'EOF', <<\EOF


@dataclass(frozen=True)
class Spec:
    """How a network command names its target.

    pick: "first" positional, "all" positionals, "url" (only `scheme://` positionals), "remote" (`[user@]host:path`).
    value_opts: options that take the next word as their value (ssh family: a deny-list of known value options).
    flags / flag_letters: for "url" commands, options known to take NO value; any other option takes the next word,
    so an unknown option can only hide a target, never make one.
    """

    pick: str
    value_opts: frozenset[str] = frozenset()
    flags: frozenset[str] = frozenset()
    flag_letters: frozenset[str] = frozenset()


_SSH_VALUE = frozenset({"-B", "-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J", "-L", "-l", "-m", "-O", "-o",
                        "-P", "-p", "-Q", "-R", "-S", "-W", "-w"})
# ping -c 3, nc -w 5, ping -I eth0, nc -x proxy: options whose next word is a value, never the target
_NUMERIC_VALUE = frozenset({"-c", "-w", "-W", "-i", "-I", "-s", "-t", "-p", "-q", "-m", "-S", "-x", "-X", "-l", "-T",
                            "-g"})
_CURL_FLAGS = frozenset({"--silent", "--show-error", "--location", "--insecure", "--include", "--head", "--verbose",
                         "--fail", "--fail-with-body", "--compressed", "--globoff", "--get", "--no-buffer", "--http1.1",
                         "--http2", "--ipv4", "--ipv6", "--progress-bar", "--netrc", "--remote-name", "--create-dirs",
                         "--parallel", "--ssl-reqd", "--no-keepalive", "--raw", "--location-trusted"})
_WGET_FLAGS = frozenset({"--spider", "--quiet", "--no-verbose", "--continue", "--mirror", "--recursive",
                         "--no-check-certificate", "--server-response", "--timestamping", "--no-clobber", "-nv", "-nc"})
COMMANDS: dict[str, Spec] = {
    **{c: Spec("first", _NUMERIC_VALUE) for c in ("host", "nslookup", "whois", "ping", "telnet", "nc", "traceroute",
                                                  "mtr")},
    "ssh": Spec("first", _SSH_VALUE), "sftp": Spec("first", _SSH_VALUE),
    "scp": Spec("remote", _SSH_VALUE), "rsync": Spec("remote"),
    "dig": Spec("all"),
    "curl": Spec("url", flags=_CURL_FLAGS, flag_letters=frozenset("sSLkiIvfGNq46#jlnpRZO")),
    "wget": Spec("url", flags=_WGET_FLAGS, flag_letters=frozenset("qcNSvrkpmEKx")),
}


def action_hosts(text: str, tool: str) -> set[str]:
    """Lower-case hosts the tool call `tool` with JSON input `text` acts on; empty for a tool that only carries text."""
    url_tool = tool.startswith(URL_TOOLS) or tool.endswith(URL_TOOL_SUFFIXES)
    mail_tool = bool(MAIL_SERVER_RE.match(tool)) and _sends_mail(tool.rsplit("__", 1)[-1])
    if not (url_tool or mail_tool or tool == "Bash"):
        return set()
    try:
        data = json.loads(text)
    except ValueError:
        return set()
    if not isinstance(data, dict):
        return set()
    if url_tool:
        url = data.get("url")
        host = _url_host(url) if isinstance(url, str) else None
        return {host} if host else set()
    if mail_tool:
        return set().union(set(), *(_recipient_hosts(v) for k, v in data.items() if RECIPIENT_KEY_RE.match(k)))
    cmd = data.get("command")
    return command_hosts(cmd) if isinstance(cmd, str) else set()


def under(host: str, domain: str) -> bool:
    """`host` is `domain` or one of its subdomains."""
    return host == domain or host.endswith("." + domain)


def _sends_mail(name: str) -> bool:
    """A tool that sends, replies, forwards or drafts mail; a read, search, list or settings tool does not."""
    words = {w.lower() for w in _NAME_WORD.findall(name)}
    sends = words & MAIL_SEND_WORDS or ("draft" in words and words & MAIL_DRAFT_WORDS)
    return bool(sends) and not words & MAIL_READ_WORDS


def _recipient_hosts(value: object) -> set[str]:
    """Domains of the addresses in a recipient field; a display name (`"a@x" <b@y>`) is not an address."""
    if isinstance(value, list):
        return set().union(set(), *(_recipient_hosts(v) for v in value))
    if not isinstance(value, str):
        return set()
    return {addr.rsplit("@", 1)[1].lower().rstrip(".") for _, addr in getaddresses([value]) if "@" in addr}


def _url_host(url: str) -> str | None:
    try:
        host = urlsplit(url.replace("\\", "/")).hostname  # clients read `\` as `/`: other.tld\@x is other.tld
    except ValueError:
        return None
    return host.lower() if host else None


def _arg_host(arg: str) -> str | None:
    """A host named by a command argument: a URL, user@host[:path], host[:port]; None for anything else."""
    if "://" in arg:
        return _url_host(arg)
    host = arg.rsplit("@", 1)[-1].split(":", 1)[0].lower().rstrip(".")
    return host if HOST_RE.match(host) else None


def _shell_lines(cmd: str) -> str:
    """The command text with heredoc bodies dropped (their text is data, not a command), one body per `<<` marker."""
    out: list[str] = []
    markers: list[tuple[str, str]] = []  # (dash, word): `<<-` lets the end line start with tabs, nothing else
    for line in cmd.replace("\\\n", " ").split("\n"):
        if markers:
            dash, word = markers[0]
            end = line.rstrip("\r")
            if (end.lstrip("\t") if dash else end) == word:
                markers.pop(0)
            continue
        out.append(line)
        if "((" not in line:  # not `$((1 << n))`
            markers = _HEREDOC.findall(line)
    return "\n".join(out)


def _unquoted_breaks(text: str) -> str:
    """Comments cut and line ends made `;`, both only outside quotes, so a quoted multi-line string stays one word."""
    out: list[str] = []
    quote = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\" and quote == '"' and i + 1 < len(text):
                out.append(text[i:i + 2])
                i += 2
                continue
            if ch == quote:
                quote = ""
        elif ch == "\\" and i + 1 < len(text):
            out.append(text[i:i + 2])
            i += 2
            continue
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (not out or out[-1][-1:].isspace() or out[-1][-1:] in ";&|()"):
            while i < len(text) and text[i] != "\n":
                i += 1  # a word-initial `#` starts a comment; `#` inside a word (URL fragment) does not
            continue
        elif ch == "\n":
            ch = " ; "
        out.append(ch)
        i += 1
    return "".join(out)


def _segments(cmd: str) -> list[list[str]]:
    """Simple commands of a shell command line list; redirect files and comments dropped; [] for unbalanced quotes."""
    try:
        lex = shlex.shlex(_unquoted_breaks(_shell_lines(cmd)), posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""  # comments were cut by _unquoted_breaks
        tokens = list(lex)
    except ValueError:
        return []
    segs: list[list[str]] = [[]]
    skip = False
    for tok in tokens:
        if skip:
            skip = False
        elif tok and set(tok) <= _REDIRECTS and ("<" in tok or ">" in tok):
            skip = True
        elif tok and set(tok) <= _OPERATORS:
            segs.append([])
        else:
            segs[-1].append(tok)
    return [s for s in segs if s]


def command_hosts(cmd: str) -> set[str]:
    """Target hosts of the network commands in a Bash command line."""
    hosts: set[str] = set()
    for seg in _segments(cmd):
        words = _strip_prefixes(seg)
        spec = COMMANDS.get(words[0].rsplit("/", 1)[-1]) if words else None
        if spec is not None:
            hosts.update(h for h in map(_arg_host, _targets(spec, words[1:])) if h)
    return hosts


def _strip_prefixes(seg: list[str]) -> list[str]:
    words = list(seg)
    while words and (words[0].rsplit("/", 1)[-1] in WRAPPERS or _ENV_ASSIGN.match(words[0])):
        words = words[1:]  # sudo, env, VAR=1 before the command
    return words


def _takes_value(spec: Spec, opt: str) -> bool:
    if spec.pick != "url":
        return opt in spec.value_opts
    if "=" in opt or opt in spec.flags:
        return False
    short = opt[1:] if opt.startswith("-") and not opt.startswith("--") else ""
    return not (short and set(short) <= spec.flag_letters)


def _targets(spec: Spec, args: list[str]) -> list[str]:
    positional: list[str] = []
    it = iter(args)
    for w in it:
        if w == "--url":
            positional.append(next(it, ""))
        elif w.startswith(("-", "+")):
            if _takes_value(spec, w):
                next(it, None)
        else:
            positional.append(w)
    if spec.pick == "first":
        return positional[:1]
    if spec.pick == "url":
        return [w for w in positional if "://" in w]
    if spec.pick == "remote":
        return [w for w in positional if ":" in w and "://" not in w]
    return positional
