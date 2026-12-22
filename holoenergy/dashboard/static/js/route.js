/* Route of a mission seen from above (world x to the right, world y up), drawn from the start
   pose and the phases: waypoints are absolute; depth changes, transits and "return to start"
   are resolved from the point before. Points are lettered A (start), B, C… in the order the
   vehicle reaches them. The live view draws the track HoloOcean reports on the same map.
   Drawing only: the HoloOcean runner and controller decide where the vehicle really goes. */
import { esc, html, num, raw } from "./core.js";

const LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ";
export const letter = (i) => (i < 26 ? LETTERS[i] : `${LETTERS[Math.floor(i / 26) - 1]}${LETTERS[i % 26]}`);

/* [{x, y, z, phase}] from the start location and the mission phases (null when no start). */
export function routePoints(start, phases) {
  if (!start) return [];
  let p = { x: Number(start[0]), y: Number(start[1]), z: Number(start[2]) };
  const pts = [{ ...p, phase: null }];
  (phases || []).forEach((ph, index) => {
    const o = ph.objective || {};
    const n = (v) => (v === null || v === undefined || v === "" ? null : Number(v));
    if (o.type === "waypoint" && [o.x_m, o.y_m, o.z_m].every((v) => Number.isFinite(n(v)))) p = { x: n(o.x_m), y: n(o.y_m), z: n(o.z_m) };
    else if (o.type === "depth") {
      const target = Number.isFinite(n(o.depth_m)) ? -n(o.depth_m) : Number.isFinite(n(o.depth_change_m)) ? p.z - n(o.depth_change_m) : null;
      if (target === null) return;
      p = { ...p, z: Math.min(0, target) };
    } else if (o.type === "transit" && Number.isFinite(n(o.distance_m)) && Number.isFinite(n(o.heading_deg))) {
      const a = (n(o.heading_deg) * Math.PI) / 180;
      p = { x: p.x + n(o.distance_m) * Math.cos(a), y: p.y + n(o.distance_m) * Math.sin(a), z: p.z };
    } else if (o.type === "return") p = { x: pts[0].x, y: pts[0].y, z: pts[0].z };
    else return;
    pts.push({ ...p, phase: ph.name, index });
  });
  return pts;
}

/* Track of reported positions: [x, y, z, t] points, ``null`` where the track breaks. A sample
   breaks the track when simulated time goes back (a reset) or when the vehicle would have moved
   faster than TRACK_MAX_SPEED_M_S since the previous sample (a teleport or a respawn): the two
   places are not joined as if the vehicle had travelled between them. Genuine motion, however
   quick at the start, is kept. Returns a new array (at most TRACK_MAX_POINTS points). */
export const TRACK_MAX_SPEED_M_S = 3;  // above any speed a BlueROV2 reaches (about 1.5 m/s)
export const TRACK_MAX_POINTS = 4000;
const TRACK_STEP_M = 0.05;
export function extendTrack(track, pos, t) {
  if (!Array.isArray(pos) || pos.length < 2 || !pos.slice(0, 3).every((v) => v === undefined || Number.isFinite(v))) return track;
  const time = Number.isFinite(t) ? t : null;
  const point = [pos[0], pos[1], pos[2] ?? 0, time];
  const last = track.length ? track[track.length - 1] : null;
  if (!last) return [point];
  const moved = Math.hypot(pos[0] - last[0], pos[1] - last[1], (pos[2] ?? 0) - last[2]);
  const dt = time !== null && last[3] !== null ? time - last[3] : null;
  const jump = dt !== null && (dt < 0 || moved > 1 + TRACK_MAX_SPEED_M_S * dt);
  if (!jump && Math.hypot(pos[0] - last[0], pos[1] - last[1]) < TRACK_STEP_M) return track;
  const next = jump ? [...track, null, point] : [...track, point];
  if (next.length <= TRACK_MAX_POINTS) return next;
  const trimmed = next.slice(next.length - TRACK_MAX_POINTS);
  return trimmed[0] === null ? trimmed.slice(1) : trimmed;
}

