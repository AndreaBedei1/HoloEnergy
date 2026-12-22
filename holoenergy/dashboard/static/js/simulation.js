/* Simulation stage: HoloOcean runs only. Two primary actions (automatic mission, manual
   piloting; the one matching the Mission choice comes first), the option to show the HoloOcean
   window (on by default: the vehicle is seen moving), a compact readiness list, the live view
   (battery gauge, route map with the track HoloOcean reports, power and charge over time,
   actuators, equipment) with stop-and-save, and the manual piloting panel. */
import { $, api, errorBox, html, icon, num, raw, watts } from "./core.js";
import { S, attempt, href } from "./state.js";
import { effortBars } from "./schematic.js";
import { bindCharts, lineChart } from "./charts.js";
import { bindPilot, pilotPanel, startPilot, stopPilot } from "./pilot.js";
import { extendTrack, routeMap, routePoints } from "./route.js";
import { placeVideo, resetVideo, startVideo } from "./video.js";

const STAGE_LABEL = { robot: "Robot", equipment: "Equipment", mission: "Mission", simulation: "Simulation" };
let poller = null;

function readinessView(r) {
  const blocking = r.blocking || [];
  return html`${blocking.length
    ? html`<ul class="issues">${blocking.map((b) => html`<li class="issue error"><span class="issue-icon" aria-hidden="true">${icon("x")}</span><div>
        <p class="issue-msg">${b.summary}</p>${b.fix ? html`<p class="issue-fix">${b.fix}</p>` : ""}
        ${b.target ? html`<a class="fix-link" href="${href(b.target.stage, b.target.anchor || null)}">Fix in ${STAGE_LABEL[b.target.stage] || b.target.stage}</a>` : ""}
        ${b.technical && b.technical !== b.summary ? html`<details class="tech"><summary>Technical detail</summary><code>${b.technical}</code></details>` : ""}</div></li>`)}</ul>`
    : html`<p class="ready">${icon("check", "ico tiny")} Ready to run in HoloOcean.</p>`}
    ${(r.attention || []).length ? html`<h3 class="attn-h">Needs your attention <span class="count">${r.attention.length}</span></h3><ul class="issues">${r.attention.map((a) => html`<li class="issue attention"><span class="issue-icon" aria-hidden="true">${icon("alert")}</span><div><p class="issue-msg">${a.message}</p>
      <a class="fix-link" href="${href(a.stage || "equipment")}">Open ${STAGE_LABEL[a.stage] || "Equipment"}</a></div></li>`)}</ul>` : ""}`;
}

/* Battery gauge: state of charge, change since the run started and energy used. */
function batteryGauge(d, l) {
  const soc = d.soc_percent, start = S.ui.sim.soc0;
  const drop = typeof soc === "number" && typeof start === "number" ? soc - start : null;
  const fill = typeof soc === "number" ? Math.max(0, Math.min(100, soc)) : 0;
  return html`<div class="battery" role="group" aria-label="Battery">
    <div class="bat-body" role="meter" aria-label="State of charge" aria-valuemin="0" aria-valuemax="100" ${typeof soc === "number" ? raw(`aria-valuenow="${soc.toFixed(2)}"`) : ""}>
      ${raw(`<svg class="bat-svg" viewBox="0 0 124 44" aria-hidden="true" focusable="false"><rect class="bat-case" x="1" y="1" width="114" height="42" rx="7"/><rect class="bat-tip" x="116" y="14" width="7" height="16" rx="2"/><rect class="bat-fill${fill < 20 ? " low" : ""}" x="5" y="5" width="${(1.06 * fill).toFixed(2)}" height="34" rx="4"/></svg>`)}</div>
    <div class="bat-read"><span class="bat-soc">${typeof soc === "number" ? `${soc.toFixed(2)} %` : "unavailable"}</span>
      <span class="bat-sub">${drop === null ? "charge" : `${drop <= 0 ? "−" : "+"}${Math.abs(drop).toFixed(2)} % since the start`}${typeof l.energy_used_Wh === "number" ? `, ${num(l.energy_used_Wh)} Wh used` : ""}</span></div></div>`;
}

