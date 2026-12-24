/* Indicator Check — interface layer only.
 *
 * Every status, number, unit, caveat and sentence on this page came from the
 * Python service over /api. Nothing here decides anything: there is no copy of
 * the rules in the browser, so the page cannot disagree with the MCP server or
 * the evidence file about the same request.
 */
"use strict";

const $ = (id) => document.getElementById(id);

const state = {
  boot: null,
  assessment: null,
  originalQuestion: null,
  revisions: [],
  snapshotId: null,
  lastSentBody: null,
};

/* ---------- transport ---------- */

async function api(path, body) {
  const options = body
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
    : {};
  let response;
  try {
    response = await fetch(path, options);
  } catch (err) {
    throw new Error(
      "Could not reach the local service. If it has stopped, restart it with " +
      "`python -m pipeline.serve`. No result is shown rather than a stale one."
    );
  }
  const payload = await response.json().catch(() => ({ error: "The service returned something unreadable." }));
  if (!response.ok) throw new Error(payload.error || `Request failed (${response.status}).`);
  return payload;
}

/* ---------- boot ---------- */

async function boot() {
  try {
    state.boot = await api("/api/bootstrap");
  } catch (err) {
    $("snapshot-line").textContent = err.message;
    return;
  }
  state.snapshotId = state.boot.current_snapshot;
  renderSnapshotLine();
  renderExamples();
  renderManualControls();
  wireEvents();
}

function currentSnapshot() {
  return (state.boot.snapshots || []).find((s) => s.snapshot_id === state.snapshotId) || {};
}

function renderSnapshotLine() {
  const snap = currentSnapshot();
  const line = $("snapshot-line");
  line.textContent = "";
  if (!snap.snapshot_id) {
    line.textContent = "No snapshot loaded. Run: python -m pipeline.refresh";
    return;
  }
  if (snap.mode === "fixture") {
    const badge = document.createElement("span");
    badge.className = "mode-fixture";
    badge.textContent = "SYNTHETIC TEST DATA — not World Bank observations, not quotable";
    line.append(badge, " ");
  }
  const age = snap.age_days === null || snap.age_days === undefined ? null : snap.age_days;
  const stale = age !== null && age > 30 ? " · this snapshot is over 30 days old" : "";
  line.append(
    `Snapshot ${snap.snapshot_id} · retrieved ${snap.retrieved_utc} · ` +
    `upstream last updated ${snap.upstream_lastupdated || "not reported"} · ` +
    `period searched ${(snap.period || []).join("–")}${stale}`
  );
}

function renderExamples() {
  const list = $("examples");
  list.textContent = "";
  for (const example of state.boot.examples) {
    const li = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.append(document.createTextNode(example.label));
    const note = document.createElement("span");
    note.className = "ex-note";
    note.textContent = example.note;
    button.append(note);
    button.addEventListener("click", () => {
      $("question").value = example.label;
      runQuestion(example.label);
    });
    li.append(button);
    list.append(li);
  }
}

function option(value, label) {
  const o = document.createElement("option");
  o.value = value === null ? "" : String(value);
  o.textContent = label;
  return o;
}

function renderManualControls() {
  const code = $("m-code");
  code.textContent = "";
  for (const entry of state.boot.catalogue) code.append(option(entry.code, `${entry.name} (${entry.code})`));

  const unit = $("m-unit");
  unit.textContent = "";
  for (const u of state.boot.units) {
    unit.append(option(u.id, u.label + (u.held ? "" : " — no series held")));
  }

  for (const id of ["m-a", "m-b"]) {
    const select = $(id);
    select.textContent = "";
    for (const c of state.boot.countries) select.append(option(c.iso3, c.name));
  }
  $("m-b").value = "THA";

  const year = $("m-year");
  year.textContent = "";
  year.append(option("latest_common", "Latest year both cover"));
  const snap = currentSnapshot();
  const [from, to] = snap.period || [2000, 2026];
  for (let y = to; y >= from; y--) year.append(option(y, String(y)));

  const snapshots = $("m-snapshot");
  snapshots.textContent = "";
  for (const s of state.boot.snapshots) {
    snapshots.append(option(s.snapshot_id, `${s.snapshot_id} (${s.mode})`));
  }
  snapshots.value = state.snapshotId;
}

