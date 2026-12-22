"""Operations on a project and the view model the stages render.

``apply(project, op, args)`` returns the changed project (validated by the Python modules);
``project_view(project, runs)`` computes everything the browser shows: robot, installed
equipment, rails, mission summary and stage status.
"""

from __future__ import annotations

import copy

from ...native.comms import MACS
from . import (
    actuator_edits,
    actuators,
    assessment,
    custom_hardware,
    equipment,
    equipment_view,
    rails,
    robot_settings,
    robots,
    scenarios,
)
from .errors import CONFIG_ERRORS, error, plain, require_text
from .missions import environment_labels, mission_summary, objective_catalog
from .presets import preset_outdated
from .projects import equipment_states, modem_names, refit_mission
from .wording import plain_robot_note


def _robot(project, robot):
    out = {**project, "robot": rails.auto_supply(robot)}
    out["mission"] = refit_mission(out, out["mission"])
    return out


def _rename_in_mission(mission, old, new):
    mission = copy.deepcopy(mission)
    for phase in mission.get("phases", []):
        states = phase.get("equipment") or {}
        if old in states:
            phase["equipment"] = {(new if k == old else k): v for k, v in states.items()}
    comms = mission.get("communications") or {}
    if comms.get("modem") == old:
        comms["modem"] = new
    return mission


def _select(project, args):
    key = args.get("key")
    if key == "custom":
        return _robot(project, robots.new_robot("custom"))
    return _robot(project, robots.new_robot("predefined", key))


def _customize(project, _args):
    robot = project["robot"]
    if robot["kind"] == "custom":
        return project
    custom = robots.new_robot("custom", robot["key"])
    document = copy.deepcopy(custom["document"])
    for section in ("components", "rails", "evidence"):
        if section in robot["document"]:
            document[section] = copy.deepcopy(robot["document"][section])
    return _robot(project, actuators.sync_actuation({**custom, "document": document}))


def _rename_robot(project, args):
    robot = project["robot"]
    if robot["kind"] != "custom":
        raise error(409, "A predefined robot keeps its name.", "Customize it to rename the copy.")
    document = copy.deepcopy(robot["document"])
    document["vehicle"] = {
        **(document.get("vehicle") or {}),
        "name": require_text(args.get("name"), "Robot name", max_length=80),
    }
    return _robot(project, {**robot, "document": document})


def _dynamics(project, args):
    robot = project["robot"]
    if robot["kind"] != "custom":
        raise error(409, "A predefined robot keeps its dynamics relation.", "Customize it first.")
    choice = {"mode": args.get("mode"), "agent": args.get("agent")}
    if choice["mode"] not in ("native", "wrench_equivalent", "energy_only"):
        raise error(422, "Unknown dynamics relation.", None, repr(choice["mode"]))
    return _robot(project, actuators.sync_actuation({**robot, "dynamics": choice}))


def _battery(project, args):
    robot = project["robot"]
    if robot["kind"] != "custom":
        raise error(
            409, "A predefined robot keeps its battery.", "Customize it to change the battery."
        )
    if args.get("key"):
        return _robot(project, robots.set_battery_library(robot, args["key"]))
    return _robot(project, robots.set_battery_custom(robot, args.get("fields") or {}))


def _equipment(fn):
    def run(project, args):
        result = fn(project["robot"], args)
        robot = result[0] if isinstance(result, tuple) else result
        return _robot(project, robot)

    return run


def _rename_device(project, args):
    old, new = args.get("name"), args.get("new_name")
    out = _robot(project, equipment.rename_item(project["robot"], old, new))
    out["mission"] = refit_mission(out, _rename_in_mission(project["mission"], old, new))
    return out


def _state(project, args):
    supported = equipment_states(project).get(args.get("name"))
    if supported is None:
        raise error(
            404, f"No installed equipment is called {args.get('name')!r}.", "Reload the page."
        )
    return _robot(
        project,
        equipment.set_initial_state(project["robot"], args["name"], args.get("state"), supported),
    )


