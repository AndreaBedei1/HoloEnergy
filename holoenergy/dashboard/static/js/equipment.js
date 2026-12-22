/* Equipment stage: catalogue browser (search, category chips, Add), installed devices
   (initial state, power in that state), the "Add custom part" dialog and, behind a disclosure,
   the power distribution (supply rails and converters, power.js). Powers come from the API. */
import { $, $$, confirmDialog, html, icon, openDialog, raw, toast, volts, watts } from "./core.js";
import { S, attempt, op } from "./state.js";
import { bindPower, powerPanel } from "./power.js";

function statePowers(states) {
  if (!states?.length) return "";
  return html`${states.map((s, i) => html`${i ? ", " : ""}<span class="state-power"><span class="state">${s.state}</span> ${s.power_W === null || s.power_W === undefined ? (s.max_W ? `≤ ${watts(s.max_W)}` : "unknown") : watts(s.power_W)}${s.max_W && s.power_W !== null && s.power_W !== undefined && s.max_W !== s.power_W ? html` <span class="muted">(max ${watts(s.max_W)})</span>` : ""}</span>`)}`;
}

function catalogueRow(item) {
  return html`<li class="cat-item">
    <span class="cat-icon" title="${item.type}">${icon(item.category)}</span>
    <div class="cat-main">
      <p class="cat-name">${item.name}</p>
      <p class="cat-meta">${item.type}${item.supply_V && item.supply_V[0] !== null && item.supply_V[0] !== undefined ? `, supply ${volts(item.supply_V)}` : ""}</p>
      <p class="cat-power">${statePowers(item.states)}</p>
    </div>
    <div class="cat-side">
      <button type="button" class="btn small" data-action="add" data-kind="${item.kind}" data-key="${item.id}" aria-label="Add ${item.name}">${icon("plus")} Add</button>
    </div></li>`;
}

function filtered() {
  const ui = S.ui.equipment;
  const q = (ui.q || "").trim().toLowerCase();
  return S.ref.catalogue.items.filter((it) => (!ui.cat || it.category === ui.cat)
    && (!q || `${it.name} ${it.type} ${it.manufacturer || ""}`.toLowerCase().includes(q)));
}

function catalogueList() {
  const items = filtered();
  const total = S.ref.catalogue.items.length;
  return html`<div class="cat-scroll" tabindex="0" role="region" aria-label="Catalogue items"><ul class="cat-list">${items.map(catalogueRow)}</ul></div>
    ${items.length ? "" : html`<p class="empty">No item matches. Clear the search or choose another category, or add your own part with “Add custom part”.</p>`}
    <p class="muted small" aria-live="polite">Showing ${items.length} of ${total} items.</p>`;
}

function installedRow(row) {
  const current = row.states.find((s) => s.state === row.initial_state);
  const custom = row.provenance === "User supplied";
  return html`<li class="inst" id="equipment-${row.name}">
    <div class="inst-head">
      <span class="cat-icon">${icon(row.category)}</span>
      <div class="inst-title"><p class="inst-name">${custom ? row.name : row.label || row.name}</p><p class="muted small"><span class="inst-id" title="Name used in missions and results">${custom ? "Custom part" : row.name}</span></p></div>
      <button type="button" class="btn icon-only quiet" data-action="rename" data-name="${row.name}" aria-label="Rename ${row.name}">${raw('<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20h4L19 9l-4-4L4 16z"/></svg>')}</button>
      <button type="button" class="btn icon-only quiet" data-action="remove" data-name="${row.name}" aria-label="Remove ${row.name}">${icon("trash")}</button>
    </div>
    <div class="inst-fields">
      <div class="field small"><label for="st-${row.name}">Initial state</label><select id="st-${row.name}" data-change="state" data-name="${row.name}">
        ${row.supported_states.map((s) => html`<option value="${s}" ${s === row.initial_state ? "selected" : ""}>${s}</option>`)}</select></div>
      <p class="inst-power"><span class="muted small">In this state</span><br>${row.initial_state === "OFF" ? "0 W (off)" : current ? (current.power_W === null || current.power_W === undefined ? (current.max_W ? `up to ${watts(current.max_W)}` : "unknown") : watts(current.power_W)) : "unknown"}</p>
    </div>
  </li>`;
}

