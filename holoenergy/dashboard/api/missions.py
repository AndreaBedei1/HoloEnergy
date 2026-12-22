"""Mission stage: objective-based phases, environment and communications.

A project mission is ``{"name", "mode", "preset", "scenario", "environment", "phases",
"communications"}``. ``mode`` is how the user drives the run: ``pilot`` (manual piloting),
``plan`` (own phases) or ``preset`` (a ready scenario, :mod:`.presets`). Each phase has an
objective (hold, waypoint, depth, transit, return, drift, manual), a transition (fixed
duration, or on arrival with a timeout) and the equipment states it sets. Outputs:

* :func:`native_plan` - the phases for the HoloOcean runner (``holoenergy.native.plan``);
* :func:`offline_mission` - a :class:`holoenergy.mission.Mission` with the user's prescribed
  thrust (no dynamics). The web application no longer offers it; the Python API and the
  ``/api/projects/<id>/offline`` endpoint keep it for scripts and tests.
"""

from __future__ import annotations

import copy
import math

from ...mission import ENVIRONMENT_STATUS
from .errors import CONFIG_ERRORS, config_failure, error, require_number, require_text

OBJECTIVES = {
    "hold": ("Hold position", ("heading_deg",)),
    "waypoint": ("Go to waypoint", ("x_m", "y_m", "z_m", "speed_m_s", "heading_deg")),
    "depth": ("Change depth", ("depth_m", "depth_change_m", "speed_m_s")),
    "transit": ("Transit", ("heading_deg", "distance_m", "speed_m_s")),
    "return": ("Return to start", ("speed_m_s", "heading_deg")),
    "drift": ("Drift", ()),
    "manual": ("Manual", ()),
}
ARRIVAL = ("waypoint", "depth", "transit", "return")
# (label, unit, min, max, required). Limits follow holoenergy.native.plan_schema (speed <= 2).
PARAMS = {
    "x_m": ("World x", "m", -5000, 5000, True),
    "y_m": ("World y", "m", -5000, 5000, True),
    "z_m": ("World z (0 = surface)", "m", -2000, 0, True),
    "depth_m": ("Target depth", "m", 0, 2000, False),
    "depth_change_m": ("Depth change, + down", "m", -2000, 2000, False),
    "distance_m": ("Distance", "m", 0.01, 10000, True),
    "speed_m_s": ("Speed", "m/s", 0.01, 2, True),
    "heading_deg": ("Heading", "deg", -360, 360, False),
}
NATIVE_TYPE = {"waypoint": "goto"}
MAX_PHASES = 50
MAX_DURATION_S = 24 * 3600
TICKS_PER_SEC = 100
MISSION_MODES = ("pilot", "plan", "preset")
# What HoloOcean itself does with each environment field when the user leaves it empty, with
# the file of the HoloOcean 2.3.0 source tree for each statement:
# * current: no current acts unless the client calls ``set_ocean_currents``
#   (client/src/holoocean/environments.py); the runner sets zero when none is given.
# * water density: a fixed ``WaterDensity = 997`` kg/m^3 for buoyancy and drag
#   (engine/Source/Holodeck/HolodeckCore/Public/HolodeckBuoyantAgent.h); no setting changes it,
#   and no energy model uses it, so the application does not offer the field. A value stored by
#   an earlier version is still accepted and kept as a descriptive record.
# * water temperature: not simulated by HoloOcean; HoloEnergy uses it as the battery's thermal
#   ambient (holoenergy.mission.ENVIRONMENT_STATUS), else the robot profile's own value.
ENVIRONMENT_FIELDS = {
    "current_speed_m_s": {
        "default": 0.0,
        "hint": "HoloOcean default: no current. A current here pushes the vehicle in HoloOcean.",
    },
    "current_direction_deg": {
        "default": 0.0,
        "hint": "Where the water flows to: 0 = +x, 90 = +y.",
    },
    "current_vertical_m_s": {
        "default": 0.0,
        "hint": "Upward (+) or downward (-) flow, added to the horizontal current.",
    },
    "water_temperature_C": {
        "default": None,
        "hint": "HoloOcean does not simulate water temperature. If you enter one, HoloEnergy "
        "uses it around the battery; empty: the robot's own setting.",
    },
}


