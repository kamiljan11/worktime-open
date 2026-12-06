"use strict";
// Czas pracy - single page, vanilla JS, no external resources. All text goes through textContent.

const TOKEN = document.querySelector('meta[name="wt-token"]').content;
const INSTANCE = document.querySelector('meta[name="wt-instance"]').content;
const S = { state: null, tab: "dzis", company: "", timerTick: null };
const $ = (id) => document.getElementById(id);
const REASON = { cwd: "folder projektu", tool_path: "plik w repo", tag: "przypisane ręcznie", keyword: "nazwa w treści",
  commit: "commit", internal: "praca nad licznikiem", domain: "domena klienta (URL, mail, komenda)" };
const CONF = { certain: "pewne", probable: "prawdopodobne", internal: "wewnętrzne" };
const STATUS = { zatwierdzony: "zatwierdzony", "w toku": "w toku", propozycja: "propozycja" };

function el(tag, attrs, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat()) if (c !== null && c !== undefined) n.append(c instanceof Node ? c : String(c));
  return n;
}
function svg(tag, attrs) {
  const n = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, v);
  return n;
}
function hm(s) {
  const m = Math.round((s || 0) / 60);
  return `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}`;
}
function hms(s) {
  s = Math.max(0, Math.floor(s));
  return `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}
function dt(ts) {
  if (!ts) return "";
  const d = typeof ts === "number" ? new Date(ts * 1000) : new Date(ts);
  return d.toLocaleString("pl-PL", { dateStyle: "short", timeStyle: "short" });
}
function tm(ts) { return new Date(ts * 1000).toLocaleTimeString("pl-PL", { hour: "2-digit", minute: "2-digit" }); }
function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); return n; }
function toast(msg, bad) {
  const t = el("div", { class: bad ? "bad" : "", text: msg });
  $("toast").append(t);
  setTimeout(() => t.remove(), bad ? 9000 : 4000);
}
function reasons(r) {
  const keys = Array.isArray(r) ? r : Object.keys(r || {});
  return keys.map((k) => el("span", { class: "tag", text: REASON[k] || k, title: k }));
}
function projectName(key) {
  const p = (S.state?.projects || []).find((x) => x.key === key);
  return p ? p.client : key;
}

async function api(path, body, timeoutMs) {
  let r;
  try {
    // a hung local server must end in the offline banner, not an endless spinner (state can take ~30 s)
    const signal = AbortSignal.timeout(timeoutMs || 60000);
    r = await fetch(path, body === undefined ? { cache: "no-store", signal } : {
      method: "POST", cache: "no-store", signal,
      headers: { "content-type": "application/json", "x-token": TOKEN }, body: JSON.stringify(body) });
  } catch (e) {
    $("offline").hidden = false;
    throw new Error("Serwer nie odpowiada.");
  }
  $("offline").hidden = true;
  let data = null;
  try { data = await r.json(); } catch (e) { data = null; }
  if (!r.ok || !data || data.ok === false) {
    const err = new Error((data && data.error) || `Błąd ${r.status}`);
    err.code = data && data.code;
    throw err;
  }
  return data;
}
async function act(btn, fn) {
  if (btn) btn.disabled = true;
  try { return await fn(); } catch (e) { toast(e.message, true); return null; } finally { if (btn) btn.disabled = false; }
}

// ------------------------------------------------------------------ state + chrome

async function load(refresh) {
  $("status").textContent = "liczę…";
  try {
    S.state = await api("/api/state" + (refresh ? "?refresh=1" : ""));
  } catch (e) {
    $("status").textContent = e.message;
    return;
  }
  const st = S.state;
  $("status").textContent = `stan z ${dt(st.generated_at)}` +
    (st.statuses.some((s) => s.status === "error") ? " · BŁĄD źródła (zob. Sprawdzenie)" : "");
  $("who").textContent = `${st.person} · ${st.machine_id}`;
  const pc = $("prop-count");
  pc.hidden = !st.proposals;
  pc.textContent = st.proposals || "";
  fillCompanies();
  render();
}
function fillCompanies() {
  const st = S.state;
  const sel = $("company");
  const keep = S.company;
  clear(sel).append(el("option", { value: "", text: "Wszystkie firmy" }),
    ...st.projects.map((p) => el("option", { value: p.key, text: p.client + (p.archived ? " (archiwum)" : "") })));
  sel.value = keep;
  for (const id of ["timer-company", "m-project"]) {
    const s = $(id);
    const v = s.value;
    clear(s).append(el("option", { value: "", text: "— wybierz firmę —" }),
      ...st.projects.filter((p) => !p.archived).map((p) => el("option", { value: p.key, text: p.client })));
    s.value = v || (st.projects.filter((p) => !p.archived).length === 1 ? st.projects[0].key : "");
  }
  const xp = $("x-project");
  const xv = xp.value;
  clear(xp).append(...st.projects.map((p) => el("option", { value: p.key, text: p.client })));
  xp.value = xv || S.company || (st.projects[0] && st.projects[0].key) || "";
  fillPeriods();
}
function fillPeriods() {
  const p = S.state.projects.find((x) => x.key === $("x-project").value);
  const s = $("x-period");
  clear(s);
  if (!p) return;
  for (const per of p.periods) s.append(el("option", { value: per.key, text: per.label }));
  s.append(el("option", { value: "probable", text: "Prawdopodobne (do wyjaśnienia)" }));
  exportLinks();
}
function exportLinks() {
  const q = `project=${encodeURIComponent($("x-project").value)}&period=${encodeURIComponent($("x-period").value)}`;
  $("x-csv").href = `/api/export?${q}&format=csv`;
  $("x-md").href = `/api/export?${q}&format=md`;
}
function show(tab) {
  S.tab = tab;
  for (const b of document.querySelectorAll("#tabs button")) b.classList.toggle("active", b.dataset.tab === tab);
  for (const s of document.querySelectorAll("section.tab")) s.hidden = s.id !== `tab-${tab}`;
  render();
}
function render() {
  if (!S.state) return;
  const f = { dzis: renderToday, firmy: renderFirmy, okresy: renderOkresy, zespol: renderZespol, koszt: renderKoszt, wpisy: renderWpisy,
    propozycja: renderProposal, sprawdzenie: renderDoctor, eksport: () => {} }[S.tab];
  f();
}
function rowsOf(company, billedOnly) {
  return S.state.rows.filter((r) => (!company || r.project === company) && (!billedOnly || r.billed));
}

// ------------------------------------------------------------------ Dziś

function renderToday() {
  const st = S.state;
  const nw = st.today.now_working;
  const box = clear($("now-working"));
  if (nw) {
    box.append(el("div", {}, "Teraz pracujesz nad: ", el("strong", { text: nw.client }), " ",
      el("span", { class: `tag ${nw.confidence}`, text: CONF[nw.confidence] || nw.confidence }),
      ...reasons(nw.reasons), el("span", { class: "muted", text: ` od ${tm(nw.since)}` })));
  } else {
    box.append(el("div", { class: "muted", text: "W ostatnich 15 minutach nie widać pracy przypisanej do żadnej firmy." }));
  }
  const rows = [];
  let tot = { h: 0, a: 0 };
  for (const [key, d] of Object.entries(st.today.projects)) {
    if (S.company && key !== S.company) continue;
    for (const [person, v] of Object.entries(d.persons)) {
      rows.push(el("tr", {}, el("td", { text: projectName(key) }), el("td", { text: person }),
        el("td", { class: "num", text: hm(v.human_s) }), el("td", { class: "num", text: hm(v.agent_s) }),
        el("td", { class: "num", text: hm(v.human_s + v.agent_s) })));
      tot.h += v.human_s; tot.a += v.agent_s;
    }
  }
  const t = el("table", {}, el("thead", {}, el("tr", {}, el("th", { text: "Firma" }), el("th", { text: "Osoba" }),
    el("th", { class: "num", text: "Człowiek" }), el("th", { class: "num", text: "Agenci" }),
    el("th", { class: "num", text: "Suma" }))), el("tbody", {}, rows.length ? rows :
    el("tr", {}, el("td", { colspan: 5, class: "muted", text: "Dziś jeszcze nic." }))),
    rows.length ? el("tfoot", {}, el("tr", { class: "total" }, el("td", { text: "Razem" }), el("td"),
      el("td", { class: "num", text: hm(tot.h) }), el("td", { class: "num", text: hm(tot.a) }),
      el("td", { class: "num", text: hm(tot.h + tot.a) }))) : null);
  clear($("today-table")).append(t);
  renderTimer();
}
function renderTimer() {
  const t = S.state.timer;
  $("timer-idle").hidden = !!t;
  $("timer-running").hidden = !t;
  clearInterval(S.timerTick);
  if (t) {
    const start = Date.parse(t.from) / 1000;
    $("timer-what").textContent = `${projectName(t.project)}${t.note ? " · " + t.note : ""} · od ${tm(start)}`;
    const tick = () => { $("timer-clock").textContent = hms(Date.now() / 1000 - start); };
    tick();
    S.timerTick = setInterval(tick, 1000);
  }
}

// ------------------------------------------------------------------ Firmy

function bucket(date, gran) {
  if (gran === "day") return date;
  if (gran === "month") return date.slice(0, 7);
  const d = new Date(date + "T12:00:00Z");
  const day = (d.getUTCDay() + 6) % 7;
  d.setUTCDate(d.getUTCDate() - day + 3);
  const y = d.getUTCFullYear();
  const w = 1 + Math.round(((d - Date.UTC(y, 0, 4)) / 86400000 - 3 + ((new Date(Date.UTC(y, 0, 4)).getUTCDay() + 6) % 7)) / 7);
  return `${y}-W${String(w).padStart(2, "0")}`;
}
function renderFirmy() {
  const gran = $("gran").value;
  const rows = rowsOf(S.company, true);
  const agg = new Map();
  const per = new Map();
  for (const r of rows) {
    const k = `${r.project}|${r.person}|${bucket(r.date, gran)}`;
    const a = agg.get(k) || { project: r.project, person: r.person, b: bucket(r.date, gran), h: 0, a: 0, w: 0 };
    a.h += r.human_s; a.a += r.agent_s; a.w += r.wallclock_s || 0;
    agg.set(k, a);
    const t = per.get(r.project) || { h: 0, a: 0 };
    t.h += r.human_s; t.a += r.agent_s;
    per.set(r.project, t);
  }
  const cards = clear($("firmy-totals"));
  for (const [key, t] of per) {
    const p = S.state.projects.find((x) => x.key === key);
    cards.append(el("div", { class: "card" }, el("div", { class: "muted", text: p ? p.client : key }),
      el("div", { class: "big", text: hm(t.h + t.a) }),
      el("div", { class: "muted", text: `Ludzie ${hm(t.h)} · agenci ${hm(t.a)} · rozliczane: ${p ? p.basis_label : ""}` })));
  }
  if (!per.size) cards.append(el("div", { class: "muted", text: "Brak rozliczanego czasu." }));
  const list = [...agg.values()].sort((x, y) => (x.project + x.b + x.person).localeCompare(y.project + y.b + y.person));
  const body = list.map((a) => el("tr", {}, el("td", { text: projectName(a.project) }), el("td", { text: a.person }),
    el("td", { text: a.b }), el("td", { class: "num", text: hm(a.h) }), el("td", { class: "num", text: hm(a.a) }),
    el("td", { class: "num", text: hm(a.h + a.a) })));
  const foot = [...per].map(([key, t]) => el("tr", { class: "total" }, el("td", { text: `${projectName(key)} razem` }),
    el("td"), el("td"), el("td", { class: "num", text: hm(t.h) }), el("td", { class: "num", text: hm(t.a) }),
    el("td", { class: "num", text: hm(t.h + t.a) })));
  clear($("firmy-table")).append(el("div", { class: "scroll" }, el("table", { id: "all-companies" },
    el("thead", {}, el("tr", {}, ...["Firma", "Osoba", gran === "day" ? "Dzień" : gran === "week" ? "Tydzień" : "Miesiąc"]
      .map((x) => el("th", { text: x })), ...["Ludzie", "Agenci", "Suma"].map((x) => el("th", { class: "num", text: x })))),
    el("tbody", {}, body), el("tfoot", {}, foot))));
  renderHistory();
}

function periodLabel(project, period) {
  const p = S.state.projects.find((x) => x.key === project);
  const x = p && p.periods.find((y) => y.key === period);
  return x ? x.label : period;
}

let historySeq = 0;  // renderFirmy runs on every filter change: only the newest answer may draw

async function renderHistory() {
  const seq = ++historySeq;
  const data = await act(null, () => api("/api/proposal"));
  if (!data || seq !== historySeq) return;
  const box = clear($("firmy-history"));
  const list = (data.history || []).filter((d) => !S.company || d.project === S.company);
  if (!list.length) { box.append(el("div", { class: "muted", text: "Brak zatwierdzonych dni." })); return; }
  const head = ["Firma", "Okres", "Dni same", "Dni z propozycji", "Z propozycji: ludzie", "Z propozycji: agenci",
    "Z propozycji: prawdop.", "Poprawione dni", "Zmiana (korekty)", "Czeka"];
  const delta = (s) => (s < 0 ? "−" : s > 0 ? "+" : "") + hm(Math.abs(s));
  box.append(el("div", { class: "scroll" }, el("table", { id: "acceptance-history" },
    el("thead", {}, el("tr", {}, ...head.map((x, i) => el("th", { class: i > 1 ? "num" : "", text: x })))),
    el("tbody", {}, list.map((d) => el("tr", {}, el("td", { text: projectName(d.project) }),
      el("td", { text: periodLabel(d.project, d.period) }), el("td", { class: "num", text: String(d.auto_days) }),
      el("td", { class: "num", text: String(d.proposal_days) }), el("td", { class: "num", text: hm(d.proposal_human_s) }),
      el("td", { class: "num", text: hm(d.proposal_agent_s) }), el("td", { class: "num", text: hm(d.proposal_probable_s) }),
      el("td", { class: "num", text: `${d.corrected_days} (${d.corrections}×)` }),
      el("td", { class: "num", text: delta(d.correction_human_s + d.correction_agent_s) }),
      el("td", { class: "num", text: String(d.pending) })))))));
}

// ------------------------------------------------------------------ Dodaj firmę (ADR-0009)

const csv = (id) => $(id).value.split(",").map((x) => x.trim()).filter(Boolean);

function npCandidate() {
  const name = $("np-name").value.trim();
  return { key: $("np-key").value.trim(), client: name, label: name, start: $("np-start").value,
    keywords: csv("np-keywords"), path_names: csv("np-paths"), repos: csv("np-repos"), domains: csv("np-domains") };
}

async function npSuggest(ev) {
  ev.preventDefault();
  $("err-np-name").textContent = "";
  if (!$("np-name").value.trim()) { $("err-np-name").textContent = "Podaj nazwę firmy."; return; }
  const r = await act($("np-suggest"), () => api("/api/project/suggest", { name: $("np-name").value.trim() }, 120000));
  if (!r) return;
  const c = r.candidate;
  $("np-key").value = c.key; $("np-start").value = c.start.slice(0, 10);
  $("np-keywords").value = c.keywords.join(", "); $("np-paths").value = c.path_names.join(", ");
  $("np-repos").value = c.repos.join(", "); $("np-domains").value = c.domains.join(", ");
  $("np-found").textContent = r.found.length
    ? `Znalezione repozytoria: ${r.found.map((f) => f.path).join("; ")}. Usuń te, które nie należą do firmy.`
    : "Nie znaleziono repozytoriów z tą nazwą. Dopisz folder albo repozytorium, jeśli jest.";
  if (r.key_taken) $("err-np-form").textContent = "Ten klucz już istnieje - zmień go.";
  clear($("np-result"));
  $("np-edit").hidden = false;
}

async function npPreview() {
  $("err-np-form").textContent = "";
  const box = clear($("np-result"));
  box.append(el("p", { class: "muted", text: "Liczę podgląd… pierwszy raz może potrwać do 3 minut." }));
  const r = await act($("np-preview"), () => api("/api/project/preview", { candidate: npCandidate() }, 300000));
  clear(box);
  if (!r) return;
  const why = Object.entries(r.reasons).map(([k, v]) => `${REASON[k] || k}: ${v}`).join(", ") || "brak dowodów";
  box.append(el("div", { class: "cards" },
    el("div", { class: "card" }, el("div", { class: "muted", text: `Pewne, ostatnie ${r.days} dni` }),
      el("div", { class: "big", text: hm(r.certain_human_s + r.certain_agent_s) }),
      el("div", { class: "muted", text: `Ty ${hm(r.certain_human_s)} · agenci ${hm(r.certain_agent_s)}` })),
    el("div", { class: "card" }, el("div", { class: "muted", text: "Prawdopodobne (nierozliczane)" }),
      el("div", { class: "big", text: hm(r.probable_human_s + r.probable_agent_s) }))),
    el("p", { class: "muted", text: `Dowody: ${why}. Foldery, repozytoria i domeny innej firmy nie są dozwolone (zapis zostanie odrzucony).` }));
}

async function npSave() {
  $("err-np-form").textContent = "";
  const r = await act($("np-save"), () => api("/api/project/add", { candidate: npCandidate() }));
  if (!r) return;
  toast(r.note);
  $("np-form").reset(); $("np-edit").hidden = true;
  await load(true);
}

// ------------------------------------------------------------------ Okresy

function chart(days) {
  const W = 900, H = 220, pad = 34;
  const s = svg("svg", { class: "chart", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Godziny per dzień" });
  const max = Math.max(3600, ...days.map((d) => Math.max(d.h + d.a, d.ph + d.pa)));
  const n = Math.max(days.length, 1);
  const slot = (W - pad - 6) / n;
  const bw = Math.max(3, Math.min(26, slot * 0.38));
  const y = (v) => H - 22 - (v / max) * (H - 40);
  for (let g = 0; g <= max; g += Math.max(3600, Math.ceil(max / 4 / 3600) * 3600)) {
    s.append(svg("line", { x1: pad, x2: W, y1: y(g), y2: y(g) }));
    const t = svg("text", { x: 2, y: y(g) + 4 }); t.textContent = `${g / 3600} h`; s.append(t);
  }
  days.forEach((d, i) => {
    const x = pad + i * slot + slot * 0.08;
    const add = (cls, v0, v1, xx) => { if (v1 > v0) s.append(svg("rect", { class: cls, x: xx, width: bw, y: y(v1), height: y(v0) - y(v1) })); };
    add("h", 0, d.h, x); add("a", d.h, d.h + d.a, x);
    add("ph", 0, d.ph, x + bw + 2); add("pa", d.ph, d.ph + d.pa, x + bw + 2);
    const title = svg("title", {});
    title.textContent = `${d.date}: Ty ${hm(d.h)}, agenci ${hm(d.a)}; prawdopodobne ${hm(d.ph)} / ${hm(d.pa)}`;
    const hit = svg("rect", { x: x - 2, y: 0, width: slot * 0.9, height: H, fill: "transparent" });
    hit.append(title); s.append(hit);
    if (n <= 16 || i % Math.ceil(n / 12) === 0) {
      const t = svg("text", { x, y: H - 6 }); t.textContent = d.date.slice(5); s.append(t);
    }
  });
  return s;
}
function renderOkresy() {
  const body = clear($("okresy-body"));
  const projects = S.state.projects.filter((p) => !S.company || p.key === S.company);
  for (const p of projects) {
    body.append(el("h2", { text: p.client }));
    for (const per of p.periods) {
      const rows = S.state.rows.filter((r) => r.project === p.key && r.period === per.key && r.person === S.state.person);
      if (!rows.length && !per.billed) continue;
      const byDay = new Map();
      for (const r of rows) {
        const d = byDay.get(r.date) || { date: r.date, h: 0, a: 0, ph: 0, pa: 0, prop: false };
        if (r.status !== "propozycja") { d.h += r.human_s; d.a += r.agent_s; } else d.prop = true;
        d.ph += r.probable_human_s || 0; d.pa += r.probable_agent_s || 0;
        byDay.set(r.date, d);
      }
      const days = [...byDay.values()].sort((a, b) => a.date.localeCompare(b.date));
      const tot = days.reduce((t, d) => ({ h: t.h + d.h, a: t.a + d.a, ph: t.ph + d.ph, pa: t.pa + d.pa }), { h: 0, a: 0, ph: 0, pa: 0 });
      body.append(el("div", { class: "card", id: `period-${p.key}-${per.key}` },
        el("div", { class: "row" }, el("strong", { text: per.label }),
          el("span", { class: per.billed ? "tag certain" : "tag", text: per.billed ? "rozliczany" : "informacyjnie" }),
          el("span", { text: `pewne: Ty ${hm(tot.h)} · agenci ${hm(tot.a)} · suma ${hm(tot.h + tot.a)}` }),
          el("span", { class: "muted", text: `prawdopodobne (osobno): ${hm(tot.ph)} / ${hm(tot.pa)}` })),
        days.length ? chart(days) : el("p", { class: "muted", text: "Brak danych w tym okresie." })));
    }
  }
}

// ------------------------------------------------------------------ Zespół

async function renderZespol() {
  const data = await act(null, () => api("/api/team"));
  if (!data) return;
  const tb = data.persons.map((p) => el("tr", { class: p.red ? "red" : "" },
    el("td", { text: p.name + (p.me ? " (ta maszyna)" : "") }), el("td", { text: p.last_run_at ? dt(p.last_run_at) : "nigdy" }),
    el("td", { text: p.last_push_at ? dt(p.last_push_at) : "—" }),
    el("td", { text: p.red ? (p.error || (p.age_s === null ? "brak danych" : p.age_s > data.stale_after_s ?
      `nieaktualne (${Math.round(p.age_s / 3600)} h)` : "problem")) : "OK" }),
    el("td", { text: [...p.flags, ...p.problems].join("; ") })));
  clear($("zespol-sync")).append(el("table", { id: "team-table" }, el("thead", {}, el("tr", {},
    ...["Osoba", "Ostatnie liczenie", "Ostatnia wysyłka", "Stan", "Uwagi"].map((x) => el("th", { text: x })))),
    el("tbody", {}, tb)),
    el("h2", { text: "Mapowanie (ostatnie 7 dni)" }),
    el("p", { class: "muted", text: "Ile plików sesji każda osoba ma przypisanych do firmy: pewnie, tylko prawdopodobnie, i ile zostało bez firmy (ten czas nie liczy się nikomu, dopóki nie dodacie firmy albo nie przypiszecie sesji)." }),
    ...data.persons.map((p) => el("div", {},
      el("h3", { text: p.name + (p.me ? " (ta maszyna)" : "") }),
      p.mapping.length ? el("table", { class: "mapping" }, el("thead", {}, el("tr", {},
        ...["Firma", "Pewne", "Tylko prawdopodobne", "Czas bez firmy"].map((x) => el("th", { text: x })))),
        el("tbody", {}, p.mapping.map((m) => el("tr", { class: m.project === "bez-firmy" && m.certain ? "warn" : "" },
          el("td", { text: m.project === "bez-firmy" ? "bez firmy" : projectName(m.project) }),
          el("td", { text: String(m.certain) }), el("td", { text: m.project === "bez-firmy" ? "—" : String(m.probable) }),
          el("td", { text: m.project === "bez-firmy" ? hm(m.lost_s) : "—" })))))
        : el("p", { class: "muted", text: "Brak danych o mapowaniu (starsza wersja programu albo jeszcze nie liczyło)." }))));
  const rows = rowsOf(S.company, true);
  const persons = [...new Set(rows.map((r) => r.person))].sort();
  const projects = [...new Set(rows.map((r) => r.project))];
  const sum = (pr, pe, f) => rows.filter((r) => r.project === pr && (!pe || r.person === pe)).reduce((t, r) => t + (r[f] || 0), 0);
  const trs = projects.map((pr) => el("tr", {}, el("td", { text: projectName(pr) }),
    ...persons.map((pe) => el("td", { class: "num", text: `${hm(sum(pr, pe, "sum_s"))} (Ty ${hm(sum(pr, pe, "human_s"))})` })),
    el("td", { class: "num", text: hm(sum(pr, null, "sum_s")) })));
  clear($("zespol-sum")).append(el("table", {}, el("thead", {}, el("tr", {}, el("th", { text: "Firma" }),
    ...persons.map((p) => el("th", { class: "num", text: p })), el("th", { class: "num", text: "Razem" }))),
  el("tbody", {}, trs.length ? trs : el("tr", {}, el("td", { class: "muted", text: "Brak danych." })))));
}

// ------------------------------------------------------------------ Koszty (agenci API, GitHub Actions)

function usd(x) { return "$" + x.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
function pct(x) { return `~${x.toLocaleString("pl-PL", { minimumFractionDigits: 1, maximumFractionDigits: 1 })}% tyg. limitu (szac.)`; }
async function renderCi() {
  const data = await act(null, () => api("/api/ci-cost"));
  if (!data) return;
  const cards = clear($("ci-totals"));
  const note = $("ci-note");
  if (!data.ok) {
    note.textContent = "Brak danych CI: " + data.statuses.map((s) => `${s.name}: ${s.detail || s.status}`).join("; ");
    return;
  }
  const min = (m) => `${m.toLocaleString("pl-PL")} min`;
  for (const p of data.projects.filter((x) => (!S.company || x.key === S.company) && x.has_repos)) {
    cards.append(el("div", { class: "card" }, el("div", { class: "muted", text: p.client }),
      el("div", { class: "big", text: usd(p.usd) }), el("div", { class: "muted", text: `wszystko w danych · ${min(p.minutes)}` }),
      el("div", { class: "muted", text: `rozliczany ${usd(p.billed_usd)} · ${min(p.billed_minutes)}` }),
      el("div", { class: "muted", text: `bieżący tydzień ${usd(p.week_usd)} · ${min(p.week_minutes)}` }),
      ...Object.entries(p.repos).sort((a, b) => b[1] - a[1]).map(([r, m]) => el("div", { class: "muted", text: `${r}: ${min(m)}` })),
      p.unpriced_minutes ? el("div", { class: "muted", text: `bez ceny: ${min(p.unpriced_minutes)}` }) : null,
      p.public_repos.length ? el("div", { class: "muted", text: `publiczne ($0): ${p.public_repos.join(", ")}` }) : null));
  }
  if (!cards.children.length) cards.append(el("div", { class: "muted", text: "Żadna firma nie ma repozytoriów z GitHub Actions." }));
  const bill = Object.entries(data.billing).flatMap(([o, ms]) => Object.entries(ms).map(([m, a]) =>
    `${o} ${m}: brutto ${usd(a.gross || 0)}, darmowa pula ${usd(a.discount || 0)}, netto ${usd(a.net || 0)}`));
  note.textContent = `Stan na ${data.synced_at ? dt(data.synced_at) : "?"}, dane od ${data.since}. Cennik ${data.pricing.as_of}. ` +
    (bill.length ? `GitHub (całe konto): ${bill.join("; ")}.` : "Billing GitHub niedostępny tym tokenem: nie wiadomo, ile pokrywa darmowa pula.");
}
async function renderKoszt() {
  renderCi();
  const data = await act(null, () => api("/api/cost"));
  if (!data) return;
  const cards = clear($("koszt-totals"));
  const note = $("koszt-note");
  if (!data.ok) {
    note.textContent = "Koszt niedostępny: " + data.statuses.map((s) => `${s.name}: ${s.detail || s.status}`).join("; ");
    clear($("koszt-table"));
    return;
  }
  const projects = data.projects.filter((p) => !S.company || p.key === S.company);
  for (const p of projects) {
    cards.append(el("div", { class: "card" }, el("div", { class: "muted", text: p.client }),
      el("div", { class: "big", text: usd(p.usd) }), el("div", { class: "muted", text: `cały projekt · ${pct(p.pct)}` }),
      el("div", { class: "muted", text: `rozliczany ${usd(p.billed_usd)} · ${pct(p.billed_pct)}` }),
      el("div", { class: "muted", text: `bieżący tydzień ${usd(p.week_usd)} · ${pct(p.week_pct)}` }),
      p.unpriced ? el("div", { class: "muted", text: `bez ceny: ${p.unpriced} wiadomości (${Object.entries(p.unpriced_models).map(([m, n]) => `${m}: ${n}`).join(", ")})` }) : null,
      p.probable_usd ? el("div", { class: "muted", text: `prawdopodobne (osobno): ${usd(p.probable_usd)}` }) : null));
  }
  if (!projects.length) cards.append(el("div", { class: "muted", text: "Brak firm." }));
  const pr = data.pricing;
  note.textContent = `Tydzień limitu od ${dt(data.week_start)}. Ceny: pricing.json (${pr.as_of}). ` +
    `${usd(pr.usd_per_weekly_pct)} = 1% limitu: ${pr.limit_source}.`;
  const body = projects.flatMap((p) => p.days.slice().reverse().map((d) => el("tr", {}, el("td", { text: p.client }),
    el("td", { text: d.date }), el("td", { text: S.state.projects.find((x) => x.key === p.key)?.periods.find((x) => x.key === d.period)?.label || d.period }),
    el("td", { class: "num", text: usd(d.usd) }), el("td", { class: "num", text: pct(d.pct) }),
    el("td", { class: "num", text: String(d.messages) }), el("td", { class: "num", text: String(d.unpriced) }),
    el("td", { class: "num", text: usd(d.probable_usd) }))));
  clear($("koszt-table")).append(el("div", { class: "scroll" }, el("table", { id: "cost-table" },
    el("thead", {}, el("tr", {}, ...["Firma", "Dzień", "Okres"].map((x) => el("th", { text: x })),
      ...["Koszt API", "Limit tygodniowy", "Wiadomości", "Bez ceny", "Prawdopodobne"].map((x) => el("th", { class: "num", text: x })))),
    el("tbody", {}, body.length ? body : el("tr", {}, el("td", { class: "muted", text: "Brak danych." }))))));
}

// ------------------------------------------------------------------ Wpisy ręczne

const FIELD_OF = { bad_date: "m-date", bad_time: "m-from", missing_from: "m-from", end_before_start: "m-to",
  missing_end: "m-to", too_long: "m-to", too_short: "m-to", future: "m-to", bad_hours: "m-hours", note_long: "m-note",
  bad_type: "m-type", bad_project: "m-project", overlap: "m-form" };
async function renderWpisy() {
  const data = await act(null, () => api("/api/manual"));
  if (!data) return;
  const ty = $("m-type");
  if (!ty.options.length) ty.append(el("option", { value: "", text: "—" }), ...data.types.map((t) => el("option", { value: t, text: t })));
  if (!$("m-date").value) $("m-date").value = new Date().toISOString().slice(0, 10);
  const rows = data.all.filter((e) => !S.company || e.project === S.company).map((e) => {
    const s = Date.parse(e.from) / 1000, en = Date.parse(e.to) / 1000;
    return el("tr", { class: e.deleted ? "tomb" : "", title: e.deleted ? `usunięty ${dt(e.deleted_at)} ${e.deleted_reason || ""}` : "" },
      el("td", { text: projectName(e.project) }), el("td", { text: `${dt(s)}–${tm(en)}` }),
      el("td", { class: "num", text: hm(en - s) }), el("td", { text: e.type }), el("td", { text: e.note }),
      el("td", { text: e.author }), el("td", { text: dt(e.created_at) }),
      el("td", {}, e.deleted ? el("span", { class: "muted", text: "usunięty" }) :
        el("button", { type: "button", class: "small ghost danger", text: "Usuń", onclick: (ev) => delEntry(ev.target, e) })));
  });
  clear($("manual-list")).append(el("div", { class: "scroll" }, el("table", { id: "manual-table" },
    el("thead", {}, el("tr", {}, ...["Firma", "Kiedy", "Czas", "Typ", "Notatka", "Autor", "Dodano", ""].map((x) => el("th", { text: x })))),
    el("tbody", {}, rows.length ? rows : el("tr", {}, el("td", { colspan: 8, class: "muted", text: "Brak wpisów." }))))));
}
async function delEntry(btn, e) {
  const reason = window.prompt(`Usunąć wpis „${e.note || e.type}”? Ślad zostaje w rejestrze. Powód (opcjonalnie):`, "");
  if (reason === null) return;
  const r = await act(btn, () => api("/api/manual/delete", { id: e.id, reason }));
  if (r) { toast(r.message); await load(true); }
}
async function submitManual(ev) {
  ev.preventDefault();
  for (const n of document.querySelectorAll("#manual-form .err")) n.textContent = "";
  const body = { project: $("m-project").value, date: $("m-date").value, from: $("m-from").value.trim(),
    to: $("m-to").value.trim(), hours: $("m-hours").value.trim().replace(",", "."), type: $("m-type").value,
    note: $("m-note").value, confirm_overlap: $("m-overlap").checked };
  if (!body.project) { $("err-m-project").textContent = "Wybierz firmę."; return; }
  try {
    $("m-submit").disabled = true;
    const r = await api("/api/manual/add", body);
    toast(r.message);
    $("m-from").value = $("m-to").value = $("m-hours").value = $("m-note").value = "";
    $("m-overlap").checked = false;
    await load(true);
  } catch (e) {
    const f = $(`err-${FIELD_OF[e.code] || "m-form"}`);
    f.textContent = e.message;
    toast(e.message, true);
  } finally { $("m-submit").disabled = false; }
}

// ------------------------------------------------------------------ Propozycja

async function renderProposal() {
  const data = await act(null, () => api("/api/proposal"));
  if (!data) return;
  const rows = data.rows.filter((r) => !S.company || r.project === S.company).map((r) => el("tr", {},
    el("td", {}, el("input", { type: "checkbox", class: "prop-sel", value: r.id, "aria-label": `zaznacz ${r.date}` })),
    el("td", { text: r.kind }), el("td", { text: projectName(r.project) }), el("td", { text: r.period }),
    el("td", { text: r.date }), el("td", { class: "num", text: hm(r.human_s) + (r.old_human_s !== null ? ` (było ${hm(r.old_human_s)})` : "") }),
    el("td", { class: "num", text: hm(r.agent_s) + (r.old_agent_s !== null ? ` (było ${hm(r.old_agent_s)})` : "") }),
    el("td", {}, ...reasons(r.reasons)), el("td", { class: "num", text: `${r.commits} / ${r.sessions}` }),
    el("td", {}, el("button", { type: "button", class: "small", text: "Akceptuj", onclick: (ev) => propAct(ev.target, [r.id], true) }), " ",
      el("button", { type: "button", class: "small ghost danger", text: "Odrzuć", onclick: (ev) => propAct(ev.target, [r.id], false) }))));
  clear($("prop-table")).append(el("div", { class: "scroll" }, el("table", { id: "proposal-table" },
    el("thead", {}, el("tr", {}, ...["", "Rodzaj", "Firma", "Okres", "Dzień", "Ty", "Agenci", "Dowody", "Commity/sesje", ""]
      .map((x) => el("th", { text: x })))),
    el("tbody", {}, rows.length ? rows : el("tr", {}, el("td", { colspan: 10, class: "muted", text: "Nic do akceptacji." }))))));
}
async function propAct(btn, ids, accept, all) {
  if (!all && !ids.length) { toast("Zaznacz wiersze.", true); return; }
  if (all && !window.confirm("Zaakceptować wszystkie wiersze propozycji?")) return;
  const r = await act(btn, () => api(accept ? "/api/proposal/accept" : "/api/proposal/reject", all ? { all: true } : { ids }));
  if (r) { toast(r.message); await load(true); }
}
function selectedProps() { return [...document.querySelectorAll(".prop-sel:checked")].map((x) => x.value); }

// ------------------------------------------------------------------ Sprawdzenie

async function renderDoctor() {
  const data = await act(null, () => api("/api/doctor"));
  if (!data) return;
  clear($("doctor-checks")).append(el("table", { id: "doctor-table" }, el("tbody", {}, data.sources.map((c) =>
    el("tr", {}, el("td", { class: `st-${c.status}`, text: { ok: "OK", warn: "UWAGA", error: "BŁĄD" }[c.status] }),
      el("td", { text: c.name }), el("td", { text: c.detail }))))));
  const flags = data.flags.filter((f) => !S.company || f.project === S.company);
  clear($("doctor-flags")).append(flags.length ? el("ul", {}, flags.map((f) => el("li", { text: `${projectName(f.project)} ${f.date}: ${f.flag}` })))
    : el("p", { class: "muted", text: "Brak flag." }));
  if (!$("ev-date").value) $("ev-date").value = new Date().toISOString().slice(0, 10);
}
async function loadEvidence(btn) {
  const project = S.company || (S.state.projects[0] && S.state.projects[0].key);
  if (!project) return;
  const q = `project=${encodeURIComponent(project)}&date=${encodeURIComponent($("ev-date").value)}` +
    ($("ev-internal").checked ? "&internal=1" : "");
  const data = await act(btn, () => api(`/api/evidence?${q}`));
  if (!data) return;
  const rows = data.intervals.map((iv) => {
    const sel = el("select", { "aria-label": "przenieś do" }, ...data.targets.map((t) => el("option", { value: t,
      text: t === "@internal" ? "praca nad licznikiem" : t === "none" ? "nic (nie liczyć)" : projectName(t) })));
    sel.value = iv.target.split("~")[0];
    return el("tr", {}, el("td", { text: `${tm(iv.from)}–${tm(iv.to)}` }), el("td", { class: "num", text: hm(iv.seconds) }),
      el("td", {}, el("span", { class: `tag ${iv.confidence}`, text: CONF[iv.confidence] || iv.confidence })),
      el("td", {}, ...reasons(iv.reasons)), el("td", { text: iv.session }), el("td", { text: iv.title }),
      el("td", {}, sel, " ", el("button", { type: "button", class: "small ghost", text: "Przenieś sesję",
        onclick: async (ev) => { const r = await act(ev.target, () => api("/api/tag", { session: iv.session, target: sel.value }));
          if (r) { toast(r.message); await load(true); loadEvidence(); } } })));
  });
  clear($("ev-table")).append(el("p", { class: "muted", text: `${projectName(project)}, ${data.date}` }),
    el("div", { class: "scroll" }, el("table", { id: "evidence-table" }, el("thead", {}, el("tr", {},
      ...["Przedział", "Czas", "Pewność", "Powody", "Sesja", "Tytuł", "Przypisanie"].map((x) => el("th", { text: x })))),
    el("tbody", {}, rows.length ? rows : el("tr", {}, el("td", { colspan: 7, class: "muted", text: "Brak przedziałów w tym dniu." }))))));
}

// ------------------------------------------------------------------ wiring

function wire() {
  for (const b of document.querySelectorAll("#tabs button")) b.addEventListener("click", () => show(b.dataset.tab));
  $("company").addEventListener("change", (e) => { S.company = e.target.value; if (S.company) $("x-project").value = S.company; fillPeriods(); render(); });
  $("refresh").addEventListener("click", (e) => act(e.target, () => load(true)));
  $("gran").addEventListener("change", renderFirmy);
  $("manual-form").addEventListener("submit", submitManual);
  $("np-form").addEventListener("submit", npSuggest);
  $("np-preview").addEventListener("click", npPreview);
  $("np-save").addEventListener("click", npSave);
  $("timer-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    $("err-timer-company").textContent = "";
    if (!$("timer-company").value) { $("err-timer-company").textContent = "Wybierz firmę."; return; }
    const r = await act($("timer-start"), () => api("/api/timer/start", { project: $("timer-company").value, note: $("timer-note").value }));
    if (r) { toast(r.message); await load(true); }
  });
  $("timer-stop").addEventListener("click", async (e) => {
    $("err-timer-to").textContent = "";
    try {
      e.target.disabled = true;
      const r = await api("/api/timer/stop", { to: $("timer-to").value.trim() });
      toast(r.message); $("timer-to").value = ""; await load(true);
    } catch (err) { $("err-timer-to").textContent = err.message; toast(err.message, true); } finally { e.target.disabled = false; }
  });
  $("timer-discard").addEventListener("click", async (e) => {
    if (!window.confirm("Odrzucić licznik bez zapisu?")) return;
    const r = await act(e.target, () => api("/api/timer/stop", { discard: true }));
    if (r) { toast(r.message); await load(true); }
  });
  $("prop-accept-sel").addEventListener("click", (e) => propAct(e.target, selectedProps(), true));
  $("prop-reject-sel").addEventListener("click", (e) => propAct(e.target, selectedProps(), false));
  $("prop-accept-all").addEventListener("click", (e) => propAct(e.target, [], true, true));
  $("ev-load").addEventListener("click", (e) => loadEvidence(e.target));
  $("x-project").addEventListener("change", fillPeriods);
  $("x-period").addEventListener("change", exportLinks);
  for (const id of ["x-csv", "x-md"]) $(id).addEventListener("click", () => toast("Pobieranie pliku…"));
  const tab = (location.hash || "").slice(1);
  if (tab && $(`tab-${tab}`)) show(tab);
  setInterval(() => { if (!document.hidden) load(false); }, 60000);
  setInterval(checkInstance, 10000);
}

// After an automatic update the server restarts on the same port with a new instance (and token): reload the page.
async function checkInstance() {
  try {
    const r = await fetch("/health", { cache: "no-store", signal: AbortSignal.timeout(5000) });
    const h = await r.json();
    if (h && h.instance && h.instance !== INSTANCE) location.reload();
  } catch (e) { /* server restarting or down: the api() banner covers it */ }
}

document.addEventListener("DOMContentLoaded", () => { wire(); load(false); });
