/* Water current drawn from above (world x to the right, world y up, as on the route map) with
   a side gauge for the vertical part. Drawing only: the values are the ones the user typed or
   the ones the run recorded; nothing is computed here beyond placing the arrow. */
import { html, num, raw } from "./core.js";

export const MAX_CURRENT_M_S = 3;  // runner limit on the 3-D magnitude (missions.MAX_CURRENT_M_S)

const n = (v) => (Number.isFinite(Number(v)) && v !== null && v !== "" ? Number(v) : 0);

/* {speed, direction, vertical} from a mission environment or a phase's own current. */
export const currentParts = (c) => ({
  speed: n(c?.current_speed_m_s), direction: n(c?.current_direction_deg), vertical: n(c?.current_vertical_m_s),
});

export function currentText({ speed, direction, vertical }) {
  if (!speed && !vertical) return "No current";
  const parts = [];
  if (speed) parts.push(`${num(speed)} m/s towards ${num(Math.round(direction))}°`);
  if (vertical) parts.push(`${vertical > 0 ? "up" : "down"} ${num(Math.abs(vertical))} m/s`);
  return parts.join(", ");
}

/* Compass (horizontal part, rings every 1 m/s up to the limit) and a vertical gauge. A weak
   current keeps a short visible shaft so the arrow still points the right way; the caption and
   the label carry the exact value. */
const MIN_SHAFT = 16, HEAD = 6;
export function currentDial(parts, { title = "Current", compact = false } = {}) {
  const { speed, direction, vertical } = parts;
  const c = 46, r = 40, scale = r / MAX_CURRENT_M_S;
  const len = speed > 1e-9 ? Math.max(MIN_SHAFT, Math.min(speed, MAX_CURRENT_M_S) * scale) : 0;
  const a = (direction * Math.PI) / 180;
  const tip = [c + len * Math.cos(a), c - len * Math.sin(a)];
  const head = (ang, dx, base) => [0.45, -0.45].map((s) => `${base[0] - dx * Math.cos(ang + s)},${base[1] + dx * Math.sin(ang + s)}`).join(" ");
  const arrow = len
    ? `<line x1="${c}" y1="${c}" x2="${tip[0]}" y2="${tip[1]}" class="cd-arrow"/><polygon points="${tip[0]},${tip[1]} ${head(a, HEAD, tip)}" class="cd-head"/>`
    : `<circle cx="${c}" cy="${c}" r="3" class="cd-head"/>`;
  const vlen = Math.max(MIN_SHAFT, Math.min(Math.abs(vertical), MAX_CURRENT_M_S) * scale);
  const vy = 46 - Math.sign(vertical) * vlen;
  const vArrow = Math.abs(vertical) > 1e-9
    ? `<line x1="112" y1="46" x2="112" y2="${vy}" class="cd-arrow"/><polygon points="112,${vy} ${head(vertical > 0 ? Math.PI / 2 : -Math.PI / 2, HEAD, [112, vy])}" class="cd-head"/>`
    : "";
  const rings = [1, 2, 3].map((k) => `<circle cx="${c}" cy="${c}" r="${k * scale}" class="cd-ring"/>`).join("");
  const text = currentText(parts);
  return html`<figure class="current-dial${compact ? " compact" : ""}"><svg viewBox="0 0 128 92" role="img" aria-label="${title}: ${text}">
    ${raw(`${rings}<line x1="${c - r}" y1="${c}" x2="${c + r}" y2="${c}" class="cd-axis"/><line x1="${c}" y1="${c - r}" x2="${c}" y2="${c + r}" class="cd-axis"/>
    <text x="${c + r + 2}" y="${c + 3}" class="cd-label">x</text><text x="${c - 3}" y="${c - r - 1}" class="cd-label">y</text>
    ${arrow}<line x1="112" y1="6" x2="112" y2="86" class="cd-axis"/><line x1="107" y1="46" x2="117" y2="46" class="cd-axis"/>
    <text x="108" y="10" class="cd-label" text-anchor="end">up</text>${vArrow}`)}</svg>
    ${compact ? "" : html`<figcaption>${text}</figcaption>`}</figure>`;
}

/* Results of a native run: the current each phase applied next to the propulsion power and the
   battery energy of that phase (all from the run's own records, GET /api/result). */
export function currentsPanel(view) {
  const c = view.currents;
  if (!c || !c.phases?.length) return "";
  if (!c.any) return html`<p class="small muted" id="no-current">No water current acted during this run.</p>`;
  const parts = (cur) => (cur ? { speed: cur.horizontal_m_s || 0, direction: cur.direction_deg || 0, vertical: cur.vertical_m_s || 0 } : { speed: 0, direction: 0, vertical: 0 });
  return html`<section class="panel" id="currents" aria-labelledby="cur-h"><h2 id="cur-h">Currents and propulsion</h2>
    <div class="table-wrap"><table class="data cur-table"><caption>Current applied in each phase</caption>
      <thead><tr><th scope="col">Phase</th><th scope="col">Current</th><th scope="col">Duration (s)</th><th scope="col">Mean propulsion (W)</th><th scope="col">Peak propulsion (W)</th><th scope="col">Battery energy (Wh)</th></tr></thead>
      <tbody>${c.phases.map((p) => html`<tr><th scope="row">${p.phase}</th>
        <td><div class="cur-cell">${currentDial(parts(p.current), { title: `Current during ${p.phase}`, compact: true })}<span>${currentText(parts(p.current))}</span></div></td>
        <td data-label="Duration (s)">${num(p.duration_s)}</td><td data-label="Mean propulsion (W)">${num(p.mean_propulsion_W)}</td><td data-label="Peak propulsion (W)">${num(p.peak_propulsion_W)}</td><td data-label="Battery energy (Wh)">${num(p.energy_Wh)}</td></tr>`)}</tbody></table></div></section>`;
}