/* ---------- staleness ---------- */

function markStale() {
  if (!state.assessment) return;
  state.assessment = null;
  state.revisions = [];
  state.originalQuestion = null;
  for (const id of ["decision", "comparison", "coverage", "trace-panel"]) $(id).hidden = true;
  $("evidence-body").hidden = true;
  $("evidence-placeholder").hidden = false;
  $("copy-button").disabled = true;
  $("download-button").disabled = true;
  $("stale").hidden = false;
}

function wireEvents() {
  $("ask-form").addEventListener("submit", (event) => {
    event.preventDefault();
    runQuestion($("question").value);
  });
  $("question").addEventListener("input", markStale);
  $("reset-button").addEventListener("click", () => {
    $("question").value = state.boot.examples[0].label;
    markStale();
    $("stale").hidden = true;
  });
  for (const id of ["m-code", "m-unit", "m-a", "m-b", "m-year", "m-snapshot"]) {
    $(id).addEventListener("change", markStale);
  }
  $("m-snapshot").addEventListener("change", () => {
    state.snapshotId = $("m-snapshot").value;
    renderSnapshotLine();
    renderManualControls();
    $("m-snapshot").value = state.snapshotId;
  });
  $("manual-run").addEventListener("click", runManual);
  $("copy-button").addEventListener("click", copySentence);
  $("download-button").addEventListener("click", downloadEvidence);
  $("trace-close").addEventListener("click", () => { $("trace-panel").hidden = true; });
}

/* ---------- running a check ---------- */

async function runQuestion(question) {
  state.originalQuestion = question;
  state.revisions = [];
  await run({ question, snapshot_id: state.snapshotId });
}

async function runManual() {
  const unitValue = $("m-unit").value;
  const yearValue = $("m-year").value;
  const request = {
    operation: "compare",
    code: $("m-code").value,
    level: "country",
    unit: unitValue === "" ? null : unitValue,
    countries: [$("m-a").value, $("m-b").value],
    year: yearValue === "latest_common" ? "latest_common" : Number(yearValue),
  };
  state.originalQuestion = state.originalQuestion || "(set with the manual controls)";
  await run({ request, question: state.originalQuestion, snapshot_id: state.snapshotId });
}

async function run(body) {
  $("stale").hidden = true;
  $("check-button").disabled = true;
  try {
    body.revisions = state.revisions;
    state.lastSentBody = body;
    const assessment = await api("/api/assess", body);
    state.assessment = assessment;
    render(assessment);
  } catch (err) {
    showError(err.message);
  } finally {
    $("check-button").disabled = false;
  }
}

function showError(message) {
  state.assessment = null;
  const panel = $("decision");
  panel.hidden = false;
  $("status-chip").className = "chip BLOCK";
  $("status-chip").textContent = "ERROR";
  $("status-note").textContent = "";
  $("decision-headline").textContent = "The check did not run.";
  $("decision-detail").textContent = message;
  $("decision-next").textContent = "";
  for (const id of ["choices", "keep-original", "limits", "warnings", "question-trace"]) $(id).hidden = true;
  for (const id of ["comparison", "coverage"]) $(id).hidden = true;
  $("evidence-body").hidden = true;
  $("evidence-placeholder").hidden = false;
}

/* ---------- rendering ---------- */

const STATUS_NOTE = {
  READY: "Basic checks passed for a descriptive comparison. Not a significance test.",
  REVIEW: "The sentence is withheld until the notes below have been read.",
  CLARIFY: "A choice is needed before any number is shown.",
  BLOCK: "This request cannot be answered from this data.",
};

function render(a) {
  $("decision").hidden = false;
  $("status-chip").className = "chip " + a.status;
  $("status-chip").textContent = a.status;
  $("status-note").textContent = STATUS_NOTE[a.status] || "";

  const explanation = a.explanation || {};
  $("decision-headline").textContent = explanation.headline || "";
  $("decision-detail").textContent = explanation.detail || "";
  $("decision-next").textContent = explanation.next || "";

  renderChoices(a);
  renderList("limits", a.limits || []);
  renderList("warnings", (a.warnings || []).map((w) => w.text));
  renderQuestionTrace(a);
  renderComparison(a);
  renderCoverage(a);
  renderEvidence(a);

  if (a.manual_mode_required) $("manual").open = true;
}

