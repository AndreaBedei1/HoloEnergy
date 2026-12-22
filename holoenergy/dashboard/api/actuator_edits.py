"""Actuator edits on a custom robot: add, remove, name, model (library or user-supplied
custom thruster), position and orientation (yaw/pitch or a preset)."""

from __future__ import annotations

import copy

from ...catalog import actuators as actuator_catalog
from .actuators import (
    CUSTOM_KEYS,
    MAX_ACTUATORS,
    MAX_OFFSET_M,
    PRESETS,
    angles,
    direction_of,
    sync_actuation,
)
from .errors import error, require_identifier, require_number
from .profiles_io import hardware_index


def _entries(robot):
    if robot["kind"] != "custom":
        raise error(
            409,
            "A predefined robot is read-only.",
            "Choose 'Customize configuration' to edit a copy of it.",
            "robot.kind is predefined",
        )
    entries = robot["document"].get("actuators")
    if not entries:
        raise error(
            409,
            "This profile describes its propulsion without individual actuators.",
            "Start a custom robot from the 4-thruster layout to edit actuators one by one.",
            "legacy propulsion section",
        )
    return copy.deepcopy(entries)


def _with_entries(robot, entries):
    document = {**copy.deepcopy(robot["document"]), "actuators": entries}
    return sync_actuation({**robot, "document": document})


def _index(entries, value):
    try:
        index = int(value)
    except (TypeError, ValueError) as exc:
        raise error(400, "Unknown actuator.", None, repr(value)) from exc
    if not 0 <= index < len(entries):
        raise error(404, "Unknown actuator.", "Reload the page.", repr(value))
    return index


def add_actuator(robot, preset="forward"):
    entries = _entries(robot)
    if len(entries) >= MAX_ACTUATORS:
        raise error(422, f"A robot can have at most {MAX_ACTUATORS} actuators here.", None)
    taken = {e.get("id") for e in entries}
    n = len(entries) + 1
    while f"T{n}" in taken:
        n += 1
    model = {
        k: copy.deepcopy(v) for k, v in entries[-1].items() if k == "profile" or k in CUSTOM_KEYS
    }
    yaw, pitch = _preset_angles(preset)
    entries.append(
        {
            "id": f"T{n}",
            "position_m": [0.0, 0.0, 0.0],
            "direction": direction_of(yaw, pitch),
            **model,
        }
    )
    return _with_entries(robot, entries)


def remove_actuator(robot, index):
    entries = _entries(robot)
    if len(entries) == 1:
        raise error(422, "A robot needs at least one actuator.", "Add another one first.")
    del entries[_index(entries, index)]
    return _with_entries(robot, entries)


def _preset_angles(preset):
    for key, _label, yaw, pitch in PRESETS:
        if key == preset:
            return yaw, pitch
    raise error(422, "Unknown orientation preset.", None, repr(preset))


def update_actuator(robot, index, fields):
    entries = _entries(robot)
    i = _index(entries, index)
    entry = entries[i]
    if "id" in fields:
        new_id = require_identifier(fields["id"], "Actuator name")
        if any(e.get("id") == new_id for j, e in enumerate(entries) if j != i):
            raise error(
                422, f"Another actuator is already called {new_id}.", "Choose a different name."
            )
        entry["id"] = new_id
    if "position_m" in fields:
        value = fields["position_m"]
        if not isinstance(value, list) or len(value) != 3:
            raise error(422, "The position needs x, y and z in metres.", None, repr(value)[:80])
        entry["position_m"] = [
            require_number(v, f"Position {axis} (m)", minimum=-MAX_OFFSET_M, maximum=MAX_OFFSET_M)
            for v, axis in zip(value, "xyz", strict=True)
        ]
    if "preset" in fields:
        entry["direction"] = direction_of(*_preset_angles(fields["preset"]))
    if "yaw_deg" in fields or "pitch_deg" in fields:
        yaw0, pitch0 = angles(entry.get("direction") or [1, 0, 0])
        yaw = require_number(fields.get("yaw_deg", yaw0), "Yaw (deg)", minimum=-360, maximum=360)
        pitch = require_number(
            fields.get("pitch_deg", pitch0), "Pitch (deg)", minimum=-90, maximum=90
        )
        entry["direction"] = direction_of(yaw, pitch)
    if "model" in fields:
        entry = _set_model(entry, fields["model"], fields.get("thruster"))
    elif "thruster" in fields:
        entry = _set_model(entry, "custom", fields["thruster"])
    entries[i] = entry
    return _with_entries(robot, entries)


def _set_model(entry, model, thruster=None):
    base = {k: v for k, v in entry.items() if k != "profile" and k not in CUSTOM_KEYS}
    if model == "custom":
        return {
            **base,
            **custom_thruster(thruster or (entry.get("metadata") or {}).get("user_thruster") or {}),
        }
    library = actuator_catalog()
    if model not in library:
        raise error(404, f"Unknown thruster model {model!r}.", "Choose a model from the list.")
    return {**base, "profile": "package:" + library[model]}


def custom_thruster(values):
    """Two-point user table per direction (0 N at 0 W to the stated maximum), at the ends of
    the supply range; graded D by the evidence layer (user supplied, not measured)."""
    fmax = require_number(
        values.get("max_forward_N"), "Maximum forward thrust (N)", positive=True, maximum=1e5
    )
    rmax = require_number(
        values.get("max_reverse_N"), "Maximum reverse thrust (N)", positive=True, maximum=1e5
    )
    pf = require_number(
        values.get("power_forward_W"),
        "Power at maximum forward thrust (W)",
        positive=True,
        maximum=1e6,
    )
    pr = require_number(
        values.get("power_reverse_W"),
        "Power at maximum reverse thrust (W)",
        positive=True,
        maximum=1e6,
    )
    lo = require_number(
        values.get("supply_min_V"), "Lowest supply voltage (V)", positive=True, maximum=1e4
    )
    hi = require_number(
        values.get("supply_max_V"), "Highest supply voltage (V)", positive=True, maximum=1e4
    )
    if lo > hi:
        raise error(422, "The lowest supply voltage is above the highest.", "Swap the two values.")

    def table(force, power):
        return [
            {"command": 0.0, "force_N": 0.0, "power_W": 0.0},
            {"command": 1.0, "force_N": force, "power_W": power},
        ]

    voltages = [lo] if lo == hi else [lo, hi]
    user = {
        "max_forward_N": fmax,
        "max_reverse_N": rmax,
        "power_forward_W": pf,
        "power_reverse_W": pr,
        "supply_min_V": lo,
        "supply_max_V": hi,
    }
    return {
        "model": "custom_lookup",
        "voltage_tables": [
            {"voltage_V": v, "forward": table(fmax, pf), "reverse": table(rmax, pr)}
            for v in voltages
        ],
        "metadata": {
            "status": "USER-SUPPLIED",
            "source": "user supplied (not measured)",
            "user_thruster": user,
        },
    }


def thruster_models():
    """Thruster models the application offers: real products only (demonstration and
    literature-proxy models stay usable from Python; the user's own thruster is "Custom")."""
    index = hardware_index().get("actuators", {})
    return [
        {
            "key": key,
            "label": index.get(key, {}).get("model", key),
            "manufacturer": index.get(key, {}).get("manufacturer"),
            "type": index.get(key, {}).get("type", "Thruster"),
        }
        for key in actuator_catalog()
        if not key.startswith(("proxy-", "demo-"))
    ]


def presets():
    return [{"key": k, "label": label, "yaw_deg": y, "pitch_deg": p} for k, label, y, p in PRESETS]