/* Telemetry of the session shown (not of the run before it, while a new one is loading). */
const sameRun = (nat, session) => !nat?.run_id || !session?.run_id || nat.run_id === session.run_id;

/* Telemetry of an application run is shown on the page of the project that started it, never
   on another one; with no application run, telemetry comes from a script using the library and
   is shown as it arrives. */
const appRun = (state, session) => Boolean(session?.project_id && (ACTIVE.has(session.state)
  || (state?.native?.run_id && state.native.run_id === session.run_id)));
/* A runner's telemetry (it carries a run id) waits until the page knows the session. */
const unknown = (state, session) => session === undefined && Boolean(state?.native?.run_id);
/* A runner's sample carries its run id: when the session does not own that run (another
   project's run, or one from before the dashboard restarted) it is never shown as this
   project's; only scripts (no run id) stream telemetry that any page shows. */
const orphan = (state, session) => Boolean(state?.native?.run_id) && session?.run_id !== state.native.run_id;
const ownTelemetry = (state, session) => {
  if (unknown(state, session)) return false;
  if (orphan(state, session)) return Boolean(session?.project_id === S.view.project.id && ACTIVE.has(session?.state));
  if (!appRun(state, session)) return Boolean(state?.latest);
  return session.project_id === S.view.project.id && (ACTIVE.has(session.state) || (sameRun(state?.native, session) && Boolean(state?.latest)));
};

/* The vehicle (position and track) belongs on this map only for a run of this project and of
   the mission as it is now: after the mission changes, the last run's position may be far from
   the new route and would shrink it to a dot. */
function vehicleShown(nat, session) {
  if (orphan(S.ui.sim.state, session)) return false;  // a run this session does not own
  if (!appRun(S.ui.sim.state, session)) return true;  // a script's run: drawn as it reports
  if (!sameRun(nat, session) || session.project_id !== S.view.project.id) return false;
  if (ACTIVE.has(session.state)) return true;
  return session.project_revision == null || session.project_revision === (S.view.project.revision || 0);
}

function liveMap(nat) {
  const m = S.view.project.mission, sc = m.scenario, session = S.ui.sim.session;
  const manual = session?.mode === "manual";
  const pts = manual ? routePoints(sc?.location, []) : routePoints(sc?.location, m.phases);
  const shown = vehicleShown(nat, session);
  return routeMap({ points: pts, track: shown ? S.ui.sim.track || [] : [], here: shown ? nat?.position_m || null : null, id: "live-route", max: 520, title: manual ? "Where the vehicle is (seen from above)" : "Planned route and track (seen from above)" });
}

