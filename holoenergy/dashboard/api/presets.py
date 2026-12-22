"""Ready scenarios ("presets"): a HoloOcean world, a start pose and a mission, ready to run.

The data files live in ``holoenergy/dashboard/presets/*.json``. Each records where its start
pose and waypoints come from (HoloOcean's own scenario files and world documentation) and
whether a native run has verified them. Applying a preset replaces the project's scenario and
phases; capture equipment (cameras, sonars, lights, modems) is switched off in the first phase
and DESERT communications are disabled, so the run shows propulsion and the base load only.
No sensor is ever added to the HoloOcean scenario.
"""

from __future__ import annotations

import copy
import json
import math
import re
from functools import lru_cache
from itertools import pairwise
from pathlib import Path

from .errors import error

PRESET_DIR = Path(__file__).resolve().parents[1] / "presets"
# Equipment switched off by a preset: capture and signalling payload (cameras, sonars, lights,
# modems). Computing devices (flight controller, companion computer), navigation sensors,
# converters and other auxiliaries keep their own states.
OFF_CATEGORIES = frozenset({"sonar", "cameras", "lighting", "acoustic", "optical", "rf"})
CAPTURE_WORDS = re.compile(r"camera|sonar|echosounder|lights?|lumen|lamp|modem")
# The presets are planned for the BlueROV2 Heavy, the robot the application runs natively: its
# layout is HoloOcean's own BlueROV2 agent (8 thrusters, direct mapping). A robot emulated on
# another supported agent keeps that agent.
PRESET_AGENTS = ("BlueROV2", "HoveringAUV")  # holoenergy.native.scenario.BUILD_AGENTS


@lru_cache(maxsize=1)
def _load_all():
    presets = []
    for path in sorted(PRESET_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        data["file"] = path.name
        presets.append(data)
    presets.sort(key=lambda p: (p.get("order", 99), p["id"]))
    return tuple(presets)


def presets():
    """Every preset as stored (deep copies)."""
    return [copy.deepcopy(p) for p in _load_all()]


def preset(preset_id):
    for item in _load_all():
        if item["id"] == preset_id:
            return copy.deepcopy(item)
    raise error(404, f"Unknown ready scenario {preset_id!r}.", "Choose one of the listed ones.")


def route(item):
    """Planned path points ``[x, y, z]`` from the start (relative moves resolved)."""
    start = list(item["start"]["location"])
    point, points = list(start), [list(start)]
    for phase in item["mission"]["phases"]:
        obj = phase["objective"]
        kind = obj["type"]
        if kind == "waypoint":
            point = [obj["x_m"], obj["y_m"], obj["z_m"]]
        elif kind == "depth":
            depth = obj.get("depth_m", -point[2] + obj.get("depth_change_m", 0.0))
            point = [point[0], point[1], -depth]
        elif kind == "transit":
            angle = math.radians(obj["heading_deg"])
            distance = obj["distance_m"]
            point = [
                point[0] + distance * math.cos(angle),
                point[1] + distance * math.sin(angle),
                point[2],
            ]
        elif kind == "return":
            point = list(start)
        else:
            continue
        points.append([round(v, 6) for v in point])
    return points


def nominal_time_s(item):
    """Path length over the planned speeds plus fixed durations (no acceleration, turns or
    settling: the run takes longer)."""
    start = item["start"]["location"]
    total, here = 0.0, list(start)
    targets = iter(route(item)[1:])
    for phase in item["mission"]["phases"]:
        obj, rule = phase["objective"], phase["transition"]
        if obj["type"] in ("waypoint", "depth", "transit", "return"):
            target = next(targets)
            total += math.dist(here, target) / obj["speed_m_s"]
            here = target
        elif rule["type"] == "time":
            total += rule["duration_s"]
    return total


def _length(points):
    return sum(math.dist(a, b) for a, b in pairwise(points))


def catalogue():
    """What the Mission stage shows: id, title, summary, world, start, route, sources."""
    rows = []
    for item in _load_all():
        points = route(item)
        rows.append(
            {
                "id": item["id"],
                "title": item["title"],
                "summary": item["summary"],
                "world": item["world"],
                "start": item["start"],
                "phase_count": len(item["mission"]["phases"]),
                "route": points,
                "route_m": round(_length(points), 1),
                "nominal_s": round(nominal_time_s(item)),
                "sources": item["sources"],
                "verified": bool(item.get("verified")),
                "verification": item.get("verification"),
            }
        )
    return rows


def _off_states(project):
    """``{device: "OFF"}`` for installed capture and signalling equipment."""
    from .equipment_view import installed_view
    from .robots import resolve

    try:
        config = resolve(project["robot"]["document"])
    except Exception:  # noqa: BLE001 - a robot that does not resolve has no states to set
        return {}
    return {
        row["name"]: "OFF"
        for row in installed_view(project["robot"], config)
        if _capture(row) and "OFF" in row["supported_states"]
    }


def _capture(row):
    """Capture or signalling equipment; a computing device never is (whatever its label)."""
    if row.get("model_category") == "compute":
        return False
    if row.get("modem") or row.get("category") in OFF_CATEGORIES:
        return True
    text = f"{row.get('name')} {row.get('type')} {row.get('label')}".lower().replace("_", " ")
    return bool(CAPTURE_WORDS.search(text))


def preset_mission(project, preset_id):
    """The project's mission with the preset applied (not yet cleaned)."""
    from .robots import robot_view

    item = preset(preset_id)
    agent = (robot_view(project["robot"]).get("dynamics") or {}).get("agent")
    phases = []
    off = _off_states(project)
    for i, phase in enumerate(item["mission"]["phases"]):
        phases.append(
            {
                **phase,
                "equipment": dict(off) if i == 0 else {},
                "offline": None,
            }
        )
    return {
        **project["mission"],
        "name": item["mission"]["name"],
        "mode": "preset",
        "preset": item["id"],
        "scenario": {
            "mode": "create",
            "world": item["world"],
            "agent_type": agent if agent in PRESET_AGENTS else PRESET_AGENTS[0],
            "location": list(item["start"]["location"]),
            "rotation": list(item["start"]["rotation"]),
        },
        "communications": {"enabled": False},
        "phases": phases,
    }


def _route_key(mission):
    scenario = mission.get("scenario") or {}
    return (
        scenario.get("world"),
        [round(float(v), 6) for v in scenario.get("location") or []],
        [round(float(v), 6) for v in scenario.get("rotation") or []],
        [
            (p.get("name"), json.dumps(p.get("objective"), sort_keys=True),
             json.dumps(p.get("transition"), sort_keys=True))
            for p in mission.get("phases") or []
        ],
    )  # fmt: skip


def preset_outdated(project):
    """True when the project runs a ready scenario whose definition changed after it was
    applied (start, world or phases differ from the current preset file)."""
    mission = project.get("mission") or {}
    if mission.get("mode") != "preset" or mission.get("preset") not in preset_ids():
        return False
    from .projects import refit_mission  # cleaned exactly as an applied preset is stored

    fresh = refit_mission(project, preset_mission(project, mission["preset"]))
    return _route_key(mission) != _route_key(fresh)


def preset_ids():
    return [p["id"] for p in _load_all()]
