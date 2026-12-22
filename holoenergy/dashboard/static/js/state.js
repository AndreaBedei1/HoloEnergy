/* Application state: reference lists, the open project's view model and the route.
   Every change is an operation sent to the Python API, which validates it, saves the project
   (autosave) and answers with the new view model. */
import { api, toast } from "./core.js";

export const STAGES = [
  ["robot", "Robot"], ["equipment", "Equipment"], ["mission", "Mission"], ["simulation", "Simulation"], ["results", "Results"],
];

export const S = {
  ref: null,          // GET /api/reference (robots, models, catalogue, objectives, worlds)
  view: null,         // GET /api/projects/<id> (project + view model)
  route: { project: null, stage: null, extra: null },
  saving: 0,
  listeners: new Set(),
  ui: {},             // per-stage transient UI state (filters, open panels)
};

export function onChange(fn) { S.listeners.add(fn); }
function emit(kind) { for (const fn of S.listeners) fn(kind); }

export function parseHash() {
  const h = location.hash.replace(/^#\/?/, "");
  const m = h.match(/^p\/(p-[0-9a-f]{12})\/([a-z]+)(?:\/(.*))?$/);
  if (m && STAGES.some(([k]) => k === m[2])) return { project: m[1], stage: m[2], extra: m[3] || null };
  if (h === "projects") return { project: null, stage: "projects", extra: null };
  if (h === "") return { project: null, stage: null, extra: null };
  return { project: null, stage: "missing", extra: h };  // an unknown address: "Page not found"
}
export const href = (stage, extra = null, project = S.route.project) => `#/p/${project}/${stage}${extra ? `/${extra}` : ""}`;
export function go(stage, extra = null) { location.hash = href(stage, extra); }

export async function loadReference() {
  if (!S.ref) S.ref = await api("/api/reference");
  return S.ref;
}

export async function loadProject(id, { quiet = false } = {}) {
  S.view = await api(`/api/projects/${id}`);
  try { localStorage.setItem("he.project", id); } catch (e) { /* storage optional */ }
  if (!quiet) emit("project");
  return S.view;
}

function setSaving(delta) {
  S.saving += delta;
  const el = document.getElementById("save-state");
  if (el) el.textContent = S.saving > 0 ? "Saving…" : "Saved";
}

/* Apply one operation; resolves with the new view or rejects with the API error. */
export async function op(name, args = {}) {
  const id = S.view?.project?.id;
  if (!id) throw new Error("No project is open.");
  setSaving(1);
  try {
    S.view = await api(`/api/projects/${id}/op`, { op: name, args });
    emit("project");
    return S.view;
  } finally { setSaving(-1); }
}

/* Wrapper for UI handlers: errors become a toast or are shown in the given box. */
export async function attempt(fn, onError) {
  try { return await fn(); } catch (err) {
    if (onError) onError(err); else toast(err.payload?.summary || err.message);
    return null;
  }
}
