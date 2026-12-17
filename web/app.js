// Regenerix dashboard. Plain JS, no build step; all server data is inserted with textContent.
"use strict";

const STAGES = [
  ["load", "Load"], ["explore", "Explore UI"], ["generate", "Generate"], ["validate", "Validate"],
  ["execute", "Execute"], ["triage", "Triage"], ["evaluate", "Evaluate"], ["strengthen", "Harden"], ["report", "Report"],
];
const POLL_MS = 2000;
const state = { runId: null, lastEvent: 0, events: [], poll: null, report: null, files: [] };
const $ = (id) => document.getElementById(id);

function el(tag, attrs = {}, ...children) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v);
  }
  for (const c of children) if (c !== null && c !== undefined) n.append(c);
  return n;
}

async function api(path, options = {}) {
  const res = await fetch(path, options);
  const type = res.headers.get("content-type") || "";
  const body = type.includes("json") ? await res.json() : await res.text();
  if (!res.ok) {
    const d = body && body.detail;
    const err = new Error(Array.isArray(d) ? d.map((x) => x.msg).join("; ") : d || `Request failed (${res.status})`);
    err.status = res.status;
    throw err;
  }
  return body;
}

function headers() {
  const h = { "Content-Type": "application/json" };
  if ($("api_key").value) h["X-API-Key"] = $("api_key").value;
  return h;
}

function pill(node, run) {
  let cls = "pill", text = run.status;
  if (run.status === "running" || run.status === "queued") cls += " run";
  else if (run.status === "failed") cls += " bad";
  else if (run.status === "completed") cls += " ok";
  node.className = cls;
  node.textContent = text;
}

// ------------------------------------------------------------------ sidebar

async function loadMeta() {
  try {
    const h = await api("/api/health");
    $("health").textContent = `v${h.version}`;
    $("health").className = "pill ok";
  } catch {
    $("health").textContent = "API unreachable";
    $("health").className = "pill bad";
  }
  const [projects, providers] = await Promise.all([api("/api/projects"), api("/api/providers")]);
  $("project").replaceChildren(...projects.map((p) => el("option", { value: p.id }, `${p.id} (${p.path})`)));
  $("provider").replaceChildren(...providers.map((p) => {
    const o = el("option", { value: p.id }, p.label + (p.available ? "" : " (not configured)"));
    if (!p.available) o.disabled = true;
    return o;
  }));
  const llm = providers.find((p) => p.available && p.id !== "rules");
  if (llm) $("provider").value = llm.id;
  $("heal-llm").disabled = !llm;
}

async function loadRuns() {
  const runs = await api("/api/runs?limit=30");
  if (!runs.length) { $("runs").replaceChildren(el("li", { class: "sub" }, "No runs yet.")); return; }
  $("runs").replaceChildren(...runs.map((r) => {
    const p = el("span"); pill(p, r);
    const sub = r.summary ? `mutation ${r.summary.mutation_score}% · ${r.summary.defects} defect(s)` : r.options.provider;
    return el("li", { class: r.id === state.runId ? "selected" : "", onclick: () => openRun(r.id) },
      el("div", {}, el("div", { class: "name" }, `${r.project} · ${r.options.provider}`), el("div", { class: "sub" }, `${new Date(r.created_at).toLocaleString()} · ${sub}`)), p);
  }));
}

async function submitRun(ev) {
  ev.preventDefault();
  $("form-error").textContent = "";
  const body = {
    project: $("project").value, provider: $("provider").value,
    include_ui: $("include_ui").checked, mutation: $("mutation").checked,
    strengthen: $("strengthen").checked, compare_handwritten: $("compare_hw").checked,
  };
  if (body.strengthen && (!body.mutation || body.provider === "rules")) body.strengthen = false;
  $("submit").disabled = true;
  try {
    const r = await api("/api/runs", { method: "POST", headers: headers(), body: JSON.stringify(body) });
    await loadRuns();
    openRun(r.id);
  } catch (e) {
    if (e.status === 401) $("api-key-wrap").classList.remove("hidden");
    $("form-error").textContent = e.message;
  } finally {
    $("submit").disabled = false;
  }
}

// ------------------------------------------------------------------ run detail

function openRun(id) {
  clearTimeout(state.poll);
  Object.assign(state, { runId: id, lastEvent: 0, events: [], report: null, files: [] });
  $("empty").classList.add("hidden");
  $("run").classList.remove("hidden");
  for (const s of ["compare", "defects", "heal", "mutants", "tests"]) $(s).classList.add("hidden");
  $("events").replaceChildren();
  $("file-view").textContent = "";
  $("file-select").replaceChildren();
  refresh();
}