function liveView(state, session) {
  const fresh = sameRun(state.native, session);
  const l = (fresh && state.latest) || {}, d = (fresh && state.derived) || {}, nat = (fresh && state.native) || null;
  const hist = (fresh && state.history) || [];
  const tile = (label, value) => html`<div class="tile"><dt>${label}</dt><dd class="${value === "unavailable" ? "unavailable" : ""}">${value}</dd></div>`;
  // Only devices the energy model counts (a power value in at least one state), as on the
  // Equipment stage: entries the runner reports for other devices are not listed.
  const counted = new Set((S.view.equipment?.installed || []).filter((r) => (r.states || []).some((st) => st.power_W != null || st.max_W != null)).map((r) => r.name));
  const keep = ([k]) => !counted.size || counted.has(k);
  const comps = Object.fromEntries(Object.entries(nat?.components ? Object.fromEntries(Object.entries(nat.components).map(([k, c]) => [k, c.power_W])) : (l.component_power_W || {})).filter(keep));
  const states = nat?.components ? Object.fromEntries(Object.entries(nat.components).map(([k, c]) => [k, c.state])) : (l.component_states || {});
  // In a phase that sends messages the modem is charged from DESERT's events (its scheduled
  // state is OFF meanwhile): it is listed with the communication power the run reports.
  const hasModem = (S.view.mission.modems || []).length > 0;
  const cfg = S.view.project.mission.communications || {};
  const sending = session?.mode === "manual" ? cfg.during_piloting !== false : (cfg.active_phases || []).includes(nat?.phase);
  if (hasModem && cfg.enabled && cfg.modem && sending && typeof l.power_communications_W === "number") {
    comps[cfg.modem] = l.power_communications_W;
    states[cfg.modem] = "DESERT";
  }
  const acts = nat?.actuators ? Object.fromEntries(Object.entries(nat.actuators).map(([k, a]) => [k, { command: a.command_N, force_N: a.applied_N, action_units: "force_N" }])) : l.actuators;
  const phase = nat?.phase ? `${nat.phase}${nat.phases_total ? ` (${(nat.phase_index ?? 0) + 1} of ${nat.phases_total})` : ""}` : d.phase;
  const simTime = typeof nat?.sim_time_s === "number" ? nat.sim_time_s : l.time_s;
  const manual = session?.mode === "manual" && session?.state === "running";
  const supported = S.view.mission.states || {};
  const socHist = hist.map((h) => (typeof h.soc === "number" ? 100 * h.soc : null));
  return html`<div class="live-status" id="lv-status"><span class="dot ${state.status}" aria-hidden="true"></span>
      <span><strong>${session?.state === "running" ? (session.mode === "manual" ? "Manual piloting" : "Automatic mission") : "Telemetry"}</strong>, ${state.status}</span>
      <span>Phase: <strong>${phase || "unavailable"}</strong></span>
      <span>Sim time: <strong>${typeof simTime === "number" ? `${num(simTime, 4)} s` : "unavailable"}</strong></span>
      ${nat?.manual_status ? html`<span>Input: <strong>${nat.manual_status.replaceAll("_", " ")}</strong></span>` : ""}
      ${nat?.position_m ? html`<span class="muted">Position ${nat.position_m.map((v) => (Math.abs(v) < 0.005 ? 0 : v).toFixed(2)).join(", ")} m</span>` : ""}
      ${nat?.current_m_s ? html`<span class="muted">Current ${nat.current_m_s.map((v) => num(v, 2)).join(", ")} m/s</span>` : ""}
      ${session?.state === "running" ? html`<button type="button" class="btn stop" data-action="stop">${icon("stop")} Stop and save</button>` : ""}</div>
    <div class="live-hero"><div class="live-video-slot" id="video-slot"></div>
      <div class="live-side" id="lv-side">${batteryGauge(d, l)}${liveMap(nat)}</div></div>
    <div id="lv-rest"><dl class="tiles live-tiles">
      ${tile("SOC", d.soc_percent === null || d.soc_percent === undefined ? "unavailable" : `${num(d.soc_percent)} %`)}
      ${tile("Total power", watts(l.power_total_W))}${tile("Voltage", l.voltage_V === undefined || l.voltage_V === null ? "unavailable" : `${num(l.voltage_V)} V`)}
      ${tile("Current", l.current_A === undefined || l.current_A === null ? "unavailable" : `${num(l.current_A)} A`)}
      ${tile("Propulsion", watts(l.power_propulsion_W))}${tile("Equipment", watts(d.power_equipment_W))}${hasModem ? tile("Communications", watts(l.power_communications_W)) : ""}</dl>
    <div class="live-grid">
      <div class="live-eq-box"><h3>Equipment</h3><ul class="live-eq">${Object.keys(comps).length ? Object.entries(comps).map(([name, w]) => html`<li><span class="eq-name">${name}</span>
        ${manual && supported[name] ? html`<label class="sr-only" for="live-st-${name}">${name} state</label><select id="live-st-${name}" data-live-state="${name}">${supported[name].map((s) => html`<option ${s === states[name] ? "selected" : ""}>${s}</option>`)}</select>` : html`<span class="tag small">${states[name] || "–"}</span>`}
        <span class="eq-power">${watts(w)}</span></li>`) : html`<li class="muted">No equipment data yet.</li>`}</ul></div>
      <figure class="chart-fig live-acts"><figcaption><span class="chart-title">Actuators: command vs applied force</span></figcaption>${raw(effortBars(acts))}
        <p class="legend-inline"><span class="key-cmd" aria-hidden="true"></span> command <span class="key-app" aria-hidden="true"></span> applied</p></figure>
    </div>
    ${nat?.last_error ? errorBox({ payload: { summary: nat.last_error } }) : ""}
    ${hist.length > 1 ? lineChart({ id: "live-power", title: "Total power (last 2 min)", unit: "W", zero: true, x: hist.map((h) => h.time_s), domain: [hist[0].time_s, hist.at(-1).time_s], height: 160, series: [{ label: "Total", values: hist.map((h) => h.power_total_W) }] }) : ""}
    ${hist.length > 1 && socHist.some((v) => v !== null) ? lineChart({ id: "live-soc", title: "Battery charge (last 2 min)", unit: "%", x: hist.map((h) => h.time_s), domain: [hist[0].time_s, hist.at(-1).time_s], height: 140, series: [{ label: "Charge", values: socHist }] }) : ""}</div>`;
}

