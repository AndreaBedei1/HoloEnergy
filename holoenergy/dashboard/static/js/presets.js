/* Ready scenarios on the Mission stage: four presets (world, start pose, phases) served by the
   Python API (holoenergy/dashboard/presets/*.json). Choosing one replaces the project's world,
   start pose and phases on the server; cameras, sonars, lights and modems are switched off so
   the run shows the vehicle moving and the battery draining. The run itself is started on the
   Simulation page. */
import { $, api, confirmDialog, errorBox, html, icon, num, toast } from "./core.js";
import { S, attempt, href } from "./state.js";
import { routeList, routeMap, routePoints } from "./route.js";

const WORLD_NOTE = { Dam: "Reservoir dam", OpenWater: "Open sea floor", PierHarbor: "Harbour piers", SimpleUnderwater: "Small basin" };
const minutes = (s) => (s < 90 ? `${num(Math.round(s / 10) * 10)} s` : `${num(Math.round(s / 30) / 2)} min`);

export const presetList = () => S.ref.scenario_presets || [];
export const currentPreset = () => {
  const m = S.view.project.mission;
  return m.mode === "preset" && m.preset ? presetList().find((p) => p.id === m.preset) || null : null;
};

function card(p, chosen) {
  const pts = p.route.map(([x, y, z], i) => ({ x, y, z, phase: i ? "" : null }));
  return html`<article class="preset-card${chosen ? " selected" : ""}" aria-labelledby="pc-${p.id}">
    <div class="pc-map">${routeMap({ points: pts, id: `pc-map-${p.id}`, title: `${p.title}: route`, compact: true })}</div>
    <div class="pc-body">
      <p class="pc-world">${WORLD_NOTE[p.world] || "HoloOcean world"}, <span class="pc-world-name">${p.world}</span></p>
      <h3 id="pc-${p.id}">${p.title}</h3>
      <p class="pc-sum">${p.summary}</p>
      <p class="pc-facts"><span>BlueROV2 Heavy</span><span>${num(p.route_m)} m route</span><span>about ${minutes(p.nominal_s)} at the planned speeds</span><span>Sensors off</span></p>
      ${chosen
        ? html`<p class="pc-chosen">${icon("check", "ico tiny")} Set up in this mission</p>`
        : html`<button type="button" class="btn ${S.view.project.mission.preset ? "" : "primary"}" data-action="use-preset" data-preset="${p.id}">Use this scenario</button>`}
    </div></article>`;
}

function chosenPanel(p) {
  const m = S.view.project.mission, sc = m.scenario;
  const pts = routePoints(sc?.location, m.phases);
  const off = Object.keys(m.phases[0]?.equipment || {}).filter((k) => m.phases[0].equipment[k] === "OFF");
  return html`<section class="panel preset-chosen" id="preset-chosen" aria-labelledby="pch-h">
    <div class="panel-head"><h2 id="pch-h">${p.title} in ${p.world}</h2>${p.verified ? "" : html`<span class="tag warn" title="${p.verification || ""}">to be verified in a native run</span>`}</div>
    ${S.view.mission.preset_outdated ? html`<p class="issue attention" id="preset-outdated"><span class="issue-icon" aria-hidden="true">${icon("alert")}</span><span>This ready scenario was updated after you set it up: this mission still has the old start or route.
      <button type="button" class="btn small" data-action="use-preset" data-preset="${p.id}">Use the updated scenario</button></span></p>` : ""}
    <div class="pch-grid">
      <div>${routeMap({ points: pts, id: "preset-route", title: "Route seen from above" })}</div>
      <div>
        <ul class="pch-facts">${[
          `${p.world} world`,
          sc ? `${S.view.robot.name}, start x ${num(sc.location[0])}, y ${num(sc.location[1])}, ${num(-sc.location[2])} m deep` : S.view.robot.name,
          `${m.phases.length} phases, at most ${num(S.view.mission.summary.max_duration_s)} s`,
          off.length ? `${off.join(", ")} off` : "no payload installed",
        ].map((fact) => html`<li>${fact}</li>`)}</ul>
        ${routeList(pts)}
      </div>
    </div>
    <details class="sub"><summary>Where the coordinates come from</summary><ul class="plain small">
      ${Object.entries(p.sources).map(([k, v]) => html`<li><strong>${k.replace("_", " ")}:</strong> ${v}</li>`)}
      <li>${p.verification}</li></ul></details>
    <div class="actions"><button type="button" class="btn" data-action="preset-edit">Edit as my own plan</button></div>
    <p class="hint">The mission is set. Run it from the <a href="${href("simulation")}">Simulation</a> page.</p>
    <div id="preset-err"></div></section>`;
}

export function presetPanels() {
  const chosen = currentPreset();
  return html`<section class="panel" id="presets" aria-labelledby="ps-h"><h2 id="ps-h">Ready scenarios</h2>
      <p class="hint">Each one sets the HoloOcean world, the start and the route. Pick one; you run it from the Simulation page.</p>
      <div class="preset-grid">${presetList().map((p) => card(p, chosen?.id === p.id))}</div>
      <div id="presets-err"></div></section>
    ${chosen ? chosenPanel(chosen) : ""}`;
}

async function usePreset(id) {
  const m = S.view.project.mission, p = presetList().find((x) => x.id === id);
  if (!p) return;
  // The current phases are the user's own (not a ready scenario's) and a world was set: ask.
  if (m.preset === id && !S.view.mission.preset_outdated) return;
  if (!m.preset && m.scenario && !(await confirmDialog(`Use “${p.title}”`, "This replaces the world, the start position and the phases of this mission with the ready scenario. Your current phases are not kept.", "Use it"))) return;
  const box = $("#presets-err");
  await attempt(async () => {
    S.view = await api(`/api/projects/${S.view.project.id}/preset`, { preset: id });
    toast(`${p.title} is set up`);
    window.dispatchEvent(new CustomEvent("he:render"));
    $("#preset-chosen")?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, (err) => { if (box) box.innerHTML = String(errorBox(err)); });
}

export function bindPresets(main, { setMode }) {
  main.addEventListener("click", async (e) => {
    if (S.route.stage !== "mission") return;
    const t = e.target.closest("[data-action]");
    if (!t) return;
    const a = t.dataset.action;
    if (a === "use-preset") await usePreset(t.dataset.preset);
    if (a === "preset-edit") await setMode("plan");
  });
}
