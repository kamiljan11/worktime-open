"""Attribution on a labelled corpus: precision/recall per class; zero false "certain" (owner requirement)."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from worktime import config as cfg
from worktime.attribution import INTERNAL, Matcher, attribute_session, strip_quoted
from worktime.intervals import parse_ts
from worktime.sources import Scanner

CORPUS = Path(__file__).parent / "fixtures" / "attribution" / "projects"


def _predict(spans, ts):
    out = set()
    for sp in spans:
        if sp.lo <= ts <= sp.hi:
            out.add(f"{sp.target}:{sp.confidence}")
    if any(x.endswith(":internal") for x in out):
        return {f"{INTERNAL}:internal"}
    if any(x.endswith(":certain") for x in out):
        out = {x for x in out if x.endswith(":certain")}
    return out or {"none:none"}


def score(env):
    projects = env.projects()
    team = cfg.Team(persons={})
    matcher = Matcher.build(projects, team, cfg.load_machine(), [Path("/home/u/src/worktime")])
    sessions, _ = Scanner(matcher, 0, 4e9).scan((CORPUS,))
    labels = {}
    for f in CORPUS.rglob("*.jsonl"):
        for line in f.read_text(encoding="utf-8").splitlines():
            e = json.loads(line)
            labels[(f.name, parse_ts(e["timestamp"]))] = e["_label"]
    tp, fp, fn = Counter(), Counter(), Counter()
    wrong = []
    for s in sessions:
        spans = attribute_session(s, projects["summit"].rules)
        for e in s.events:
            truth = labels[(s.key.rsplit("/", 1)[-1], e.ts)]
            pred = _predict(spans, e.ts)
            for p in pred:
                if p == truth:
                    tp[p] += 1
                else:
                    fp[p] += 1
                    wrong.append((s.key, e.ts, truth, p))
            if truth not in pred:
                fn[truth] += 1
    return tp, fp, fn, wrong


def test_corpus_has_no_false_certain_and_probable_precision(env):
    tp, fp, fn, wrong = score(env)
    classes = sorted(set(tp) | set(fp) | set(fn))
    report = {c: (tp[c] / max(1, tp[c] + fp[c]), tp[c] / max(1, tp[c] + fn[c])) for c in classes}
    print("precision/recall per class:", json.dumps(report, indent=1))
    false_certain = [w for w in wrong if w[3].endswith(":certain")]
    assert not false_certain, false_certain
    for c in classes:
        if c.endswith(":probable"):
            assert report[c][0] >= 0.9, (c, report[c], wrong)
    assert not wrong, wrong  # the corpus is small and exact: every event must be classified as labelled


@pytest.mark.parametrize("text,hit", [
    ("ok summit", True), ("SUMMIT!", True), ("repo summit-orders", True), ("summitx", False),
    ("```\nsummit log line\n```\nco to jest?", False), ("2026-11-20 10:00 summit failed", False),
    ("Sumit mówi że", True), ("odpisz Summitowi", True), ("mail do Summitu", True), ("summitowego", True),
    ("summitxyz", False),
])
def test_keyword_whole_word_and_pasted_logs(env, text, hit):
    m = Matcher.build(env.projects(), cfg.Team(persons={}), cfg.load_machine())
    assert ("summit|keyword" in m.text_hits(text)) is hit


def test_path_match_is_exact_segment(env):
    m = Matcher.build(env.projects(), cfg.Team(persons={}), cfg.load_machine())
    assert "summit|cwd" in m.cwd_hits("/home/u/work/summit-orders/.claude/worktrees/x")
    assert not m.cwd_hits("/home/u/work/summit-orders-old")
    assert "summit|tool_path" in m.tool_hits('{"command": "git -C /a/summit-orders log"}')
    assert "summit|tool_path" not in m.tool_hits('{"command": "ls ~/.claude/projects/-home-a-summit-orders"}')


def test_mapped_local_checkout_with_other_name_is_certain(env):
    env.machine(project_paths={"summit": ["/data/klient-s"]})
    m = Matcher.build(env.projects(), cfg.Team(persons={}), cfg.load_machine())
    assert "summit|cwd" in m.cwd_hits("/data/klient-s/src")


def test_strip_quoted_keeps_prose():
    assert "zrób summit" in strip_quoted("zrób summit\n> quoted summit\n{\"a\": 1}")
    assert "quoted" not in strip_quoted("> quoted summit")


@pytest.mark.parametrize("url,hit", [
    ("https://smmt.test/", True), ("https://www.smmt.test/kontakt", True), ("https://APP.smmt.test", True),
    ("https://notsmmt.test/", False), ("https://smmt.test.evil.com/", False), ("https://smmt.test.1x.com/", False),
    ("https://smmt.test@evil.com/", False), ("https://smmt.test:x@evil.com/", False),  # userinfo, not the host
    ("https://www.google.com/search?q=smmt.test", False), ("https://acme.com/smmt.test", False),
    ("not a url", False), ("http://[::1", False),
])
def test_client_domain_is_the_url_host(env, url, hit):
    m = Matcher.build(env.projects(), cfg.Team(persons={}), cfg.load_machine())
    assert ("summit|domain" in m.tool_hits(json.dumps({"url": url}), "WebFetch")) is hit


@pytest.mark.parametrize("tool,inp,hit", [
    ("Bash", {"command": "dig +short MX smmt.test"}, True),
    ("Bash", {"command": "cd /tmp && curl -sI https://app.smmt.test/"}, True),
    ("Bash", {"command": "/usr/bin/ssh admin@smmt.test uptime"}, True),
    ("Bash", {"command": "sudo env X=1 curl https://smmt.test/"}, True),
    ("Bash", {"command": "scp f admin@smmt.test:/tmp/"}, True),
    ("Bash", {"command": "grep -rn smmt.test ~/notes"}, False),
    ("Bash", {"command": "echo mail it@partner.test | tee n.md"}, False),
    ("Bash", {"command": "grep smmt.test x; dig example.org"}, False),
    ("Bash", {"command": "echo 'x; curl smmt.test'"}, False),  # quoted text, not a command
    ("Bash", {"command": "curl https://acme.com/api -d note=smmt.test"}, False),  # data, not the host
    ("Bash", {"command": "ssh acme-host grep -r smmt.test /var/log"}, False),  # remote command argument
    ("Bash", {"command": "curl 'unbalanced"}, False),
    ("Bash", {"command": "curl https://acme.com > smmt.test"}, False),  # redirect file
    ("Bash", {"command": "curl -d smmt.test https://acme.com"}, False),  # option value
    ("Bash", {"command": "wget -O smmt.test https://acme.com"}, False),
    ("Bash", {"command": "scp smmt.test acme.com:/tmp/"}, False),  # local file, remote is acme.com
    ("Bash", {"command": "ssh -p 22 -i key admin@smmt.test"}, True),
    ("Bash", {"command": "dig +short @1.1.1.1 smmt.test 2>/dev/null"}, True),
    ("WebFetch", {"url": "https://smmt.test/"}, True),
    ("WebFetch", {"url": "https://acme.com/", "prompt": "compare with smmt.test"}, False),
    ("mcp__Claude_Browser__navigate", {"url": "https://smmt.test/"}, True),
    ("mcp__zoho-mail__ZohoMail_reply_to_mail", {"ccAddress": "it@partner.test"}, True),
    ("mcp__gmail-multi__gmail_send_email", {"to": ["Jan <it@partner.test>"]}, True),
    ("mcp__claude_ai_Gmail__create_draft", {"to": "it@partner.test"}, True),
    ("mcp__gmail-multi__gmail_send_email", {"to": '"it@smmt.test" <x@acme.com>'}, False),  # display name only
    ("mcp__gmail-multi__gmail_send_email", {"to": "Acme <x@acme.com>, IT <it@partner.test>"}, True),
    ("mcp__zoho-mail__ZohoMail_reply_to_mail", {"content": "see it@partner.test", "toAddress": "a@acme.com"}, False),
    ("mcp__zoho-mail__ZohoMail_search_mail_advanced", {"to": "it@partner.test"}, False),  # reading, not sending
    ("mcp__zoho-mail__ZohoMail_list_drafts", {"to": "it@partner.test"}, False),
    ("mcp__zoho-mail__ZohoMail_reply_to_thread", {"to": "it@partner.test"}, True),
    ("mcp__zoho-mail__ZohoMail_getForwardingRules", {"to": "it@partner.test"}, False),  # camelCase read
    ("mcp__zoho-mail__ZohoMail_searchSendLog", {"to": "it@partner.test"}, False),
    ("mcp__zoho-mail__ZohoMail_updateReplyToAddressSelf", {"to": "it@partner.test"}, False),  # settings
    ("mcp__gmail-multi__gmail_send_email", {"to": "it@partner.test"}, True),
    ("Bash", {"command": "curl https://smmt.test/api?x=1"}, True),
    ("Bash", {"command": "ssh -o StrictHostKeyChecking=no admin@smmt.test"}, True),
    ("Bash", {"command": "FOO=1 BAR=2 curl https://smmt.test"}, True),
    ("Bash", {"command": "curl -s https://acme.com\necho see https://smmt.test"}, False),  # next line, not curl
    ("Bash", {"command": "curl -s https://acme.com > o.json\ncat > n.md <<'EOF'\ncurl https://smmt.test\nEOF"}, False),
    ("Bash", {"command": "curl --referer https://smmt.test -x http://proxy.smmt.test:3128 https://acme.com"}, False),
    ("Bash", {"command": "cat <<EOF\nx\nEOF\ndig smmt.test"}, True),  # after the heredoc ends
    ("Bash", {"command": "cat > n.md <<\\EOF\ncurl https://smmt.test\nEOF"}, False),  # backslash-quoted marker
    ("Bash", {"command": "cat <<A <<B\nx\nA\ncurl https://smmt.test\nB"}, False),  # second heredoc body
    ("Bash", {"command": "curl https://acme.com  # compare https://smmt.test"}, False),  # inline comment
    ("Bash", {"command": "echo hi # ; curl https://smmt.test"}, False),  # `;` inside a comment
    ("Bash", {"command": "curl https://smmt.test/#top"}, True),  # `#` inside a word is a URL fragment
    ("Bash", {"command": "git commit -m \"fix\ncurl https://smmt.test/health\n\""}, False),  # quoted multi-line text
    ("Bash", {"command": "gh pr create --body 'Test plan:\ndig smmt.test\nok'"}, False),  # multi-line quoted body
    ("Bash", {"command": "echo \"a # b\"; dig smmt.test"}, True),  # `#` inside quotes is no comment
    ("Bash", {"command": "cat <<EOF\nnote\n  EOF\nssh smmt.test\nEOF"}, False),  # indented EOF is body text
    ("Bash", {"command": "cat <<-EOF\n\tx\n\tEOF\ndig smmt.test"}, True),  # <<- ends on a tab-indented EOF
    ("Bash", {"command": "ssh -B smmt.test e.com"}, False),  # bind interface value, not the target
    ("Bash", {"command": "ping -I smmt.test e.com"}, False),  # source interface value, not the target
    ("Bash", {"command": "curl -s \\\n  https://smmt.test/"}, True),  # line continuation
    ("Bash", {"command": "cat <<< hello\ncurl https://smmt.test/"}, True),  # here-string, not a heredoc
    ("Bash", {"command": "echo $((1 << N))\ncurl https://smmt.test/"}, True),  # shift, not a heredoc
    ("Bash", {"command": "curl https://acme.com/#x\ncurl https://smmt.test/"}, True),  # `#` is a fragment
    ("Bash", {"command": "# curl https://smmt.test/"}, False),  # a comment line
    ("Bash", {"command": "ping -c 3 smmt.test"}, True),
    ("Bash", {"command": "nc -w 5 smmt.test 443"}, True),
    ("Bash", {"command": "curl --data-ascii https://smmt.test/x https://acme.com"}, False),  # unknown option: a value
    ("Bash", {"command": "curl --preproxy http://smmt.test https://acme.com"}, False),
    ("Bash", {"command": "curl --json https://smmt.test/x https://acme.com"}, False),
    ("Bash", {"command": "wget -B https://smmt.test/ https://acme.com/f"}, False),
    ("Bash", {"command": "curl -fsSL -O https://smmt.test/f.tgz"}, True),  # flags only, then the target
    ("Bash", {"command": "curl -X POST --url https://smmt.test/api"}, True),
    ("Bash", {"command": "curl --referer=https://smmt.test https://acme.com"}, False),
    ("WebFetch", {"url": "https://acme.com\\@smmt.test/"}, False),  # backslash read as a slash
    ("Bash", {"command": "curl -u it@partner.test https://acme.com/"}, False),
    ("Bash", {"command": "ssh -i smmt.test acme.com"}, False),
    ("Write", {"content": "it@partner.test"}, False),
    ("Agent", {"prompt": "it@partner.test"}, False),
    ("SendMessage", {"message": "it@partner.test"}, False),
    ("Grep", {"pattern": "smmt.test"}, False),
    ("ExitPlanMode", {"plan": "mail it@smmt.test"}, False),
    ("Skill", {"args": "smmt.test"}, False),
    ("mcp__claude-artifacts__publish_version", {"content": "smmt.test"}, False),
    ("mcp__new-server__anything", {"url": "https://smmt.test/"}, False),
])
def test_client_domain_counts_only_as_an_action_target(env, tool, inp, hit):
    """ADR-0008: only the host or recipient an action targets; a mention anywhere else is no evidence."""
    m = Matcher.build(env.projects(), cfg.Team(persons={}), cfg.load_machine())
    assert ("summit|domain" in m.tool_hits(json.dumps(inp), tool)) is hit


def test_client_domain_in_person_text_is_only_a_keyword(env):
    m = Matcher.build(env.projects(), cfg.Team(persons={}), cfg.load_machine())
    assert "summit|domain" not in m.text_hits("napisz do it@partner.test")


@pytest.mark.parametrize("cmd", [
    "gh api repos/x/summit-orders/pulls", "gh pr list --repo x/summit-orders",
    "curl https://api.github.com/repos/x/summit-orders/actions/runs",
])
def test_project_repo_in_api_call_is_already_tool_path(env, cmd):
    """ADR-0008 option 1a: repo slugs in API calls are certain through `path_names`; no new rule needed."""
    m = Matcher.build(env.projects(), cfg.Team(persons={}), cfg.load_machine())
    assert "summit|tool_path" in m.tool_hits(json.dumps({"command": cmd}))


def test_shared_or_multi_project_domains_are_not_evidence(env):
    import dataclasses

    projects = env.projects()
    projects["summit"] = dataclasses.replace(
        projects["summit"], domains=("gmail.com", "mail.google.com", "com.pl", "partner.test", "both.pl", "parent.pl"))
    projects["acme"] = dataclasses.replace(projects["acme"], domains=("both.pl", "it.parent.pl"))
    m = Matcher.build(projects, cfg.Team(persons={}), cfg.load_machine())
    send = "mcp__zoho-mail__ZohoMail_send_mail"
    for addr in ("a@gmail.com", "x@mail.google.com", "a@both.pl", "a@parent.pl", "a@it.parent.pl", "a@x.com.pl"):
        assert not {h for h in m.tool_hits(json.dumps({"toAddress": addr}), send) if h.endswith("|domain")}, addr
    assert "summit|domain" in m.tool_hits(json.dumps({"toAddress": "a@partner.test"}), send)


def test_domain_check_is_fast_on_long_dotted_input(env):
    import time

    m = Matcher.build(env.projects(), cfg.Team(persons={}), cfg.load_machine())
    t = time.perf_counter()
    m.tool_hits('{"url": "' + "a." * 64000 + '"}', "WebFetch")
    assert time.perf_counter() - t < 5.0  # the first regex version took about 42 s


def test_hosting_suffix_is_not_a_client_domain_but_its_subdomain_is(env):
    import dataclasses

    projects = env.projects()
    projects["summit"] = dataclasses.replace(projects["summit"], domains=("github.io", "summit.github.io"))
    m = Matcher.build(projects, cfg.Team(persons={}), cfg.load_machine())
    assert "summit|domain" not in m.tool_hits(json.dumps({"url": "https://other.github.io/"}), "WebFetch")
    assert "summit|domain" in m.tool_hits(json.dumps({"url": "https://summit.github.io/"}), "WebFetch")
    projects["summit"] = dataclasses.replace(projects["summit"], domains=("waw.pl", "biz.pl"))
    m = Matcher.build(projects, cfg.Team(persons={}), cfg.load_machine())
    assert not m.tool_hits(json.dumps({"url": "https://someone.waw.pl/"}), "WebFetch")  # Polish regional suffix


# ---------------------------------------------------------------- deepest folder wins (ADR-0009, review 2026-11-22)


def _m():
    from worktime.attribution import Matcher, Target

    return Matcher([Target("evil", ("jan-user",)), Target("real", ("acme-app",)),
                    Target("real~proto", ("proto",)), Target("loc", (), (), ("/data/klienci/loc-app",))])


@pytest.mark.parametrize("cwd, want", [
    ("/home/jan-user/src/acme-app", {"real|cwd"}),                    # ancestor folder of another company: no
    ("/home/jan-user/notes", {"evil|cwd"}),                           # alone it still is evidence
    ("/home/jan-user/src/acme-app/proto", {"real|cwd", "real~proto|cwd"}),  # same company: both stay
    ("/data/klienci/loc-app/jan-user", {"evil|cwd"}),                 # deeper than the local checkout wins
    ("/data/klienci/loc-app/x", {"loc|cwd"}),
])
def test_cwd_ancestor_folder_of_another_company_is_no_evidence(cwd, want):
    assert _m().cwd_hits(cwd) == want


def test_tool_path_ancestor_folder_is_no_evidence_but_other_paths_count():
    m = _m()
    assert m.tool_hits("cat /home/jan-user/src/acme-app/main.py") == {"real|tool_path"}
    hits = m.tool_hits("diff /home/jan-user/todo.txt /home/x/acme-app/a.py")
    assert hits == {"evil|tool_path", "real|tool_path"}  # two paths: each its own deepest match


def _ranked():
    from worktime.attribution import Matcher, Target

    return Matcher([Target("summit", ("summit",)), Target("old", ("old-app",), rank=1),
                    Target("sub", ("supabase",), rank=2), Target("up", ("jan-user",), rank=3)])


@pytest.mark.parametrize("cwd, want", [
    ("/home/jan-user/src/summit/supabase", {"summit|cwd"}),   # shared subfolder never takes a code company's time
    ("/home/jan-user/src/summit", {"summit|cwd"}),            # shared ancestor neither
    ("/home/jan-user/src/old-app/supabase", {"old|cwd"}),       # between shared ones: the older wins, any depth
    ("/home/jan-user/notes/supabase", {"sub|cwd"}),             # newer over newest-ancestor: rank, not depth
    ("/tmp/supabase", {"sub|cwd"}),                              # alone it counts
])
def test_shared_company_never_takes_folder_time_from_a_code_or_older_company(cwd, want):
    assert _ranked().cwd_hits(cwd) == want


def test_shared_subfolder_tool_path_stays_with_the_code_company():
    assert _ranked().tool_hits("Edit /home/k/src/summit/supabase/migrations/001.sql") == {"summit|tool_path"}

