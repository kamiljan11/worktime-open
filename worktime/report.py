"""Render day rows as CSV + markdown. Pure (no I/O except `write_reports`).

Units (FIXLIST 10): every stored number is integer seconds. Tables show H:MM, computed from whole minutes per
row; totals are the sum of the row minutes, so rows always add up to TOTAL. Decimal hours are given next to it.
Billed rows, probable rows and informational periods go to separate files/sections (FIXLIST 11).
"""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime
from pathlib import Path

from .assemble import STATUS_PROPOSED, DayRow, period_label
from .config import Project
from .fsutil import atomic_write
from .measure import BILLED

BASIS_LABEL = {"sum": "suma (Ty + agenci)", "wallclock": "czas zegarowy (suma przedziałów)", "human": "tylko człowiek"}


def minutes(s: int) -> int:
    return int(round(s / 60))


def hm(mins: int) -> str:
    sign = "-" if mins < 0 else ""
    mins = abs(mins)
    return f"{sign}{mins // 60}:{mins % 60:02d}"


def dec(mins: int) -> str:
    return f"{mins / 60:.2f}"


FIELDS = ("human_s", "agent_s", "wallclock_s", "agent_session_s", "manual_s", "switching_s",
          "probable_human_s", "probable_agent_s", "probable_agent_session_s")


def row_minutes(r: DayRow) -> dict[str, int]:
    out = {f: minutes(getattr(r, f)) for f in FIELDS}
    out["sum_s"] = out["human_s"] + out["agent_s"]
    out["commits"] = r.commits
    return out


def totals(rows: Iterable[DayRow]) -> dict[str, int]:
    t: dict[str, int] = defaultdict(int)
    for r in rows:
        for k, v in row_minutes(r).items():
            t[k] += v
    return dict(t)


def billed_value(p: Project, t: dict[str, int]) -> int:
    return {"sum": t.get("sum_s", 0), "wallclock": t.get("wallclock_s", 0), "human": t.get("human_s", 0)}[
        p.billing_basis]


def group(rows: Iterable[DayRow], keyfn: Callable[[str], str]) -> list[tuple[str, dict[str, int]]]:
    g: dict[str, list[DayRow]] = defaultdict(list)
    for r in rows:
        g[keyfn(r.date)].append(r)
    return [(k, totals(v)) for k, v in sorted(g.items())]


def iso_week(d: str) -> str:
    y, w, _ = date.fromisoformat(d).isocalendar()
    return f"{y}-W{w:02d}"


def month(d: str) -> str:
    return d[:7]


BILLED_CSV = ["date", "status", "human_h", "agent_h", "sum_h", "wallclock_h", "agent_session_h", "manual_h",
              "switching_h", "human_s", "agent_s", "sum_s", "wallclock_s", "agent_session_s", "commits", "method",
              "reasons", "sessions", "commit_shas", "flags",
              "api_usd", "weekly_limit_pct_est",  # agents at API prices, a comparison (ADR-0010)
              "ci_minutes", "ci_list_usd"]  # GitHub Actions minutes and their list price (ADR-0011)


def billed_rows(rows: list[DayRow], project: str) -> list[DayRow]:
    return [r for r in rows if r.project == project and r.period == BILLED and r.status != STATUS_PROPOSED]


def _day_usd(cost, project: str, date: str) -> float:
    d = cost.days.get((project, BILLED, date))
    return d.usd if d else 0.0


def _cost_cells(cost, amount: float) -> list[str]:
    """api_usd + estimated % of the weekly limit; empty without cost data (never a made-up 0)."""
    if cost is None:
        return ["", ""]
    from .cost import weekly_pct

    return [f"{amount:.2f}", f"{weekly_pct(cost.pricing, amount):.2f}"]


def _ci_day(ci, r: DayRow) -> tuple[int, float] | None:
    """(minutes rounded as shown, list USD) of one day; None when there is no CI data for it (a gap, not a 0)."""
    if ci is None or not ci.has_data(r.project, r.date):
        return None
    d = ci.days.get((r.project, r.date))
    return (round(d.minutes), d.usd) if d else (0, 0.0)


