/* Results stage: summary tiles, power / energy / SOC / voltage charts on one time axis,
   breakdowns by subsystem, device, actuator and phase, the comparison with another run of the
   project or of its variants, downloads and run deletion. Provenance and evidence are not
   shown: they are in the run's technical notes (one download link). */
import { $, api, confirmDialog, download, errorBox, html, icon, num, toast } from "./core.js";
import { S, attempt, href, loadProject } from "./state.js";
import { barChart, bindCharts, lineChart } from "./charts.js";
import { routeMap } from "./route.js";
import { currentsPanel } from "./currents.js";

const SOURCE_LABEL = { native: "Run in HoloOcean", offline: "Offline analysis" };

function tiles(view) {
  return html`<dl class="tiles">${view.tiles.map((t) => html`<div class="tile"><dt>${t.label}</dt>
    <dd class="${t.value === null ? "unavailable" : ""}">${t.value === null ? "unavailable" : html`${num(t.value)}<span class="tile-unit"> ${t.unit}</span>`}</dd></div>`)}</dl>`;
}

function charts(view) {
  const s = view.series, x = s.time_s || [], domain = [view.time_axis.min, view.time_axis.max];
  return html`<div class="chart-stack">
    ${lineChart({ id: "ch-power", title: "Power", unit: "W", x, domain, zero: true, series: [
      { label: "Total", values: s.power_total_W || [] }, { label: "Propulsion", values: s.power_propulsion_W || [] },
      { label: "Equipment", values: s.power_equipment_W || [] },
      ...(view.communications ? [{ label: "Communications", values: s.power_communications_W || [] }] : [])] })}
    ${view.currents?.any ? lineChart({ id: "ch-current", title: "Water current", unit: "m/s", x, domain, height: 150, zero: true, series: [
      { label: "Horizontal speed", values: s.current_speed_m_s || [] }, { label: "Vertical (+ up)", values: s.current_vertical_m_s || [] }] }) : ""}
    ${lineChart({ id: "ch-energy", title: "Cumulative energy", unit: "Wh", x, domain, zero: true, series: [{ label: "Energy", values: s.energy_Wh || [] }] })}
    ${lineChart({ id: "ch-soc", title: "State of charge", unit: "%", x, domain, height: 170, series: [{ label: "SOC", values: s.soc_percent || [] }] })}
    ${lineChart({ id: "ch-volt", title: "Battery voltage", unit: "V", x, domain, height: 170, series: [{ label: "Voltage", values: s.voltage_V || [] }] })}
    ${s.gaps ? html`<p class="hint">${s.gaps} gap${s.gaps > 1 ? "s" : ""} in the recorded samples: lines are broken there, not interpolated.</p>` : ""}
  </div>`;
}

/* Native runs: the planned route (start and the phase targets) with the recorded track seen
   from above, and the depth over time on the time axis of the other charts. */
function routePanel(view) {
  const r = view.route;
  if (!r || !r.track?.length) return "";
  const s = view.series, x = s.time_s || [], domain = [view.time_axis.min, view.time_axis.max];
  const points = (r.planned || []).map((p, i) => ({ x: p[0], y: p[1], z: p[2], phase: i ? "" : null }));
  // Only a phase that ended on its time limit before reaching its target is worth a warning;
  // a stop by the user or the end of piloting is a normal end.
  const off = (r.phases || []).filter((p) => p.outcome === "timeout");
  return html`<section class="panel" aria-labelledby="rt-h"><h2 id="rt-h">Route</h2>
    <div class="route-results">${routeMap({ points, track: r.track, end: r.end, endYaw: r.end_yaw_deg, id: "res-route", max: 460, title: "Planned route and track (seen from above)" })}
      ${lineChart({ id: "ch-depth", title: "Depth", unit: "m", x, domain, height: 170, invert: true, series: [{ label: "Depth", values: s.depth_m || [] }] })}</div>
    <p class="small muted">Dashed turquoise: the planned route, lettered from A in the order of travel; each arrow beside it shows the direction of that pass. Dark line: the track HoloOcean reported. Orange ring: the start. Vehicle: where the run ended, with its recorded heading.${r.breaks ? ` The track is broken in ${r.breaks} place${r.breaks > 1 ? "s" : ""} where the position jumped.` : ""}</p>
    ${off.length ? html`<p class="issue attention"><span class="issue-icon" aria-hidden="true">${icon("alert")}</span><span>${off.length === 1 ? `Phase ${off[0].name} ended on its time limit before reaching its target` : `Phases ${off.map((p) => p.name).join(", ")} ended on their time limit before reaching their targets`}${off.some((p) => p.end_error_m != null) ? ` (${off.filter((p) => p.end_error_m != null).map((p) => `${p.name} ${num(p.end_error_m)} m away`).join(", ")})` : ""}.</span></p>` : ""}
  </section>`;
}