def objective_catalog():
    return [
        {
            "type": key,
            "label": label,
            "arrival": key in ARRIVAL,
            "params": [
                {"key": p, "label": PARAMS[p][0], "unit": PARAMS[p][1], "required": PARAMS[p][4]}
                for p in params
            ],
        }
        for key, (label, params) in OBJECTIVES.items()
    ]


def default_mission(name="inspection"):
    """Descend, transit, inspect while holding station, return (relative moves: they need no
    knowledge of the start position)."""
    arrival = {"type": "arrival", "timeout_s": 90, "tolerance_m": 0.3}
    return {
        "schema_version": 1,
        "name": name,
        "mode": "plan",
        "preset": None,
        "scenario": None,
        "environment": {},
        "communications": {"enabled": False},
        "phases": [
            _phase("descend", {"type": "depth", "depth_change_m": 2, "speed_m_s": 0.2}, arrival),
            _phase(
                "transit",
                {"type": "transit", "heading_deg": 0, "distance_m": 4, "speed_m_s": 0.25},
                arrival,
            ),
            _phase("inspection", {"type": "hold"}, {"type": "time", "duration_s": 60}),
            _phase("return", {"type": "return", "speed_m_s": 0.25}, {**arrival, "timeout_s": 120}),
        ],
    }


def _phase(name, objective, transition):
    return {
        "name": name,
        "objective": objective,
        "transition": transition,
        "equipment": {},
        "offline": None,
    }


# ---------------------------------------------------------------- validation


def clean_objective(value):
    if not isinstance(value, dict) or value.get("type") not in OBJECTIVES:
        raise error(422, "Choose an objective type for the phase.", None, repr(value)[:80])
    kind = value["type"]
    out = {"type": kind}
    for key in OBJECTIVES[kind][1]:
        label, unit, lo, hi, required = PARAMS[key]
        number = require_number(
            value.get(key), f"{label} ({unit})", minimum=lo, maximum=hi, allow_none=not required
        )
        if number is not None:
            out[key] = number
    if kind == "transit" and "heading_deg" not in out:
        raise error(422, "A transit needs a heading.", "Enter the heading in degrees.")
    if kind == "depth" and ("depth_m" in out) == ("depth_change_m" in out):
        raise error(
            422,
            "Give either a target depth or a depth change, not both.",
            "Fill exactly one of the two depth fields.",
        )
    return out


def clean_transition(value, kind):
    if not isinstance(value, dict):
        raise error(422, "Choose how the phase ends.", None, repr(value)[:80])
    if value.get("type") == "arrival":
        if kind not in ARRIVAL:
            raise error(
                422,
                f"'{OBJECTIVES[kind][0]}' has no arrival point.",
                "End this phase after a fixed duration.",
            )
        timeout = require_number(
            value.get("timeout_s"), "Timeout (s)", positive=True, maximum=MAX_DURATION_S
        )
        tolerance = require_number(
            value.get("tolerance_m"),
            "Arrival tolerance (m)",
            positive=True,
            maximum=100,
            allow_none=True,
        )
        out = {"type": "arrival", "timeout_s": timeout}
        if tolerance is not None:
            out["tolerance_m"] = tolerance
        return out
    duration = require_number(
        value.get("duration_s"), "Duration (s)", positive=True, maximum=MAX_DURATION_S
    )
    return {"type": "time", "duration_s": duration}


