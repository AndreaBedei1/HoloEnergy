"""Document-level endpoints kept from the first web application (robot/mission documents in,
results out). The tests that pin GUI-API result equality and the hardening rules use them."""

from __future__ import annotations

import copy

from .errors import (
    CONFIG_ERRORS,
    ApiError,
    config_failure,
    error,
    plain,
    require_robot,
    with_fix,
)
from .robots import CUSTOM_TEMPLATE

TEMPLATES = {
    "bluerov2-heavy": {
        "label": "BlueROV2 Heavy (HoloOcean, 8 x T200)",
        "robot": {
            "profile": "package:vehicles/bluerov2_heavy_holoocean.yaml",
            "battery": {"profile": "package:batteries/bluerobotics_4s18ah_v2.yaml"},
        },
    },
    "four-thruster-rov": {
        "label": "Custom 4-thruster ROV (T200, user battery)",
        "robot": {
            **{k: copy.deepcopy(v) for k, v in CUSTOM_TEMPLATE.items() if k != "vehicle"},
            "vehicle": {"name": "custom 4-thruster ROV"},
            "actuation": {
                "action_mode": "thrusters",
                "allocation": {"method": "redistributed"},
                "backend": {"mapping": "direct", "backend_index": [0, 1, 2, 3]},
            },
        },
    },
}

DEFAULT_MISSION = {
    "schema_version": 1,
    "name": "inspection",
    "phases": [
        {"name": "startup", "duration_s": 30},
        {"name": "transit", "duration_s": 120, "propulsion": {"thrust_N": [10, 10, 0, 0]}},
        {
            "name": "inspection",
            "duration_s": 300,
            "propulsion": {"thrust_N": [2, 2, 3, 3]},
            "action": "hold station and image the target",
        },
        {"name": "return", "duration_s": 120, "propulsion": {"thrust_N": [10, 10, 0, 0]}},
    ],
}


def templates():
    return {
        "robots": {k: {"label": v["label"], "robot": v["robot"]} for k, v in TEMPLATES.items()},
        "mission": DEFAULT_MISSION,
    }


def catalog():
    from ...catalog import list_profiles
    from ...hardware import hardware_library, library_counts

    cards = hardware_library()
    return {"cards": cards, "counts": library_counts(cards), "profiles": list_profiles()}


def catalog_item(kind, key):
    from ...hardware import hardware_detail

    try:
        return hardware_detail(kind, key)
    except KeyError as exc:
        raise ApiError(404, {"summary": str(exc), "fix": None, "technical": str(exc)}) from exc


def robot_summary(body):
    """Actuators, components, rails and battery of a robot document, as the model resolves them."""
    from ...config import load_config
    from ...mission import actuator_count

    robot = require_robot(body)
    try:
        config = load_config(data=copy.deepcopy(robot))
        count = actuator_count(config)
    except CONFIG_ERRORS as exc:
        raise config_failure(exc) from exc
    battery = config.get("battery") or {}
    geometry = config.get("actuators") or (config.get("actuation") or {}).get("geometry") or []
    keys = (
        "model",
        "nominal_voltage_V",
        "capacity_Ah",
        "capacity_Wh",
        "cutoff_voltage_V",
        "max_current_A",
        "chemistry",
    )
    return {
        "name": (config.get("vehicle") or {}).get("name"),
        "dt_s": (config.get("simulation") or {}).get("dt_s"),
        "action_mode": (config.get("actuation") or {}).get("action_mode", "thrusters"),
        "actuator_count": count,
        "actuators": [
            {"id": a.get("id"), "position_m": a.get("position_m"), "direction": a.get("direction")}
            for a in geometry
        ],
        "components": [
            {
                "name": c.get("name"),
                "category": c.get("category", "sensors"),
                "states": sorted((c.get("states") or {}).keys()) + ["OFF"],
                "rail": c.get("rail"),
                "status": c.get("status", "configured"),
                "simulation_sensor": c.get("simulation_sensor"),
                "device": c.get("device"),
            }
            for c in config.get("components") or []
        ],
        "rails": config.get("rails") or [],
        "battery": {k: battery.get(k) for k in keys},
    }


def preflight_check(body):
    """Scientific pre-flight check; errors carry a fix hint where one is known."""
    from ...preflight import preflight

    robot = require_robot(body)
    try:
        result = preflight(robot, mission=body.get("mission"), mode=body.get("mode", "energy-only"))
    except CONFIG_ERRORS as exc:
        raise config_failure(exc) from exc
    return plain({**result, "errors": [with_fix(e) for e in result.get("errors", [])]})


def compare(body, runs_dir):
    """Nominal, evidence-aware and strict comparison of two saved runs (A vs B)."""
    from .comparison import legacy_compare
    from .runs import load_run

    a = load_run(runs_dir, str(body.get("a", "")))
    b = load_run(runs_dir, str(body.get("b", "")))
    return legacy_compare(a, b)


def custom_component(body):
    from .custom_hardware import legacy_custom_component

    return legacy_custom_component(body)


__all__ = ["TEMPLATES", "DEFAULT_MISSION", "error"]