function renderChoices(a) {
  const box = $("choices");
  box.textContent = "";
  const keep = $("keep-original");
  keep.hidden = true;
  keep.textContent = "";

  if (!a.alternatives) { box.hidden = true; return; }
  box.hidden = false;
  for (const alt of a.alternatives) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = alt.id === "use_offered_unit" ? "primary" : "quiet";
    button.textContent = alt.label;
    button.addEventListener("click", () => {
      if (alt.id === "keep_original") {
        showKeepOriginal(a);
        return;
      }
      state.revisions.push({
        field: "unit",
        from: String(a.requested_unit),
        to: String(a.offered_unit),
      });
      run({ request: alt.request, question: state.originalQuestion, snapshot_id: state.snapshotId });
    });
    box.append(button);
  }
}

function showKeepOriginal(a) {
  const keep = $("keep-original");
  const info = a.keep_original || {};
  keep.hidden = false;
  keep.textContent = "";
  const h = document.createElement("h3");
  h.textContent = "Keeping the question as asked";
  const p = document.createElement("p");
  p.textContent =
    `No ranking and no number are shown for this question, because the loaded series reports ` +
    `${info.held_measure} and the question asks for ${info.question_measure}. ` +
    `Answering it would need:`;
  const ul = document.createElement("ul");
  for (const item of info.needed || []) {
    const li = document.createElement("li");
    li.textContent = item;
    ul.append(li);
  }
  const no = document.createElement("p");
  no.textContent = info.not_offered || "";
  keep.append(h, p, ul, no);
  state.revisions.push({ field: "unit", from: String(a.requested_unit), to: "kept_unchanged" });
}

function renderList(id, items) {
  const el = $(id);
  el.textContent = "";
  el.hidden = items.length === 0;
  for (const item of items) {
    const li = document.createElement("li");
    li.textContent = item;
    el.append(li);
  }
}

function renderQuestionTrace(a) {
  const box = $("question-trace");
  const original = state.originalQuestion;
  if (!original) { box.hidden = true; return; }
  box.hidden = false;
  $("q-original").textContent = original;
  const r = a.request || {};
  const unitLabel = unitText(r.unit);
  $("q-current").textContent =
    `compare ${(r.countries || []).join(" and ")} · ${r.code || "no series"} · ` +
    `measure: ${unitLabel} · year: ${r.year === "latest_common" ? "latest year both cover" : r.year}`;
}

function unitText(unit) {
  if (unit === null || unit === undefined) return "not stated";
  const match = (state.boot.units || []).find((u) => u.id === unit);
  return match ? match.label : unit;
}

function renderComparison(a) {
  const panel = $("comparison");
  if (!a.evidence || !a.evidence.length) { panel.hidden = true; return; }
  panel.hidden = false;

  const c = a.comparison || {};
  if (c.ranked) {
    const higher = a.evidence.find((e) => e.country === c.higher);
    $("comparison-summary").textContent =
      `In ${a.year}, ${higher.country_name} recorded the higher figure of the two, ` +
      `measured as ${a.unit_label}.`;
  } else {
    $("comparison-summary").textContent = c.note || "";
  }

  $("values-caption").textContent =
    `Both values for ${a.year}. Ties and near-ties are reported, not ranked.`;

  const body = $("values-body");
  body.textContent = "";
  for (const e of a.evidence) {
    const tr = document.createElement("tr");
    tr.append(cell("th", e.country_name, { scope: "row" }));
    tr.append(cell("td", formatValue(e.value), { className: "num" }));
    tr.append(cell("td", e.unit_label || a.unit_label || ""));
    tr.append(cell("td", String(e.year)));

    const td = document.createElement("td");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "trace-link";
    button.textContent = "Where this came from";
    button.setAttribute("aria-label", `Trace the ${e.country_name} value back to its source`);
    button.addEventListener("click", () => showTrace(e.ref));
    td.append(button);
    tr.append(td);
    body.append(tr);
  }

  const ind = a.indicator || {};
  $("source-line").textContent =
    `${ind.name} · ${ind.source_organization || "provider not reported"} · ` +
    `World Development Indicators, World Bank · definition ${ind.definition_id}`;
}