export function renderEquipment(main) {
  S.ui.equipment = S.ui.equipment || { q: "", cat: null };
  const ui = S.ui.equipment;
  const v = S.view, eq = v.equipment;
  const cats = S.ref.catalogue.categories;
  main.innerHTML = String(html`<section class="page" aria-labelledby="page-h">
    <header class="page-head"><h1 id="page-h">Equipment</h1><p class="lede">${eq.installed.length} devices on ${v.robot.name}, powered by its battery.</p></header>
    <div class="equip-grid">
      <section class="panel catalogue" aria-labelledby="cat-h">
        <div class="panel-head"><h2 id="cat-h">Catalogue</h2><button type="button" class="btn primary" data-action="custom">${icon("plus")} Add custom part</button></div>
        <div class="field"><label for="cat-q">Search</label><input id="cat-q" type="search" value="${ui.q}" placeholder="Name, type or manufacturer" autocomplete="off"></div>
        <div class="chips" role="group" aria-label="Category">
          <button type="button" class="chip" data-cat="" aria-pressed="${!ui.cat}">All</button>
          ${cats.filter((c) => c.count).map((c) => html`<button type="button" class="chip" data-cat="${c.key}" aria-pressed="${ui.cat === c.key}">${c.label} <span class="chip-count">${c.count}</span></button>`)}
        </div>
        <div id="cat-results">${catalogueList()}</div>
      </section>
      <div class="installed-col">
        <section class="panel" id="installed" aria-labelledby="inst-h"><h2 id="inst-h">Installed <span class="count">${eq.installed.length}</span></h2>
          ${eq.installed.length ? html`<ul class="inst-list">${eq.installed.map((r) => installedRow(r))}</ul>`
            : html`<p class="empty">Nothing installed yet. Add items from the catalogue or add your own custom part.</p>`}
        </section>
        ${powerPanel()}
      </div>
    </div></section>`);
}

/* A new device is scrolled into view, focused and briefly highlighted (not left at the
   bottom of a long list). */
