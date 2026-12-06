"""Generate the labelled attribution corpus (synthetic sessions). Run: python3 tests/fixtures/attribution/make_corpus.py

Every event carries "_label" = "<target>:<class>" (class certain | probable | internal | none); the scanner
ignores unknown keys, the test compares the label with the predicted class of the event's timestamp.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).parent
T = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
ST = "/home/u/work/summit-orders"
AC = "/home/u/work/acme-shop"
OR = "/home/u/.claude"
CW = "/home/u/.config/Claude/scratch-workspaces/abc/def"
n = 0


def ev(kind, minute, cwd, label, text="", tools=(), end=False, **extra):
    global n
    n += 1
    t = (T + timedelta(minutes=minute)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    base = {"parentUuid": None, "isSidechain": False, "type": kind, "uuid": f"c-{n:06d}", "timestamp": t,
            "cwd": cwd, "_label": label, **extra}
    if kind == "user":
        base["message"] = {"role": "user", "content": text}
    else:
        content = [{"type": "text", "text": text or "ok"}]
        content += [{"type": "tool_use", "id": f"tu{n}", "name": "Bash", "input": {"command": c}} for c in tools]
        base["message"] = {"role": "assistant", "content": content, "stop_reason": "end_turn" if end else "tool_use"}
    return base


def result(minute, cwd, label):
    e = ev("user", minute, cwd, label)
    e["message"]["content"] = [{"type": "tool_result", "tool_use_id": "x", "content": "out"}]
    return e


SESSIONS = {
    "pure_summit": [ev("user", 0, ST, "summit:certain", "dodaj walidację zamówień"),
                     ev("assistant", 1, ST, "summit:certain", tools=["npm test"]),
                     result(2, ST, "summit:certain"),
                     ev("assistant", 3, ST, "summit:certain", end=True),
                     ev("user", 20, ST, "summit:certain", "a teraz acme? nie, dalej tutaj"),
                     ev("assistant", 22, ST, "summit:certain", end=True)],
    "other_client": [ev("user", 0, AC, "acme:certain", "napraw koszyk"),
                     ev("assistant", 2, AC, "acme:certain", tools=["pytest"]),
                     ev("user", 30, AC, "acme:certain", "porównaj z tym co robimy w Summit"),
                     ev("assistant", 31, AC, "acme:certain", end=True)],
    "orch_mention_once": [ev("user", 0, OR, "summit:probable", "jak idzie Summit?"),
                          ev("assistant", 2, OR, "summit:probable", "sprawdzam", end=True),
                          ev("user", 40, OR, "none:none", "przypomnij mi o fakturach"),
                          ev("assistant", 41, OR, "none:none", end=True),
                          ev("user", 60, OR, "none:none", "a co z pogodą"),
                          ev("assistant", 61, OR, "none:none", end=True)],
    "orch_tracker": [ev("user", 0, OR, "@internal:internal", "napraw worktime, liczy źle godziny summit"),
                     ev("assistant", 1, OR, "@internal:internal", tools=["cd /home/u/src/worktime && pytest -q"]),
                     ev("assistant", 4, OR, "@internal:internal", tools=["git -C /home/u/work/summit-orders log"]),
                     ev("assistant", 6, OR, "@internal:internal", end=True)],
    "cowork": [ev("user", 0, CW, "summit:probable", "przygotuj ofertę dla Summit na etap 2"),
               ev("assistant", 3, CW, "summit:probable", end=True),
               ev("user", 30, CW, "summit:certain", "zapisz to w repo"),
               ev("assistant", 31, CW, "summit:certain", tools=["cat > /home/u/work/summit-orders/docs/offer.md"]),
               ev("assistant", 33, CW, "summit:certain", end=True),
               ev("user", 70, CW, "acme:probable", "teraz mail do Acme"),
               ev("assistant", 72, CW, "acme:probable", end=True)],
    "mid_switch": [ev("user", 0, OR, "acme:certain", "zrób deploy"),
                   ev("assistant", 1, OR, "acme:certain", tools=["cd /home/u/work/acme-shop && make deploy"]),
                   ev("assistant", 3, OR, "acme:certain", end=True),
                   ev("user", 8, OR, "summit:certain", "a teraz tamto drugie repo"),
                   ev("assistant", 9, OR, "summit:certain", tools=["git -C /home/u/work/summit-orders status"]),
                   ev("assistant", 11, OR, "summit:certain", end=True),
                   ev("user", 60, OR, "acme:probable", "napisz klientowi acme podsumowanie"),
                   ev("assistant", 62, OR, "acme:probable", end=True)],
    "pasted_log": [ev("user", 0, OR, "none:none",
                      "co to za błąd w bsm?\n```\n2026-11-20 ERROR summit-orders build failed\n```"),
                   ev("assistant", 1, OR, "none:none", end=True),
                   ev("user", 30, OR, "none:none",
                      "<system-reminder>Linked sessions now: summit-agent = done</system-reminder>ok dalej"),
                   ev("assistant", 31, OR, "none:none", end=True),
                   ev("user", 60, OR, "none:none",
                      "Another Claude session sent a message: summit PR merged"),
                   ev("assistant", 61, OR, "none:none", end=True)],
    "backup_folder": [ev("user", 0, "/home/u/backup-of-summit-orders-old", "none:none", "posprzątaj"),
                      ev("assistant", 2, "/home/u/backup-of-summit-orders-old", "none:none", end=True)],
}
SUBAGENTS = {
    "orch_sub/subagents/agent-1": [ev("assistant", 100, OR, "summit:certain",
                                      tools=["rg TODO /home/u/work/summit-orders/src"], isSidechain=True),
                                   ev("assistant", 104, OR, "summit:certain", isSidechain=True, end=True)],
}


def main() -> None:
    for name, evs in {**SESSIONS, **SUBAGENTS}.items():
        p = HERE / "projects" / "-corpus" / f"{name}.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in evs), encoding="utf-8")


if __name__ == "__main__":
    main()