def _ci_cells(ci, rows: list[DayRow]) -> list[str]:
    """ci_minutes + ci_list_usd of the days in `rows`, summed from the per-day values as shown (TOTAL = sum of rows);
    empty when none of the days has CI data (never a made-up 0)."""
    ds = [x for r in rows if (x := _ci_day(ci, r)) is not None]
    if not ds:
        return ["", ""]
    return [str(sum(m for m, _ in ds)), f"{sum(round(u, 2) for _, u in ds):.2f}"]


def to_billed_csv(rows: list[DayRow], cost=None, ci=None) -> str:
    """`cost` = cost.CostResult, `ci` = ci_cost.CiResult (both optional): fill their columns, else they stay empty.
    TOTAL is the sum of the rows above it, like every other column."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(BILLED_CSV)
    for r in rows:
        m = row_minutes(r)
        w.writerow([r.date, r.status, dec(m["human_s"]), dec(m["agent_s"]), dec(m["sum_s"]), dec(m["wallclock_s"]),
                    dec(m["agent_session_s"]), dec(m["manual_s"]), dec(m["switching_s"]), r.human_s, r.agent_s,
                    r.sum_s, r.wallclock_s, r.agent_session_s, r.commits, r.method,
                    ";".join(f"{k}={v}" for k, v in sorted(r.reasons.items())), r.sessions,
                    " ".join(r.commit_shas), " | ".join(r.flags),
                    *_cost_cells(cost, _day_usd(cost, r.project, r.date) if cost else 0.0), *_ci_cells(ci, [r])])
    t = totals(rows)
    w.writerow(["TOTAL", "", dec(t.get("human_s", 0)), dec(t.get("agent_s", 0)), dec(t.get("sum_s", 0)),
                dec(t.get("wallclock_s", 0)), dec(t.get("agent_session_s", 0)), dec(t.get("manual_s", 0)),
                dec(t.get("switching_s", 0)), "", "", "", "", "", t.get("commits", 0), "", "", "", "", "",
                *_cost_cells(cost, sum(_day_usd(cost, r.project, r.date) for r in rows) if cost else 0.0),
                *_ci_cells(ci, rows)])
    return buf.getvalue()


def to_probable_csv(rows: list[DayRow], project: str) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["date", "period", "probable_human_h", "probable_agent_h", "probable_agent_session_h"])
    for r in rows:
        if r.project == project and (r.probable_human_s or r.probable_agent_s):
            m = row_minutes(r)
            w.writerow([r.date, r.period, dec(m["probable_human_s"]), dec(m["probable_agent_s"]),
                        dec(m["probable_agent_session_s"])])
    return buf.getvalue()


def to_prior_csv(rows: list[DayRow], p: Project) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["period", "label", "date", "status", "human_h", "agent_h", "sum_h", "wallclock_h",
                "agent_session_h", "commits", "reasons"])
    for r in rows:
        if r.project == p.key and r.period != BILLED:
            m = row_minutes(r)
            w.writerow([r.period, period_label(p, r.period), r.date, r.status, dec(m["human_s"]), dec(m["agent_s"]),
                        dec(m["sum_s"]), dec(m["wallclock_s"]), dec(m["agent_session_s"]), r.commits,
                        ";".join(f"{k}={v}" for k, v in sorted(r.reasons.items()))])
    return buf.getvalue()


_HEAD = ("| {k} | Ty | agenci | suma | zegarowo | sesje agentów | ręczne | przełączanie | commity |\n"
         "|---|---|---|---|---|---|---|---|---|")


def _line(label: str, m: dict[str, int]) -> str:
    return (f"| {label} | {hm(m.get('human_s', 0))} | {hm(m.get('agent_s', 0))} | {hm(m.get('sum_s', 0))} | "
            f"{hm(m.get('wallclock_s', 0))} | {hm(m.get('agent_session_s', 0))} | {hm(m.get('manual_s', 0))} | "
            f"{hm(m.get('switching_s', 0))} | {m.get('commits', 0)} |")


def to_markdown(p: Project, rows: list[DayRow], generated: float, extra: dict | None = None) -> str:
    extra = extra or {}
    tz = p.tz
    br = billed_rows(rows, p.key)
    t = totals(br)
    out = [f"# {p.client}: czas pracy ({p.label})", "",
           f"Wygenerowano {datetime.fromtimestamp(generated, tz):%Y-%m-%d %H:%M %Z}. Start rozliczania "
           f"{p.start:%Y-%m-%dT%H:%M:%SZ}. Osoba: {extra.get('person', '?')}.", "",
           f"**Rozliczane: {BASIS_LABEL[p.billing_basis]} = {hm(billed_value(p, t))} h "
           f"({dec(billed_value(p, t))} h).** Podstawa rozliczenia to pole `billing_basis` projektu "
           "(decyzja właściciela).", "",
           "Ty = czas człowieka (prompty + wpisy ręczne, po podziale między firmy). Agenci = czas pracy agentów "
           "(sesje równoległe jako suma przedziałów). Suma = Ty + agenci (liczy podwójnie czas równoległy). "
           "Zegarowo = suma przedziałów Ty ∪ agenci (realnie upłynęło). Sesje agentów = suma po plikach "
           "(widać równoległość). Godziny w formacie H:MM, sumy z pełnych minut wierszy.", "",
           "## Razem (rozliczane, pewne)", "", _HEAD.format(k="zakres"), _line("TOTAL", t), ""]
    for title, fn in (("Tygodnie", iso_week), ("Miesiące", month)):
        out += [f"## {title}", "", _HEAD.format(k=title.lower())] + [_line(k, g) for k, g in group(br, fn)] + [""]
    head, sep = _HEAD.format(k="data").split("\n")
    out += ["## Dni (rozliczane)", "", head + " status | metoda | powody | flagi |", sep + "---|---|---|---|"]
    for r in br:
        out.append(_line(r.date, row_minutes(r)) + f" {r.status} | {r.method} | "
                   + ", ".join(f"{k}:{v}" for k, v in sorted(r.reasons.items())) + " | " + "; ".join(r.flags) + " |")
    out += ["", "## Prawdopodobne (osobno, NIE wliczone)", "",
            "Okna wokół wiadomości, które nazywają projekt w sesjach poza repo projektu. Do przejrzenia; "
            "`worktime tag <sesja> <projekt>` przenosi całą sesję do pewnych.", "",
            "| data | okres | Ty | agenci | sesje agentów |", "|---|---|---|---|---|"]
    for r in rows:
        if r.project == p.key and (r.probable_human_s or r.probable_agent_s):
            m = row_minutes(r)
            out.append(f"| {r.date} | {period_label(p, r.period)} | {hm(m['probable_human_s'])} | "
                       f"{hm(m['probable_agent_s'])} | {hm(m['probable_agent_session_s'])} |")
    out += ["", "## Okresy informacyjne (nie rozliczane)", "",
            "Praca przed startem: prototyp i inne okresy. Nigdy w sumie rozliczanej. Okresy mogą się nakładać.", "",
            "| okres | dni | od | do | Ty | agenci | suma | zegarowo | sesje agentów | commity |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    per: dict[str, list[DayRow]] = defaultdict(list)
    for r in rows:
        if r.project == p.key and r.period != BILLED:
            per[r.period].append(r)
    for key in [x.key for x in p.prior_periods] + ["before"]:
        rs = per.get(key, [])
        if not rs:
            continue
        m = totals(rs)
        ds = sorted(r.date for r in rs)
        out.append(f"| {period_label(p, key)} | {len(ds)} | {ds[0]} | {ds[-1]} | {hm(m['human_s'])} | "
                   f"{hm(m['agent_s'])} | {hm(m['sum_s'])} | {hm(m['wallclock_s'])} | {hm(m['agent_session_s'])} | "
                   f"{m['commits']} |")
    if extra.get("activity") is not None:
        out += activity_markdown(p, extra["activity"])
    if extra.get("network") is not None:
        out += network_markdown(p, extra["network"])
    if extra.get("cost") is not None:
        out += cost_markdown(p, extra["cost"])
    if extra.get("ci") is not None:
        out += ci_markdown(p, extra["ci"])
    if extra.get("statuses"):
        out += ["", "## Źródła danych", "", "| źródło | status | szczegóły | liczba |", "|---|---|---|---|"]
        out += [f"| {s.name} | {s.status} | {s.detail} | {s.count} |" for s in extra["statuses"]]
    if extra.get("problems"):
        out += ["", "## Problemy z rejestrem", ""] + [f"- {x}" for x in extra["problems"]]
    return "\n".join(out) + "\n"


def to_activity_csv(p: Project, act: dict) -> str:
    """Probable activity outside Claude Code per day and source (ADR-0006). Never billed."""
    from .activity import SOURCES

    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["date", "browser_h", "mail_h", "calendar_h", "together_h"])  # order = SOURCES
    for (key, d), secs in sorted(act.get("days", {}).items()):
        if key == p.key:
            w.writerow([d, *[dec(minutes(secs.get(s, 0))) for s in SOURCES], dec(minutes(secs.get("razem", 0)))])
    return buf.getvalue()


def activity_markdown(p: Project, act: dict) -> list[str]:
    from .activity import SOURCES, add_command

    out = ["", "## Aktywność poza Claude Code (prawdopodobna, NIE wliczona)", "",
           "Historia przeglądarki, wysłana poczta i kalendarz dopasowane do słów kluczowych i domen projektu. "
           "Może się pokrywać z czasem pewnym. Do rozliczenia trafia tylko to, co dodasz jako wpis ręczny.", ""]
    days = sorted((d, secs) for (k, d), secs in act.get("days", {}).items() if k == p.key)
    if not days:
        out.append("Brak dopasowanej aktywności" + ("" if act.get("statuses") else " (żadne źródło nie jest włączone)")
                   + ".")
    else:
        out += ["| data | " + " | ".join(SOURCES) + " | razem |", "|---" * (len(SOURCES) + 2) + "|"]
        out += [f"| {d} | " + " | ".join(hm(minutes(secs.get(s, 0))) for s in SOURCES)
                + f" | {hm(minutes(secs.get('razem', 0)))} |" for d, secs in days]
    sug = [s for s in act.get("suggestions", []) if s.project == p.key]
    if sug:
        out += ["", "### Podpowiedzi wpisów ręcznych", "", "Sprawdź i dodaj tylko to, co było pracą dla klienta:", ""]
        out += [f"- `{add_command(s, p.tz)}`" for s in sug]
    return out


NETWORK_LABELS = {"api_ty": "API: Ty", "api_agenci": "API: agenci", "wifi": "Wi-Fi", "sonda": "sonda",
                  "razem": "razem"}  # keys = netloss.COLUMNS


def to_network_csv(p: Project, net: dict) -> str:
    """Time lost to the network per day (ADR-0007). Upper bounds; never billed, never subtracted."""
    from .netloss import COLUMNS

    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["date", "api_human_h", "api_agents_h", "wifi_h", "probe_h", "together_h"])  # order = COLUMNS
    for (key, d), secs in sorted(net.get("days", {}).items()):
        if key == p.key:
            w.writerow([d, *[dec(minutes(secs.get(c, 0))) for c in COLUMNS]])
    return buf.getvalue()


def network_markdown(p: Project, net: dict) -> list[str]:
    from .netloss import COLUMNS

    out = ["", "## Stracone przez sieć (NIE wliczone, NIE odjęte)", "",
           "Górne granice czasu czekania na sieć w czasie pracy w Claude Code: błąd połączenia z API do następnej "
           "odpowiedzi (maks. 30 min, minus zwykły czas odpowiedzi tej sesji), zerwane Wi-Fi i nieudane sondy "
           "łączności w czasie sesji. Godziny w tabelach wyżej ich nie odejmują; decyzja należy do Ciebie.", ""]
    days = sorted((d, secs) for (k, d), secs in net.get("days", {}).items() if k == p.key)
    if not days:
        out.append("Brak strat w czasie pracy.")
        return out
    out += ["| data | " + " | ".join(NETWORK_LABELS[c] for c in COLUMNS) + " |", "|---" * (len(COLUMNS) + 1) + "|"]
    out += [f"| {d} | " + " | ".join(hm(minutes(secs.get(c, 0))) for c in COLUMNS) + " |" for d, secs in days]
    return out


def cost_markdown(p: Project, res) -> list[str]:
    """Agents' work at API list prices (ADR-0010): a comparison with the subscription, never a bill."""
    from .cost import fmt_usd, pct_label

    pr = res.pricing
    pc = res.projects.get(p.key)
    out = ["", "## Koszt agentów w cenach API (porównanie, NIE rachunek)", "",
           "Ile kosztowałaby praca agentów przypisana do tej firmy (te same przedziały co czas pewny), gdyby szła "
           "przez płatne API zamiast subskrypcji. Ceny: `pricing.json` "
           f"({pr.as_of}; {pr.source}). Procent limitu tygodniowego to szacunek z jednego pomiaru: "
           f"{fmt_usd(pr.usd_per_weekly_pct)} = 1% limitu ({pr.limit_source}).", ""]
    if pc is None or (pc.messages == 0 and pc.probable_usd == 0):
        out.append("Brak wiadomości agentów przypisanych do tej firmy.")
        return out
    wk = datetime.fromtimestamp(res.week_start, p.tz)
    out += ["| zakres | koszt API | limit tygodniowy |", "|---|---|---|",
            f"| cały projekt (wszystkie okresy) | {fmt_usd(pc.usd)} | {pct_label(pr, pc.usd)} |",
            f"| rozliczany (od startu) | {fmt_usd(pc.billed_usd)} | {pct_label(pr, pc.billed_usd)} |",
            f"| bieżący tydzień limitu (od {wk:%Y-%m-%d %H:%M}) | {fmt_usd(pc.week_usd)} | "
            f"{pct_label(pr, pc.week_usd)} |", ""]
    if pc.probable_usd:
        out += [f"Prawdopodobne (osobno, NIE wliczone): {fmt_usd(pc.probable_usd)}.", ""]
    if pc.unpriced:
        models = ", ".join(f"{m}: {n}" for m, n in sorted(pc.unpriced_models.items()))
        out += [f"Bez ceny: {pc.unpriced} wiadomości ({models}); nie wliczone do kwot.", ""]
    out += ["| data | okres | koszt API | limit tygodniowy | wiadomości | bez ceny | prawdopodobne |",
            "|---|---|---|---|---|---|---|"]
    for (key, period, d), dc in sorted(res.days.items(), key=lambda x: (x[0][2], x[0][1])):
        if key == p.key:
            out.append(f"| {d} | {period_label(p, period)} | {fmt_usd(dc.usd)} | {pct_label(pr, dc.usd)} | "
                       f"{dc.messages} | {dc.unpriced} | {fmt_usd(dc.probable_usd)} |")
    return out