/* Runs of a robot with a modem: what communicating cost. With DESERT the modem's energy comes
   from the messages it really sent and received; the network details stay in the downloads. */
function commsPanel(view) {
  const c = view.communications;
  if (!c) return "";
  const n = c.network;
  return html`<section class="panel" aria-labelledby="cm-h"><h2 id="cm-h">Communications</h2>
    <p class="small muted">${c.source === "desert" ? `Simulated with DESERT (${c.modem_name || c.modem}, ${c.medium} link): energy from the messages sent and received, listening in between.` : "No messages simulated: the modem used the state each phase gave it."}</p>
    ${tiles({ tiles: c.tiles })}
    ${barChart({ id: "br-comm", title: "Communication energy by device and state", data: c.by_state, empty: "No communication energy recorded." })}
    ${n ? html`<p class="small muted">${n.messages_sent ?? 0} messages sent, ${n.transmissions ?? 0} transmissions, ${n.deliveries ?? 0} delivered.${n.events_export ? " The DESERT event log is saved with the run (desert_events.zip)." : ""}</p>` : ""}
  </section>`;
}

function breakdowns(view) {
  const b = view.breakdowns;
  return html`<div class="breakdowns">
    ${barChart({ id: "br-sub", title: "By subsystem", data: b.subsystem })}
    ${barChart({ id: "br-dev", title: "By device", data: b.device, empty: "No equipment energy recorded." })}
    ${barChart({ id: "br-act", title: "By actuator", data: b.actuator, empty: "No actuator energy recorded." })}
    ${barChart({ id: "br-phase", title: "By phase", data: b.phase, empty: "No phase energy recorded." })}</div>`;
}

function comparePanel(current, family) {
  const others = family.filter((r) => r.file !== current);
  const ui = S.ui.results;
  return html`<section class="panel" id="compare" aria-labelledby="cmp-h"><h2 id="cmp-h">Compare with another run</h2>
    ${others.length ? html`<form id="cmp-form" class="cmp-form">
      <div class="field grow"><label for="cmp-b">Other run (this project or its variants)</label><select id="cmp-b" name="b">
        ${others.map((r) => html`<option value="${r.file}" ${r.file === ui.other ? "selected" : ""}>${r.label || r.run_id}, ${num(r.terminal_energy_Wh)} Wh, ${r.source === "native" ? "HoloOcean" : "offline"}${r.completed === false ? ", partial" : ""}</option>`)}</select></div>
      <button type="submit" class="btn primary">Compare</button></form>
      <div id="cmp-out" aria-live="polite">${ui.cmp ? comparison(ui.cmp) : ""}</div>`
      : html`<p class="empty">No other run of this project or its variants yet. Run the mission again, or use <em>Duplicate as variant</em> in the project menu to try an alternative and compare it here.</p>`}
  </section>`;
}

/* What the run is judged against: the project's requirement (battery less the reserve, or the
   budget) when the API gives it, else the battery's rated energy. */
const fitAgainst = (f) => (f.requirement_Wh ? ` (against ${num(f.requirement_Wh)} Wh, ${f.requirement_text})` : f.rated_Wh ? ` (rated ${num(f.rated_Wh)} Wh)` : "");

