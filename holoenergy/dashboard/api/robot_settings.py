"""Advanced robot settings of a customized robot: the thrust allocation method
(:mod:`holoenergy.allocation`) and the battery's lumped thermal model
(:mod:`holoenergy.models.thermal`). Values are validated by those modules; nothing is
recomputed here."""

from __future__ import annotations

import copy

from ...allocation import ThrustAllocator
from .actuators import sync_actuation
from .errors import CONFIG_ERRORS, error, require_number

METHODS = ThrustAllocator.METHODS

DEFAULT_METHOD = "redistributed"
# Plain wording of the methods documented in holoenergy.allocation.
ALLOCATION_TEXT = {
    "redistributed": (
        "Redistributed pseudo-inverse (default)",
        "A thruster that reaches its limit is held there and the others make up the rest.",
    ),
    "pseudoinverse": (
        "Pseudo-inverse",
        "Minimum-effort thrust for the requested force, without saturation handling.",
    ),
    "power_irls": (
        "Power-weighted",
        "Favours the thrusters that give the force for less electrical power (a heuristic, "
        "not a certified optimum).",
    ),
}

# key: (label, unit, minimum, required)
THERMAL_FIELDS = {
    "initial_temperature_C": ("Initial pack temperature", "°C", -40, True),
    "thermal_capacity_J_per_C": ("Heat capacity", "J/°C", 0, True),
    "cooling_coeff_W_per_C": ("Cooling to the water", "W/°C", 0, True),
    "derating_temperature_C": ("Derating starts at", "°C", -40, True),
    "cutoff_temperature_C": ("Cut-off at", "°C", -40, True),
    "minimum_temperature_C": ("Minimum temperature", "°C", -60, False),
}


def _custom(robot, what):
    if robot["kind"] != "custom":
        raise error(409, f"A predefined robot keeps its {what}.", "Customize it first.")


def allocation_view(config):
    actuation = (config or {}).get("actuation") or {}
    method = (actuation.get("allocation") or {}).get("method", DEFAULT_METHOD)
    return {
        "method": method,
        # Without actuator geometry no allocation runs (each actuator is driven directly).
        "applies": bool(actuation.get("geometry")),
        "options": [
            {"key": key, "label": ALLOCATION_TEXT[key][0], "text": ALLOCATION_TEXT[key][1]}
            for key in METHODS
        ],
    }


def set_allocation(robot, method):
    _custom(robot, "thrust allocation")
    if method not in METHODS:
        raise error(422, "Unknown thrust allocation method.", None, repr(method)[:40])
    document = copy.deepcopy(robot["document"])
    actuation = dict(document.get("actuation") or {})
    actuation["allocation"] = {**(actuation.get("allocation") or {}), "method": method}
    document["actuation"] = actuation
    return sync_actuation({**robot, "document": document})


def thermal_view(document, config):
    thermal = dict((config or {}).get("thermal") or {})
    battery = (config or {}).get("battery") or {}
    model = thermal.get("model", "lumped")
    bucket = battery.get("model") == "energy_bucket"
    placeholders = set((thermal.get("metadata") or {}).get("placeholders") or [])
    return {
        "model": model,
        # An energy-bucket pack has no internal resistance: no heat, the temperature is fixed.
        "effective": "isothermal" if bucket else model,
        "forced_isothermal": bucket,
        "water_temperature_C": thermal.get("water_temperature_C"),
        "fields": [
            {
                "key": key,
                "label": label,
                "unit": unit,
                "required": required,
                "value": thermal.get(key),
                "placeholder": key in placeholders,
            }
            for key, (label, unit, _, required) in THERMAL_FIELDS.items()
        ],
    }


def set_thermal(robot, args, resolve):
    """New thermal section from ``{model, fields}``; checked by loading the whole robot.
    A value the user enters is no longer a placeholder."""
    _custom(robot, "battery thermal model")
    model = args.get("model", "lumped")
    if model not in ("lumped", "isothermal"):
        raise error(422, "The thermal model is lumped or isothermal.")
    document = copy.deepcopy(robot["document"])
    current = dict(document.get("thermal") or {})
    fields = args.get("fields") or {}
    if not isinstance(fields, dict):
        raise error(422, "The thermal settings must be a group of values.")
    if set(fields) - set(THERMAL_FIELDS):
        raise error(422, "Unknown thermal setting.", None, repr(sorted(map(str, fields)))[:80])
    metadata = copy.deepcopy(current.get("metadata") or {})
    placeholders = list(metadata.get("placeholders") or [])
    evidence = dict(metadata.get("evidence") or {})
    for key, value in fields.items():
        label, unit, minimum, required = THERMAL_FIELDS[key]
        number = require_number(
            value, f"{label} ({unit})", minimum=minimum, maximum=1e9, allow_none=not required
        )
        if number == current.get(key):
            continue  # unchanged: an example value stays an example, its evidence stays
        if number is None:
            current.pop(key, None)
        else:
            current[key] = number
        # A value the user changed is theirs: no longer a placeholder, no longer backed by
        # the evidence recorded for the old value.
        placeholders = [p for p in placeholders if p != key]
        evidence.pop(key, None)
    if placeholders:
        metadata["placeholders"] = placeholders
    else:
        metadata.pop("placeholders", None)
    if evidence:
        metadata["evidence"] = evidence
    else:
        metadata.pop("evidence", None)
    if metadata:
        current["metadata"] = metadata
    if model == "isothermal":
        current["model"] = "isothermal"
    else:
        current.pop("model", None)
    document["thermal"] = current
    out = {**robot, "document": document}
    try:
        from ...models.thermal import ThermalModel

        config = resolve(document)
        if model == "lumped":
            section = {k: v for k, v in config["thermal"].items() if k not in ("metadata", "model")}
            ThermalModel(section)
    except CONFIG_ERRORS + (ValueError, KeyError) as exc:
        raise error(
            422,
            "These thermal values do not form a valid model.",
            "Fill in every value; the cut-off must be above the derating temperature and the "
            "minimum below it.",
            f"{type(exc).__name__}: {exc}",
        ) from exc
    return out