function cell(tag, text, attrs = {}) {
  const el = document.createElement(tag);
  el.textContent = text;
  if (attrs.scope) el.setAttribute("scope", attrs.scope);
  if (attrs.className) el.className = attrs.className;
  return el;
}

function formatValue(value) {
  if (value === null || value === undefined) return "no observation";
  return value.toLocaleString("en", { maximumFractionDigits: 6 });
}

const CELL_MARK = { present: "●", missing: "·", flagged: "▲" };
const CELL_WORD = { present: "value reported", missing: "no observation", flagged: "flagged, excluded" };

function renderCoverage(a) {
  const panel = $("coverage");
  if (!a.coverage) { panel.hidden = true; return; }
  panel.hidden = false;

  const years = a.coverage.years;
  const countries = Object.keys(a.coverage.grid);
  $("coverage-intro").textContent =
    `Every year the snapshot searched, for both economies. Select a year to ask for it ` +
    `specifically; a year without a usable observation for both will say so rather than ` +
    `move you to a neighbouring year.`;
  $("coverage-caption").textContent =
    `Coverage ${years[0]}–${years[years.length - 1]} by economy and year.`;

  const head = $("coverage-head");
  head.textContent = "";
  head.append(cell("th", "Economy", { scope: "col" }));
  for (const y of years) head.append(cell("th", String(y).slice(2), { scope: "col" }));

  const body = $("coverage-body");
  body.textContent = "";
  for (const country of countries) {
    const tr = document.createElement("tr");
    tr.append(cell("th", (a.coverage.names || {})[country] || country, { scope: "row" }));
    for (const y of years) {
      const info = a.coverage.grid[country][String(y)] || { state: "missing" };
      const td = document.createElement("td");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "trace-link cell " + info.state;
      button.textContent = CELL_MARK[info.state];
      button.setAttribute(
        "aria-label",
        `${country} ${y}: ${CELL_WORD[info.state]}` +
        (info.value !== null && info.value !== undefined ? `, value ${info.value}` : "") +
        ". Select to check this year."
      );
      button.title = `${y}: ${CELL_WORD[info.state]}`;
      if (a.year === y) button.classList.add("selected");
      button.addEventListener("click", () => {
        state.revisions.push({ field: "year", from: String(a.year || a.request.year), to: String(y) });
        run({
          request: { ...a.request, year: y },
          question: state.originalQuestion,
          snapshot_id: state.snapshotId,
        });
      });
      td.append(button);
      tr.append(td);
    }
    body.append(tr);
  }

  const eligible = a.coverage.eligible_years;
  $("eligible-line").textContent = eligible.length
    ? `Usable for comparison, meaning both economies reported and neither observation is ` +
      `flagged: ${eligible.join(", ")}. The latest of these is ${eligible[eligible.length - 1]}` +
      (a.sql_latest_common_year ? ` (confirmed independently in SQL as ${a.sql_latest_common_year}).` : ".")
    : "No year in this period is usable for both economies.";
}

function renderEvidence(a) {
  $("evidence-placeholder").hidden = true;
  $("evidence-body").hidden = false;

  const meta = $("evidence-meta");
  meta.textContent = "";
  const snap = a.snapshot || {};
  const ind = a.indicator || {};
  const rows = [
    ["Status", `${a.status}${a.reason ? " · " + a.reason : ""}`],
    ["Series", ind.name ? `${ind.name} (${ind.code})` : "none resolved"],
    ["Unit", ind.unit_label || "—"],
    ["Where the unit comes from", ind.unit_origin ? `${ind.unit_origin} — the API reports no unit for this series` : "—"],
    ["Source organization", ind.source_organization || "—"],
    ["Snapshot", `${snap.snapshot_id} (${snap.mode})`],
    ["Retrieved", snap.retrieved_utc || "—"],
    ["Upstream last updated", snap.upstream_lastupdated || "not reported"],
    ["Period searched", (a.period_searched || []).join("–")],
    ["Rule set", a.ruleset_version || "—"],
  ];
  for (const [term, value] of rows) {
    meta.append(cell("dt", term), cell("dd", value));
  }

  const quotable = Boolean(a.quotable);
  $("copy-button").disabled = !quotable;
  $("copy-hint").textContent = quotable
    ? "Copies one sentence with both values, units, year and data credit."
    : copyBlockedReason(a);

  $("download-button").disabled = false;
  $("download-button").textContent = quotable ? "Download evidence JSON" : "Download diagnostic JSON";
  $("download-hint").textContent = quotable
    ? "The full record behind the sentence."
    : "Marked as a diagnostic record, not a publishable claim.";

  const diag = $("diagnostics-body");
  diag.textContent = "";
  const pre = document.createElement("pre");
  pre.textContent = JSON.stringify(
    { request: a.request, status: a.status, reason: a.reason, warnings: a.warnings,
      intent: a.intent, sql_latest_common_year: a.sql_latest_common_year },
    null, 1
  );
  diag.append(pre);
}