function showInstalled(name) {
  const el = document.getElementById(`equipment-${name}`);
  if (!el) return;
  el.classList.add("just-added");
  el.setAttribute("tabindex", "-1");
  el.scrollIntoView({ block: "center", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  el.focus({ preventScroll: true });
  setTimeout(() => el.classList.remove("just-added"), 2400);
}

/* ---------- custom hardware dialog ---------- */
function stateRow(i, advanced) {
  return html`<div class="state-row" data-state-row="${i}">
    <div class="field small"><label for="cs-s-${i}">State</label><select id="cs-s-${i}" name="state">${S.ref.catalogue.standard_states.filter((s) => s !== "OFF").map((s, k) => html`<option ${k === (i === 0 ? 2 : 1) ? "selected" : ""}>${s}</option>`)}${advanced ? html`<option value="__custom">Custom name…</option>` : ""}</select></div>
    <div class="field small custom-state" hidden><label for="cs-c-${i}">Custom state name</label><input id="cs-c-${i}" name="custom" maxlength="40" pattern="[A-Za-z0-9_]+"></div>
    <div class="field small"><label for="cs-p-${i}">Power (W)</label><input id="cs-p-${i}" name="power_W" type="number" step="any" min="0"></div>
    <div class="field small"><label for="cs-a-${i}">or current (A)</label><input id="cs-a-${i}" name="current_A" type="number" step="any" min="0"></div>
    <button type="button" class="btn icon-only quiet" data-remove-state aria-label="Remove this state">${icon("trash")}</button></div>`;
}

function customDialog() {
  let rows = 1;
  const { dialog } = openDialog(html`<form class="dlg wide" id="custom-form" novalidate>
    <header class="dlg-head"><h2>Add custom part</h2><button type="button" class="btn icon-only" data-close aria-label="Close">${icon("x")}</button></header>
    <p class="muted">Your own device and what it draws in each state. It is powered by the battery.</p>
    <div class="grid-2">
      <div class="field"><label for="cu-name">Name</label><input id="cu-name" name="name" required maxlength="64" placeholder="lab_winch" autofocus><span class="hint">Letters, digits and underscores.</span></div>
      <div class="field"><label for="cu-cat">Category</label><select id="cu-cat" name="category">${S.ref.catalogue.categories.filter((c) => c.key !== "converters").map((c) => html`<option value="${c.key}" ${c.key === "auxiliary" ? "selected" : ""}>${c.label}</option>`)}</select></div>
    </div>
    <fieldset class="states"><legend>Consumption: power or current in each state</legend>
      <div id="cu-states">${stateRow(0, false)}</div>
      <button type="button" class="btn small" data-add-state>${icon("plus")} Add state</button>
      <label class="check"><input type="checkbox" id="cu-adv"> Allow my own state names</label>
    </fieldset>
    <div class="grid-2">
      <div class="field"><label for="cu-init">Initial state</label><select id="cu-init" name="initial_state"></select></div>
      <div class="field"><label for="cu-v">Supply voltage (V), optional</label><input id="cu-v" name="v" type="number" step="any" min="0" placeholder="e.g. 12"><span class="hint">Needed only when you give a current instead of a power.</span></div>
    </div>
    <div data-dialog-error></div>
    <div class="dlg-actions"><button type="button" class="btn" data-close>Cancel</button><button type="submit" class="btn primary">Add part</button></div>
  </form>`, {
    label: "Add custom part",
    onSubmit: async (fd, form) => {
      const states = $$(".state-row", form).map((r) => {
        const sel = r.querySelector("[name=state]").value;
        return { state: sel === "__custom" ? r.querySelector("[name=custom]").value : sel, power_W: r.querySelector("[name=power_W]").value, current_A: r.querySelector("[name=current_A]").value };
      });
      const volt = fd.get("v");
      const body = { name: fd.get("name"), category: fd.get("category"), states, initial_state: fd.get("initial_state"), supply_V: volt ? [Number(volt), Number(volt)] : null, source: { type: "user_supplied" } };
      const before = new Set(S.view.equipment.installed.map((r) => r.name));
      const view = await op("equipment.custom", body);
      toast(`Added ${body.name}`);
      const added = view?.equipment.installed.find((r) => !before.has(r.name));
      if (added) setTimeout(() => showInstalled(added.name), 0);
    },
  });
  const form = dialog.querySelector("form");
  const refreshInit = () => {
    const names = $$(".state-row", form).map((r) => { const v = r.querySelector("[name=state]").value; return v === "__custom" ? (r.querySelector("[name=custom]").value || "").toUpperCase() : v; }).filter(Boolean);
    const init = form.querySelector("#cu-init"), keep = init.value;
    init.innerHTML = String(html`${[...new Set(names), "OFF"].map((n) => html`<option ${n === keep ? "selected" : ""}>${n}</option>`)}`);
  };
  refreshInit();
  form.addEventListener("click", (e) => {
    if (e.target.closest("[data-add-state]")) { form.querySelector("#cu-states").insertAdjacentHTML("beforeend", String(stateRow(rows++, form.querySelector("#cu-adv").checked))); refreshInit(); }
    const rm = e.target.closest("[data-remove-state]");
    if (rm && $$(".state-row", form).length > 1) { rm.closest(".state-row").remove(); refreshInit(); }
  });
  form.addEventListener("change", (e) => {
    if (e.target.id === "cu-adv") {
      $$("select[name=state]", form).forEach((s) => {
        const has = [...s.options].some((o) => o.value === "__custom");
        if (e.target.checked && !has) s.insertAdjacentHTML("beforeend", '<option value="__custom">Custom name…</option>');
        if (!e.target.checked && has) { s.querySelector('[value="__custom"]').remove(); s.closest(".state-row").querySelector(".custom-state").hidden = true; }
      });
    }
    if (e.target.name === "state") e.target.closest(".state-row").querySelector(".custom-state").hidden = e.target.value !== "__custom";
    refreshInit();
  });
  form.addEventListener("input", (e) => { if (e.target.name === "custom") refreshInit(); });
}

function renameDialog(name) {
  openDialog(html`<form class="dlg"><header class="dlg-head"><h2>Rename ${name}</h2><button type="button" class="btn icon-only" data-close aria-label="Close">${icon("x")}</button></header>
    <div class="field"><label for="ren-name">New name</label><input id="ren-name" name="name" value="${name}" required maxlength="64" autofocus><span class="hint">Mission phases follow the new name.</span></div>
    <div data-dialog-error></div>
    <div class="dlg-actions"><button type="button" class="btn" data-close>Cancel</button><button type="submit" class="btn primary">Rename</button></div></form>`,
  { label: `Rename ${name}`, onSubmit: async (fd) => { await op("equipment.rename", { name, new_name: fd.get("name") }); } });
}

export function bindEquipment(main) {
  bindPower(main);
  const on = (type, fn) => main.addEventListener(type, (e) => { if (S.route.stage === "equipment") fn(e); });
  on("input", (e) => {
    if (e.target.id === "cat-q") { S.ui.equipment.q = e.target.value; $("#cat-results").innerHTML = String(catalogueList()); }
  });
  on("click", async (e) => {
    const chip = e.target.closest("[data-cat]");
    if (chip) {
      S.ui.equipment.cat = chip.dataset.cat || null;
      $$(".chip", main).forEach((c) => c.setAttribute("aria-pressed", String((c.dataset.cat || null) === S.ui.equipment.cat)));
      $("#cat-results").innerHTML = String(catalogueList());
      return;
    }
    const t = e.target.closest("[data-action]");
    if (!t) return;
    const a = t.dataset.action, name = t.dataset.name;
    if (a === "add") {
      const before = new Set(S.view.equipment.installed.map((r) => r.name));
      S.ui.equipment.pendingAdd = true;
      const v = await attempt(() => op("equipment.add", { kind: t.dataset.kind, key: t.dataset.key }));
      S.ui.equipment.pendingAdd = false;
      const added = v?.equipment.installed.find((r) => !before.has(r.name));
      if (added) { toast(`Added ${added.label || added.name}`); showInstalled(added.name); }
    }
    if (a === "custom") customDialog();
    if (a === "remove" && await confirmDialog("Remove device", `Remove ${name}? Mission phases stop setting its state.`, "Remove")) await attempt(() => op("equipment.remove", { name }));
    if (a === "rename") renameDialog(name);
  });
  on("change", async (e) => {
    const t = e.target;
    if (t.dataset.change === "state") await attempt(() => op("equipment.state", { name: t.dataset.name, state: t.value }));
  });
}
