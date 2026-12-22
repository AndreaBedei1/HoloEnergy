/* Live HoloOcean view on the Simulation page. HoloOcean runs with its window hidden and the
   runner keeps the latest image of its viewport; this module pulls it from /api/sim/frame (one
   request at a time, about ten per second while a run with the live view is active) and shows
   it in one persistent <figure>. placeVideo() puts that figure into #video-slot when the live
   view is first drawn; later redraws leave it in place (simulation.js patchLive). */
import { S } from "./state.js";

const ACTIVE = new Set(["starting", "running", "stopping"]);
const FAST_MS = 100, IDLE_MS = 1000;
let fig = null, img = null, msg = null, overlay = null, spinner = null, badgeText = null;
let timer = null, chain = 0, running = false, frameId = null, run = null, shown = false;

function build() {
  fig = document.createElement("figure");
  fig.className = "live-video";
  fig.innerHTML = `<div class="lv-screen"><img class="lv-img" alt="HoloOcean view of the vehicle" hidden>
    <span class="lv-badge" aria-hidden="true"><span class="lv-dot"></span><span class="lv-badge-text">HoloOcean</span></span>
    <div class="lv-overlay" role="status" aria-live="polite"><span class="lv-spinner" aria-hidden="true"></span><span class="lv-msg"></span></div></div>
    <figcaption class="muted small">HoloOcean view, window hidden (the simulator runs in the background).</figcaption>`;
  img = fig.querySelector(".lv-img");
  msg = fig.querySelector(".lv-msg");
  overlay = fig.querySelector(".lv-overlay");
  spinner = fig.querySelector(".lv-spinner");
  badgeText = fig.querySelector(".lv-badge-text");
}

/* Show a new image; the previous object URL is released at once (loaded or not). */
function show(blob) {
  const old = img.src.startsWith("blob:") ? img.src : null;
  img.src = URL.createObjectURL(blob);
  if (old) URL.revokeObjectURL(old);
  img.hidden = false;
  shown = true;
}

function clearImage() {
  if (img?.src.startsWith("blob:")) URL.revokeObjectURL(img.src);
  if (img) { img.removeAttribute("src"); img.hidden = true; }
  frameId = null; shown = false;
}

/* What the overlay says for the current session (empty: the image is on screen, no overlay). */
function overlayText(session) {
  const state = session?.state;
  if (!session || state === "idle") return shown ? "" : "Start a run above to watch HoloOcean here.";
  if (session.live_view === false) return "No live image: this run goes as fast as it can.";
  if (state === "starting") return "Loading HoloOcean… the world can take a minute to open.";
  if (ACTIVE.has(state) && !shown) return "Waiting for the first image…";
  if (!ACTIVE.has(state) && !shown) return "The run ended before the first image.";
  return "";
}

/* Only what changed is written: the overlay is a live region, and repeated writes would make
   screen readers announce it again. */
function set(el, prop, value) { if (el[prop] !== value) el[prop] = value; }

function paint() {
  if (!fig) return;
  const session = S.ui.sim?.session;
  const live = ACTIVE.has(session?.state);
  const text = overlayText(session);
  set(msg, "textContent", text);
  set(overlay, "hidden", !text);
  set(spinner, "hidden", !(live && !shown && session?.live_view !== false));
  fig.classList.toggle("is-live", live && shown);
  fig.classList.toggle("is-ended", !live && shown);
  set(badgeText, "textContent", live && shown ? "Live" : shown ? "Last image" : "HoloOcean");
}

export function placeVideo(root) {
  const slot = root.querySelector("#video-slot");
  if (!slot) return;
  if (!fig) build();
  slot.replaceWith(fig);
  paint();
}

function newRun(session) {
  const id = session?.run_id || null;
  if (id === run || !ACTIVE.has(session?.state)) return;
  run = id;
  clearImage();
}

async function pull(mine) {
  timer = null;
  if (mine !== chain || S.route.stage !== "simulation") { if (mine === chain) running = false; return; }
  const session = S.ui.sim?.session;
  const live = ACTIVE.has(session?.state) && session?.live_view !== false;
  if (fig) newRun(session);
  if (fig && live && fig.isConnected) {
    try {
      const res = await fetch(`/api/sim/frame${frameId ? `?after=${encodeURIComponent(frameId)}` : ""}`, { cache: "no-store" });
      if (mine !== chain) return;  // reset meanwhile: this answer belongs to another page
      if (res.status === 200) {
        const blob = await res.blob();
        if (mine !== chain) return;
        frameId = res.headers.get("X-Frame-Id");
        show(blob);
      }
    } catch { /* the live view reports a lost server; the last image stays */ }
  }
  paint();
  if (S.route.stage === "simulation") timer = setTimeout(pull, live ? FAST_MS : IDLE_MS, mine);
  else running = false;
}

/* One pull chain at a time: a render while a request is in flight does not start another. */
export function startVideo() {
  if (running) return;
  running = true;
  timer = setTimeout(pull, 0, chain);
}

/* A different project: forget the previous run's image and end the chain (an answer still in
   flight is dropped). */
export function resetVideo() {
  chain += 1;
  running = false;
  if (timer) { clearTimeout(timer); timer = null; }
  clearImage();
  fig = img = msg = overlay = spinner = badgeText = null;
  run = null;
}