/* Redraw of the live view: the status line, the side column and the rest are replaced; the
   HoloOcean image between them stays in the page (moving it would restart its animations). */
function patchLive(body, markup) {
  if (!body.querySelector("#lv-side") || !body.querySelector(".live-video")) {
    body.innerHTML = markup;
    placeVideo(body);
    return;
  }
  const fresh = document.createElement("template");
  fresh.innerHTML = markup;
  for (const id of ["lv-status", "lv-side", "lv-rest"]) {
    const from = fresh.content.querySelector(`#${id}`), to = body.querySelector(`#${id}`);
    if (from && to) to.replaceWith(from);
  }
  body.querySelectorAll(":scope > .issue.error").forEach((el) => el.remove());  // contact is back
}

const missionMode = () => S.view.project.mission.mode || "plan";
const presetMissing = () => missionMode() === "preset" && !S.view.project.mission.preset;

function actionState() {
  const r = S.ui.sim.readiness, session = S.ui.sim.session;
  const busy = Boolean(session && ACTIVE.has(session.state));
  const blocked = !r || !r.ready;
  const hint = !r ? "Checking readiness…" : blocked ? `Blocked by ${r.blocking.length} item${r.blocking.length > 1 ? "s" : ""} below.`
    : busy ? "A session is running." : "";
  const auto = presetMissing() ? "Choose a ready scenario on the Mission page first." : null;
  return { disabled: blocked || busy, busy, auto, hint: S.ui.sim.checking && r ? `${hint} Re-checking…` : hint };
}

/* One start button: the mission set on the Mission page decides what runs (piloting, the
   ready scenario or the user's own phases). */
const RUN_LABEL = { pilot: "Start piloting in HoloOcean", preset: "Run the ready scenario in HoloOcean", plan: "Run my mission in HoloOcean" };
const runMode = () => (missionMode() === "pilot" ? "manual" : "auto");

function actionButtons(disabled, auto) {
  const mode = missionMode();
  return html`<button type="button" class="btn primary big" data-action="run" ${disabled || auto ? "disabled" : ""}>${icon(mode === "pilot" ? "gamepad" : "play")} ${RUN_LABEL[mode] || RUN_LABEL.plan}</button>`;
}

