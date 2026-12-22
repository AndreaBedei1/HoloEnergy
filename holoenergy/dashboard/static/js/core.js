/* Core helpers: escaping-by-default templates, API client, dialogs, display formatting.
   Formatting here is display only (rounding for print); every number comes from the API. */

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
export const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ESC[c]);

class Safe {
  constructor(text) { this.text = text; }
  toString() { return this.text; }
}
export const raw = (text) => new Safe(String(text ?? ""));
const part = (v) => (v instanceof Safe ? v.text : Array.isArray(v) ? v.map(part).join("") : v === false || v === null || v === undefined ? "" : esc(v));
/* Tagged template: every interpolated value is escaped unless it is itself an html`` result. */
export function html(strings, ...values) {
  let out = strings[0];
  values.forEach((v, i) => { out += part(v) + strings[i + 1]; });
  return new Safe(out);
}

export async function api(path, body) {
  const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  let r;
  try { r = await fetch(path, opt); } catch (e) {
    const err = new Error("The HoloEnergy server does not answer.");
    err.payload = { summary: "The HoloEnergy server does not answer.", fix: "Check that holoenergy-dashboard is still running, then reload.", technical: String(e) };
    throw err;
  }
  const data = await r.json().catch(() => ({ error: { summary: `HTTP ${r.status}`, technical: "" } }));
  if (!r.ok) {
    const err = new Error(data.error?.summary || `HTTP ${r.status}`);
    err.payload = data.error; err.status = r.status;
    throw err;
  }
  return data;
}

/* ---------- display formatting (no physics) ---------- */
export function num(v, digits = 3) {
  if (v === null || v === undefined || Number.isNaN(v)) return "unavailable";
  if (typeof v !== "number") return String(v);
  if (v === 0) return "0";
  const a = Math.abs(v);
  if (a < 1e-3 || a >= 1e6) return v.toExponential(2);
  return Number(v.toPrecision(digits)).toLocaleString("en-US", { maximumFractionDigits: 6 });
}
export const unit = (v, u, digits) => (v === null || v === undefined ? "unavailable" : `${num(v, digits)} ${u}`);
export function watts(w) {
  if (w === null || w === undefined) return "unavailable";
  const a = Math.abs(w);
  if (a !== 0 && a < 1) return `${num(w * 1e3)} mW`;
  if (a >= 1e3) return `${num(w / 1e3)} kW`;
  return `${num(w)} W`;
}
export const volts = (r) => (!r || r[0] === null || r[0] === undefined ? "not recorded" : r[0] === r[1] ? `${num(r[0])} V` : `${num(r[0])}–${num(r[1])} V`);
export const vec = (v) => (v ? `(${v.map((x) => num(Math.abs(x) < 5e-13 ? 0 : x, 2)).join(", ")})` : "—");

/* ---------- feedback ---------- */
export function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.remove("show"), 3500);
}
export function errorBox(err, id = "") {
  const p = err?.payload || { summary: err?.message || String(err) };
  // A refused input (4xx) is the user's to fix: no "Technical detail" that makes it look like a failure.
  const technical = !(err?.status >= 400 && err?.status < 500) && p.technical && p.technical !== p.summary;
  return html`<div class="issue error" role="alert" ${raw(id ? `id="${esc(id)}"` : "")}>
    <span class="issue-icon" aria-hidden="true">${icon("x")}</span>
    <div><p class="issue-msg">${p.summary}</p>${p.fix ? html`<p class="issue-fix">${p.fix}</p>` : ""}
    ${technical ? html`<details class="tech"><summary>Technical detail</summary><code>${p.technical}</code></details>` : ""}</div></div>`;
}
export function download(name, text, type = "text/yaml") {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type }));
  a.download = name;
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
export function readFile(file) {
  return new Promise((resolve, reject) => {
    if (file.size > 2_000_000) { reject(Object.assign(new Error("The file is larger than 2 MB."), { payload: { summary: "The file is larger than 2 MB.", fix: "Choose a robot, mission, project or scenario file." } })); return; }
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(file);
  });
}

/* Inline validation instead of the browser's bubbles (forms carry novalidate): every invalid
   field is marked aria-invalid and named in one error box; returns true when something is wrong. */