def _billing_lines(p: Project, res) -> list[str]:
    """What GitHub's billing API reported for the project's repos and their accounts, as reported (ADR-0011)."""
    from .ci_cost import fmt_usd, repo_of

    repos = [r for r in (repo_of(x) for x in p.repos) if r]
    out: list[str] = []
    for owner in sorted({r.split("/")[0] for r in repos}):
        months = res.billing.get(owner)
        if not isinstance(months, dict) or not months:
            out.append(f"- `{owner}`: billing GitHub niedostępny tym tokenem [NIEPEWNE: czy darmowa pula planu "
                       "pokrywa te minuty]")
            continue
        for month, m in sorted(months.items()):
            acc = m.get("account", {})
            part = "" if m.get("final") else f" (miesiąc niepełny, stan na {m.get('fetched', '?')})"
            out.append(f"- `{owner}` {month}{part}, całe konto: {acc.get('minutes', 0):.0f} min, brutto "
                       f"{fmt_usd(acc.get('gross', 0))}, rabat (darmowa pula planu) {fmt_usd(acc.get('discount', 0))}, "
                       f"**netto {fmt_usd(acc.get('net', 0))}**")
            for r in repos:
                if r.startswith(owner + "/") and (x := m.get("repos", {}).get(r.split("/")[1])):
                    out.append(f"  - repo `{r}`: {x.get('minutes', 0):.0f} min, brutto {fmt_usd(x.get('gross', 0))}, "
                               f"netto {fmt_usd(x.get('net', 0))}")
    return out