export const routeLength =(pts) => pts.slice(1).reduce((s, q, i) => s + Math.hypot(q.x - pts[i].x, q.y - pts[i].y, q.z - pts[i].z), 0);

function niceStep(span) {
  const raw0 = span / 4, mag = 10 ** Math.floor(Math.log10(raw0 || 1));
  return [1, 2, 5, 10].map((k) => k * mag).find((s) => span / s <= 5) || 10 * mag;
}

/* Points that fall on the same spot of the map share one marker and one label ("B  E"). */
function labelled(pts, tol) {
  const groups = [];
  pts.forEach((p, i) => {
    const g = groups.find((q) => Math.hypot(q.x - p.x, q.y - p.y) <= tol);
    if (g) g.names.push(letter(i)); else groups.push({ x: p.x, y: p.y, names: [letter(i)], start: i === 0 });
  });
  return groups;
}

/* Map frame, drawn like a nautical chart: a neatline with graduated edges and coordinates
   around it. One scale for both axes (no distortion); the data sit inside the neatline with a
   margin, and each axis shows at least MIN_SPAN_M and two fifths of the longer side, so a short
   or straight route is neither over-zoomed nor squeezed. */
const MIN_SPAN_M = 4;
function frame(all, compact, max) {
  const vw = document.documentElement.clientWidth || window.innerWidth;
  const W = Math.round(Math.max(200, Math.min(compact ? 300 : max, vw - 72)));
  const xs = all.map((p) => p[0]), ys = all.map((p) => p[1]);
  const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const span = Math.max(x1 - x0, y1 - y0, MIN_SPAN_M), pad = Math.max(0.8, span * 0.08);
  const dx = Math.max(x1 - x0, span * 0.4, MIN_SPAN_M) + 2 * pad, dy = Math.max(y1 - y0, span * 0.4, MIN_SPAN_M) + 2 * pad;
  // Outside the neatline: coordinates on the top and left, graduation on all four sides.
  const [L, R, T, B] = compact ? [6, 6, 6, 6] : [50, 16, 34, 14], aw = W - L - R;
  const H = Math.round(Math.min(Math.max((aw * dy) / dx + T + B, W * 0.45), W * 0.9));
  const ah = H - T - B, k = Math.min(aw / dx, ah / dy);
  const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2, px = L + aw / 2, py = T + ah / 2;
  return { W, H, k, cx, cy, px, py, box: [L, T, W - R, H - B], sx: (x) => px + (x - cx) * k, sy: (y) => py - (y - cy) * k };
}

const wx = (f, sx) => f.cx + (sx - f.px) / f.k;
const wy = (f, sy) => f.cy - (sy - f.py) / f.k;

/* Graticule inside the neatline, alternating graduation blocks outside it and the coordinates of
   the grid lines (metres in the HoloOcean world). Returns the grid step for the scale bar. */
