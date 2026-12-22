"""Actuator editing and the robot's relation to HoloOcean dynamics.

Directions are stored as unit vectors (the YAML schema); the editor works in yaw/pitch angles,
converted here with :func:`holoenergy.allocation.direction_from_angles` (no geometry in the
browser). After every edit :func:`sync_actuation` sets the actuation section for the chosen
dynamics relation:

* ``native`` - the layout equals the HoloOcean agent's own thrusters (direct mapping);
* ``wrench_equivalent`` - another layout emulated on the agent's body through the wrench it
  produces (``action_mode: wrench``, the agent's native geometry as backend);
* ``energy_only`` - no HoloOcean vehicle; offline energy analysis only.
"""

from __future__ import annotations

import copy
import math

from .profiles_io import hardware_index, key_of, native_layout, raw_profile, thruster_agents

MAX_ACTUATORS = 24
MAX_OFFSET_M = 50.0
PRESETS = (
    ("forward", "Forward (+x)", 0.0, 0.0),
    ("backward", "Backward (-x)", 180.0, 0.0),
    ("left", "Lateral left (+y)", 90.0, 0.0),
    ("right", "Lateral right (-y)", -90.0, 0.0),
    ("up", "Vertical up (+z)", 0.0, 90.0),
    ("down", "Vertical down (-z)", 0.0, -90.0),
    ("vec45", "Vectored 45 deg", 45.0, 0.0),
    ("vec-45", "Vectored -45 deg", -45.0, 0.0),
    ("vec135", "Vectored 135 deg", 135.0, 0.0),
    ("vec-135", "Vectored -135 deg", -135.0, 0.0),
)
CUSTOM_KEYS = ("model", "voltage_tables", "metadata", "force_power_tables", "voltage_policy")
DYNAMICS_TEXT = {
    "native": "HoloOcean {agent}: native {n}-thruster geometry",
    "wrench_equivalent": "{n}-thruster layout emulated on HoloOcean {agent} (wrench-equivalent: "
    "the simulator applies the net force and moment of your thrusters)",
    "energy_only": "No HoloOcean vehicle: offline energy analysis only",
}


def angles(direction):
    """``(yaw_deg, pitch_deg)`` of a unit direction (yaw about +z from +x, pitch toward +z)."""
    x, y, z = (float(v) for v in direction)
    yaw = math.degrees(math.atan2(y, x)) if abs(x) > 1e-12 or abs(y) > 1e-12 else 0.0
    pitch = math.degrees(math.asin(max(-1.0, min(1.0, z))))
    return round(yaw, 6) + 0.0, round(pitch, 6) + 0.0


def direction_of(yaw_deg, pitch_deg):
    from ...allocation import direction_from_angles

    vector = direction_from_angles(azimuth=yaw_deg, elevation=pitch_deg)
    cleaned = [0.0 if abs(v) < 1e-12 else round(v, 12) for v in vector]
    norm = math.sqrt(sum(v * v for v in cleaned))
    return [v / norm for v in cleaned]


def _preset_of(yaw, pitch):
    for key, _label, py, pp in PRESETS:
        if abs(pp - pitch) < 1e-6 and (abs(pp) == 90 or abs(((py - yaw) + 180) % 360 - 180) < 1e-6):
            return key
    return None


def raw_entries(robot):
    document = robot["document"]
    entries = document.get("actuators")
    if entries is None and "profile" in document:
        entries = raw_profile(document["profile"]).get("actuators")
    out = []
    for item in entries or []:
        for _ in range(item.get("count", 1)):
            out.append(item)
    return out


def _model_info(entry):
    key = key_of(entry.get("profile"), "actuators")
    if key:
        meta = hardware_index().get("actuators", {}).get(key, {})
        return key, meta.get("model", key), meta.get("type", "Thruster"), None
    user = (entry.get("metadata") or {}).get("user_thruster")
    if user:
        return "custom", "Custom thruster (user supplied)", "Thruster", user
    label = (entry.get("metadata") or {}).get("model") or entry.get("model") or "Profile model"
    return None, str(label), "Thruster", None


def actuator_rows(robot, config):
    entries = raw_entries(robot)
    geometry = ((config or {}).get("actuation") or {}).get("geometry") or []
    ids = ((config or {}).get("propulsion") or {}).get("actuator_ids") or []
    rows = []
    for i, entry in enumerate(entries):
        key, label, kind, user = _model_info(entry)
        geo = geometry[i] if i < len(geometry) else {}
        position = geo.get("position_m", entry.get("position_m"))
        direction = geo.get("direction", entry.get("direction"))
        yaw, pitch = angles(direction) if direction else (None, None)
        rows.append(
            {
                "index": i,
                "id": geo.get("id") or entry.get("id") or (ids[i] if i < len(ids) else f"T{i + 1}"),
                "model_key": key,
                "model_label": label,
                "type_label": kind,
                "custom": key == "custom",
                "user_thruster": user,
                "position_m": list(position) if position is not None else None,
                "direction": list(direction) if direction is not None else None,
                "yaw_deg": yaw,
                "pitch_deg": pitch,
                "preset": _preset_of(yaw, pitch) if yaw is not None else None,
            }
        )
    return rows


def _agent_of(robot, config=None):
    choice = robot.get("dynamics") or {}
    if choice.get("agent"):
        return choice["agent"]
    source = config or robot["document"]
    if "profile" in source and config is None:
        source = raw_profile(source["profile"])
    backend = ((source.get("actuation") or {}).get("backend")) or {}
    return backend.get("agent_type") or (source.get("simulation") or {}).get("expected_agent_type")


