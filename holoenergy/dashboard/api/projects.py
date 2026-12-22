"""Projects: robot + equipment + mission + simulation settings + their runs.

A project is one JSON file ``<workspace>/projects/<id>.json``. The browser never edits a
project directly: it sends an operation (``POST /api/projects/<id>/op``); the operation is
applied here by the Python modules, validated, saved (autosave) and answered with the
project and its view model. Runs are saved in the runs folder and carry ``project_id``.
"""

from __future__ import annotations

import copy
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from . import robots
from .errors import error, plain, require_text
from .missions import clean_mission, default_mission

PROJECT_ID = re.compile(r"^p-[0-9a-f]{12}$")
MAX_PROJECTS = 500
DEFAULT_ROBOT = "bluerov2-heavy"


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def new_project(name="Inspection mission", robot_key=DEFAULT_ROBOT):
    robot = (
        robots.new_robot("custom")
        if robot_key == "custom"
        else robots.new_robot("predefined", robot_key)
    )
    project = {
        "schema_version": 1,
        "id": f"p-{secrets.token_hex(6)}",
        "name": require_text(name, "Project name", max_length=80),
        "created": _now(),
        "modified": _now(),
        "variant_of": None,
        "robot": robot,
        "mission": default_mission(),
        "simulation": {"manual": {"dead_zone": 0.1}},
    }
    return with_inspection_states(project)


def with_inspection_states(project):
    """Inspection phase: cameras and lights ACTIVE; return phase: lights OFF (as the native
    default mission does). Only states the profiles define are used."""
    states = equipment_states(project)
    on = {
        n: "ACTIVE"
        for n, s in states.items()
        if ("camera" in n or n.startswith("light")) and "ACTIVE" in s
    }
    off = {n: "OFF" for n, s in states.items() if n.startswith("light") and "OFF" in s}
    mission = copy.deepcopy(project["mission"])
    for phase in mission["phases"]:
        if phase["name"] == "inspection":
            phase["equipment"] = {**on, **phase.get("equipment", {})}
        if phase["name"] == "return":
            phase["equipment"] = {**off, **phase.get("equipment", {})}
    return {**project, "mission": mission}