function chartFrame(f, compact) {
  const [l, t, r, b] = f.box;
  const step = niceStep(Math.max(wx(f, r) - wx(f, l), wy(f, t) - wy(f, b)));
  let out = `<rect class="rt-sea" x="${l}" y="${t}" width="${r - l}" height="${b - t}"/>`;
  const xs = [], ys = [];
  for (let g = Math.ceil(wx(f, l) / step) * step; f.sx(g) <= r; g += step) xs.push(g);
  for (let g = Math.ceil(wy(f, b) / step) * step; f.sy(g) >= t; g += step) ys.push(g);
  out += xs.map((g) => `<line class="rt-grid" x1="${f.sx(g).toFixed(1)}" x2="${f.sx(g).toFixed(1)}" y1="${t}" y2="${b}"/>`).join("");
  out += ys.map((g) => `<line class="rt-grid" y1="${f.sy(g).toFixed(1)}" y2="${f.sy(g).toFixed(1)}" x1="${l}" x2="${r}"/>`).join("");
  if (!compact) {
    let blk = step / 5;
    if (blk * f.k < 6) blk = step / 2;
    if (blk * f.k < 6) blk = step;
    const bars = [];
    for (let g = Math.floor(wx(f, l) / blk); g * blk < wx(f, r); g++) {
      const a = Math.max(l, f.sx(g * blk)), z = Math.min(r, f.sx((g + 1) * blk));
      if (z > a) for (const y of [t - 6, b + 2]) bars.push(`<rect class="${g % 2 ? "off" : "on"}" x="${a.toFixed(1)}" y="${y}" width="${(z - a).toFixed(1)}" height="4"/>`);
    }
    for (let g = Math.floor(wy(f, b) / blk); g * blk < wy(f, t); g++) {
      const a = Math.min(b, f.sy(g * blk)), z = Math.max(t, f.sy((g + 1) * blk));
      if (a > z) for (const x of [l - 6, r + 2]) bars.push(`<rect class="${g % 2 ? "off" : "on"}" x="${x}" y="${z.toFixed(1)}" width="4" height="${(a - z).toFixed(1)}"/>`);
    }
    out += `<g class="rt-grad">${bars.join("")}</g><g class="rt-axes">`;
    out += xs.filter((g) => f.sx(g) < r - 34).map((g) => `<text x="${f.sx(g).toFixed(1)}" y="${t - 12}" text-anchor="middle">${esc(num(g))}</text>`).join("");
    out += ys.filter((g) => f.sy(g) > t + 8).map((g) => `<text x="${l - 12}" y="${(f.sy(g) + 4).toFixed(1)}" text-anchor="end">${esc(num(g))}</text>`).join("");
    out += `<text class="unit" x="${r}" y="${t - 12}" text-anchor="end">x, m</text><text class="unit" x="${l - 12}" y="${t - 12}" text-anchor="end">y, m</text></g>`;
  }
  return { out, step };
}

/* One short arrow at the middle of each planned leg, beside it on the right-hand side of travel:
   the out and back legs of an out-and-back pass get their arrows on opposite sides, each next to
   its own pass. An arrow moves outwards until it clears the recorded track on its side and any
   arrow already on that line; a leg too short on the map (a depth change) gets none. */
function flowArrows(plan, track, size) {
  const placed = [], base = size / 3.4, reach = size, clear = size / 4.4;
  plan.slice(1).forEach((q, i) => {
    const p = plan[i], len = Math.hypot(q[0] - p[0], q[1] - p[1]);
    if (len < size * 1.4) return;
    const ux = (q[0] - p[0]) / len, uy = (q[1] - p[1]) / len, nx = -uy, ny = ux;
    const half = Math.min(size, len * 0.5) / 2, s0 = len / 2 - half, s1 = len / 2 + half;
    let off = base;
    for (const t of track) {
      if (!t) continue;
      const along = (t[0] - p[0]) * ux + (t[1] - p[1]) * uy, side = (t[0] - p[0]) * nx + (t[1] - p[1]) * ny;
      if (along >= s0 - 10 && along <= s1 + 10 && side >= 0 && side <= reach) off = Math.max(off, side + clear);
    }
    const at = (o) => [[p[0] + ux * s0 + nx * o, p[1] + uy * s0 + ny * o], [p[0] + ux * s1 + nx * o, p[1] + uy * s1 + ny * o]];
    let seg = at(off);
    for (let n = 0; n < 8 && placed.some((o) => sameLine(seg, o)); n++) seg = at((off += clear));
    placed.push(seg);
  });
  return placed;
}

function sameLine([[ax, ay], [bx, by]], other) {
  const len = Math.hypot(bx - ax, by - ay) || 1, ux = (bx - ax) / len, uy = (by - ay) / len;
  const ends = other.map(([x, y]) => [(x - ax) * ux + (y - ay) * uy, Math.abs((x - ax) * -uy + (y - ay) * ux)]);
  return ends.every((e) => e[1] < 6) && Math.max(ends[0][0], ends[1][0]) > 0 && Math.min(ends[0][0], ends[1][0]) < len;
}

