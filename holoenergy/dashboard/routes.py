"""URL routing of the local web application (GET and POST tables).

Each route maps to a function of :mod:`.api`; the handler in :mod:`.server` performs the
transport checks (loopback host, same origin, JSON content type, size limit) before calling it.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from pathlib import Path

from . import api
from .api import (
    assessment,
    comparison,
    missions,
    presets,
    project_ops,
    projects,
    readiness,
    robots,
    runs,
    scenarios,
    yaml_io,
)
from .api.errors import error
from .store import compare_reports

ENGINE_PROBE_TTL_S = 5.0  # a DESERT engine probe is reused this long

PROJECT = re.compile(r"^/api/projects/(p-[0-9a-f]{12})(?:/([a-z-]+))?$")
RUN = re.compile(r"^/api/(result|runs)/([^/]+)$")
RUN_NOTES = re.compile(r"^/api/notes/([^/]+)$")
RUN_DELETE = re.compile(r"^/api/runs/([^/]+)/delete$")
ACTIVE_SESSION = ("starting", "running", "stopping")


class App:
    """State shared by the routes: folders, project store, simulation manager, caches."""

    def __init__(
        self, runs_dir, workspace, store, manager, holoocean_package=None, reports_dir=None
    ):
        self.runs_dir = Path(runs_dir)
        self.workspace = Path(workspace)
        self.projects = projects.ProjectStore(self.workspace / "projects")
        self.store = store
        self.manager = manager
        self.holoocean_package = holoocean_package
        self.reports_dir = reports_dir
        self._reference = None
        self._readiness = {}
        self._readiness_lock = threading.Lock()
        self._engine_probe = {}  # DESERT port -> (monotonic time, blocking issues)

    # -------------------------------------------------------------- helpers
    def reference(self):
        if self._reference is None:
            data = project_ops.reference_data()
            data["worlds"] = scenarios.installed_worlds(self.holoocean_package)
            data["native_available"] = self.manager.available
            data["telemetry_port"] = self.manager.telemetry_port
            data["scenario_presets"] = presets.catalogue()
            self._reference = data
        return self._reference

    def family(self, project):
        """Ids of the project, the project it was duplicated from and its other variants."""
        listing = self.projects.list()
        parent = {p["id"]: p.get("variant_of") for p in listing}

        def root(pid, seen=()):
            up = parent.get(pid)
            return pid if not up or up in seen or up not in parent else root(up, (*seen, pid))

        mine = root(project["id"])
        return {pid for pid in parent if root(pid) == mine} | {project["id"]}

    def project_runs(self, project, family=False):
        ids = self.family(project) if family else {project["id"]}
        return runs.list_runs(self.runs_dir, ids)["runs"]

    def view(self, project_id):
        project = self.projects.get(project_id)
        return project_ops.project_view(project, self.project_runs(project))

    def readiness(self, project_id):
        """Readiness depends only on the robot, the mission and the runner: cached by their
        content (a visit or an op elsewhere does not rebuild the models); the session status
        is always fresh."""
        project = self.projects.get(project_id)
        mission = project["mission"]
        phases = [
            {k: v for k, v in p.items() if k != "offline"} for p in mission.get("phases") or []
        ]  # the prescribed offline propulsion does not enter any readiness check
        key = hashlib.sha256(
            json.dumps(
                [project["robot"], {**mission, "phases": phases}, self.manager.available],
                sort_keys=True,
                default=str,
            ).encode()
        ).hexdigest()
        with self._readiness_lock:
            cached = self._readiness.get(key)
        if cached is None:
            cached = readiness.readiness(project, self.manager)
            with self._readiness_lock:
                if len(self._readiness) >= 32:
                    self._readiness.pop(next(iter(self._readiness)))
                self._readiness[key] = cached
        out = {**cached, "session": self.manager.status(), "cached": key[:12]}
        if cached.get("desert_port"):
            # The DESERT engine can be started or stopped without any project change: it is
            # probed at each request (remembered for a few seconds), never cached with the rest.
            port, now = cached["desert_port"], time.monotonic()
            with self._readiness_lock:
                probe = self._engine_probe.get(port)
            if probe is None or now - probe[0] > ENGINE_PROBE_TTL_S:
                probe = (now, readiness.engine_blocking(port))
                with self._readiness_lock:
                    self._engine_probe[port] = probe
            if probe[1]:
                out = {**out, "ready": False, "blocking": [*cached["blocking"], *probe[1]]}
        return out

    def op(self, project_id, body):
        with self.projects.lock_for(project_id):
            project = self.projects.get(project_id)
            expected = body.get("revision")
            if expected is not None and expected != project.get("revision", 0):
                raise error(
                    409,
                    "This project was changed elsewhere (another tab or window).",
                    "Reload the page to see the current version, then repeat the change.",
                    f"revision {expected} != {project.get('revision', 0)}",
                )
            changed = project_ops.apply(project, body.get("op"), body.get("args") or {})
            saved = self.projects.save(
                changed, bump=body.get("op") not in project_ops.KEEP_REVISION
            )
        return project_ops.project_view(saved, self.project_runs(saved))

    def apply_preset(self, project_id, body):
        """Replace the project's world, start pose and phases with a ready scenario."""
        with self.projects.lock_for(project_id):
            project = self.projects.get(project_id)
            mission = presets.preset_mission(project, body.get("preset"))
            saved = self.projects.save(
                {**project, "mission": projects.refit_mission(project, mission)}
            )
        return project_ops.project_view(saved, self.project_runs(saved))

    def create(self, body):
        project = self.projects.create(
            body.get("name"), body.get("robot") or projects.DEFAULT_ROBOT
        )
        return self.view(project["id"])

    def import_any(self, body):
        """Project JSON, robot YAML (new project) or an energy-only mission YAML (into a project)."""
        data = yaml_io.load_text(body.get("text"))
        if isinstance(data.get("robot"), dict) and "mission" in data:
            return self.view(self.projects.import_project(data)["id"])
        if "phases" in data and "battery" not in data:
            target = body.get("into")
            if not target:
                raise error(
                    422, "A mission file is imported into an open project.", "Open a project first."
                )
            project = self.projects.get(target)
            mission = legacy_mission(data, project)
            saved = self.projects.save(
                {**project, "mission": projects.refit_mission(project, mission)}
            )
            return self.view(saved["id"])
        api.errors.check_robot_shape(data)
        project = projects.new_project(body.get("name") or "Imported robot")
        project["robot"] = {
            "kind": "custom",
            "key": None,
            "derived_from": None,
            "dynamics": None,
            "document": data,
        }
        project["mission"] = projects.refit_mission(project, project["mission"])
        return self.view(self.projects.save(project)["id"])

    def export(self, project_id, body):
        project = self.projects.get(project_id)
        kind = body.get("kind", "project")
        if kind == "project":
            return {"name": f"{project['name']}.holoenergy.json", "text": None, "json": project}
        if kind == "robot":
            return {"name": "robot.yaml", "text": yaml_io.dump(project["robot"]["document"])}
        if kind == "mission":
            view = robots.robot_view(project["robot"])
            mission = missions.offline_mission(
                project["mission"], view["action_mode"], len(view["actuators"])
            )
            return {"name": "mission.yaml", "text": yaml_io.dump(mission.to_mapping())}
        if kind == "scenario":
            return {
                "name": "scenario.json",
                "text": None,
                "json": scenarios.export_scenario(project["mission"].get("scenario")),
            }
        raise error(400, "Unknown export.", None, repr(kind))

    def frame(self):
        """Latest live-view image of the running session (see ``SimulationManager.frame``)."""
        return self.manager.frame()

    def delete_run(self, name):
        """Remove a saved run from the workspace's runs folder (not one being simulated)."""
        status = self.manager.status()
        active = status.get("run_id") if status.get("state") in ACTIVE_SESSION else None
        return runs.delete_run(self.runs_dir, self.workspace, name, active)

    def compare(self, body):
        """Two saved runs; with ``project`` the project's assessment settings (requirement,
        reserve, evidence policy) apply, else the policy given in the body."""
        a = runs.load_run(self.runs_dir, str(body.get("a", "")))
        b = runs.load_run(self.runs_dir, str(body.get("b", "")))
        settings = None
        if body.get("project"):
            settings = assessment.settings_of(self.projects.get(str(body["project"])))
        policy = settings or body
        return comparison.compare_runs(
            a,
            b,
            min_grade=policy.get("min_grade") or None,
            dynamics_policy=policy.get("dynamics_policy") or "conditional",
            settings=settings,
        )

    def assess(self, project_id, body):
        """Energy assessment of one saved run under the project's settings."""
        project = self.projects.get(project_id)
        report = runs.load_run(self.runs_dir, str(body.get("file", "")))
        return assessment.assess(report, assessment.settings_of(project))

    # -------------------------------------------------------------- tables
    def get(self, path):
        """``(function, args)`` for a GET path, or ``None``."""
        fixed = {
            "/api/state": (self.store.snapshot,),
            "/api/reports": (compare_reports, self.reports_dir),
            "/api/catalog": (api.catalog,),
            "/api/templates": (api.templates,),
            "/api/runs": (api.list_runs, self.runs_dir),
            "/api/reference": (self.reference,),
            "/api/projects": (lambda: {"projects": self.projects.list()},),
            "/api/sim/status": (self.manager.status,),
        }
        if path in fixed:
            return fixed[path]
        if path.startswith("/api/catalog/") and path.count("/") == 4:
            _, _, _, kind, key = path.split("/")
            return (api.catalog_item, kind, key)
        found = RUN_NOTES.match(path)
        if found:
            return (runs.run_notes, self.runs_dir, found.group(1))
        found = RUN.match(path)
        if found:
            func = api.result if found.group(1) == "result" else api.load_run
            return (func, self.runs_dir, found.group(2))
        if path.startswith("/api/job/") and path.count("/") == 3:
            return (api.job_status, path.rsplit("/", 1)[1])
        found = PROJECT.match(path)
        if found:
            pid, action = found.groups()
            if action is None:
                return (self.view, pid)
            if action == "runs":
                return (lambda: {"runs": self.project_runs(self.projects.get(pid), family=True)},)
        return None

    def post(self, path):
        fixed = {
            "/api/robot/summary": (api.robot_summary,),
            "/api/preflight": (api.preflight_check,),
            "/api/export": (api.to_yaml,),
            "/api/import": (api.import_document,),
            "/api/run": (api.run_energy_only, self.runs_dir),
            "/api/run/start": (api.start_run, self.runs_dir),
            "/api/compare": (api.compare, self.runs_dir),
            "/api/component/custom": (api.custom_component,),
            "/api/projects": (self.create,),
            "/api/projects/import": (self.import_any,),
            "/api/compare/runs": (self.compare,),
            "/api/sim/command": (self.manager.command,),
            "/api/sim/stop": (lambda body: self.manager.stop(),),
        }
        if path in fixed:
            return fixed[path]
        found = RUN_DELETE.match(path)
        if found:
            return (lambda body: self.delete_run(found.group(1)),)
        if path.startswith("/api/job/") and path.endswith("/cancel") and path.count("/") == 4:
            return (lambda body: runs.cancel_job(path.split("/")[3]),)
        found = PROJECT.match(path)
        if not found or found.group(2) is None:
            return None
        pid, action = found.groups()
        table = {
            "op": lambda body: self.op(pid, body),
            "assess": lambda body: self.assess(pid, body),
            "duplicate": lambda body: self.view(
                self.projects.duplicate(pid, body.get("name"))["id"]
            ),
            "delete": lambda body: self.projects.delete(pid),
            "readiness": lambda body: self.readiness(pid),
            # Not offered by the application any more; kept for scripts and the tests that
            # create runs without HoloOcean (Results and comparison).
            "offline": lambda body: readiness.start_offline(
                self.projects.get(pid), self.runs_dir, body.get("label")
            ),
            "simulate": lambda body: self.manager.start(
                self.projects.get(pid),
                body.get("mode"),
                body.get("label"),
                body.get("viewport", True),
            ),
            "preset": lambda body: self.apply_preset(pid, body),
            "export": lambda body: self.export(pid, body),
        }
        return (table[action],) if action in table else None


def legacy_mission(data, project):
    """An energy-only mission file as objective phases (objective 'hold', time transitions;
    its prescribed propulsion kept for the offline analysis)."""
    from ..mission import Mission

    try:
        mission = Mission.from_mapping(data)
    except api.errors.CONFIG_ERRORS as exc:
        raise api.errors.config_failure(exc) from exc
    phases = []
    for phase in mission.phases:
        phases.append(
            {
                "name": phase.name,
                "objective": {"type": "hold"},
                "transition": {"type": "time", "duration_s": phase.duration_s},
                "equipment": dict(phase.component_states),
                "offline": dict(phase.propulsion) if phase.propulsion else None,
            }
        )
    return {**project["mission"], "name": mission.name, "phases": phases}