async function refresh() {
  const id = state.runId;
  try {
    const [run, events] = await Promise.all([api(`/api/runs/${id}`), api(`/api/runs/${id}/events?after=${state.lastEvent}`)]);
    if (id !== state.runId) return;
    header(run);
    appendEvents(events);
    stages(run);
    if (run.report && (!state.report || state.report.heal_runs.length !== run.report.heal_runs.length || state.report.generated_at !== run.report.generated_at)) {
      state.report = run.report;
      renderReport(run.report);
      loadFiles();
    }
    const busy = ["queued", "running"].includes(run.status) || ["queued", "running"].includes(run.heal_status);
    $("heal-run").disabled = busy;
    $("heal-run").textContent = run.heal_status === "running" ? "Healing run in progress..." : "Run on UI v2";
    if (busy) state.poll = setTimeout(refresh, POLL_MS);
    else loadRuns();
  } catch (e) {
    $("run-error").textContent = e.message;
  }
}

function header(run) {
  $("run-title").textContent = `${run.project} · ${run.options.provider}`;
  const o = run.options;
  $("run-meta").textContent = `run ${run.id} · UI ${o.include_ui ? "on" : "off"} · mutation ${o.mutation ? "on" : "off"} · hardening ${o.strengthen ? "on" : "off"} · ${new Date(run.created_at).toLocaleString()}`;
  pill($("run-status"), run);
  $("run-error").textContent = run.error || "";
  $("download").classList.toggle("hidden", run.status !== "completed");
  $("download").href = `/api/runs/${run.id}/download`;
}

function appendEvents(events) {
  if (!events.length) return;
  state.lastEvent = events[events.length - 1].id;
  state.events.push(...events);
  for (const e of events) $("events").append(el("li", { class: e.level }, el("span", { class: "stage" }, e.stage), el("span", { class: "msg" }, e.message)));
  $("events").scrollTop = $("events").scrollHeight;
}

function stages(run) {
  const seen = new Set(state.events.map((e) => e.stage));
  const warned = new Set(state.events.filter((e) => e.level !== "info").map((e) => e.stage));
  const last = state.events.length ? state.events[state.events.length - 1].stage : null;
  const running = ["queued", "running"].includes(run.status);
  $("stages").replaceChildren(...STAGES.map(([k, label]) => {
    let cls = seen.has(k) ? (warned.has(k) ? "warn" : "done") : "";
    if (running && k === last) cls = "active";
    return el("li", { class: cls }, label);
  }));
}

function barRow(label, value, max, cls, suffix = "%") {
  const pct = value === null || value === undefined ? 0 : Math.min(100, (100 * value) / max);
  const fill = el("div", { class: `bar-fill ${cls}` });
  fill.style.width = `${pct}%`; // CSSOM, not a style attribute, so the strict CSP allows it
  return el("div", { class: "bar-row" }, el("span", {}, label),
    el("div", { class: "bar-track" }, fill),
    el("span", { class: "val" }, value === null || value === undefined ? "n/a" : `${value}${suffix}`));
}

function renderReport(r) {
  const g = r.suites.generated, h = r.suites.handwritten;
  const metric = (label, key, max = 100, suffix = "%") =>
    el("div", { class: "metric" }, el("div", { class: "label" }, label),
      barRow("Generated", g[key], max, "gen", suffix), h ? barRow("Hand-written", h[key], max, "hand", suffix) : null);
  const maxTests = Math.max(g.tests, h ? h.tests : 0);
  $("compare-grid").replaceChildren(
    metric("Mutation score (API tests)", "mutation_score"),
    metric("Line coverage", "line_coverage"),
    metric("Branch coverage", "branch_coverage"),
    metric("Tests", "tests", maxTests, ""),
  );
  const m = r.mutation;
  $("compare-note").textContent = m.mutants.length
    ? `${m.mutants.length} mutants. Killed only by the generated suite: ${m.only_generated_kills}; only by the hand-written suite: ${m.only_handwritten_kills}.` +
      (r.strengthen && r.strengthen.proposed ? ` LLM hardening kept ${r.strengthen.kept}/${r.strengthen.proposed} new tests, which killed ${r.strengthen.newly_killed} more mutants.` : "")
    : "Mutation testing was not run.";
  $("compare").classList.remove("hidden");

  $("defects").classList.toggle("hidden", !r.defects.length);
  $("defect-list").replaceChildren(...r.defects.map((d) =>
    el("li", {}, el("b", {}, d.title), ` (${d.verdict})`, el("span", { class: "ev" }, d.evidence))));

  $("heal").classList.toggle("hidden", !Object.keys(r.locators || {}).length);
  renderHeal(r.heal_runs[r.heal_runs.length - 1]);

  renderMutants();
  $("mutants").classList.toggle("hidden", !m.mutants.length);

  const origins = Object.entries(g.by_origin || {}).sort((a, b) => b[1] - a[1]);
  const max = Math.max(1, ...origins.map(([, n]) => n));
  $("origin-bars").replaceChildren(...origins.map(([o, n]) => barRow(o, n, max, "gen", "")));
  $("unresolved").textContent = r.unresolved_scenarios.length ? "Not automated: " + r.unresolved_scenarios.map((u) => `${u.ref} (${u.reason})`).join("; ") : "";
  $("tests").classList.remove("hidden");
}