function arrowSvg([[ax, ay], [bx, by]], headLen, headW) {
  const len = Math.hypot(bx - ax, by - ay) || 1, ux = (bx - ax) / len, uy = (by - ay) / len, nx = -uy, ny = ux;
  const hx = bx - ux * headLen, hy = by - uy * headLen, f = (v) => v.toFixed(1);
  return `<path class="shaft" d="M${f(ax)} ${f(ay)}L${f(hx + ux * 1.5)} ${f(hy + uy * 1.5)}"/><path class="tip" d="M${f(bx)} ${f(by)}L${f(hx + nx * headW)} ${f(hy + ny * headW)}L${f(hx + ux * 1.8)} ${f(hy + uy * 1.8)}L${f(hx - nx * headW)} ${f(hy - ny * headW)}Z"/>`;
}

/* Where a point's label goes: of eight places around the marker, the one farthest from the
   lines, the arrows and the labels already placed, inside the neatline. */
const AROUND = [[1, -1], [1, 1], [-1, -1], [-1, 1], [0, -1.25], [0, 1.25], [1.3, 0], [-1.3, 0]];
function placeLabel(x, y, w, h, gap, f, lines, taken) {
  let best = null;
  for (const [ax, ay] of AROUND) {
    const lx = x + ax * (w / 2 + gap), ly = y + ay * (h / 2 + gap * 0.8);
    const box = [lx - w / 2, ly - h / 2, lx + w / 2, ly + h / 2];
    if (box[0] < f.box[0] + 2 || box[1] < f.box[1] + 2 || box[2] > f.box[2] - 2 || box[3] > f.box[3] - 2) continue;
    const near = lines.reduce((m, [qx, qy]) => Math.min(m, Math.max(0, Math.abs(qx - lx) - w / 2) ** 2 + Math.max(0, Math.abs(qy - ly) - h / 2) ** 2), Infinity);
    const hit = taken.some((t) => box[0] < t[2] + 3 && box[2] > t[0] - 3 && box[1] < t[3] + 3 && box[3] > t[1] - 3);
    const score = Math.min(near, 400) - (hit ? 1e6 : 0);
    if (!best || score > best.score) best = { score, box };
  }
  return best ? best.box : [x + gap, y - h - gap, x + gap + w, y - gap];
}

/* Screen points along the drawn lines, for keeping labels off them (every few pixels). */
function sampled(paths) {
  const out = [];
  for (const pts of paths) pts.forEach((p, i) => {
    if (!p) return;
    out.push(p);
    const q = pts[i + 1];
    if (!q) return;
    const n = Math.min(400, Math.floor(Math.hypot(q[0] - p[0], q[1] - p[1]) / 5));
    for (let j = 1; j < n; j++) out.push([p[0] + ((q[0] - p[0]) * j) / n, p[1] + ((q[1] - p[1]) * j) / n]);
  });
  return out;
}

/* Waypoint markers: a ring for the start, a small chart symbol for the others; letters in italic
   beside them. Points on the same spot share one marker ("B  E"). */
function pointMarks(points, f, lines, reserved, sz) {
  const taken = [...reserved];
  return labelled(points, 8 / f.k).map((g) => {
    const x = f.sx(g.x), y = f.sy(g.y), text = g.names.join(" ");
    const w = 4 + sz.letter * text.length, h = sz.font + 4;
    const box = placeLabel(x, y, w, h, g.start ? sz.ring + 8 : sz.wp + 6, f, lines, taken);
    taken.push(box);
    const where = g.names.map((n) => `Point ${n}`).join(", ");
    const mark = g.start ? `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${sz.ring}"/>`
      : `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${sz.wp}"/><circle class="dot" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${(sz.wp * 0.3).toFixed(1)}"/>`;
    return `<g class="rt-pt${g.start ? " start" : ""}"><title>${esc(`${where}: x ${num(g.x)}, y ${num(g.y)}`)}</title>${mark}<text x="${((box[0] + box[2]) / 2).toFixed(1)}" y="${(box[3] - 4).toFixed(1)}" text-anchor="middle">${esc(text)}</text></g>`;
  }).join("");
}

/* Top view of the BlueROV2 Heavy (a symbol, not to scale), nose along the vehicle's x axis: open
   frame, side hulls, central tube with its front dome, four vectored and four vertical thrusters.
   ``yaw`` is the recorded world yaw (counter-clockwise from world +x); SVG's y axis points down,
   so the drawing turns by -yaw. */