def clean_phase(value, equipment_states):
    if not isinstance(value, dict):
        raise error(422, "Each phase must be a group of settings.")
    name = require_text(value.get("name"), "Phase name", max_length=60)
    objective = clean_objective(value.get("objective"))
    transition = clean_transition(value.get("transition") or {}, objective["type"])
    states = {}
    for device, state in (value.get("equipment") or {}).items():
        if state in (None, "", "keep"):
            continue
        supported = equipment_states.get(device)
        if supported is None:
            continue  # the device was removed: its setting is dropped
        if state not in supported:
            raise error(
                422,
                f"Phase {name}: {device} has no state {state!r}.",
                "Choose one of the listed states.",
            )
        states[device] = state
    out = {
        "name": name,
        "objective": objective,
        "transition": transition,
        "equipment": states,
        "offline": clean_offline(value.get("offline")),
    }
    # A phase without its own current uses the mission's: no key (older projects unchanged).
    current = clean_phase_current(value.get("current"), name)
    if current is not None:
        out["current"] = current
    return out


def clean_offline(value):
    if not value:
        return None
    if not isinstance(value, dict) or len(value) != 1:
        raise error(422, "Prescribed propulsion is thrust_N or wrench_N.", None, repr(value)[:80])
    ((kind, values),) = value.items()
    if kind not in ("thrust_N", "wrench_N") or not isinstance(values, list) or not values:
        raise error(422, "Prescribed propulsion is thrust_N or wrench_N.", None, repr(value)[:80])
    return {
        kind: [require_number(v, "Prescribed force (N)", minimum=-1e5, maximum=1e5) for v in values]
    }


# Limit of holoenergy.native.plan_schema (MAX_CURRENT_M_S): each component and the magnitude.
MAX_CURRENT_M_S = 3.0


def _current_parts(value, where):
    """Horizontal speed, direction and vertical speed of a current, checked against the
    runner's limit on the 3-D magnitude (``where`` names the phase in messages)."""

    def label(text):
        return f"{where}{text}" if where else text[0].upper() + text[1:]

    speed = require_number(
        value.get("current_speed_m_s"),
        label("current speed (m/s)"),
        minimum=0,
        maximum=MAX_CURRENT_M_S,
        allow_none=True,
    )
    direction = require_number(
        value.get("current_direction_deg"),
        label("current direction (deg)"),
        minimum=-360,
        maximum=360,
        allow_none=True,
    )
    vertical = require_number(
        value.get("current_vertical_m_s"),
        label("vertical current (m/s)"),
        minimum=-MAX_CURRENT_M_S,
        maximum=MAX_CURRENT_M_S,
        allow_none=True,
    )
    if math.hypot(speed or 0.0, vertical or 0.0) > MAX_CURRENT_M_S:
        raise error(
            422,
            f"{(where[:1].upper() + where[1:]) or 'The '}current is faster than "
            f"{MAX_CURRENT_M_S:g} m/s overall.",
            "Lower the horizontal or the vertical speed.",
        )
    out = {}
    if speed is not None:
        out["current_speed_m_s"] = speed
        out["current_direction_deg"] = direction if direction is not None else 0.0
    if vertical:
        out["current_vertical_m_s"] = vertical
    return out


PHASE_CURRENT_KEYS = ("current_speed_m_s", "current_direction_deg", "current_vertical_m_s")


def _toward_zero(value):
    """``value`` rounded to 12 decimals towards zero: rounding never makes a current that is
    within the runner's limit exceed it."""
    scaled = value * 1e12
    return (math.floor(scaled) if scaled >= 0 else math.ceil(scaled)) / 1e12 + 0.0


def clean_phase_current(value, name):
    """A phase's own current, or ``None``: the phase then uses the mission's current."""
    if value in (None, {}):
        return None
    if not isinstance(value, dict):
        raise error(422, f"Phase {name}: the current must be a group of settings.")
    unknown = set(value) - set(PHASE_CURRENT_KEYS)
    if unknown:
        raise error(422, f"Phase {name}: unknown current setting.", None, str(sorted(unknown))[:80])
    if value.get("current_speed_m_s") in (None, "") and not value.get("current_vertical_m_s"):
        raise error(
            422,
            f"Phase {name}: its own current needs a speed.",
            "Type 0 for still water, or let the phase use the mission's current.",
        )
    parts = _current_parts(value, f"phase {name}: ")
    return {
        "current_speed_m_s": parts.get("current_speed_m_s", 0.0),
        "current_direction_deg": parts.get("current_direction_deg", 0.0),
        "current_vertical_m_s": parts.get("current_vertical_m_s", 0.0),
    }


