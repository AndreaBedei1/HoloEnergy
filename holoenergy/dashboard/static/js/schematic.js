/* Actuator arrangement schematic generated from the robot geometry returned by the API.
   Top view: forward (+x) up, left (+y) to the left. Side view (from the left side): forward to
   the right, up (+z) up. Arrows show the thrust direction of a positive command; a thrust
   along the viewing axis is a dot (towards the viewer) or a cross (away). Numbers match the
   actuator list. Projection to screen pixels is drawing only. */
import { esc } from "./core.js";

const SIZE = 200;      // each view is SIZE x SIZE user units
const PAD = 34;
const ARROW = 24;
const EPS = 1e-6;

function extent(rows) {
  let m = 0.05;
  for (const r of rows) for (const v of r.position_m || []) m = Math.max(m, Math.abs(v));
  return m * 1.15;
}

function marker(cx, cy, d1, d2, along, n, idx, active) {
  // d1/d2: screen components of the direction; along: component on the viewing axis (+ = towards viewer)
  const len = Math.hypot(d1, d2);
  const cls = `act${active ? " active" : ""}`;
  let out = `<g class="${cls}" data-act="${idx}">`;
  if (len > 0.2) {
    const ex = cx + (d1 / len) * ARROW * Math.min(1, len + 0.25);
    const ey = cy + (d2 / len) * ARROW * Math.min(1, len + 0.25);
    const ang = Math.atan2(ey - cy, ex - cx);
    const h1x = ex - 7 * Math.cos(ang - 0.45), h1y = ey - 7 * Math.sin(ang - 0.45);
    const h2x = ex - 7 * Math.cos(ang + 0.45), h2y = ey - 7 * Math.sin(ang + 0.45);
    out += `<line class="arrow" x1="${cx.toFixed(1)}" y1="${cy.toFixed(1)}" x2="${ex.toFixed(1)}" y2="${ey.toFixed(1)}"/>`;
    out += `<path class="arrow-head" d="M${ex.toFixed(1)} ${ey.toFixed(1)}L${h1x.toFixed(1)} ${h1y.toFixed(1)}L${h2x.toFixed(1)} ${h2y.toFixed(1)}Z"/>`;
  }
  if (Math.abs(along) > 0.2) {
    out += `<circle class="axis-mark" cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="9"/>`;
    out += along > 0
      ? `<circle class="axis-dot" cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="2.6"/>`
      : `<path class="axis-cross" d="M${(cx - 5).toFixed(1)} ${(cy - 5).toFixed(1)}l10 10m0 -10l-10 10"/>`;
  }
  out += `<circle class="pos" cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="3"/>`;
  out += "</g>";
  return out;
}

/* "5,6,7,8" -> "5-8": consecutive numbers shown as a range so stacked labels stay short. */
function compress(nums) {
  const parts = [];
  for (let i = 0; i < nums.length; i += 1) {
    let j = i;
    while (j + 1 < nums.length && nums[j + 1] === nums[j] + 1) j += 1;
    parts.push(j - i >= 2 ? `${nums[i]}–${nums[j]}` : nums.slice(i, j + 1).join(","));
    i = j;
  }
  return parts.join(",");
}

/* Label placement without overlaps: each number takes the first spot around its actuator whose
   box touches no marker, arrow, axis label or earlier number (12 px text, about 6.6 px per
   character). */
const CHAR_W = 6.6, TEXT_H = 12;
const hits = (a, b) => a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1;
function placeLabel(g, text, taken, bounds) {
  const w = text.length * CHAR_W;
  const spots = [[0, 21, "middle"], [0, -13, "middle"], [14, 5, "start"], [-14, 5, "end"],
    [12, 20, "start"], [-12, 20, "end"], [12, -11, "start"], [-12, -11, "end"], [0, 33, "middle"], [0, -25, "middle"]];
  const boxOf = ([dx, dy, anchor]) => {
    const x = g.cx + dx, base = g.cy + dy;
    const x0 = anchor === "start" ? x : anchor === "end" ? x - w : x - w / 2;
    return { x, y: base, anchor, x0, x1: x0 + w, y0: base - TEXT_H + 2, y1: base + 2 };
  };
  const inside = (b) => b.x0 >= bounds.x0 && b.x1 <= bounds.x1 && b.y0 >= bounds.y0 && b.y1 <= bounds.y1;
  const free = spots.map(boxOf).find((b) => inside(b) && !taken.some((t) => hits(b, t)));
  return free || boxOf(spots[0]);
}