def _custom(project, args):
    made = custom_hardware.custom_hardware(project["robot"], args)
    return _robot(project, equipment.install_custom(project["robot"], made))


def _mission(project, args):
    mission = {**project["mission"], **(args.get("mission") or {})}
    return {**project, "mission": refit_mission(project, mission)}


def _scenario(project, args):
    action = args.get("action")
    if action == "create":
        scenario = scenarios.created_scenario(args.get("fields") or {})
    elif action == "import":
        scenario = scenarios.import_scenario(args.get("text"), args.get("agent_name"))
    elif action == "update":
        scenario = scenarios.clean_scenario(
            {**(project["mission"].get("scenario") or {}), **(args.get("fields") or {})}
        )
    elif action == "clear":
        scenario = None
    else:
        raise error(400, "Unknown scenario action.", None, repr(action))
    return {
        **project,
        "mission": refit_mission(project, {**project["mission"], "scenario": scenario}),
    }


def _manual_settings(project, args):
    manual = dict((project.get("simulation") or {}).get("manual") or {})
    value = args.get("dead_zone")
    if value is not None:
        from .errors import require_number

        manual["dead_zone"] = require_number(value, "Dead zone", minimum=0, maximum=0.5)
    mapping = args.get("mapping")
    if isinstance(mapping, dict):
        allowed = {"surge", "sway", "heave", "yaw"}
        clean = {}
        for axis, spec in mapping.items():
            if axis not in allowed or not isinstance(spec, dict):
                continue
            index = int(spec.get("axis", 0))
            if not 0 <= index < 16:
                raise error(422, "Gamepad axis numbers go from 0 to 15.")
            clean[axis] = {"axis": index, "invert": bool(spec.get("invert"))}
        manual["mapping"] = clean
    return {**project, "simulation": {**(project.get("simulation") or {}), "manual": manual}}


OPS = {
    "project.rename": lambda p, a: {
        **p,
        "name": require_text(a.get("name"), "Project name", max_length=80),
    },
    "robot.select": _select,
    "robot.customize": _customize,
    "robot.rename": _rename_robot,
    "robot.dynamics": _dynamics,
    "robot.actuator.add": lambda p, a: _robot(
        p, actuator_edits.add_actuator(p["robot"], a.get("preset", "forward"))
    ),
    "robot.actuator.remove": lambda p, a: _robot(
        p, actuator_edits.remove_actuator(p["robot"], a.get("index"))
    ),
    "robot.actuator.update": lambda p, a: _robot(
        p, actuator_edits.update_actuator(p["robot"], a.get("index"), a.get("fields") or {})
    ),
    "robot.battery": _battery,
    "robot.allocation": lambda p, a: _robot(
        p, robot_settings.set_allocation(p["robot"], a.get("method"))
    ),
    "robot.thermal": lambda p, a: _robot(
        p, robot_settings.set_thermal(p["robot"], a, robots.resolve)
    ),
    "equipment.add": _equipment(lambda r, a: equipment.add_item(r, a.get("kind"), a.get("key"))),
    "equipment.remove": _equipment(lambda r, a: equipment.remove_item(r, a.get("name"))),
    "equipment.rename": _rename_device,
    "equipment.state": _state,
    "equipment.rail": _equipment(
        lambda r, a: equipment.set_rail(r, a.get("name"), a.get("rail") or "")
    ),
    "equipment.rail_compatible": _equipment(
        lambda r, a: rails.create_compatible_rail(r, a.get("name"), a.get("output_V"))
    ),
    "equipment.custom": _custom,
    "rails.add": _equipment(lambda r, a: rails.add_rail(r, a.get("fields") or {})),
    "rails.update": _equipment(
        lambda r, a: rails.update_rail(r, a.get("name"), a.get("fields") or {})
    ),
    "rails.remove": _equipment(lambda r, a: rails.remove_rail(r, a.get("name"))),
    "mission.update": _mission,
    "mission.scenario": _scenario,
    "simulation.manual": _manual_settings,
    "assessment.update": lambda p, a: {
        **p,
        "assessment": assessment.clean_assessment(
            {**assessment.settings_of(p), **assessment.settings_arg(a.get("settings"))}
        ),
    },
}