def _range(res, key: str) -> str:
    rng = res.covered.get(key)
    return f"{rng[0]} – {rng[1]}" if rng else "brak pełnego odczytu (uruchom `worktime ci-sync`)"


def _synced(res) -> str:
    return datetime.fromtimestamp(res.synced_at, UTC).strftime("%Y-%m-%d %H:%M UTC") if res.synced_at else "?"


def ci_markdown(p: Project, res) -> list[str]:
    """GitHub Actions minutes of the project's repos at list price (ADR-0011); the bill is GitHub's, shown apart."""
    from .ci_cost import SELF_HOSTED, UNPRICED, fmt_min, fmt_usd

    pr = res.pricing
    pc = res.projects.get(p.key)
    out = ["", "## Koszt GitHub Actions (minuty i cena listowa)", "",
           "Minuty jobów w repozytoriach projektu (`repos` w konfiguracji), każdy job zaokrąglony w górę do minuty, "
           f"wycenione cennikiem `ci-pricing.json` ({pr.as_of}). Repozytorium publiczne i runner self-hosted = $0. "
           "Cena listowa to nie rachunek: darmowa pula planu GitHub może pokrywać część albo całość "
           f"(miesięcznie: {', '.join(f'{k} {fmt_usd(v)}' for k, v in pr.included_usd.items())}). "
           f"Odczytane dni (wszystkie repo projektu): {_range(res, p.key)}, stan na {_synced(res)} "
           "(`worktime ci-sync`; bez timera). Dzień poza tym zakresem = pusta komórka w CSV, nie 0.", ""]
    if pc is None or pc.minutes == 0:
        out.append("Brak jobów GitHub Actions w odczytanych dniach." if p.key in res.covered else
                   "Brak danych: repozytoria tej firmy nie zostały w pełni odczytane "
                   "(albo projekt nie ma pola `repos`).")
        return out + ([""] + _billing_lines(p, res) if p.repos else [])
    out += ["| zakres | minuty | cena listowa |", "|---|---|---|",
            f"| wszystko w danych | {fmt_min(pc.minutes)} | {fmt_usd(pc.usd)} |",
            f"| rozliczany (od startu) | {fmt_min(pc.billed_minutes)} | {fmt_usd(pc.billed_usd)} |",
            f"| bieżący tydzień (od poniedziałku) | {fmt_min(pc.week_minutes)} | {fmt_usd(pc.week_usd)} |", ""]
    names = {SELF_HOSTED: "self-hosted ($0)", UNPRICED: "bez ceny (większe runnery / nieznane etykiety)"}
    skus = ", ".join(f"{names.get(k, k)} {fmt_min(v)}" for k, v in sorted(pc.by_sku.items()))
    per_repo = ", ".join(f"`{k}` {fmt_min(v)}" for k, v in sorted(pc.repos.items()))
    out.append(f"Minuty per runner: {skus}. Per repo: {per_repo}.")
    if pc.public_repos:
        out.append(f"Publiczne (bez opłat, minuty pokazane): {', '.join(sorted(pc.public_repos))}.")
    if pc.unpriced_minutes:
        out.append(f"Bez ceny: {fmt_min(pc.unpriced_minutes)} min; nie wliczone do kwot.")
    out += ["", "Rachunek wg GitHub (billing API, jak zgłoszony):", ""] + _billing_lines(p, res)
    out += ["", "| data | minuty | cena listowa | bez ceny |", "|---|---|---|---|"]
    for (key, d), dc in sorted(res.days.items()):
        if key == p.key:
            out.append(f"| {d} | {fmt_min(dc.minutes)} | {fmt_usd(dc.usd)} | {fmt_min(dc.unpriced_minutes)} |")
    return out


def write_reports(out: Path, p: Project, rows: list[DayRow], generated: float, extra: dict | None = None) -> list[Path]:
    """Atomic writes (temp + rename): a crash never leaves half a CSV (FIXLIST 2)."""
    files = {
        out / f"{p.key}-daily.csv": to_billed_csv(billed_rows(rows, p.key), (extra or {}).get("cost"),
                                                  (extra or {}).get("ci")),
        out / f"{p.key}-probable.csv": to_probable_csv(rows, p.key),
        out / f"{p.key}-prior.csv": to_prior_csv(rows, p),
        out / f"{p.key}-report.md": to_markdown(p, rows, generated, extra),
    }
    act = (extra or {}).get("activity")
    if act is not None:
        files[out / f"{p.key}-activity.csv"] = to_activity_csv(p, act)
    net = (extra or {}).get("network")
    if net is not None:
        files[out / f"{p.key}-network.csv"] = to_network_csv(p, net)
    for path, text in files.items():
        atomic_write(path, text)
    return list(files)
