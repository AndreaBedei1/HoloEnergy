/* Project bar and stage rail; project dialogs (new, open, rename, duplicate, delete, import,
   export). The rail shows each stage's status as the API computes it. */
import { $, api, confirmDialog, download, errorBox, html, icon, num, openDialog, readFile, toast } from "./core.js";
import { S, STAGES, href } from "./state.js";

const STATUS_WORD = { done: "done", attention: "needs attention", error: "error", todo: "to do" };

export function renderShell() {
  const v = S.view;
  const name = $("#project-name");
  const rail = $("#rail");
  if (!v) {
    if ($("#prev-btn")) $("#prev-btn").hidden = true;
    name.textContent = "No project";
    rail.innerHTML = "";
    return;
  }
  name.textContent = v.project.name;
  const prev = $("#prev-btn");
  if (prev) { prev.hidden = false; $("#prev-count").textContent = String((v.runs || []).length); }
  const current = S.route.stage;
  rail.innerHTML = String(html`<ol class="stages">${STAGES.map(([key, label], i) => {
    const st = v.stages[key] || { status: "todo", text: "" };
    return html`<li class="stage st-${st.status}">
      <a href="${href(key)}" ${current === key ? html`aria-current="step"` : ""} data-focus="rail-${key}">
        <span class="stage-num" aria-hidden="true">${st.status === "done" ? icon("check", "ico tiny") : i + 1}</span>
        <span class="stage-name">${label}</span>
        <span class="stage-text">${st.text}</span>
        <span class="sr-only">(${STATUS_WORD[st.status] || st.status})</span>
      </a></li>`;
  })}</ol>
  `);
}

async function openProject(id, stage = "robot") {
  location.hash = `#/p/${id}/${stage}`;
}

export function projectMenu() {
  const v = S.view;
  const { dialog, close } = openDialog(html`<div class="dlg" role="document">
    <header class="dlg-head"><h2>Project</h2><button type="button" class="btn icon-only" data-close aria-label="Close">${icon("x")}</button></header>
    ${v ? html`<p class="muted">Open: <strong>${v.project.name}</strong>${v.project.variant_of ? " (variant)" : ""}</p>
    <div class="menu-grid">
      <button type="button" class="btn" data-m="rename">Rename</button>
      <button type="button" class="btn" data-m="duplicate">Duplicate as variant</button>
      <button type="button" class="btn" data-m="export">Export project</button>
      <button type="button" class="btn" data-m="export-robot">Export robot YAML</button>
      <button type="button" class="btn" data-m="export-mission">Export mission YAML</button>
      <button type="button" class="btn danger" data-m="delete">Delete project</button>
    </div>` : ""}
    <h3>Open another project</h3><div id="project-list" class="project-list"><p class="muted">Loading…</p></div>
    <div class="menu-grid">
      <button type="button" class="btn primary" data-m="new">New project</button>
      <label class="btn file-btn"><input type="file" id="project-import" accept=".json,.yaml,.yml" class="sr-only"> Import file</label>
    </div>
    <p class="hint">Import accepts a project export (.json), a robot YAML (new project) or a mission YAML (into the open project).</p>
    <div data-dialog-error></div></div>`, { label: "Project" });
  const out = dialog.querySelector("[data-dialog-error]");
  const fail = (err) => { out.innerHTML = String(errorBox(err)); };
  api("/api/projects").then(({ projects }) => {
    const list = dialog.querySelector("#project-list");
    if (!list) return;
    list.innerHTML = projects.length ? String(html`<ul>${projects.map((p) => html`<li>
      <button type="button" class="link" data-open="${p.id}" ${v && p.id === v.project.id ? html`aria-current="true"` : ""}>${p.name}</button>
      <span class="muted small">${p.robot || ""}${p.variant_of ? ", variant" : ""}, ${when(p.modified)}</span></li>`)}</ul>`) : `<p class="muted">No saved projects.</p>`;
  }).catch(fail);
  dialog.addEventListener("click", async (e) => {
    const open = e.target.closest("[data-open]");
    if (open) { close(); openProject(open.dataset.open, S.route.stage || "robot"); return; }
    const m = e.target.closest("[data-m]")?.dataset.m;
    if (!m) return;
    try {
      if (m === "new") { close(); newProjectDialog(); }
      if (m === "rename") { close(); renameDialog(); }
      if (m === "duplicate") {
        const view = await api(`/api/projects/${v.project.id}/duplicate`, {});
        close(); toast(`Created variant “${view.project.name}”`); openProject(view.project.id, S.route.stage);
      }
      if (m === "delete") {
        close();
        if (await confirmDialog("Delete project", `Delete “${v.project.name}”? Its saved runs stay in the runs folder.`, "Delete")) {
          await api(`/api/projects/${v.project.id}/delete`, {});
          try { localStorage.removeItem("he.project"); } catch (err) { /* optional */ }
          S.view = null; location.hash = "#/projects";
        }
      }
      if (m.startsWith("export")) {
        const kind = m === "export" ? "project" : m.replace("export-", "");
        const res = await api(`/api/projects/${v.project.id}/export`, { kind });
        if (res.json) download(res.name, JSON.stringify(res.json, null, 1), "application/json");
        else download(res.name, res.text);
      }
    } catch (err) { fail(err); }
  });
  dialog.querySelector("#project-import").addEventListener("change", async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    try {
      const text = await readFile(file);
      const view = await api("/api/projects/import", { text, into: v?.project.id, name: file.name.replace(/\.[a-z]+$/i, "") });
      close(); toast(`Imported ${file.name}`);
      if (v && view.project.id === v.project.id) { S.view = view; window.dispatchEvent(new HashChangeEvent("hashchange")); } else openProject(view.project.id);
    } catch (err) { fail(err); }
  });
}

