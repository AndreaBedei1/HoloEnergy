"""Validation of native mission plans (see :mod:`holoenergy.native.plan`).

Every number has an upper bound so a plan can never describe an unbounded run; names and
free text are length-limited so they fit the 8 KiB control/status datagrams.
"""

from __future__ import annotations

import math

from .controllers import OBJECTIVES

TRACKING = ("goto", "depth", "transit", "return")
DEFAULT_TOLERANCE_M = 0.3
DEFAULT_SPEED_TOLERANCE_M_S = 0.1
DEFAULT_TIMEOUT_S = 120.0
MAX_SPEED_M_S = 2.0
MAX_PHASE_S = 4 * 3600.0
MAX_CURRENT_M_S = 3.0
MAX_COORDINATE_M = 10000.0
MAX_DEPTH_M = 1000.0
MAX_PHASES = 100
MAX_NAME = 64
MAX_TEXT = 2000
PHASE_KEYS = {"name", "objective", "transition", "component_states", "current_m_s", "notes"}


class PlanError(ValueError):
    """The mission plan is invalid."""


def _number(value, name, *, minimum=None, maximum=None, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PlanError(f"{name} must be a finite number")
    try:
        value = float(value)
    except OverflowError as exc:
        raise PlanError(f"{name} is out of range") from exc
    if not math.isfinite(value):
        raise PlanError(f"{name} must be a finite number")
    if positive and value <= 0:
        raise PlanError(f"{name} must be positive")
    if minimum is not None and value < minimum:
        raise PlanError(f"{name} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise PlanError(f"{name} must be <= {maximum}")
    return value


def _vector(value, name, bound=MAX_COORDINATE_M):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise PlanError(f"{name} must be three numbers")
    return [_number(v, name, minimum=-bound, maximum=bound) for v in value]


def _current(value, name):
    vector = _vector(value, name, MAX_CURRENT_M_S)
    if math.sqrt(sum(v * v for v in vector)) > MAX_CURRENT_M_S:
        raise PlanError(f"{name} magnitude must be <= {MAX_CURRENT_M_S} m/s")
    return vector


def text(value, name, limit=MAX_NAME, *, required=True):
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise PlanError(f"{name} must be a nonempty string")
    if len(value) > limit:
        raise PlanError(f"{name} must be at most {limit} characters")
    return value.strip()


def _speed(obj, where):
    return _number(obj.get("speed_m_s"), f"{where}.speed_m_s", positive=True, maximum=MAX_SPEED_M_S)


def _yaw(obj, where):
    yaw = obj.get("yaw_deg")
    if yaw is None or yaw in ("keep", "path"):
        return yaw
    return _number(yaw, f"{where}.yaw_deg", minimum=-3600, maximum=3600)


OBJECTIVE_KEYS = {
    "hold": {"position", "yaw_deg"},
    "goto": {"target", "speed_m_s", "yaw_deg"},
    "depth": {"depth_m", "depth_change_m", "speed_m_s"},
    "transit": {"heading_deg", "distance_m", "speed_m_s", "yaw_deg"},
    "return": {"speed_m_s", "yaw_deg"},
    "drift": set(),
    "manual": set(),
}


def _depth(data, where, out):
    if ("depth_m" in data) == ("depth_change_m" in data):
        raise PlanError(f"{where}: give exactly one of depth_m or depth_change_m")
    if "depth_m" in data:
        out["depth_m"] = _number(
            data["depth_m"], f"{where}.depth_m", minimum=0, maximum=MAX_DEPTH_M
        )
    else:
        out["depth_change_m"] = _number(
            data["depth_change_m"],
            f"{where}.depth_change_m",
            minimum=-MAX_DEPTH_M,
            maximum=MAX_DEPTH_M,
        )


def _objective(data, where):
    if not isinstance(data, dict) or data.get("type") not in OBJECTIVES:
        raise PlanError(f"{where}.objective.type must be one of {list(OBJECTIVES)}")
    kind, out = data["type"], {"type": data["type"]}
    unknown = set(data) - OBJECTIVE_KEYS[kind] - {"type"}
    if unknown:
        raise PlanError(f"{where}.objective ({kind}) has unknown fields {sorted(unknown)}")
    if kind == "hold" and data.get("position") is not None:
        out["position"] = _vector(data["position"], f"{where}.position")
    if kind == "goto":
        out["target"] = _vector(data.get("target"), f"{where}.target")
        if out["target"][2] > 0:
            raise PlanError(f"{where}.target is above the surface (z must be <= 0)")
    if kind == "depth":
        _depth(data, where, out)
    if kind == "transit":
        out["heading_deg"] = _number(
            data.get("heading_deg"), f"{where}.heading_deg", minimum=-3600, maximum=3600
        )
        out["distance_m"] = _number(
            data.get("distance_m"), f"{where}.distance_m", positive=True, maximum=MAX_COORDINATE_M
        )
    if kind in TRACKING:
        out["speed_m_s"] = _speed(data, where)
    if "yaw_deg" in OBJECTIVE_KEYS[kind] and data.get("yaw_deg") is not None:
        out["yaw_deg"] = _yaw(data, where)
    return out


def _seconds(data, key, where, default=None):
    value = data.get(key, default)
    return _number(value, f"{where}.{key}", positive=True, maximum=MAX_PHASE_S)


def _transition(data, kind, where):
    if data is None and kind in TRACKING:
        data = {"type": "arrival"}
    if not isinstance(data, dict):
        raise PlanError(f"{where}.transition is required for a {kind} phase")
    rule = data.get("type")
    if rule == "time":
        return {"type": "time", "duration_s": _seconds(data, "duration_s", where)}
    if rule == "arrival":
        if kind not in TRACKING:
            raise PlanError(
                f"{where}: arrival transitions need a goto/depth/transit/return objective"
            )
        tolerance = data.get("tolerance_m", DEFAULT_TOLERANCE_M)
        speed = data.get("speed_tolerance_m_s", DEFAULT_SPEED_TOLERANCE_M_S)
        return {
            "type": "arrival",
            "tolerance_m": _number(tolerance, f"{where}.tolerance_m", positive=True, maximum=100),
            "speed_tolerance_m_s": _number(
                speed, f"{where}.speed_tolerance_m_s", positive=True, maximum=MAX_SPEED_M_S
            ),
            "timeout_s": _seconds(data, "timeout_s", where, DEFAULT_TIMEOUT_S),
        }
    if rule == "manual":
        if kind != "manual":
            raise PlanError(f"{where}: a manual transition needs a manual objective")
        if data.get("max_duration_s") is None:
            raise PlanError(f"{where}: a manual phase needs max_duration_s (a session limit)")
        return {"type": "manual", "max_duration_s": _seconds(data, "max_duration_s", where)}
    raise PlanError(f"{where}.transition.type must be time, arrival or manual")


def validate_states(data, where, allowed):
    """``{component: STATE}`` checked against the profile states (``allowed``) when known."""
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise PlanError(f"{where} must map component names to states")
    for name, state in data.items():
        if (
            not isinstance(name, str)
            or not isinstance(state, str)
            or not state
            or state != state.upper()
        ):
            raise PlanError(f"{where} maps component names to uppercase states")
        text(name, f"{where} component name")
        text(state, f"{where} state")
        if allowed is not None:
            if name not in allowed:
                raise PlanError(f"{where}: the robot has no component {name!r}")
            if state not in allowed[name]:
                raise PlanError(
                    f"{where}: {name} has no state {state} (profile states: {allowed[name]})"
                )
    return dict(data)


def _phase(data, index, allowed):
    where = f"phase {index + 1}"
    if not isinstance(data, dict):
        raise PlanError(f"{where} must be a mapping")
    unknown = set(data) - PHASE_KEYS
    if unknown:
        raise PlanError(f"{where} has unknown fields {sorted(unknown)}")
    name = text(data.get("name"), f"{where}.name")
    where = f"phase {name!r}"
    objective = _objective(data.get("objective"), where)
    phase = {
        "name": name,
        "objective": objective,
        "transition": _transition(data.get("transition"), objective["type"], where),
        "component_states": validate_states(
            data.get("component_states"), f"{where}.component_states", allowed
        ),
    }
    if data.get("current_m_s") is not None:
        phase["current_m_s"] = _current(data["current_m_s"], f"{where}.current_m_s")
    if data.get("notes") is not None:
        phase["notes"] = text(data["notes"], f"{where}.notes", MAX_TEXT)
    return phase


def _environment(data):
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise PlanError("environment must be a mapping")
    environment = dict(data)
    unknown = set(environment) - {"current_m_s", "water_temperature_C"}
    if unknown:
        raise PlanError(f"environment has unknown fields {sorted(unknown)}")
    if "current_m_s" in environment:
        environment["current_m_s"] = _current(environment["current_m_s"], "environment.current_m_s")
    if "water_temperature_C" in environment:
        environment["water_temperature_C"] = _number(
            environment["water_temperature_C"], "water_temperature_C", minimum=-5, maximum=40
        )
    return environment


def validate_plan(data, component_states=None):
    """Validated copy of a plan; ``component_states`` = {name: allowed states} if known."""
    if not isinstance(data, dict):
        raise PlanError("mission plan must be a mapping")
    unknown = set(data) - {"name", "description", "phases", "environment", "schema_version"}
    if unknown:
        raise PlanError(f"mission plan has unknown fields {sorted(unknown)}")
    phases = data.get("phases")
    if not isinstance(phases, list) or not phases:
        raise PlanError("mission plan needs a nonempty phases list")
    if len(phases) > MAX_PHASES:
        raise PlanError(f"mission plan has more than {MAX_PHASES} phases")
    parsed = [_phase(p, i, component_states) for i, p in enumerate(phases)]
    names = [p["name"] for p in parsed]
    if len(set(names)) != len(names):
        raise PlanError("phase names must be unique")
    return {
        "name": text(data.get("name") or "native mission", "mission name"),
        "description": text(data.get("description"), "description", MAX_TEXT, required=False),
        "environment": _environment(data.get("environment")),
        "phases": parsed,
    }


def check_depths(plan, start_depth_m):
    """Depth targets the plan reaches from ``start_depth_m``; PlanError if any is above 0 m."""
    depth, start, reached = float(start_depth_m), float(start_depth_m), []
    for phase in plan["phases"]:
        objective = phase["objective"]
        if objective["type"] == "depth":
            depth = objective.get("depth_m", depth + objective.get("depth_change_m", 0.0))
        elif objective["type"] == "goto":
            depth = -objective["target"][2]
        elif objective["type"] == "return":
            depth = start
        if depth < 0:
            raise PlanError(
                f"phase {phase['name']!r} would put the depth target above the surface ({depth:g} m)"
            )
        reached.append(depth)
    return reached


def max_plan_duration_s(plan):
    """Upper bound of the plan's simulated duration (time + timeouts + manual limits)."""
    total = 0.0
    for phase in plan["phases"]:
        rule = phase["transition"]
        total += rule.get("duration_s") or rule.get("timeout_s") or rule.get("max_duration_s")
    return total
