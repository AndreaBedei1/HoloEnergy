"""Supply rails of the robot document: add, update, remove, and a converter rail created
for a device's supply range. An efficiency left empty is unknown (charged at 1.0: the energy of
the rail's loads is a lower bound); no value is invented."""

from __future__ import annotations

import copy

from .equipment import COMMON_RAIL_V, _unique, entries, set_rail
from .errors import error, require_identifier, require_number
from .profiles_io import raw_profile


def rails_of(document):
    if "rails" in document:
        return copy.deepcopy(document["rails"])
    if "profile" in document:
        return copy.deepcopy(raw_profile(document["profile"]).get("rails") or [])
    return []


def _with_rails(robot, rails):
    document = copy.deepcopy(robot["document"])
    document["rails"] = rails
    return {**robot, "document": document}


def rail_entry(fields):
    name = require_identifier(fields.get("name"), "Rail name")
    if name in ("payload", "hotel", "propulsion"):
        raise error(
            422, f"The rail name {name!r} is reserved by the energy model.", "Choose another name."
        )
    if fields.get("kind") == "direct":
        return {"name": name, "kind": "direct"}
    output = require_number(
        fields.get("output_V"), "Rail output voltage (V)", positive=True, maximum=1e4
    )
    efficiency = require_number(
        fields.get("efficiency"),
        "Converter efficiency (0-1)",
        positive=True,
        maximum=1,
        allow_none=True,
    )
    entry = {"name": name, "kind": "converter", "output_V": output}
    if efficiency is not None:
        entry["efficiency"] = efficiency
    return entry


def add_rail(robot, fields):
    rails = rails_of(robot["document"])
    entry = rail_entry(fields)
    if any(r.get("name") == entry["name"] for r in rails):
        raise error(422, f"A rail called {entry['name']} exists already.", "Choose another name.")
    return _with_rails(robot, rails + [entry])


def update_rail(robot, name, fields):
    rails = rails_of(robot["document"])
    index = next((i for i, r in enumerate(rails) if r.get("name") == name), None)
    if index is None:
        raise error(404, f"No rail is called {name!r}.", "Reload the page.")
    old = rails[index]
    entry = rail_entry({**old, **fields, "name": name})
    # The rail's notes stay; its efficiency evidence and relation stay only while the
    # converter they describe (kind, voltage, efficiency) is unchanged.
    if old.get("notes"):
        entry["notes"] = old["notes"]
    same = all(entry.get(k) == old.get(k) for k in ("kind", "output_V", "efficiency"))
    if same:
        for key in ("efficiency_evidence", "relation"):
            if key in old:
                entry[key] = old[key]
    rails[index] = entry
    return _with_rails(robot, rails)


def remove_rail(robot, name):
    if name not in {r.get("name") for r in rails_of(robot["document"])}:
        raise error(404, f"No rail is called {name!r}.", "Reload the page.")
    users = [c.get("name") for c in entries(robot["document"]) if c.get("rail") == name]
    if users:
        raise error(
            409,
            f"Rail {name} still supplies {', '.join(users)}.",
            "Move these devices to another rail first.",
        )
    rails = [r for r in rails_of(robot["document"]) if r.get("name") != name]
    return _with_rails(robot, rails)


def suggested_voltage(supply):
    """A rail voltage inside a device's supply range (a common value when one fits)."""
    low, high = float(supply[0]), float(supply[1])
    for volts in COMMON_RAIL_V:
        if low - 1e-9 <= volts <= high + 1e-9:
            return volts
    return low


def create_compatible_rail(robot, name, output_V=None):
    from .equipment_view import component_supply

    supply = component_supply(robot, name)
    if supply is None:
        raise error(
            422,
            f"{name} has no recorded supply range, so no compatible rail can be proposed.",
            "Choose its rail yourself in the rail selector.",
        )
    volts = (
        require_number(output_V, "Rail output voltage (V)", positive=True)
        if output_V
        else suggested_voltage(supply)
    )
    if not supply[0] - 1e-9 <= volts <= supply[1] + 1e-9:
        raise error(422, f"{volts:g} V is outside the supply range of {name}.", None)
    rails = rails_of(robot["document"])
    existing = next(
        (
            r
            for r in rails
            if r.get("kind", "converter") == "converter"
            and abs(float(r.get("output_V", -1)) - volts) < 1e-9
        ),
        None,
    )
    if existing is None:
        rail_name = _unique(f"rail_{volts:g}V".replace(".", "p"), {r.get("name") for r in rails})
        rails = rails + [{"name": rail_name, "kind": "converter", "output_V": volts}]
        robot = _with_rails(robot, rails)
    else:
        rail_name = existing["name"]
    return set_rail(robot, name, rail_name)


def auto_supply(robot):
    """The application shows no rails: every device is fed by the battery. A device on the
    battery whose recorded supply range excludes the battery's voltage gets a converter rail
    at a voltage inside its range (:func:`create_compatible_rail`; the efficiency stays
    unknown, never invented). Devices without a recorded range, or a battery whose voltage
    range is not known, are left as they are."""
    from ...evidence.runtime import _bus_voltage_range
    from .errors import CONFIG_ERRORS, ApiError
    from .robots import resolve

    try:
        config = resolve(robot["document"])
    except CONFIG_ERRORS:
        return robot
    low, high = _bus_voltage_range(config.get("battery") or {})
    if low is None or high is None:
        return robot
    for comp in config.get("components") or []:
        supply = comp.get("supply_V")
        if comp.get("rail") or not supply or supply[0] is None or supply[1] is None:
            continue
        if supply[0] - 1e-9 <= low and high <= supply[1] + 1e-9:
            continue
        try:
            robot = create_compatible_rail(robot, comp.get("name"))
        except ApiError:
            continue
    return robot


# ---------------------------------------------------------------- user evidence