class ProjectStore:
    """JSON files in one folder; writes are atomic (temporary file, then replace)."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.lock = threading.RLock()
        self._locks = {}

    def lock_for(self, project_id):
        """One lock per project: read-modify-write and delete never interleave."""
        with self.lock:
            return self._locks.setdefault(project_id, threading.RLock())

    def _path(self, project_id):
        if not isinstance(project_id, str) or not PROJECT_ID.match(project_id):
            raise error(
                404, "This project does not exist.", "Open another project.", repr(project_id)[:40]
            )
        return self.folder / f"{project_id}.json"

    def list(self):
        if not self.folder.is_dir():
            return []
        out = []
        for path in sorted(self.folder.glob("p-*.json"))[:MAX_PROJECTS]:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, RecursionError):
                out.append({"id": path.stem, "name": path.name, "invalid": True})
                continue
            if not isinstance(data, dict) or not PROJECT_ID.match(str(data.get("id", ""))):
                continue
            robot = data.get("robot") if isinstance(data.get("robot"), dict) else {}
            key = robot.get("key") or robot.get("derived_from") or "custom"
            out.append(
                {
                    "id": data["id"],
                    "name": str(data.get("name") or "")[:80],
                    "modified": str(data.get("modified") or ""),
                    "variant_of": data.get("variant_of")
                    if isinstance(data.get("variant_of"), str)
                    else None,
                    "robot": robots.short_name(key) if isinstance(key, str) else None,
                    "invalid": validate_project(data) is not None,
                }
            )
        return sorted(out, key=lambda p: p.get("modified") or "", reverse=True)

    def get(self, project_id):
        path = self._path(project_id)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise error(
                404, "This project does not exist.", "Open another project.", project_id
            ) from exc
        except (OSError, ValueError) as exc:
            raise error(
                422,
                "The project file cannot be read.",
                "Remove or replace the file.",
                type(exc).__name__,
            ) from exc
        if not isinstance(data, dict) or data.get("id") != project_id:
            raise error(422, "The project file is not a HoloEnergy project.", None, project_id)
        return data

    def save(self, project, bump=True):
        """Atomic write. ``bump`` raises the revision: runs of an earlier revision become
        previous results; a change that alters no run input (the assessment settings) keeps it."""
        revision = int(project.get("revision") or 0) + (1 if bump else 0)
        project = {**project, "modified": _now(), "revision": revision}
        path = self._path(project["id"])
        with self.lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(f".{os.getpid()}.tmp")
            temporary.write_text(
                json.dumps(plain(project), indent=1, allow_nan=False), encoding="utf-8"
            )
            os.replace(temporary, path)
        return project

    def create(self, name=None, robot_key=DEFAULT_ROBOT):
        if robot_key != "custom" and robot_key not in robots.vehicle_keys():
            raise error(404, f"Unknown robot {robot_key!r}.", "Choose one of the robots listed.")
        return self.save(new_project(name or "Inspection mission", robot_key))

    def delete(self, project_id):
        path = self._path(project_id)
        with self.lock_for(project_id), self.lock:
            if not path.is_file():
                raise error(
                    404, "This project does not exist.", "Open another project.", project_id
                )
            path.unlink()
        return {"deleted": project_id}

    def duplicate(self, project_id, name=None):
        source = self.get(project_id)
        copy_ = copy.deepcopy(source)
        copy_.update(
            id=f"p-{secrets.token_hex(6)}",
            name=require_text(
                name or f"{source.get('name')} (variant)", "Project name", max_length=80
            ),
            created=_now(),
            variant_of=source["id"],
        )
        return self.save(copy_)

    def import_project(self, data):
        """A project JSON exported by this application (validated through every module)."""
        if (
            not isinstance(data, dict)
            or data.get("schema_version") != 1
            or not isinstance(data.get("robot"), dict)
        ):
            raise error(
                422,
                "The file is not a HoloEnergy project export.",
                "Export the project again from the application.",
            )
        project = new_project(data.get("name") or "Imported project")
        robot = data["robot"]
        if robot.get("kind") not in ("predefined", "custom") or not isinstance(
            robot.get("document"), dict
        ):
            raise error(422, "The project's robot is not readable.", None)
        project["robot"] = {
            "kind": robot["kind"],
            "key": robot.get("key"),
            "derived_from": robot.get("derived_from"),
            "dynamics": robot.get("dynamics"),
            "document": robot["document"],
        }
        problem = validate_project({**project, "mission": data.get("mission") or {}})
        if problem:
            raise error(422, "The project file is not valid.", problem, problem)
        project["mission"] = refit_mission(project, data.get("mission") or default_mission())
        project["simulation"] = (
            data.get("simulation")
            if isinstance(data.get("simulation"), dict)
            else project["simulation"]
        )
        if data.get("assessment") is not None:
            from .assessment import clean_assessment

            project["assessment"] = clean_assessment(data["assessment"])
        return self.save(project)


def validate_project(data):
    """``None`` if the project's fields have the expected types, else the first problem."""
    from .errors import ApiError, check_robot_shape

    robot = data.get("robot")
    if not isinstance(robot, dict) or robot.get("kind") not in ("predefined", "custom"):
        return "robot.kind must be predefined or custom"
    for key in ("key", "derived_from"):
        if robot.get(key) is not None and not isinstance(robot[key], str):
            return f"robot.{key} must be a text or empty"
    if robot["kind"] == "predefined" and robot.get("key") not in robots.vehicle_keys():
        return "robot.key names no packaged robot"
    if robot.get("derived_from") is not None and robot["derived_from"] not in robots.vehicle_keys():
        return "robot.derived_from names no packaged robot"
    dynamics = robot.get("dynamics")
    if dynamics is not None and not (
        isinstance(dynamics, dict)
        and all(v is None or isinstance(v, str) for v in dynamics.values())
    ):
        return "robot.dynamics must map mode/agent to texts"
    if not isinstance(robot.get("document"), dict):
        return "robot.document must be a mapping"
    try:
        check_robot_shape(robot["document"])
    except ApiError as exc:
        return exc.payload["summary"]
    for key in ("name", "modified"):
        if data.get(key) is not None and not isinstance(data[key], str):
            return f"{key} must be a text"
    if data.get("mission") is not None and not isinstance(data["mission"], dict):
        return "mission must be a mapping"
    return None


def equipment_states(project):
    """``{device: [supported states]}`` of the installed equipment (Python model)."""
    from .equipment_view import installed_view

    config = None
    try:
        config = robots.resolve(project["robot"]["document"])
    except Exception:  # noqa: BLE001 - states from the raw list when the robot does not resolve
        return {}
    return {
        row["name"]: row["supported_states"] for row in installed_view(project["robot"], config)
    }


def modem_names(project):
    """``{installed modem name: medium}`` of the project's robot (DESERT-capable media only:
    a modem whose medium is unknown cannot be simulated in DESERT and is not offered)."""
    from ...native.comms import CommsError, modem_media

    try:
        media = modem_media(project["robot"]["document"])
    except CommsError:
        return {}
    return {name: medium for name, medium in media.items() if medium}


def refit_mission(project, mission):
    """Mission cleaned against the current robot: removed devices dropped, prescribed thrust
    arrays sized to the robot (missing values zero, extra values dropped)."""
    mission = copy.deepcopy(mission)
    try:
        config = robots.resolve(project["robot"]["document"])
        mode = (config.get("actuation") or {}).get("action_mode", "thrusters")
        count = (config.get("propulsion") or {}).get("thruster_count") or 0
    except Exception:  # noqa: BLE001 - keep arrays when the robot does not resolve
        mode, count = None, 0
    for phase in mission.get("phases") or []:
        offline = phase.get("offline") if isinstance(phase, dict) else None
        if not offline or mode is None:
            continue
        key, size = ("wrench_N", 6) if mode == "wrench" else ("thrust_N", count)
        values = next(iter(offline.values())) if isinstance(offline, dict) and offline else []
        if key not in offline:
            values = []
        values = list(values)[:size] + [0.0] * max(0, size - len(values))
        phase["offline"] = {key: values} if any(values) else None
    return clean_mission(mission, equipment_states(project), modem_names(project))