function renderHeal(hr) {
  if (!hr) { $("heal-summary").replaceChildren(); $("heal-table").classList.add("hidden"); return; }
  const card = (label, a, b) => el("div", { class: "metric" }, el("div", { class: "label" }, label), el("div", { class: "big" }, a === null || a === undefined ? "n/a" : `${a}/${b}`));
  $("heal-summary").replaceChildren(
    card(`Hand-written UI tests on ${hr.ui_version}`, hr.handwritten && hr.handwritten.passed, hr.handwritten && hr.handwritten.total),
    card("Generated, healing off", hr.healing_off.passed, hr.healing_off.total),
    card("Generated, healing on", hr.healing_on.passed, hr.healing_on.total),
    el("div", { class: "metric" }, el("div", { class: "label" }, "Heals written back"), el("div", { class: "big" }, String(hr.accepted))),
  );
  $("heal-table").querySelector("tbody").replaceChildren(...hr.heals.map((h) => {
    const tag = h.new_selector ? el("span", { class: `tag ${h.accepted ? "ok" : "warn"}` }, h.accepted ? "healed · accepted" : `healed (${h.method})`) : el("span", { class: "tag bad", title: h.reason }, "refused");
    return el("tr", {}, el("td", {}, h.key), el("td", {}, el("code", {}, h.old_selector)),
      el("td", {}, el("code", {}, h.new_selector || "—")), el("td", {}, h.score.toFixed(2)), el("td", { title: h.reason }, tag));
  }));
  $("heal-table").classList.remove("hidden");
}

function renderMutants() {
  const r = state.report;
  if (!r) return;
  const f = $("mutant-filter").value;
  const rows = r.mutation.mutants.filter((m) =>
    f === "all" ? true : f === "survived" ? m.generated === "survived" : m.generated !== "survived" && m.handwritten === "survived");
  const status = (s) => s ? el("span", { class: `tag ${s === "survived" ? "bad" : "ok"}` }, s) : "—";
  $("mutant-rows").replaceChildren(...rows.slice(0, 80).map((m) => el("tr", {},
    el("td", {}, `${m.id}`, el("div", { class: "hint" }, `${m.file}:${m.line}`)),
    el("td", {}, m.description),
    el("td", {}, el("code", {}, m.original), el("br"), el("code", {}, "→ " + m.mutated)),
    el("td", {}, status(m.generated)), el("td", {}, status(m.handwritten)))));
  if (!rows.length) $("mutant-rows").replaceChildren(el("tr", {}, el("td", { colspan: "5" }, "None.")));
}

async function loadFiles() {
  state.files = await api(`/api/runs/${state.runId}/files`);
  const sel = $("file-select");
  const current = sel.value;
  sel.replaceChildren(...state.files.map((f) => el("option", { value: f.name }, f.name)));
  const pick = state.files.find((f) => f.name === current) || state.files.find((f) => f.name.startsWith("test_ui")) || state.files[0];
  if (pick) { sel.value = pick.name; showFile(pick.name); }
}

async function showFile(name) {
  $("file-view").textContent = await api(`/api/runs/${state.runId}/files/${encodeURIComponent(name)}`);
}

async function runHeal() {
  $("run-error").textContent = "";
  try {
    await api(`/api/runs/${state.runId}/heal`, { method: "POST", headers: headers(),
      body: JSON.stringify({ ui_version: "v2", accept: $("heal-accept").checked, use_llm: $("heal-llm").checked }) });
    $("heal-run").disabled = true;
    refresh();
  } catch (e) {
    if (e.status === 401) $("api-key-wrap").classList.remove("hidden");
    $("run-error").textContent = e.message;
  }
}

document.addEventListener("DOMContentLoaded", () => {
  $("run-form").addEventListener("submit", submitRun);
  $("refresh").addEventListener("click", loadRuns);
  $("heal-run").addEventListener("click", runHeal);
  $("mutant-filter").addEventListener("change", renderMutants);
  $("file-select").addEventListener("change", (e) => showFile(e.target.value));
  loadMeta().catch((e) => ($("form-error").textContent = e.message));
  loadRuns().catch(() => {});
});