function copyBlockedReason(a) {
  if (a.snapshot && a.snapshot.mode === "fixture") {
    return "Disabled: this snapshot is synthetic test data and must not be quoted.";
  }
  if (a.status === "REVIEW") return "Disabled until the notes above have been resolved.";
  return "Disabled: no comparison has been approved for this question.";
}

/* ---------- export ---------- */

async function copySentence() {
  const a = state.assessment;
  if (!a || !a.citation) return;
  try {
    await navigator.clipboard.writeText(a.citation);
    $("copy-hint").textContent = "Copied: " + a.citation;
  } catch (err) {
    $("copy-hint").textContent = "Clipboard unavailable. The sentence is: " + a.citation;
  }
}

async function downloadEvidence() {
  try {
    const body = { ...state.lastSentBody, revisions: state.revisions };
    const record = await api("/api/evidence", body);
    const blob = new Blob([JSON.stringify(record, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `indicator-check-${record.export_kind}-${record.snapshot.snapshot_id}.json`;
    document.body.append(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    $("download-hint").textContent = `Saved ${record.export_kind}.`;
  } catch (err) {
    $("download-hint").textContent = err.message;
  }
}

/* ---------- trace ---------- */

async function showTrace(ref) {
  const panel = $("trace-panel");
  const body = $("trace-body");
  panel.hidden = false;
  body.textContent = "Loading…";
  let trace;
  try {
    trace = await api("/api/ref/" + encodeURIComponent(ref));
  } catch (err) {
    body.textContent = err.message;
    return;
  }
  body.textContent = "";
  const o = trace.observation, i = trace.indicator, s = trace.snapshot;
  const dl = document.createElement("dl");
  const rows = [
    ["Evidence ID", trace.ref],
    ["Observation", `${o.country_name} (${o.country_iso3}), ${o.year}: ${formatValue(o.value)} ${o.unit_label}`],
    ["Series", `${i.indicator_name} (${o.code})`],
    ["Definition", i.source_note || "not reported"],
    ["Unit basis", i.unit_basis],
    ["Provider", i.source_organization || "not reported"],
    ["Observation status", o.obs_status || "none reported"],
    ["Footnote", o.footnote || (o.footnote_state === "unknown" ? "could not be retrieved" : "none attached")],
    ["Retrieved", `${s.retrieved_utc} (snapshot ${s.snapshot_id}, mode ${s.mode})`],
    ["Upstream last updated", s.upstream_lastupdated || "not reported"],
  ];
  for (const [term, value] of rows) dl.append(cell("dt", term), cell("dd", value));
  body.append(dl);

  const links = document.createElement("p");
  const api_link = document.createElement("a");
  api_link.href = o.source_url;
  api_link.textContent = "This one observation from the API";
  api_link.rel = "noreferrer";
  const landing = document.createElement("a");
  landing.href = i.landing_url;
  landing.textContent = "Series page";
  landing.rel = "noreferrer";
  links.append(api_link, document.createTextNode(" · "), landing);
  body.append(links);

  const h = document.createElement("h3");
  h.textContent = "What was done to the number";
  const ol = document.createElement("ol");
  for (const step of trace.transformations) {
    const li = document.createElement("li");
    li.textContent = step;
    ol.append(li);
  }
  body.append(h, ol);
  panel.scrollIntoView({ block: "nearest" });
}

boot();