/* "2026-12-01T13:48:51" -> "2026-12-01 13:48" (ISO date, local time as saved). */
const when = (iso) => (iso ? String(iso).replace("T", " ").slice(0, 16) : "");

/* The first free "Inspection mission", "Inspection mission 2", ... among the saved projects. */
function freeName(base, projects) {
  const taken = new Set(projects.map((p) => p.name));
  let name = base;
  for (let k = 2; taken.has(name); k += 1) name = `${base} ${k}`;
  return name;
}

export function newProjectDialog() {
  const robots = S.ref?.robots || [];
  openDialog(html`<form class="dlg">
    <header class="dlg-head"><h2>New project</h2><button type="button" class="btn icon-only" data-close aria-label="Close">${icon("x")}</button></header>
    <div class="field"><label for="np-name">Project name</label><input id="np-name" name="name" required maxlength="80" value="Inspection mission" autofocus></div>
    <div class="field"><label for="np-robot">Robot</label><select id="np-robot" name="robot">
      ${robots.map((r) => html`<option value="${r.key}" ${r.key === "bluerov2-heavy" ? "selected" : ""}>${r.name}</option>`)}</select></div>
    <div data-dialog-error></div>
    <div class="dlg-actions"><button type="button" class="btn" data-close>Cancel</button><button type="submit" class="btn primary">Create</button></div></form>`,
  { label: "New project", onSubmit: async (fd) => {
    const view = await api("/api/projects", { name: fd.get("name"), robot: fd.get("robot") });
    openProject(view.project.id);
  } });
  api("/api/projects").then(({ projects }) => {
    const input = $("#np-name");
    if (input && input.value === input.defaultValue) input.value = freeName(input.defaultValue, projects);
  }).catch(() => { /* the default name stays; the server accepts duplicates */ });
}

function renameDialog() {
  openDialog(html`<form class="dlg">
    <header class="dlg-head"><h2>Rename project</h2><button type="button" class="btn icon-only" data-close aria-label="Close">${icon("x")}</button></header>
    <div class="field"><label for="rn-name">Project name</label><input id="rn-name" name="name" required maxlength="80" value="${S.view.project.name}" autofocus></div>
    <div data-dialog-error></div>
    <div class="dlg-actions"><button type="button" class="btn" data-close>Cancel</button><button type="submit" class="btn primary">Rename</button></div></form>`,
  { label: "Rename project", onSubmit: async (fd) => {
    const { op } = await import("./state.js");
    await op("project.rename", { name: fd.get("name") });
  } });
}

export function renderProjectsPage(main) {
  main.innerHTML = String(html`<section class="page narrow"><h1>Projects</h1>
    <p class="lede">A project holds a robot, its equipment, a mission and its runs.</p>
    <div id="projects-page" class="panel"><p class="muted">Loading…</p></div>
    <div class="actions"><button type="button" class="btn primary" id="pp-new">New project</button></div></section>`);
  $("#pp-new").addEventListener("click", newProjectDialog);
  api("/api/projects").then(({ projects }) => {
    $("#projects-page").innerHTML = projects.length ? String(html`<ul class="project-list">${projects.map((p) => html`<li><a href="#/p/${p.id}/robot">${p.name}</a> <span class="muted small">${p.robot || ""}, ${when(p.modified)}</span></li>`)}</ul>`)
      : `<p class="empty">No projects yet. Create one to start with a predefined robot and a default inspection mission.</p>`;
  }).catch((err) => { $("#projects-page").innerHTML = String(errorBox(err)); });
}

/* Date and time of a run from its id (YYYYMMDD-HHMMSS-...), as YYYY-MM-DD HH:MM. */
export function runWhen(run) {
  const m = /^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})/.exec(run.run_id || run.file || "");
  return m ? `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}` : "";
}

/* "Previous results": every saved run of this project, newest first; one is opened at a time
   on the Results page. Runs of the current configuration are marked. */
export function previousResults() {
  const v = S.view;
  if (!v) return;
  const current = new Set(v.current_runs || []);
  const runs = [...(v.runs || [])].reverse();
  openDialog(html`<div class="dlg" role="document">
    <header class="dlg-head"><h2>Previous results</h2><button type="button" class="btn icon-only" data-close aria-label="Close">${icon("x")}</button></header>
    ${runs.length ? html`<ul class="run-list">${runs.map((r) => html`<li><a class="run-item" href="${href("results", r.file)}" data-close>
        <span class="run-title">${r.label || r.run_id}</span>
        <span class="run-facts muted small">${runWhen(r)}, ${num(r.terminal_energy_Wh)} Wh${r.completed === false ? ", stopped before the end" : ""}</span>
        ${current.has(r.file) ? html`<span class="tag">current configuration</span>` : ""}</a></li>`)}</ul>`
      : html`<p class="empty">No simulation of this project yet. Results appear here after each run.</p>`}
  </div>`, { label: "Previous results" });
}
