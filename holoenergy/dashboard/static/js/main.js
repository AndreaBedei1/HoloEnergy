/* Entry point: hash routing (#/p/<project>/<stage>[/<extra>]), back/forward, rendering of the
   current stage after every change, focus kept across re-renders. */
import { $, api, captureFocus, errorBox, html, restoreFocus } from "./core.js";
import { S, STAGES, loadProject, loadReference, onChange, parseHash } from "./state.js";
import { newProjectDialog, previousResults, projectMenu, renderProjectsPage, renderShell } from "./shell.js";
import { bindRobot, renderRobot } from "./robot.js";
import { bindEquipment, renderEquipment } from "./equipment.js";
import { bindMission, renderMission } from "./mission.js";
import { bindSimulation, renderSimulation, resetSimulation } from "./simulation.js";
import { bindResults, renderResults } from "./results.js";

const RENDER = { robot: renderRobot, equipment: renderEquipment, mission: renderMission, simulation: renderSimulation, results: renderResults };
const main = $("#main");
let token = 0;
let firstRender = true;

export function renderStage({ focusMain = false } = {}) {
  const stage = S.route.stage;
  renderShell();
  if (!S.view || !RENDER[stage]) return;
  const focus = focusMain ? null : captureFocus(main);
  const y = window.scrollY;
  RENDER[stage](main);
  document.title = `${STAGES.find(([k]) => k === stage)[1]} – ${S.view.project.name} – HoloEnergy`;
  if (focusMain) {
    const anchor = S.route.extra && stage !== "results" ? document.getElementById(S.route.extra) : null;
    if (anchor) { anchor.scrollIntoView({ block: "start" }); anchor.setAttribute("tabindex", "-1"); anchor.focus({ preventScroll: true }); } else { window.scrollTo(0, 0); main.focus({ preventScroll: true }); }
  } else {
    restoreFocus(focus, main);
    window.scrollTo(0, y);
  }
}

async function route() {
  const mine = ++token;
  S.route = parseHash();
  try {
    await loadReference();
    if (S.route.stage === "missing") {
      S.view = null; renderShell(); document.title = "Page not found – HoloEnergy";
      main.innerHTML = String(html`<section class="page" aria-labelledby="page-h"><header class="page-head"><h1 id="page-h">Page not found</h1>
        <p class="lede">Nothing lives at <code>#/${S.route.extra}</code>. The link may be old or mistyped.</p></header>
        <p class="actions"><a class="btn primary" href="#/projects">Open the project list</a></p></section>`);
      main.focus({ preventScroll: true }); return;
    }
    if (S.route.stage === "projects") {
      S.view = null; renderShell(); renderProjectsPage(main); document.title = "Projects – HoloEnergy"; return;
    }
    if (!S.route.project) {
      let id = null;
      try { id = localStorage.getItem("he.project"); } catch (e) { id = null; }
      const { projects } = await api("/api/projects");
      if (!projects.some((p) => p.id === id)) id = projects[0]?.id || null;
      if (!id) id = (await api("/api/projects", { name: "Inspection mission" })).project.id;
      if (mine !== token) return;
      location.replace(`#/p/${id}/${S.route.stage || "robot"}`);
      return;
    }
    if (!S.view || S.view.project.id !== S.route.project) {
      resetSimulation();
      await loadProject(S.route.project, { quiet: true });  // rendered once, below
    }
    if (mine !== token) return;  // a later navigation won
    renderStage({ focusMain: !firstRender });
    firstRender = false;
  } catch (err) {
    if (mine !== token) return;
    renderShell();
    main.innerHTML = String(html`<section class="page"><h1>Something went wrong</h1>${errorBox(err)}
      <p><a class="btn" href="#/projects">Open the project list</a></p></section>`);
  }
}

onChange((kind) => { if (kind === "project") renderStage(); });
window.addEventListener("he:render", () => renderStage());
window.addEventListener("hashchange", route);
$("#project-btn").addEventListener("click", () => projectMenu());
$("#prev-btn").addEventListener("click", () => previousResults());
$("#new-btn")?.addEventListener("click", () => newProjectDialog());
bindRobot(main); bindEquipment(main); bindMission(main); bindSimulation(main); bindResults(main);
route();
