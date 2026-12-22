"""Simulation readiness and the offline energy analysis.

Readiness lists blocking errors (each with the stage that fixes it) and things that need the
user. It combines the robot resolution, the scenario/robot fit, the native launcher's own
offline job check and the scientific pre-flight (:func:`holoenergy.preflight.preflight`,
presentation categories only). Interpretation limits and technical background are not shown
in the application: they go into each run's technical notes (:mod:`.technical_notes`), so
``limits`` and ``technical`` stay empty here.
"""

from __future__ import annotations

from . import missions, robots, runs, scenarios
from .errors import CONFIG_ERRORS, config_failure, error, plain
from .wording import NO_VEHICLE, NO_VEHICLE_FIX, plain_issue


def _block(summary, fix, technical, stage, anchor=None):
    return {
        "summary": summary,
        "fix": fix,
        "technical": technical,
        "target": {"stage": stage, "anchor": anchor},
    }


def _communications(project):
    """``(blocking, port)``: invalid communication settings, and the DESERT port the run needs
    (``None`` when nothing is sent). The engine itself is probed live by
    :func:`engine_blocking`, never cached with the rest of the readiness."""
    from .errors import ApiError
    from .simulation import communications_job

    mode = "manual" if project["mission"].get("mode") == "pilot" else "auto"
    try:
        block = communications_job(project, mode)
    except ApiError as exc:
        p = exc.payload
        issue = _block(
            p["summary"], p.get("fix") or "", p["technical"], "mission", "communications"
        )
        return [issue], None
    if block is None or not block["active_phases"]:
        return [], None  # nothing is sent: DESERT is not contacted (see _comms_attention)
    return [], block["port"]


def engine_blocking(port):
    """Blocking issue when no DESERT engine answers on ``port`` (checked at every request)."""
    from .simulation import desert_engine

    engine = desert_engine(port)
    if engine["ok"]:
        return []
    return [
        _block(
            f"No DESERT engine is running on port {port}.",
            "Start HoloEnergy's DESERT engine (see the Quick start) and reload the page, or turn "
            "communication activity off in Mission → Communications.",
            engine["detail"],
            "mission",
            "communications",
        )
    ]


def readiness(project, manager):
    from ...preflight import preflight

    view = robots.robot_view(project["robot"])
    blocking = [
        dict(e, target={"stage": "robot", "anchor": "robot-errors"}) for e in view["errors"]
    ]
    mission = project["mission"]
    for note in scenarios.compatibility(
        mission.get("scenario"), view, project["robot"]["document"]
    ):
        if note["severity"] == "error":
            robot_side = note.get("stage") == "robot"
            blocking.append(
                _block(
                    NO_VEHICLE if robot_side else note["message"],
                    NO_VEHICLE_FIX if robot_side else "Open Mission > HoloOcean scenario.",
                    note["message"],
                    "robot" if robot_side else "mission",
                    None if robot_side else "scenario",
                )
            )
    if not manager.available:
        blocking.append(
            _block(
                "The HoloOcean runner is not installed in this build.",
                "Offline energy analysis stays available below.",
                "holoenergy.native.launcher not importable",
                "simulation",
                "offline",
            )
        )
    elif not blocking:
        refusal = manager.validate(project)
        if refusal:
            blocking.append(
                _block(
                    "The HoloOcean runner refuses this configuration.",
                    "Check the scenario's agent and the mission phases.",
                    refusal,
                    "mission",
                    "phases",
                )
            )
    comms_blocking, desert_port = _communications(project)
    blocking.extend(comms_blocking)
    try:
        comms = (mission.get("communications") or {}).get("enabled")
        check = preflight(
            project["robot"]["document"], mode="holoocean+desert" if comms else "holoocean"
        )
    except CONFIG_ERRORS as exc:
        raise config_failure(exc) from exc
    for item in check["errors"]:
        blocking.append({**item, "target": {"stage": item.get("stage", "robot"), "anchor": None}})
    attention = [
        plain_issue(issue) for issue in check["issues"] if issue.get("category") == "action"
    ]
    from .presets import preset_outdated

    comms = mission.get("communications") or {}
    if comms.get("enabled") and mission.get("mode") != "pilot" and not comms.get("active_phases"):
        attention.append(
            {
                "message": "Messages are turned on but no phase sends them (phases renamed or "
                "none chosen): the modem keeps its own states and DESERT is not used. Choose "
                "the phases in Mission → Communications.",
                "stage": "mission",
            }
        )
    if preset_outdated(project):
        attention.append(
            {
                "message": "The ready scenario of this mission was updated after you set it "
                "up: open Mission and use the updated scenario (new start or route).",
                "stage": "mission",
            }
        )
    return plain(
        {
            "ready": not blocking,
            "desert_port": desert_port,
            "blocking": blocking,
            "attention": attention,
            "limits": [],
            "technical": [],
            "scope": None,
            "session": manager.status(),
        }
    )


def start_offline(project, runs_dir, label=None):
    """Advanced offline analysis: prescribed propulsion, no HoloOcean dynamics."""
    view = robots.robot_view(project["robot"])
    if view["errors"]:
        raise error(422, **view["errors"][0])
    mission = missions.offline_mission(
        project["mission"], view["action_mode"], len(view["actuators"])
    )
    body = {
        "robot": project["robot"]["document"],
        "mission": mission.to_mapping(),
        "label": label or f"{project['mission']['name']}-offline",
        "project_id": project["id"],
        "project_revision": int(project.get("revision") or 0),
        "plan": missions.native_plan(project["mission"]),
    }
    return runs.start_prepared(runs.prepare_run(body), runs_dir)