function view(rows, kind, ox, scale, selected, labels) {
  const c = SIZE / 2;
  const proj = (p) => (kind === "top" ? [ox + c - p[1] * scale, c - p[0] * scale] : [ox + c + p[0] * scale, c - p[2] * scale]);
  const taken = [];
  let body = "";
  // Hull outline: bounding box of the actuators plus a margin (indicative, not a drawing).
  const pts = rows.map((r) => proj(r.position_m));
  const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
  const x0 = Math.min(...xs) - 14, x1 = Math.max(...xs) + 14, y0 = Math.min(...ys) - 14, y1 = Math.max(...ys) + 14;
  body += `<rect class="hull" x="${x0.toFixed(1)}" y="${y0.toFixed(1)}" width="${(x1 - x0).toFixed(1)}" height="${(y1 - y0).toFixed(1)}" rx="10"/>`;
  // Axes cross through the origin
  body += `<line class="axis" x1="${ox + 8}" y1="${c}" x2="${ox + SIZE - 8}" y2="${c}"/><line class="axis" x1="${ox + c}" y1="8" x2="${ox + c}" y2="${SIZE - 8}"/>`;
  // Axis names in the corners, clear of the actuators around the origin.
  const axisLabel = (x, y, text, anchor = "start") => {
    const w = text.length * CHAR_W, x0 = anchor === "end" ? x - w : x;
    taken.push({ x0, x1: x0 + w, y0: y - TEXT_H + 2, y1: y + 2 });
    return `<text class="axis-label" x="${x}" y="${y}" text-anchor="${anchor}">${text}</text>`;
  };
  if (kind === "top") body += axisLabel(ox + c + 4, 16, "+x fwd") + axisLabel(ox + 6, c - 5, "+y");
  else body += axisLabel(ox + SIZE - 6, c + 14, "+x fwd", "end") + axisLabel(ox + c + 4, 16, "+z up");
  const groups = new Map();
  rows.forEach((r, i) => {
    const [cx, cy] = proj(r.position_m);
    const d = r.direction || [0, 0, 0];
    const s = kind === "top" ? [-d[1], -d[0], d[2]] : [d[0], -d[2], -d[1]];
    body += marker(cx, cy, s[0], s[1], s[2], i + 1, i, selected === i);
    taken.push({ x0: cx - 11, x1: cx + 11, y0: cy - 11, y1: cy + 11 });  // marker and ring
    const len = Math.hypot(s[0], s[1]);
    if (len > 0.2) {  // the arrow: its far end and its middle
      const k = ARROW * Math.min(1, len + 0.25) / len;
      for (const f of [0.55, 1]) {
        const ax = cx + s[0] * k * f, ay = cy + s[1] * k * f;
        taken.push({ x0: ax - 5, x1: ax + 5, y0: ay - 5, y1: ay + 5 });
      }
    }
    const key = `${Math.round(cx / 8)}:${Math.round(cy / 8)}`;
    if (!groups.has(key)) groups.set(key, { cx, cy, nums: [] });
    groups.get(key).nums.push(i);
  });
  if (labels) {
    const bounds = { x0: ox + 2, x1: ox + SIZE - 2, y0: 2, y1: SIZE - 16 };  // above the view title
    for (const g of groups.values()) {
      const active = g.nums.includes(selected);
      const text = compress(g.nums.map((k) => k + 1));
      const spot = placeLabel(g, text, taken, bounds);
      taken.push(spot);
      body += `<text class="act-num${active ? " active" : ""}" x="${spot.x.toFixed(1)}" y="${spot.y.toFixed(1)}" text-anchor="${spot.anchor}" data-nums="${g.nums.map((k) => k + 1).join(",")}">${text}</text>`;
    }
  }
  const title = kind === "top" ? "Top view" : "Side view";
  body += `<text class="view-title" x="${ox + 6}" y="${SIZE - 6}">${title}</text>`;
  return body;
}