def clean_environment(value):
    value = value if isinstance(value, dict) else {}
    out = _current_parts(value, "")
    temperature = require_number(
        value.get("water_temperature_C"),
        "Water temperature (degC)",
        minimum=-5,
        maximum=40,
        allow_none=True,
    )
    if temperature is not None:
        out["water_temperature_C"] = temperature
    density = require_number(
        value.get("water_density_kg_m3"),
        "Water density (kg/m3)",
        minimum=900,
        maximum=1100,
        allow_none=True,
    )
    if density is not None:
        out["water_density_kg_m3"] = density
    return out


def default_destination(start, medium):
    """Destination ``DEFAULT_RANGE_M[medium]`` metres along +x from the mission start."""
    from ...native.comms import DEFAULT_RANGE_M

    x, y, z = (float(v) for v in (start or (0.0, 0.0, -5.0)))
    return [round(x + DEFAULT_RANGE_M.get(medium, 30.0), 3), round(y, 3), round(z, 3)]


def _legacy_communications(value, forbidden_ports, interval_range, max_bytes):
    """Settings saved before DESERT ran in the application (``period_s``, ``payload_bytes``):
    their values are kept under the new names, and activity stays off until it is turned on
    again, since it now needs a DESERT engine and charges the modem from its events."""
    if "period_s" not in value and "payload_bytes" not in value:
        return value
    out = {k: v for k, v in value.items() if k not in ("period_s", "payload_bytes")}
    out["enabled"] = False
    period, size = value.get("period_s"), value.get("payload_bytes")
    if isinstance(period, (int, float)) and not isinstance(period, bool):
        out.setdefault("interval_s", min(max(float(period), interval_range[0]), interval_range[1]))
    if isinstance(size, (int, float)) and not isinstance(size, bool):
        out.setdefault("message_bytes", int(min(max(size, 1), max_bytes)))
    if out.get("port") in forbidden_ports:
        out.pop("port")  # the old default engine port: HoloEnergy's own engine instead
    return out


def _comm_numbers(value, start, medium):
    """Port, destination, message size and interval of the communication settings, checked."""
    from ...native.comms import (
        DEFAULT_DESERT_PORT,
        DEFAULT_INTERVAL_S,
        DEFAULT_MESSAGE_BYTES,
        FORBIDDEN_PORTS,
        INTERVAL_RANGE_S,
        MAX_MESSAGE_BYTES,
    )

    port = int(
        require_number(
            value.get("port", DEFAULT_DESERT_PORT), "DESERT port", minimum=1024, maximum=65535
        )
    )
    if port in FORBIDDEN_PORTS:
        raise error(422, f"Port {port} is holo_desert's default engine.", "Use HoloEnergy's own.")
    destination = value.get("destination_m")
    if not (isinstance(destination, list) and len(destination) == 3):
        destination = default_destination(start, medium)
    destination = [
        require_number(v, f"Destination {axis} (m)", minimum=-1e6, maximum=1e6)
        for axis, v in zip("xyz", destination, strict=True)
    ]
    if destination[2] > 0:
        raise error(422, "The destination must be under water (z at or below 0 m).")
    size = int(
        require_number(
            value.get("message_bytes", DEFAULT_MESSAGE_BYTES),
            "Message size (bytes)",
            minimum=1,
            maximum=MAX_MESSAGE_BYTES,
        )
    )
    interval = require_number(
        value.get("interval_s", DEFAULT_INTERVAL_S),
        "Time between messages (s)",
        minimum=INTERVAL_RANGE_S[0],
        maximum=INTERVAL_RANGE_S[1],
    )
    return port, destination, size, interval