export function renderSimulation(main) {
  S.ui.sim = S.ui.sim || {};
  const v = S.view, m = v.project.mission, sc = m.scenario;
  const r = S.ui.sim.readiness;
  const session = S.ui.sim.session;
  const { disabled, busy, hint, auto } = actionState();
  const viewport = S.ui.sim.viewport !== false;
  main.innerHTML = String(html`<section class="page" aria-labelledby="page-h">
    <header class="page-head"><h1 id="page-h">Simulation</h1><p class="lede">${v.robot.name}, ${m.name}, ${sc ? `${sc.world}, ${sc.agent_type}` : "no HoloOcean scenario"}</p></header>
    <section class="panel" id="sim-actions" aria-label="Start a simulation">
      <div class="primary-actions">${actionButtons(disabled, auto)}</div>
      <label class="check viewport-opt"><input type="checkbox" id="sim-viewport" ${viewport ? "checked" : ""} ${busy ? "disabled" : ""}><span>Watch HoloOcean live on this page, at real-time speed <span class="muted small">(physics stays at 100 steps per second either way; piloting always shows it)</span></span></label>
      <p class="hint" id="sim-hint">${auto ? html`${auto} <a href="${href("mission", "mission-mode")}">Open Mission</a>` : hint}</p>
      ${session?.saved?.file ? html`<p class="ready">${icon("check", "ico tiny")} Run saved${session.saved.partial ? " (partial: stopped before the end)" : ""}. <a class="btn small primary" href="${href("results", session.saved.file)}">View results</a></p>` : ""}
      ${session?.saved && !session.saved.file ? html`<p class="issue attention"><span class="issue-icon" aria-hidden="true">${icon("alert")}</span><span>The last run (${session.state}) ended without a saved result: ${session.saved.message}</span></p>` : ""}
      <div id="sim-err"></div>
    </section>
    <section class="panel" id="readiness" aria-labelledby="rd-h"><h2 id="rd-h">Readiness</h2><div id="readiness-body">${r ? readinessView(r) : html`<p class="muted">Checking…</p>`}</div></section>
    <section class="panel" id="live" aria-labelledby="live-h"><h2 id="live-h">Live view</h2><div id="live-body">${ownTelemetry(S.ui.sim.state, session) ? liveView(S.ui.sim.state, session) : html`<p class="empty">No simulation is streaming. Start a run above; the HoloOcean runner sends its telemetry to UDP port ${S.ref.telemetry_port || "of this server"}.</p>`}</div></section>
    ${S.ui.sim.pilotOpen || (session?.mode === "manual" && busy) ? pilotPanel() : missionMode() === "pilot" ? html`<p><button type="button" class="link" data-action="pilot-test">Test the gamepad or keyboard</button></p>` : ""}
  </section>`);
  bindCharts(main);
  placeVideo(main);
  if ($("#pilot")) startPilot(); else stopPilot();
  refreshReadiness();
  startPolling();
  startVideo();
}

/* Readiness is fetched once per project revision (the server caches it by content as well);
   concurrent renders share one request, and the answer only patches the readiness list and the
   start buttons: the rest of the page, and any form field, is left alone. */
const inflight = new Map();
const readinessKey = () => `${S.view.project.id}:${S.view.project.revision || 0}`;

function patchReadiness() {
  const body = $("#readiness-body");
  if (!body) return;
  const r = S.ui.sim.readiness;
  if (r) body.innerHTML = String(readinessView(r));
  const { disabled, hint, auto } = actionState();
  document.querySelectorAll('[data-action="run"]').forEach((b) => { b.disabled = disabled || Boolean(auto); });
  const h = $("#sim-hint");
  if (h && !auto) h.textContent = hint;
}

async function startRun(mode) {
  await attempt(async () => {
    S.ui.sim.session = await api(`/api/projects/${S.view.project.id}/simulate`, { mode, viewport: S.ui.sim.viewport !== false });
    S.ui.sim.pilotOpen = mode === "manual";
    S.ui.sim.track = []; S.ui.sim.soc0 = null; S.ui.sim.trackRun = S.ui.sim.session?.run_id || null;
    window.dispatchEvent(new CustomEvent("he:render"));
  }, (err) => { const el = $("#sim-err"); if (el) el.innerHTML = String(errorBox(err)); });
}

/* Positions HoloOcean reports for the running session, kept for the route map (thinned to
   0.05 m steps). Only samples carrying this session's run id are kept: until the new runner's
   first sample, the telemetry store still holds the previous run's last one, which used to add a
   long line from the old run's end to the new start. A jump the vehicle cannot have travelled
   (a reset or a teleport) starts a new piece of track instead of joining the two places. */
function remember(state) {
  const session = S.ui.sim.session, nat = state.native;
  if (!ACTIVE.has(session?.state)) return;
  if (session?.run_id && S.ui.sim.trackRun !== session.run_id) { S.ui.sim.track = []; S.ui.sim.soc0 = null; S.ui.sim.trackRun = session.run_id; }
  if (!session?.run_id || nat?.run_id !== session.run_id) return;
  const soc = state.latest?.soc;
  if (typeof soc === "number" && typeof S.ui.sim.soc0 !== "number") S.ui.sim.soc0 = 100 * soc;
  S.ui.sim.track = extendTrack(S.ui.sim.track || [], nat.position_m, nat.sim_time_s);
}