def _base_native(robot):
    """``(geometry, clamp)`` of the vehicle's own thrusters in HoloOcean, if it has one."""
    agent = _agent_of(robot)
    found = native_layout(agent) if agent else None
    if found:
        return found
    base = robot.get("derived_from")
    if not base:
        return None
    from ...catalog import profile_reference

    raw = raw_profile(profile_reference(base, "vehicle"))
    backend = ((raw.get("actuation") or {}).get("backend")) or {}
    if backend.get("mapping", "direct") != "direct" or not backend.get("agent_type"):
        return None
    items = sorted(raw.get("actuators") or [], key=lambda a: a.get("backend_index", 0))
    if not all("position_m" in a for a in items):
        return None
    geometry = [
        {"id": a.get("id"), "position_m": a["position_m"], "direction": a["direction"]}
        for a in items
    ]
    return geometry, backend.get("native_clamp_N")


def _match_native(entries, native):
    """Backend index per actuator when the layout equals the native one, else ``None``."""
    if native is None or len(entries) != len(native):
        return None
    used, order = set(), []
    for entry in entries:
        if "position_m" not in entry or "direction" not in entry:
            return None
        hit = next(
            (
                j
                for j, n in enumerate(native)
                if j not in used
                and all(
                    abs(float(a) - float(b)) < 1e-6
                    for a, b in zip(entry["position_m"], n["position_m"], strict=True)
                )
                and all(
                    abs(float(a) - float(b)) < 1e-6
                    for a, b in zip(entry["direction"], n["direction"], strict=True)
                )
            ),
            None,
        )
        if hit is None:
            return None
        used.add(hit)
        order.append(hit)
    return order


def dynamics_options(robot):
    entries = raw_entries(robot)
    geometry = bool(entries) and all("position_m" in e for e in entries)
    native = _base_native(robot)
    order = _match_native(entries, native[0]) if native else None
    agent = _agent_of(robot)
    options = [
        {
            "mode": "native",
            "agent": agent,
            "available": order is not None,
            "reason": None
            if order is not None
            else "the layout differs from the agent's own thrusters",
        }
    ]
    for name in thruster_agents():
        options.append(
            {
                "mode": "wrench_equivalent",
                "agent": name,
                "available": geometry,
                "reason": None if geometry else "every actuator needs a position and direction",
            }
        )
    options.append({"mode": "energy_only", "agent": None, "available": True, "reason": None})
    return options


def dynamics_relation(robot, config):
    backend = (((config or {}).get("actuation") or {}).get("backend")) or {}
    agent = backend.get("agent_type") or ((config or {}).get("simulation") or {}).get(
        "expected_agent_type"
    )
    n = ((config or {}).get("propulsion") or {}).get("thruster_count") or len(raw_entries(robot))
    if backend.get("mapping") == "wrench_equivalent":
        mode = "wrench_equivalent"
    elif agent:
        mode = "native"
    else:
        mode = "energy_only"
    view = {"mode": mode, "agent": agent if mode != "energy_only" else None}
    view["text"] = DYNAMICS_TEXT[mode].format(agent=agent, n=n)
    if robot["kind"] == "custom":
        view["options"] = dynamics_options(robot)
    return view


def sync_actuation(robot):
    """Actuation section matching the chosen (or automatic) dynamics relation."""
    if robot["kind"] != "custom":
        return robot
    document = copy.deepcopy(robot["document"])
    entries = document.get("actuators")
    if not entries:
        return robot
    choice = dict(robot.get("dynamics") or {})
    native = _base_native(robot)
    order = _match_native(entries, native[0]) if native else None
    geometry = all("position_m" in e and "direction" in e for e in entries)
    mode = choice.get("mode")
    agent = _agent_of(robot)
    if mode is None or mode == "native":
        emulate = geometry and agent in thruster_agents()
        mode = (
            "native" if order is not None else ("wrench_equivalent" if emulate else "energy_only")
        )
    if mode == "wrench_equivalent":
        layout = native_layout(agent) if agent else None
        native = layout
        if layout is None or not geometry:
            mode = "energy_only"
    allocation = (document.get("actuation") or {}).get("allocation") or {"method": "redistributed"}
    entries = [{k: v for k, v in e.items() if k != "backend_index"} for e in entries]
    simulation = dict(document.get("simulation") or {})
    if mode == "native":
        for entry, index in zip(entries, order, strict=True):
            entry["backend_index"] = index
        backend = {"mapping": "direct", "agent_type": agent}
        if native[1] is not None:
            backend["native_clamp_N"] = native[1]
        document["actuation"] = {
            "action_mode": "thrusters",
            "allocation": allocation,
            "backend": backend,
        }
    elif mode == "wrench_equivalent":
        document["actuation"] = {
            "action_mode": "wrench",
            "allocation": allocation,
            "backend": {
                "mapping": "wrench_equivalent",
                "agent_type": agent,
                "native_clamp_N": native[1],
                "native_geometry": copy.deepcopy(native[0]),
            },
        }
    else:
        document["actuation"] = {
            "action_mode": "thrusters",
            "allocation": allocation,
            "backend": {"mapping": "direct"},
        }
        simulation.pop("expected_agent_type", None)
        simulation.pop("control_scheme", None)
    if mode != "energy_only":
        simulation["expected_agent_type"] = agent
        simulation.setdefault("control_scheme", 0)
    simulation.setdefault("dt_s", 0.1)
    document["simulation"] = simulation
    document["actuators"] = entries
    return {
        **robot,
        "document": document,
        "dynamics": {"mode": mode, "agent": agent if mode != "energy_only" else None},
    }


# ---------------------------------------------------------------- edits