def clean_communications(value, modems, start=None, phase_names=()):
    """Communication settings of a mission.

    ``modems``: ``{installed modem name: medium}``. Without a modem nothing is kept (stale
    settings never reach a run). With one, the settings are kept also while activity is off,
    so turning it on again restores them; ``enabled`` alone decides whether DESERT runs."""
    from ...native.comms import FORBIDDEN_PORTS, INTERVAL_RANGE_S, MACS, MAX_MESSAGE_BYTES

    value = value if isinstance(value, dict) else {}
    if not modems:
        return {"enabled": False}
    value = _legacy_communications(value, FORBIDDEN_PORTS, INTERVAL_RANGE_S, MAX_MESSAGE_BYTES)
    names = list(modems)
    enabled = bool(value.get("enabled"))
    modem = value.get("modem") if value.get("modem") in modems else names[0]
    if value.get("modem") and value.get("modem") not in modems:
        # The chosen modem was removed: activity stops instead of moving silently to another
        # modem (another medium, other range); its destination is not kept either.
        enabled = False
        value = {k: v for k, v in value.items() if k != "destination_m"}
    medium = modems[modem]
    port, destination, size, interval = _comm_numbers(value, start, medium)
    active = value.get("active_phases")
    active = (
        [p for p in active if p in phase_names] if isinstance(active, list) else list(phase_names)
    )
    mac = value.get("mac") if value.get("mac") in MACS[medium] else MACS[medium][0]
    return {
        "enabled": enabled,
        "modem": modem,
        "medium": medium,
        "host": "127.0.0.1",
        "port": port,
        "destination_m": destination,
        "message_bytes": size,
        "interval_s": interval,
        "active_phases": active,
        "during_piloting": value.get("during_piloting", True) is not False,
        "mac": mac,
        "ack": value.get("ack") is True,
    }


def clean_mission(value, equipment_states, modems):
    if not isinstance(value, dict):
        raise error(422, "The mission must be a group of settings.")
    phases = value.get("phases")
    if not isinstance(phases, list) or not phases:
        raise error(422, "A mission needs at least one phase.", "Add a phase.")
    if len(phases) > MAX_PHASES:
        raise error(422, f"A mission can have at most {MAX_PHASES} phases.")
    cleaned = [clean_phase(p, equipment_states) for p in phases]
    names = [p["name"] for p in cleaned]
    if len(set(names)) != len(names):
        raise error(422, "Two phases have the same name.", "Give every phase its own name.")
    from .presets import preset_ids
    from .scenarios import clean_scenario

    mode = value.get("mode") or "plan"
    if mode not in MISSION_MODES:
        raise error(422, "Choose how the mission is run.", None, repr(mode)[:40])
    chosen = value.get("preset") if mode == "preset" else None
    if chosen is not None and chosen not in preset_ids():
        raise error(422, f"Unknown ready scenario {chosen!r}.", "Choose one of the listed ones.")
    scenario = clean_scenario(value.get("scenario"))
    start = (scenario or {}).get("location")
    return {
        "schema_version": 1,
        "name": require_text(value.get("name") or "mission", "Mission name", max_length=60),
        "mode": mode,
        "preset": chosen,
        "scenario": scenario,
        "environment": clean_environment(value.get("environment")),
        "communications": clean_communications(value.get("communications"), modems, start, names),
        "phases": cleaned,
    }


# ---------------------------------------------------------------- outputs


def current_vector(environment):
    """World-frame current ``[x, y, z]`` (m/s) of the mission environment or of a phase's own
    current; ``None`` when neither a horizontal nor a vertical current is set."""
    speed = environment.get("current_speed_m_s")
    vertical = environment.get("current_vertical_m_s") or 0.0
    if speed is None and not vertical:
        return None
    angle = math.radians(environment.get("current_direction_deg") or 0.0)
    speed = speed or 0.0
    return [
        _toward_zero(speed * math.cos(angle)),
        _toward_zero(speed * math.sin(angle)),
        _toward_zero(float(vertical)),
    ]


def phase_current(phase, environment):
    """Current applied during a phase: its own, else the mission's (inheritance)."""
    own = phase.get("current")
    return current_vector(own) if own else current_vector(environment)