function comparison(c) {
  const cell = (v) => (v === null || v === undefined ? "unavailable" : num(v));
  return html`<p class="conclusion verdict-${c.verdict}"><strong>${c.conclusion}</strong></p>
    ${c.same_propulsion === false && c.same_mission ? html`<p class="small muted">Same mission timeline; the prescribed propulsion differs, so that difference is part of what is compared.</p>` : ""}
    <div class="table-wrap"><table class="data cmp-table"><caption>Numeric differences</caption>
      <thead><tr><th scope="col">Quantity</th><th scope="col">This run</th><th scope="col">Other</th><th scope="col">Difference</th><th scope="col">%</th></tr></thead>
      <tbody>${c.rows.map((r) => html`<tr><th scope="row">${r.label} (${r.unit})</th><td>${cell(r.a)}</td><td>${cell(r.b)}</td><td>${cell(r.difference)}</td><td>${r.percent === null || r.percent === undefined ? html`<span class="muted" title="No percentage of a zero reference value">—</span>` : num(r.percent)}</td></tr>`)}</tbody></table></div>
    <h3>Does it fit in the battery?</h3><ul class="plain">
      <li><strong>This run:</strong> ${c.feasibility.a.text}${fitAgainst(c.feasibility.a)}</li>
      <li><strong>Other run:</strong> ${c.feasibility.b.text}${fitAgainst(c.feasibility.b)}</li></ul>`;
}

export async function renderResults(main) {
  S.ui.results = S.ui.results || {};
  const runs = S.view.runs || [];
  const currentRuns = runs.filter((r) => (S.view.current_runs || []).includes(r.file));
  // Without a run picked under "Previous results", Results shows the latest run of the current
  // configuration; an earlier configuration's run is opened only on request.
  const picked = S.route.extra && runs.some((r) => r.file === S.route.extra) ? S.route.extra : null;
  if (!picked && !currentRuns.length) {
    S.ui.results.key = null;
    main.innerHTML = String(html`<section class="page" aria-labelledby="page-h"><header class="page-head"><h1 id="page-h">Results</h1></header>
      <div class="panel empty-state"><p>Results appear here when the simulation of the current mission has finished.</p>
        <a class="btn primary" href="${href("simulation")}">Go to Simulation</a>
        ${runs.length ? html`<p class="hint">Earlier runs of this project are under <button type="button" class="link" data-action="open-previous">Previous results</button>.</p>` : ""}</div></section>`);
    return;
  }
  const file = picked || currentRuns.at(-1).file;
  /* Drawn again only when what it shows changes (another run picked, a run added): a project
     reload for an unrelated reason leaves open details, scroll and a comparison alone. */
  const key = JSON.stringify([S.view.project.id, file, runs.map((r) => r.file)]);
  if (S.ui.results.key === key && main.querySelector("#results-page")) return;
  const placeholder = () => { if (!main.querySelector("#results-loading")) main.innerHTML = String(html`<section class="page" id="results-loading" aria-labelledby="page-h" aria-busy="true"><header class="page-head"><h1 id="page-h">Results</h1><p class="lede">Loading ${file}…</p></header></section>`); };
  if (S.ui.results.loading === key) { placeholder(); return; }
  S.ui.results.loading = key;
  if (S.ui.results.cmpFor !== file) S.ui.results.cmp = null;
  placeholder();
  let data, family;
  try {
    [data, family] = await Promise.all([api(`/api/result/${encodeURIComponent(file)}`), api(`/api/projects/${S.view.project.id}/runs`)]);
  } catch (err) {
    S.ui.results.loading = null;
    main.innerHTML = String(html`<section class="page"><header class="page-head"><h1>Results</h1></header>${errorBox(err)}</section>`);
    return;
  }
  if (S.ui.results.loading !== key) return;  // a newer render took over
  S.ui.results.loading = null;
  if (S.route.stage !== "results") return;
  S.ui.results.key = key;
  const view = data.view, p = view.provenance;
  const current = runs.find((r) => r.file === file);
  S.ui.results.report = data.report;
  main.innerHTML = String(html`<section class="page" id="results-page" aria-labelledby="page-h">
    <header class="page-head"><h1 id="page-h">Results</h1>
      <div class="run-pick"><label for="run-pick">Run</label><select id="run-pick">${[...runs].reverse().map((r) => html`<option value="${r.file}" ${r.file === file ? "selected" : ""}>${r.label || r.run_id}${r.completed === false ? " (partial)" : ""}</option>`)}</select>
        <button type="button" class="btn quiet run-delete" data-action="delete-run" data-file="${file}" data-label="${current?.label || current?.run_id || file}">${icon("trash")} Delete run</button></div></header>
    ${(S.view.current_runs || []).includes(file) ? "" : html`<p class="issue attention"><span class="issue-icon" aria-hidden="true">${icon("alert")}</span><span>Previous result: this run used an earlier configuration of the project.</span></p>`}
    <p class="run-meta"><span class="tag ${p.source === "native" ? "" : "offline"}">${SOURCE_LABEL[p.source] || p.label}</span>${p.completed ? "" : html` <span class="tag warn">${p.partial_note}</span>`} <span class="muted small">${file}</span></p>
    ${tiles(view)}
    ${routePanel(view)}
    <section class="panel" aria-labelledby="ts-h"><h2 id="ts-h">Over time</h2>${charts(view)}</section>
    ${currentsPanel(view)}
    ${commsPanel(view)}
    <section class="panel" aria-labelledby="bd-h"><h2 id="bd-h">Where the energy goes</h2>${breakdowns(view)}</section>
    ${comparePanel(file, family.runs)}
    <div class="actions downloads"><button type="button" class="btn" data-dl="report">Report JSON</button><button type="button" class="btn" data-dl="robot">Robot YAML</button><button type="button" class="btn" data-dl="mission">Mission YAML</button>
      <button type="button" class="link small notes-link" data-dl="notes">Download technical notes</button></div>
  </section>`);
  bindCharts(main);
  S.ui.results.file = file;
}