export function invalidFields(form, box) {
  const bad = [...form.elements].filter((el) => el.willValidate && !el.checkValidity());
  [...form.elements].forEach((el) => { if (el.willValidate) el.setAttribute("aria-invalid", String(bad.includes(el))); });
  if (!bad.length) { if (box) box.innerHTML = ""; return false; }
  const name = (el) => form.querySelector(`label[for="${CSS.escape(el.id)}"]`)?.textContent.trim() || el.name;
  const why = (el) => (el.validity.valueMissing ? "is required" : el.validity.rangeUnderflow ? `must be at least ${el.min}` : el.validity.rangeOverflow ? `must be at most ${el.max}` : "needs a number");
  const err = { payload: { summary: bad.length === 1 ? `${name(bad[0])} ${why(bad[0])}.` : `${bad.length} fields need a value: ${bad.map(name).join(", ")}.`, fix: bad.length > 1 ? bad.map((el) => `${name(el)} ${why(el)}`).join("; ") + "." : "" } };
  if (box) box.innerHTML = String(errorBox(err));
  bad[0].focus();
  return true;
}

/* ---------- dialogs (native <dialog>: focus trap, Esc closes, focus returns) ---------- */
export function openDialog(content, { label = "Dialog", drawer = false, onSubmit = null, onOpen = null } = {}) {
  const dlg = $(drawer ? "#drawer" : "#dialog");
  const opener = document.activeElement;
  dlg.innerHTML = String(content);
  dlg.setAttribute("aria-label", label);
  const close = () => { if (dlg.open) dlg.close(); };
  /* The browser delivers "close" after a task. When a dialog is opened right after another one
     closed (Project menu -> Rename), the old close event arrives while the new dialog is open:
     it must not empty the new dialog, so a close event seen while open is ignored. */
  dlg.onclose = () => { if (dlg.open) return; dlg.innerHTML = ""; if (opener && opener.isConnected) opener.focus(); };
  /* A click outside the dialog never closes it: a press that starts inside (selecting text in a
     field, dragging a slider) and ends on the backdrop is reported as a backdrop click, and
     closing then would discard what the user was doing. Close with ×, Cancel or Esc. */
  dlg.onclick = async (e) => {
    const btn = e.target.closest("[data-close]");
    if (btn) { close(); return; }
  };
  const form = dlg.querySelector("form");
  if (form && onSubmit) {
    form.onsubmit = async (e) => {
      e.preventDefault();
      const out = dlg.querySelector("[data-dialog-error]");
      const submit = form.querySelector("[type=submit]");
      if (submit) submit.disabled = true;
      try { await onSubmit(new FormData(form), form); close(); } catch (err) {
        if (out) { out.innerHTML = String(errorBox(err)); out.querySelector(".issue")?.focus?.(); } else toast(err.message);
      } finally { if (submit) submit.disabled = false; }
    };
  }
  dlg.showModal();
  onOpen?.(dlg);
  const first = dlg.querySelector("[autofocus], input, select, textarea, button:not([data-close])");
  first?.focus();
  return { dialog: dlg, close };
}
export function confirmDialog(title, text, action = "Continue") {
  return new Promise((resolve) => {
    let answered = false;
    const { dialog } = openDialog(html`<form method="dialog" class="dlg">
      <header class="dlg-head"><h2>${title}</h2><button type="button" class="btn icon-only" data-close aria-label="Close">${icon("x")}</button></header><p>${text}</p>
      <div class="dlg-actions"><button type="button" class="btn" data-close>Cancel</button><button type="submit" class="btn primary" autofocus>${action}</button></div></form>`,
    { label: title, onSubmit: async () => { answered = true; resolve(true); } });
    const onClose = () => {
      if (dialog.open) return; /* a previous dialog's late close event, not this one */
      dialog.removeEventListener("close", onClose);
      if (!answered) resolve(false);
    };
    dialog.addEventListener("close", onClose);
  });
}