def phase_duration(phase):
    t = phase["transition"]
    return t["duration_s"] if t["type"] == "time" else t["timeout_s"]


def _native_objective(objective):
    kind = objective["type"]
    out = {"type": NATIVE_TYPE.get(kind, kind)}
    if kind == "waypoint":
        out["target"] = [objective["x_m"], objective["y_m"], objective["z_m"]]
    for key in ("depth_m", "depth_change_m", "distance_m", "speed_m_s"):
        if key in objective:
            out[key] = objective[key]
    if "heading_deg" in objective:
        out["heading_deg" if kind == "transit" else "yaw_deg"] = objective["heading_deg"]
    return out


def native_plan(mission):
    """The plan :func:`holoenergy.native.plan.validate_plan` reads: world-frame waypoints,
    time / arrival transitions, component states per phase, current and temperature."""
    environment = mission.get("environment") or {}
    current = current_vector(environment)
    env = {}
    if current is not None:
        env["current_m_s"] = current
    if environment.get("water_temperature_C") is not None:
        env["water_temperature_C"] = environment["water_temperature_C"]
    return {
        "name": mission["name"],
        "environment": env,
        "phases": [_native_phase(p) for p in mission["phases"]],
    }


def _native_phase(phase):
    out = {
        "name": phase["name"],
        "objective": _native_objective(phase["objective"]),
        "transition": dict(phase["transition"]),
        "component_states": dict(phase["equipment"]),
    }
    if phase.get("current"):
        # The runner applies it on entry and goes back to the plan's current afterwards.
        out["current_m_s"] = current_vector(phase["current"]) or [0.0, 0.0, 0.0]
    return out


def offline_mission(mission, action_mode="thrusters", actuator_count=0):
    """Energy-only mission (prescribed propulsion; arrival phases last their timeout)."""
    from ...mission import Mission

    environment = mission.get("environment") or {}
    phases = []
    for p in mission["phases"]:
        current = phase_current(p, environment)
        item = {"name": p["name"], "duration_s": phase_duration(p)}
        if p["equipment"]:
            item["component_states"] = dict(p["equipment"])
        offline = p.get("offline")
        key = "wrench_N" if action_mode == "wrench" else "thrust_N"
        if offline and key in offline:
            item["propulsion"] = {key: list(offline[key])}
        for field in ("water_temperature_C", "water_density_kg_m3"):
            if environment.get(field) is not None:
                item[field] = environment[field]
        if current is not None:
            item["current_m_s"] = current
        item["action"] = OBJECTIVES[p["objective"]["type"]][0]
        phases.append(item)
    document = {"schema_version": 1, "name": mission["name"], "phases": phases}
    try:
        return Mission.from_mapping(copy.deepcopy(document))
    except CONFIG_ERRORS as exc:
        raise config_failure(exc) from exc


def environment_labels():
    """Per environment field: HoloOcean's own default (``None`` when HoloOcean has none) and
    one plain hint; the HoloOcean-run status of :data:`holoenergy.mission.ENVIRONMENT_STATUS`
    is kept as ``detail`` (``current_m_s`` covers speed and direction)."""
    status = {
        "current_speed_m_s": "current_m_s",
        "current_direction_deg": "current_m_s",
        "current_vertical_m_s": "current_m_s",
        "water_temperature_C": "water_temperature_C",
    }
    return {
        key: {**spec, "detail": ENVIRONMENT_STATUS[status[key]]["holoocean"]}
        for key, spec in ENVIRONMENT_FIELDS.items()
    }


def mission_summary(mission):
    total = sum(phase_duration(p) for p in mission["phases"])
    arrival = any(p["transition"]["type"] == "arrival" for p in mission["phases"])
    return {
        "phase_count": len(mission["phases"]),
        "max_duration_s": total,
        "duration_is_upper_bound": arrival,
        "ticks_per_sec": ((mission.get("scenario") or {}).get("ticks_per_sec")) or TICKS_PER_SEC,
    }