function vehicle(x, y, yaw, length) {
  const u = length / 100, r = (v) => (v * u).toFixed(2);
  const corners = [[36, -40, 45], [36, 40, -45], [-36, -40, -45], [-36, 40, 45]];
  const horiz = corners.map(([cx, cy, a]) => `<g transform="translate(${r(cx)} ${r(cy)}) rotate(${a})"><rect class="rv-body" x="${r(-11)}" y="${r(-6)}" width="${r(22)}" height="${r(12)}" rx="${r(4)}" stroke-width="${r(1.5)}"/><rect class="rv-thr" x="${r(-7)}" y="${r(-3.2)}" width="${r(14)}" height="${r(6.4)}" rx="${r(2.4)}"/></g>`).join("");
  const vert = [[18, -30], [18, 30], [-18, -30], [-18, 30]].map(([cx, cy]) => `<circle class="rv-vert" cx="${r(cx)}" cy="${r(cy)}" r="${r(6)}" stroke-width="${r(2.4)}"/>`).join("");
  return `<g class="rv" transform="translate(${x.toFixed(2)} ${y.toFixed(2)}) rotate(${(-yaw).toFixed(2)})"><rect class="rv-body" x="${r(-46)}" y="${r(-40)}" width="${r(92)}" height="${r(80)}" rx="${r(12)}" stroke-width="${r(3)}"/><rect class="rv-hull" x="${r(-42)}" y="${r(-36)}" width="${r(84)}" height="${r(14)}" rx="${r(6)}"/><rect class="rv-hull" x="${r(-42)}" y="${r(22)}" width="${r(84)}" height="${r(14)}" rx="${r(6)}"/>${vert}<rect class="rv-tube" x="${r(-38)}" y="${r(-11)}" width="${r(74)}" height="${r(22)}" rx="${r(11)}"/><circle class="rv-dome" cx="${r(38)}" cy="0" r="${r(11)}" stroke-width="${r(2.5)}"/>${horiz}</g>`;
}

/* Scale bar in five alternating blocks, one grid step long, in the lower left of the neatline. */
function scaleBar(f, step) {
  const len = step * f.k, x = f.box[0] + 12, y = f.box[3] - 14;
  const segs = [0, 1, 2, 3, 4].map((i) => `<rect class="${i % 2 ? "off" : "on"}" x="${(x + (i * len) / 5).toFixed(1)}" y="${y - 3}" width="${(len / 5).toFixed(1)}" height="4"/>`).join("");
  return `<g class="rt-scale">${segs}<text x="${(x + len + 7).toFixed(1)}" y="${y + 2}">${esc(num(step))} m</text></g>`;
}

/* SVG top view, drawn like a nautical chart. ``track``: [[x, y, z]] reported positions, ``null``
   where the track breaks; ``here``: current [x, y, z]; ``end``: final [x, y, z] of a finished
   run, with ``endYaw`` its recorded yaw in degrees. Layers, bottom to top: chart frame, track
   (with a light casing), planned route (dashed, on top so it stays visible where the vehicle
   kept to plan), direction arrows beside the route, waypoint markers and letters, the vehicle
   at the end of the run, the live vehicle. No legend: the caption under the map explains it. */