/* Full schematic (top + side). ``rows``: actuator rows of the robot view. */
export function schematic(rows, { selected = null, compact = false, label = "Actuator arrangement" } = {}) {
  const geo = (rows || []).filter((r) => r.position_m && r.direction);
  if (!geo.length) {
    return `<div class="schematic-empty">Actuator geometry not declared in this profile: no arrangement to draw.</div>`;
  }
  const scale = (SIZE / 2 - PAD) / extent(geo);
  const desc = `${label}: ${geo.length} actuators. ` + geo.map((r, i) => `${i + 1} ${r.id}`).join(", ");
  if (compact) {
    return `<svg class="schematic compact" viewBox="0 0 ${SIZE} ${SIZE}" role="img" aria-label="${esc(desc)}">${view(geo, "top", 0, scale, null, false)}</svg>`;
  }
  return `<svg class="schematic" viewBox="0 0 ${SIZE * 2 + 12} ${SIZE}" role="img" aria-label="${esc(desc)}">
    <rect class="view-bg" x="0" y="0" width="${SIZE}" height="${SIZE}" rx="6"/><rect class="view-bg" x="${SIZE + 12}" y="0" width="${SIZE}" height="${SIZE}" rx="6"/>
    ${view(geo, "top", 0, scale, selected, true)}${view(geo, "side", SIZE + 12, scale, selected, true)}</svg>`;
}

/* Live effort mini-schematic: bar per actuator, command vs applied force (from telemetry). */
export function effortBars(actuators) {
  const ids = Object.keys(actuators || {});
  if (!ids.length) return `<p class="muted">No actuator data in the telemetry yet.</p>`;
  const cmd = (a) => (typeof a.command === "number" && (a.action_units || "force_N") === "force_N" ? a.command : null);
  const max = Math.max(1e-9, ...ids.flatMap((k) => [Math.abs(cmd(actuators[k]) ?? 0), Math.abs(actuators[k].force_N ?? 0)]));
  // One user unit = one CSS pixel (12 px labels stay 12 px): the bar span fits the panel's
  // content width (page and panel padding: 66 px), at most 400 px.
  const vw = document.documentElement.clientWidth || 360;
  const W = Math.max(120, Math.min(400, vw - (vw >= 1440 ? 82 : 66) - 120)), row = 24;
  let out = `<svg class="effort" width="${W + 120}" viewBox="0 0 ${W + 120} ${ids.length * row + 8}" role="img" aria-label="Commanded and applied force per actuator">`;
  ids.forEach((k, i) => {
    const a = actuators[k];
    const req = cmd(a);
    const app = a.force_N;
    const y = 4 + i * row, mid = 60 + W / 2;
    out += `<text class="eff-label" x="54" y="${y + 13}" text-anchor="end">${esc(k)}</text>`;
    out += `<line class="eff-zero" x1="${mid}" y1="${y}" x2="${mid}" y2="${y + row - 4}"/>`;
    if (typeof req === "number") {
      const w = (req / max) * (W / 2);
      out += `<rect class="eff-cmd" x="${Math.min(mid, mid + w).toFixed(1)}" y="${y + 2}" width="${Math.abs(w).toFixed(1)}" height="6"/>`;
    }
    if (typeof app === "number") {
      const w = (app / max) * (W / 2);
      out += `<rect class="eff-app" x="${Math.min(mid, mid + w).toFixed(1)}" y="${y + 10}" width="${Math.abs(w).toFixed(1)}" height="6"/>`;
    }
    out += `<text class="eff-value" x="${60 + W + 6}" y="${y + 13}">${typeof app === "number" ? app.toFixed(1) : "–"} N</text>`;
  });
  return out + "</svg>";
}
