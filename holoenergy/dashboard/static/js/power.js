/* Power distribution on the Equipment stage, behind a disclosure: the supply rails of the robot
   (straight from the battery pack, or through a converter with its output voltage and
   efficiency) and the rail each device is wired to. The rows, the voltage checks and every
   edit come from the Python API (equipment.rails, equipment.installed[].rail/compatibility;
   ops rails.add, rails.update, rails.remove, equipment.rail, equipment.rail_compatible). */
import { $, confirmDialog, errorBox, html, num } from "./core.js";
import { S, attempt, op } from "./state.js";

const KIND = { bus: "Battery pack", direct: "Straight from the pack", converter: "Converter" };
const volts = (v) => (!v || v[0] === null || v[0] === undefined ? "unknown" : v[0] === v[1] ? `${num(v[0])} V` : `${num(v[0])} to ${num(v[1])} V`);
const show = (err) => { const b = $("#pw-err"); if (b) b.innerHTML = String(errorBox(err)); };
const clear = () => { const b = $("#pw-err"); if (b) b.innerHTML = ""; };

function railRow(r) {
  if (r.kind === "bus") {
    return html`<li class="rail-item"><p class="rail-name">${r.label}</p><p class="muted small">${volts(r.voltage_V)}</p><p class="muted small">No conversion loss</p><span></span></li>`;
  }
  const conv = r.kind === "converter";
  return html`<li class="rail-item" data-rail="${r.name}"><p class="rail-name">${r.name} <span class="muted small">${KIND[r.kind]}</span></p>
    ${conv ? html`<div class="field small"><label for="rv-${r.name}">Output (V)</label><input id="rv-${r.name}" type="number" min="0" step="any" value="${r.voltage_V?.[0] ?? ""}" data-rail-edit="${r.name}" data-key="output_V" required></div>
      <div class="field small"><label for="re-${r.name}">Efficiency (0 to 1)</label><input id="re-${r.name}" type="number" min="0" max="1" step="0.01" value="${r.efficiency ?? ""}" placeholder="not known" data-rail-edit="${r.name}" data-key="efficiency"></div>`
      : html`<p class="muted small">${volts(r.voltage_V)}</p><p class="muted small">No conversion loss</p>`}
    <button type="button" class="btn small rail-remove" data-action="rail-remove" data-rail="${r.name}">Remove</button>
    ${conv && (r.efficiency === null || r.efficiency === undefined) ? html`<p class="hint rail-note">Without an efficiency its losses are not counted, so the energy is a lower bound.</p>` : ""}</li>`;
}

function deviceRow(d, rails) {
  const c = d.compatibility || {};
  return html`<li class="pw-dev"><div class="field small"><label for="dr-${d.name}">${d.name}</label>
    <select id="dr-${d.name}" data-dev-rail="${d.name}" ${d.label && d.label !== d.name ? `aria-describedby="drh-${d.name}"` : ""}>${rails.map((r) => html`<option value="${r.name}" ${r.name === d.rail ? "selected" : ""}>${r.label}</option>`)}</select>
    ${d.label && d.label !== d.name ? html`<span class="hint" id="drh-${d.name}">${d.label}</span>` : ""}</div>
    ${c.status === "incompatible" ? html`<p class="issue attention small pw-warn"><span>${c.message}</span>${c.suggested_V ? html` <button type="button" class="btn small" data-action="rail-compatible" data-name="${d.name}">Add a ${num(c.suggested_V)} V rail for it</button>` : ""}</p>` : ""}</li>`;
}

export function powerPanel() {
  const eq = S.view.equipment, rails = eq.rails || [], named = rails.filter((r) => r.kind !== "bus");
  const custom = named.length ? `${named.length} rail${named.length > 1 ? "s" : ""} besides the pack` : "everything on the battery pack";
  return html`<details class="panel" id="power" ${S.ui.equipment.powerOpen ? "open" : ""}><summary><h2>Power distribution</h2> <span class="muted small">(${custom})</span></summary>
    <p class="hint">Devices draw from the battery pack unless you wire them to a rail. A converter rail adds its losses to the battery energy.</p>
    <h3>Supply rails</h3>
    <ul class="rail-list">${rails.map(railRow)}</ul>
    <form id="rail-add" class="rail-add">
      <div class="field small"><label for="ra-name">New rail name</label><input id="ra-name" name="name" required maxlength="40" pattern="[A-Za-z_][A-Za-z0-9_]*" placeholder="e.g. payload_12V"></div>
      <div class="field small"><label for="ra-kind">Type</label><select id="ra-kind" name="kind"><option value="converter">Converter</option><option value="direct">Straight from the pack</option></select></div>
      <div class="field small"><label for="ra-v">Output (V)</label><input id="ra-v" name="output_V" type="number" min="0" step="any" required></div>
      <div class="field small"><label for="ra-e">Efficiency</label><input id="ra-e" name="efficiency" type="number" min="0" max="1" step="0.01" placeholder="0 to 1, optional"></div>
      <button type="submit" class="btn primary">Add rail</button></form>
    ${eq.installed.length ? html`<h3>Which rail feeds each device</h3><ul class="pw-devs">${eq.installed.map((d) => deviceRow(d, rails))}</ul>` : ""}
    <div id="pw-err"></div></details>`;
}

export function bindPower(main) {
  const on = (type, fn) => main.addEventListener(type, (e) => { if (S.route.stage === "equipment") fn(e); });
  main.addEventListener("toggle", (e) => { if (e.target.id === "power") S.ui.equipment.powerOpen = e.target.open; }, true);
  on("change", async (e) => {
    const t = e.target;
    if (t.id === "ra-kind") {
      const conv = t.value === "converter";
      for (const id of ["#ra-v", "#ra-e"]) { const f = $(id); f.disabled = !conv; f.closest(".field").hidden = !conv; }
      return;
    }
    if (t.dataset.railEdit) {
      clear();
      const value = t.value === "" ? null : t.value;
      await attempt(() => op("rails.update", { name: t.dataset.railEdit, fields: { [t.dataset.key]: value } }), show);
      return;
    }
    if (t.dataset.devRail !== undefined) {
      clear();
      await attempt(() => op("equipment.rail", { name: t.dataset.devRail, rail: t.value }), show);
    }
  });
  on("click", async (e) => {
    const t = e.target.closest("[data-action]");
    if (!t) return;
    if (t.dataset.action === "rail-remove") {
      if (!(await confirmDialog("Remove rail", `Remove the rail ${t.dataset.rail}?`, "Remove"))) return;
      clear();
      await attempt(() => op("rails.remove", { name: t.dataset.rail }), show);
    }
    if (t.dataset.action === "rail-compatible") { clear(); await attempt(() => op("equipment.rail_compatible", { name: t.dataset.name }), show); }
  });
  on("submit", async (e) => {
    if (e.target.id !== "rail-add") return;
    e.preventDefault();
    const fd = new FormData(e.target), conv = fd.get("kind") === "converter";
    const fields = { name: fd.get("name"), kind: fd.get("kind"), ...(conv ? { output_V: fd.get("output_V"), efficiency: fd.get("efficiency") || null } : {}) };
    clear();
    await attempt(() => op("rails.add", { fields }), show);
  });
}