function refreshReadiness() {
  const key = readinessKey();
  if (S.ui.sim.readinessKey === key || inflight.has(key)) return inflight.get(key);
  S.ui.sim.checking = true;
  const job = attempt(async () => {
    const r = await api(`/api/projects/${S.view.project.id}/readiness`, {});
    if (!S.view || readinessKey() !== key) return;  // the project changed meanwhile
    S.ui.sim.readiness = r;
    S.ui.sim.readinessKey = key;
    S.ui.sim.session = r.session;
  }, (err) => { const el = $("#readiness-body"); if (el) el.innerHTML = String(errorBox(err)); }).finally(() => {
    inflight.delete(key);
    S.ui.sim.checking = inflight.size > 0;
    if (S.route.stage === "simulation") patchReadiness();
  });
  inflight.set(key, job);
  return job;
}

const ACTIVE = new Set(["starting", "running", "stopping"]);

/* One request chain at a time (a slow server never piles requests up); 0.5 s while a session is
   active, 2 s otherwise. When a session ends the project is reloaded so Results lists the run. */
function startPolling() {
  if (poller) return;
  let tick = 0;
  const step = async () => {
    if (S.route.stage !== "simulation") { poller = null; return; }
    tick += 1;
    try {
      const state = await api("/api/state");
      S.ui.sim.state = state;
      remember(state);
      S.ui.sim.lost = false;
      const before = S.ui.sim.session?.state;
      if (tick === 1 || tick % 2 === 0 || ACTIVE.has(before)) {
        S.ui.sim.session = await api("/api/sim/status");
        const after = S.ui.sim.session?.state;
        if (before !== after && (ACTIVE.has(before) || ACTIVE.has(after)) && S.route.stage === "simulation") {
          if (ACTIVE.has(before) && !ACTIVE.has(after)) {
            const { loadProject } = await import("./state.js");
            await loadProject(S.view.project.id);  // re-renders through the project event
          } else {
            window.dispatchEvent(new CustomEvent("he:render"));
          }
        }
      }
      const body = $("#live-body");
      if (body && ownTelemetry(state, S.ui.sim.session) && !body.contains(document.activeElement)) {
        patchLive(body, String(liveView(state, S.ui.sim.session)));
        bindCharts(body);
      }
    } catch (err) {
      if (!S.ui.sim.lost) { S.ui.sim.lost = true; const body = $("#live-body"); if (body) body.insertAdjacentHTML("afterbegin", String(errorBox({ payload: { summary: "Lost contact with the HoloEnergy server.", fix: "Check that it is still running." } }))); }
    }
    if (S.route.stage !== "simulation") { poller = null; return; }
    poller = setTimeout(step, ACTIVE.has(S.ui.sim.session?.state) ? 500 : 2000);
  };
  poller = setTimeout(step, 0);
}

export function bindSimulation(main) {
  bindPilot(main);
  const on = (type, fn) => main.addEventListener(type, (e) => { if (S.route.stage === "simulation") fn(e); });
  on("click", async (e) => {
    const t = e.target.closest("[data-action]");
    if (!t) return;
    const a = t.dataset.action;
    const fail = (err) => { $("#sim-err").innerHTML = String(errorBox(err)); };
    if (a === "run") await startRun(runMode());
    if (a === "stop") await attempt(async () => { S.ui.sim.session = await api("/api/sim/stop", {}); window.dispatchEvent(new CustomEvent("he:render")); }, fail);
    if (a === "pilot-test") { S.ui.sim.pilotOpen = true; window.dispatchEvent(new CustomEvent("he:render")); }
  });
  on("change", async (e) => {
    const t = e.target;
    if (t.id === "sim-viewport") { S.ui.sim.viewport = t.checked; patchReadiness(); return; }
    if (t.dataset.liveState) await attempt(() => api("/api/sim/command", { type: "state", component: t.dataset.liveState, state: t.value }));
  });
}

/* A different project was opened: nothing of the previous one's simulation state applies. */
export function resetSimulation() { S.ui.sim = {}; resetVideo(); }
