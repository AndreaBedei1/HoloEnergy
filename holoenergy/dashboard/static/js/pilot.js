/* Manual piloting input: browser Gamepad API (standard mapping) with a keyboard fallback.
   Produces normalised axes (surge, sway, heave, yaw in -1..1; positive = forward, left, up,
   turn left: body frame x forward, y left, z up) and sends them at about 20 Hz while a manual
   session runs. A gamepad disconnect sends neutral at once. The server forwards the axes to
   the HoloOcean runner, which turns them into a wrench; nothing here is physics. */
import { api, html, icon, num } from "./core.js";
import { S, attempt, op } from "./state.js";

export const AXES = ["surge", "sway", "heave", "yaw"];
const AXIS_HELP = { surge: "forward (+) / back (-)", sway: "left (+) / right (-)", heave: "up (+) / down (-)", yaw: "turn left (+) / right (-)" };
const DEFAULT_MAP = { surge: { axis: 1, invert: true }, sway: { axis: 0, invert: true }, heave: { axis: 3, invert: true }, yaw: { axis: 2, invert: true } };
const KEYS = { w: ["surge", 1], s: ["surge", -1], a: ["sway", 1], d: ["sway", -1], r: ["heave", 1], f: ["heave", -1], q: ["yaw", 1], e: ["yaw", -1] };
const P = { pad: null, padId: null, keys: new Set(), axes: { surge: 0, sway: 0, heave: 0, yaw: 0 }, timer: null, frame: null, sending: false, lastError: null, sent: 0 };

const settings = () => S.view?.project?.simulation?.manual || {};
const mapping = () => ({ ...DEFAULT_MAP, ...(settings().mapping || {}) });
const deadZone = () => settings().dead_zone ?? 0.1;

function applyDeadZone(v, dz) {
  if (Math.abs(v) <= dz) return 0;
  return Math.sign(v) * Math.min(1, (Math.abs(v) - dz) / (1 - dz));
}

function readGamepad() {
  const pads = (navigator.getGamepads ? [...navigator.getGamepads()] : []).filter(Boolean);
  const pad = pads.find((p) => p.connected && p.mapping === "standard") || pads.find((p) => p.connected) || null;
  if (P.padId && !pad) onDisconnect();
  P.pad = pad;
  P.padId = pad ? pad.id : null;
  return pad;
}

function compute() {
  const pad = readGamepad();
  const out = { surge: 0, sway: 0, heave: 0, yaw: 0 };
  if (pad) {
    const map = mapping(), dz = deadZone();
    for (const axis of AXES) {
      const m = map[axis];
      const raw = pad.axes[m.axis] ?? 0;
      out[axis] = applyDeadZone(m.invert ? -raw : raw, dz);
    }
  }
  if (!P.keys.has(" ")) {
    for (const k of P.keys) { const hit = KEYS[k]; if (hit) out[hit[0]] = Math.max(-1, Math.min(1, out[hit[0]] + hit[1])); }
  } else for (const a of AXES) out[a] = 0;
  P.axes = out;
  return out;
}

function onDisconnect() {
  P.axes = { surge: 0, sway: 0, heave: 0, yaw: 0 };
  if (manualRunning()) api("/api/sim/command", { type: "manual", axes: P.axes }).catch(() => {});
  status("Gamepad disconnected: neutral command sent.");
}

const manualRunning = () => S.ui.sim?.session?.state === "running" && S.ui.sim?.session?.mode === "manual";

function status(text) { const el = document.getElementById("pad-status"); if (el) el.textContent = text; }

function draw() {
  const box = document.getElementById("pilot-axes");
  if (!box) return;
  for (const a of AXES) {
    const v = P.axes[a];
    const bar = box.querySelector(`[data-axis="${a}"] rect.ax-fill`);
    const out = box.querySelector(`[data-axis="${a}"] output`);
    if (bar) { bar.setAttribute("x", String(v < 0 ? 50 + 50 * v : 50)); bar.setAttribute("width", String(Math.abs(50 * v))); }
    if (out) out.textContent = v.toFixed(2);
  }
  const raw = document.getElementById("pad-raw");
  if (raw) raw.textContent = P.pad ? P.pad.axes.map((x, i) => `${i}: ${x.toFixed(2)}`).join("  ") : "no gamepad";
  status(P.pad ? `Connected: ${P.pad.id}${P.pad.mapping === "standard" ? " (standard mapping)" : " (non-standard mapping: check the axes)"}` : "No gamepad: connect one and press a button, or use the keyboard.");
}

function loop() {
  compute();
  draw();
  P.frame = requestAnimationFrame(loop);
}