# Operations that change no input of a run: the runs of the configuration stay current.
KEEP_REVISION = frozenset({"assessment.update"})


def apply(project, op, args):
    handler = OPS.get(op)
    if handler is None:
        raise error(400, "Unknown operation.", None, repr(op)[:60])
    if not isinstance(args, dict):
        raise error(400, "Operation arguments must be an object.")
    try:
        return handler(copy.deepcopy(project), args)
    except (TypeError, ValueError, AttributeError, KeyError, OverflowError, IndexError) as exc:
        raise error(
            422,
            "A value of this change has the wrong type or is out of range.",
            "Reload the page and repeat the change.",
            f"{op}: {type(exc).__name__}",
        ) from exc


# ---------------------------------------------------------------- view model


def _stage(status, text, target=None):
    return {"status": status, "text": text, "target": target}


def project_view(project, runs=()):
    robot = project["robot"]
    view = robots.robot_view(robot)
    try:
        config = robots.resolve(robot["document"])
    except CONFIG_ERRORS:
        config = None
    # Devices without a power value are excluded from the energy model: the app neither
    # shows nor offers them (the technical notes of a run list them).
    installed = [
        r
        for r in (equipment_view.installed_view(robot, config) if config else [])
        if r["status"] == "configured"
    ]
    rail_rows = equipment_view.rail_rows(robot["document"], config)
    mission = project["mission"]
    summary = mission_summary(mission)
    # Only a run of the current configuration completes Simulation and Results; earlier runs
    # stay available under "Previous results".
    revision = int(project.get("revision") or 0)
    current = [r for r in runs if r.get("project_revision") == revision]
    stages = {
        "robot": _stage("error", view["errors"][0]["summary"], "robot")
        if view["errors"]
        else _stage("done", view["name"]),
        "equipment": _stage("done", f"{len(installed)} devices installed", "equipment"),
        "mission": _stage(
            "attention" if not mission.get("scenario") else "done",
            "No HoloOcean scenario yet"
            if not mission.get("scenario")
            else f"{summary['phase_count']} phases",
            "mission",
        ),
        "simulation": _stage(
            "done" if current else "todo",
            "Run done" if current else "Not run yet",
            "simulation",
        ),
        "results": _stage(
            "done" if current else "todo",
            "Results ready" if current else "After the simulation",
            "results",
        ),
    }
    return plain(
        {
            "project": project,
            "robot": view,
            "equipment": {"installed": installed, "rails": rail_rows},
            "mission": {
                "summary": summary,
                "environment_labels": environment_labels(),
                "preset_outdated": preset_outdated(project),
                "modems": [
                    {"name": name, "medium": medium, "macs": list(MACS[medium])}
                    for name, medium in modem_names(project).items()
                ],
                "states": {r["name"]: r["supported_states"] for r in installed},
                "compatibility": [
                    plain_robot_note(n)
                    for n in scenarios.compatibility(
                        mission.get("scenario"), view, robot["document"]
                    )
                ],
            },
            "stages": stages,
            "runs": list(runs),
            "current_runs": [r["file"] for r in current],
            "assessment": assessment.settings_of(project),
        }
    )


def reference_data():
    """Static lists the editors need (models, presets, objectives, worlds, agents)."""
    return plain(
        {
            "robots": robots.robot_cards(),
            "thruster_models": actuator_edits.thruster_models(),
            "presets": actuator_edits.presets(),
            "batteries": robots.battery_options(),
            "objectives": objective_catalog(),
            "agents": scenarios.agent_types(),
            "catalogue": equipment.catalogue(),
        }
    )
