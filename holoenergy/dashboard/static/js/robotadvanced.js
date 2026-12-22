/* Robot stage, advanced settings: how the requested force is shared among the thrusters (the
   three allocation methods of holoenergy.allocation.ThrustAllocator, redistributed by default)
   and the battery's thermal model, both behind disclosures. Options, values and validation come
   from the Python API (robot.allocation, robot.thermal views and ops). */
import { $, errorBox, html, num } from "./core.js";
import { S, attempt, op } from "./state.js";

export function allocationBlock(rv) {
  const a = rv.allocation;
  if (!a || !a.applies) return "";
  const chosen = a.options.find((o) => o.key === a.method) || a.options[0];
  const open = S.ui.robot.allocOpen || a.method !== "redistributed";
  return html`<details class="sub" id="allocation" ${open ? "open" : ""}><summary>Thrust allocation <span class="muted">(${chosen.label})</span></summary>
    ${rv.editable
      ? html`<div class="field"><label for="alloc">How the force is shared among the thrusters</label><select id="alloc" data-action-change="allocation">
          ${a.options.map((o) => html`<option value="${o.key}" ${o.key === a.method ? "selected" : ""}>${o.label}</option>`)}</select>
          <span class="hint" id="alloc-text">${chosen.text}</span></div>`
      : html`<p>${chosen.label}. <span class="muted">${chosen.text}</span></p>`}
    <div id="alloc-err"></div></details>`;
}

export function thermalBlock(rv) {
  const t = rv.thermal;
  if (!t) return "";
  const lumped = t.model !== "isothermal";
  const summary = t.forced_isothermal ? "not simulated for this battery" : lumped ? "simulated" : "kept constant";
  const facts = html`<dl class="facts cols">${t.fields.filter((f) => f.value !== null && f.value !== undefined).map((f) => html`<div><dt>${f.label}</dt><dd>${num(f.value)} ${f.unit}</dd></div>`)}</dl>`;
  return html`<details class="sub" id="thermal" ${S.ui.robot.thermalOpen ? "open" : ""}><summary>Battery temperature <span class="muted">(${summary})</span></summary>
    ${t.water_temperature_C !== null && t.water_temperature_C !== undefined ? html`<p class="hint">Water around the pack: ${num(t.water_temperature_C)} °C (the mission's water temperature replaces it when set).</p>` : ""}
    ${t.forced_isothermal ? html`<p class="muted small">Choose a battery with a voltage model to simulate its temperature.</p>`
      : rv.editable ? html`<form id="thermal-form" class="th-form" novalidate>
          <fieldset class="th-model"><legend>Model</legend>
            <label class="check"><input type="radio" name="model" value="lumped" ${lumped ? "checked" : ""}> Heats and cools with use</label>
            <label class="check"><input type="radio" name="model" value="isothermal" ${lumped ? "" : "checked"}> Constant temperature</label></fieldset>
          ${t.fields.map((f) => html`<div class="field small" ${lumped ? "" : "hidden"} data-thermal-field><label for="th-${f.key}">${f.label} (${f.unit})${f.required ? "" : ", optional"}${f.placeholder ? html` <span class="muted">example</span>` : ""}</label>
            <input id="th-${f.key}" name="${f.key}" type="number" step="any" value="${f.value ?? ""}" ${f.required && lumped ? "required" : ""} ${lumped ? "" : "disabled"}>
            </div>`)}
          ${t.fields.some((f) => f.placeholder) ? html`<p class="hint th-note" ${lumped ? "" : "hidden"} data-thermal-field>Values marked “example” are typical figures: replace them with your battery's.</p>` : ""}
          <div class="actions-row"><button type="submit" class="btn primary">Apply</button></div>
          <div id="thermal-err"></div></form>`
      : lumped ? facts : ""}</details>`;
}

export function bindRobotAdvanced(main) {
  const on = (type, fn) => main.addEventListener(type, (e) => { if (S.route.stage === "robot") fn(e); });
  main.addEventListener("toggle", (e) => {
    if (e.target.id === "allocation") S.ui.robot.allocOpen = e.target.open;
    if (e.target.id === "thermal") S.ui.robot.thermalOpen = e.target.open;
  }, true);
  on("change", async (e) => {
    const t = e.target;
    if (t.dataset.actionChange === "allocation") {
      await attempt(() => op("robot.allocation", { method: t.value }), (err) => { $("#alloc-err").innerHTML = String(errorBox(err)); });
      return;
    }
    if (t.name === "model" && t.closest("#thermal-form")) {
      const lumped = t.value === "lumped";
      t.form.querySelectorAll("[data-thermal-field]").forEach((f) => {
        f.hidden = !lumped;
        const input = f.querySelector("input");
        if (input) input.disabled = !lumped;
      });
    }
  });
  on("submit", async (e) => {
    if (e.target.id !== "thermal-form") return;
    e.preventDefault();
    const fd = new FormData(e.target), model = fd.get("model");
    const fields = model === "lumped"
      ? Object.fromEntries(S.view.robot.thermal.fields.map((f) => [f.key, fd.get(f.key) === "" ? null : fd.get(f.key)]))
      : {};
    await attempt(async () => { await op("robot.thermal", { model, fields }); },
      (err) => { $("#thermal-err").innerHTML = String(errorBox(err)); });
  });
}