/* Delete a saved run (after confirmation): its files leave the workspace's runs folder, the
   project is reloaded so the run list, the picker and the comparison follow. */
async function deleteRun(file, label) {
  const ok = await confirmDialog("Delete run", `Delete the run “${label}”? Its saved files are removed from the runs folder. This cannot be undone.`, "Delete run");
  if (!ok) return;
  await attempt(async () => {
    await api(`/api/runs/${encodeURIComponent(file)}/delete`, {});
    if (S.ui.results.other === file || S.ui.results.cmpFor === file) { S.ui.results.cmp = null; S.ui.results.cmpFor = null; }
    if (S.ui.results.other === file) S.ui.results.other = null;
    S.ui.results.key = null;
    toast(`Deleted ${label}`);
    const showing = S.route.extra === file;
    await loadProject(S.view.project.id);
    if (showing) location.hash = href("results");
  });
}

export function bindResults(main) {
  const on = (type, fn) => main.addEventListener(type, (e) => { if (S.route.stage === "results") fn(e); });
  on("click", async (e) => {
    if (e.target.closest("[data-action=open-previous]")) { const { previousResults } = await import("./shell.js"); previousResults(); }
  });
  on("change", (e) => {
    if (e.target.id === "run-pick") location.hash = href("results", e.target.value);
  });
  on("submit", async (e) => {
    if (e.target.id !== "cmp-form") return;
    e.preventDefault();
    const fd = new FormData(e.target);
    S.ui.results.other = fd.get("b");
    $("#cmp-out").innerHTML = '<p class="muted">Comparing…</p>';
    const show = (content) => { const out = $("#cmp-out"); if (out) out.innerHTML = String(content); };
    await attempt(async () => {
      const c = await api("/api/compare/runs", { a: S.ui.results.file, b: fd.get("b"), project: S.view.project.id });
      Object.assign(S.ui.results, { cmp: c, cmpFor: S.ui.results.file });
      show(comparison(c));
    }, (err) => show(errorBox(err)));
  });
  on("click", async (e) => {
    const del = e.target.closest("[data-action=delete-run]");
    if (del) { await deleteRun(del.dataset.file, del.dataset.label); return; }
    const b = e.target.closest("[data-dl]");
    if (!b) return;
    const rep = S.ui.results.report;
    if (b.dataset.dl === "report") { download(`${S.ui.results.file}`, JSON.stringify(rep, null, 1), "application/json"); return; }
    if (b.dataset.dl === "notes") {
      await attempt(async () => {
        const notes = await api(`/api/notes/${encodeURIComponent(S.ui.results.file)}`);
        download(notes.name, notes.text, "text/markdown");
      });
      return;
    }
    await attempt(async () => {
      const { yaml } = await api("/api/export", { kind: b.dataset.dl, document: rep[b.dataset.dl] });
      download(`${b.dataset.dl}.yaml`, yaml);
    });
  });
}