async function send() {
  if (!manualRunning() || P.sending) return;
  P.sending = true;
  try { await api("/api/sim/command", { type: "manual", axes: compute() }); P.sent += 1; P.lastError = null; } catch (err) { P.lastError = err.payload?.summary || err.message; status(`Command not delivered: ${P.lastError}`); } finally { P.sending = false; }
}

export function startPilot() {
  if (!P.frame) P.frame = requestAnimationFrame(loop);
  if (!P.timer) P.timer = setInterval(send, 50);
}
export function stopPilot() {
  if (P.frame) cancelAnimationFrame(P.frame);
  if (P.timer) clearInterval(P.timer);
  P.frame = null; P.timer = null; P.keys.clear();
}

window.addEventListener("gamepaddisconnected", () => onDisconnect());
window.addEventListener("keydown", (e) => {
  if (S.route.stage !== "simulation" || !document.getElementById("pilot")) return;
  if (e.target.closest?.("input, select, textarea")) return;
  const k = e.key.toLowerCase();
  if (KEYS[k] || k === " ") { P.keys.add(k); if (k === " ") e.preventDefault(); }
});
window.addEventListener("keyup", (e) => { P.keys.delete(e.key.toLowerCase()); });
window.addEventListener("blur", () => P.keys.clear());

export function pilotPanel() {
  const map = mapping();
  const running = manualRunning();
  return html`<section class="panel" id="pilot" aria-labelledby="pilot-h">
    <div class="panel-head"><h2 id="pilot-h">${icon("gamepad")} Manual piloting</h2>
      ${running ? html`<button type="button" class="btn stop big" data-action="stop">${icon("stop")} Stop simulation</button>` : ""}</div>
    <p class="statement">These controls move only the simulated vehicle in HoloOcean. ${running ? "Commands are sent 20 times per second." : "Test your controller here; nothing is sent until a manual session runs."}</p>
    <p id="pad-status" class="pad-status" role="status">No gamepad.</p>
    <p class="hint">Surge: forward / back; Sway: left / right; Heave: up / down; Yaw: turn left / right. Keyboard: W/S, A/D, R/F, Q/E.</p>
    <div class="pilot-grid">
      <div id="pilot-axes" class="axes" aria-label="Live axis values">${AXES.map((a) => html`<div class="axis-row" data-axis="${a}"><span class="axis-name" title="${AXIS_HELP[a]}">${a}</span>
        <svg class="ax-track" viewBox="0 0 100 10" preserveAspectRatio="none" aria-hidden="true"><rect class="ax-bg" x="0" y="0" width="100" height="10"/><rect class="ax-fill" x="50" y="1" width="0" height="8"/><line class="ax-zero" x1="50" x2="50" y1="0" y2="10"/></svg>
        <output>0.00</output></div>`)}</div>
      <div class="pilot-settings">
        <div class="field small"><label for="dead-zone">Dead zone</label><input id="dead-zone" type="range" min="0" max="0.5" step="0.01" value="${deadZone()}"><output id="dz-out">${num(deadZone())}</output></div>
        <details class="sub"><summary>Axis mapping</summary><div class="map-grid">${AXES.map((a) => html`<div class="field small"><label for="map-${a}">${a}</label>
          <select id="map-${a}" data-map="${a}">${[0, 1, 2, 3, 4, 5].map((i) => html`<option value="${i}" ${map[a].axis === i ? "selected" : ""}>axis ${i}</option>`)}</select>
          <label class="check small"><input type="checkbox" data-invert="${a}" ${map[a].invert ? "checked" : ""}> invert</label></div>`)}</div>
          <p class="hint">Standard mapping: axis 0/1 left stick, 2/3 right stick. Raw axes: <span id="pad-raw">no gamepad</span></p></details>
        <p class="hint">Keyboard: W/S surge, A/D sway, R/F heave, Q/E yaw, Space = all stop. Positive = forward, left, up, turn left.</p>
      </div>
    </div></section>`;
}

export function bindPilot(main) {
  main.addEventListener("change", async (e) => {
    if (S.route.stage !== "simulation") return;
    const t = e.target;
    if (t.id === "dead-zone") await attempt(() => op("simulation.manual", { dead_zone: Number(t.value) }));
    if (t.dataset.map || t.dataset.invert) {
      const map = mapping();
      const a = t.dataset.map || t.dataset.invert;
      map[a] = { ...map[a], ...(t.dataset.map ? { axis: Number(t.value) } : { invert: t.checked }) };
      await attempt(() => op("simulation.manual", { mapping: map }));
    }
  });
  main.addEventListener("input", (e) => { if (e.target.id === "dead-zone") document.getElementById("dz-out").textContent = num(Number(e.target.value)); });
}

export const pilotState = P;