export function routeMap({ points = [], track = [], here = null, end = null, endYaw = null, id = "route", title = "Route seen from above", compact = false, max = 380 }) {
  const walkedPts = track.filter(Boolean);
  const all = [...points.map((p) => [p.x, p.y]), ...walkedPts.map((t) => [t[0], t[1]]), ...(here ? [[here[0], here[1]]] : []), ...(end ? [[end[0], end[1]]] : [])];
  if (!all.length) return html`<p class="empty route-empty">No route yet: the start position comes from the HoloOcean scenario.</p>`;
  const f = frame(all, compact, max);
  const { out: chart, step } = chartFrame(f, compact);
  const sz = compact ? { ring: 9, wp: 5, font: 12, letter: 9, arrow: 22, robot: 18 } : { ring: Math.round(Math.max(14, f.W / 40)), wp: 7.5, font: 15, letter: 11, arrow: Math.max(30, f.W / 20), robot: Math.max(24, f.W / 25) };
  // A null entry breaks the line: the next point starts a new piece (no joining segment).
  const line = (pts) => pts.map((p, i) => (p === null ? "" : `${i && pts[i - 1] !== null ? "L" : "M"}${f.sx(p[0]).toFixed(1)} ${f.sy(p[1]).toFixed(1)}`)).join("");
  const planPx = points.map((p) => [f.sx(p.x), f.sy(p.y)]);
  const trackPx = track.map((t) => (t ? [f.sx(t[0]), f.sy(t[1])] : null));
  const walked = walkedPts.length > 1 ? `<path class="rt-track-halo" d="${line(track)}"/><path class="rt-track" d="${line(track)}"/>` : "";
  const planned = points.length > 1 ? `<path class="rt-plan" d="${line(points.map((p) => [p.x, p.y]))}"/>` : "";
  const flows = points.length > 1 ? flowArrows(planPx, trackPx, sz.arrow) : [];
  const arrows = flows.length ? `<g class="rt-flow">${flows.map((a) => arrowSvg(a, compact ? 5 : 6.5, compact ? 2.4 : 3)).join("")}</g>` : "";
  const endPx = end ? [f.sx(end[0]), f.sy(end[1])] : null;
  const reserved = endPx ? [[endPx[0] - sz.robot * 0.55, endPx[1] - sz.robot * 0.55, endPx[0] + sz.robot * 0.55, endPx[1] + sz.robot * 0.55]] : [];
  const marks = pointMarks(points, f, sampled([planPx, trackPx, ...flows]), reserved, sz);
  const finish = endPx ? `<g class="rt-end"><title>Where the run ended${Number.isFinite(endYaw) ? `, heading ${num(endYaw)}°` : ""}</title>${Number.isFinite(endYaw) ? vehicle(endPx[0], endPx[1], endYaw, sz.robot) : `<circle cx="${endPx[0].toFixed(1)}" cy="${endPx[1].toFixed(1)}" r="9"/><circle class="dot" cx="${endPx[0].toFixed(1)}" cy="${endPx[1].toFixed(1)}" r="2.5"/>`}</g>` : "";
  const dot = here ? `<g class="rt-here"><circle class="rt-pulse" cx="${f.sx(here[0]).toFixed(1)}" cy="${f.sy(here[1]).toFixed(1)}" r="9"/><circle cx="${f.sx(here[0]).toFixed(1)}" cy="${f.sy(here[1]).toFixed(1)}" r="5"/></g>` : "";
  const desc = points.length ? `Planned route ${points.map((p, i) => `${letter(i)} at x ${num(p.x)}, y ${num(p.y)}, depth ${num(Math.abs(p.z) < 1e-9 ? 0 : -p.z)} m`).join("; ")}.` : "Track reported by HoloOcean.";
  return html`<figure class="route-fig${compact ? " compact" : ""}" id="${id}"><figcaption class="chart-title">${title}</figcaption>
    ${raw(`<svg class="route-map" width="${f.W}" height="${f.H}" viewBox="0 0 ${f.W} ${f.H}" role="img" aria-labelledby="${id}-desc"><desc id="${id}-desc">${esc(desc)}</desc>${chart}${walked}${planned}${arrows}${marks}${finish}${dot}${scaleBar(f, step)}</svg>`)}</figure>`;
}

/* The lettered list under a map: where each point is and which phase reaches it. */
export function routeList(points) {
  if (points.length < 2) return "";
  return html`<ol class="route-list">${points.map((p, i) => html`<li><span class="rt-letter" aria-hidden="true">${letter(i)}</span>
    <span><span class="sr-only">Point ${letter(i)}: </span>${i === 0 ? "Start" : p.phase} <span class="muted">x ${num(p.x)}, y ${num(p.y)}, ${num(Math.abs(p.z) < 1e-9 ? 0 : -p.z)} m deep</span></span></li>`)}</ol>`;
}