/* ---------- icons (decorative, aria-hidden by the caller) ---------- */
const ICONS = {
  x: '<path d="M6 6l12 12M18 6L6 18"/>',
  check: '<path d="M5 12l5 5L20 7"/>',
  alert: '<path d="M12 4l9 16H3z"/><path d="M12 10v4M12 17v.5"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.5"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  trash: '<path d="M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12"/>',
  up: '<path d="M12 19V5M6 11l6-6 6 6"/>',
  down: '<path d="M12 5v14M6 13l6 6 6-6"/>',
  chevron: '<path d="M6 9l6 6 6-6"/>',
  doc: '<path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4"/>',
  sonar: '<path d="M4 12a8 8 0 0 1 16 0"/><path d="M8 12a4 4 0 0 1 8 0"/><circle cx="12" cy="12" r="1.2"/>',
  dvl: '<path d="M12 4v6"/><path d="M12 10l-6 10M12 10l6 10M12 10v10"/>',
  imu: '<rect x="6" y="6" width="12" height="12" rx="1"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3"/>',
  gnss: '<circle cx="12" cy="10" r="3"/><path d="M12 21s-6-6-6-11a6 6 0 0 1 12 0c0 5-6 11-6 11z"/>',
  depth: '<path d="M12 3v14M7 12l5 5 5-5"/><path d="M5 21h14"/>',
  cameras: '<rect x="3" y="7" width="13" height="10" rx="1"/><path d="M16 11l5-3v8l-5-3"/>',
  lighting: '<path d="M9 18h6M10 21h4"/><path d="M12 3a6 6 0 0 1 4 10.5V16H8v-2.5A6 6 0 0 1 12 3z"/>',
  computing: '<rect x="6" y="6" width="12" height="12" rx="1"/><rect x="9.5" y="9.5" width="5" height="5"/><path d="M9 3v3M15 3v3M9 18v3M15 18v3M3 9h3M3 15h3M18 9h3M18 15h3"/>',
  acoustic: '<path d="M4 12h2l3-6 3 12 3-9 2 3h3"/>',
  optical: '<circle cx="12" cy="12" r="3"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2 2M16.4 16.4l2 2M5.6 18.4l2-2M16.4 7.6l2-2"/>',
  rf: '<path d="M12 12v9"/><path d="M8.5 8.5a5 5 0 0 1 7 0M6 6a8.5 8.5 0 0 1 12 0"/><circle cx="12" cy="11" r="1"/>',
  converters: '<rect x="4" y="6" width="16" height="12" rx="1"/><path d="M8 10h3M8 14h3M14 12h3"/>',
  auxiliary: '<circle cx="12" cy="12" r="3"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="1"/>',
  play: '<path d="M8 5l11 7-11 7z"/>',
  gamepad: '<path d="M7 9h10a4 4 0 0 1 4 4v2a3 3 0 0 1-5.3 1.9L14 15h-4l-1.7 1.9A3 3 0 0 1 3 15v-2a4 4 0 0 1 4-4z"/><path d="M8 11v3M6.5 12.5h3"/><circle cx="16" cy="12" r=".8"/>',
  table: '<rect x="4" y="5" width="16" height="14" rx="1"/><path d="M4 10h16M4 15h16M10 5v14"/>',
  menu: '<path d="M4 7h16M4 12h16M4 17h16"/>',
};
export function icon(name, cls = "ico") {
  return raw(`<svg class="${esc(cls)}" viewBox="0 0 24 24" aria-hidden="true" focusable="false">${ICONS[name] || ICONS.auxiliary}</svg>`);
}

/* Focus survives a re-render: an element is found again by its id or data-focus key. */
export function captureFocus(root) {
  const el = document.activeElement;
  if (!el || !root.contains(el) || el === root) return null;
  const key = el.id ? `#${CSS.escape(el.id)}` : el.dataset.focus ? `[data-focus="${CSS.escape(el.dataset.focus)}"]` : null;
  if (!key) return null;
  let sel = null;
  try { if (typeof el.selectionStart === "number") sel = [el.selectionStart, el.selectionEnd]; } catch (e) { sel = null; }
  return { key, sel };
}
export function restoreFocus(f, root) {
  if (!f) return;
  const el = root.querySelector(f.key);
  if (!el) return;
  el.focus({ preventScroll: true });
  if (f.sel) { try { el.setSelectionRange(f.sel[0], f.sel[1]); } catch (e) { /* not a text field */ } }
}
