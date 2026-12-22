"""Installed-equipment view: states, power per state, rails and supply compatibility.

Power per state is read from the evidence records exactly as the hardware library reads them
(:func:`holoenergy.hardware._state_row`), including the user's own records. Supply
compatibility compares a device's recorded supply range with the voltage of its rail: a
converter's output, or the pack bus range ``[cutoff, maximum OCV]`` the evidence layer uses.
"""

from __future__ import annotations

from ...evidence.runtime import _bus_voltage_range
from .equipment import (
    BUS,
    catalogue_key,
    entries,
    full_name,
)
from .errors import CONFIG_ERRORS, config_failure, error
from .rails import rails_of, suggested_voltage


def _library():
    from .profiles_io import library_cards

    return {(c["kind"], c["id"]): c for c in library_cards()}


def _contains(supply, low, high):
    return supply[0] - 1e-9 <= low and high <= supply[1] + 1e-9


def rail_rows(document, config):
    """Rails as shown in the Rails panel: the pack bus first, then the named rails."""
    low, high = _bus_voltage_range((config or {}).get("battery") or {})
    rows = [
        {
            "name": BUS,
            "label": "Battery pack",
            "kind": "bus",
            "voltage_V": [low, high],
            "efficiency": None,
            "efficiency_note": "no converter",
        }
    ]
    for rail in rails_of(document):
        direct = rail.get("kind") == "direct"
        rows.append(
            {
                "name": rail.get("name"),
                "label": rail.get("name"),
                "kind": "direct" if direct else "converter",
                "voltage_V": [low, high] if direct else [rail.get("output_V")] * 2,
                "efficiency": None if direct else rail.get("efficiency"),
                "efficiency_note": "no converter"
                if direct
                else (
                    "unknown: charged at 1.0, energy reported as a lower bound"
                    if rail.get("efficiency") is None
                    else "user value"
                ),
            }
        )
    return rows


def _compatibility(supply, rail_row, rails):
    if supply is None:
        return {
            "status": "unknown",
            "message": "Supply range not recorded.",
            "compatible_rails": [],
        }
    fits = [
        r["name"]
        for r in rails
        if r["voltage_V"][0] is not None and _contains(supply, *r["voltage_V"])
    ]
    if rail_row is None or rail_row["voltage_V"][0] is None:
        return {"status": "unknown", "message": "Rail voltage not known.", "compatible_rails": fits}
    ok = _contains(supply, *rail_row["voltage_V"])
    need = f"{supply[0]:g}-{supply[1]:g} V" if supply[0] != supply[1] else f"{supply[0]:g} V"
    lo, hi = rail_row["voltage_V"]
    have = f"{lo:.3g}-{hi:.3g} V" if lo != hi else f"{lo:g} V"
    return {
        "status": "ok" if ok else "incompatible",
        "message": f"Needs {need}; {rail_row['label']} supplies {have}.",
        "compatible_rails": fits,
        "suggested_V": None if ok else suggested_voltage(supply),
    }


def installed_view(robot, config):
    """One row per installed instance; ``None`` config (robot does not resolve) gives raw rows."""
    from ...evidence import registry_for
    from ...hardware import _state_row, _worst

    raw = entries(robot["document"])
    resolved = (config or {}).get("components") or []
    rails = rail_rows(robot["document"], config)
    by_name = {r["name"]: r for r in rails}
    try:
        registry = registry_for(config) if config else None
    except CONFIG_ERRORS:
        registry = None
    library = _library()
    rows = []
    for i, comp in enumerate(resolved):
        entry = raw[i] if i < len(raw) else {}
        kind, key = catalogue_key(entry)
        card = library.get((kind, key)) if kind else None
        relation = comp.get("relation", "exact")
        states = []
        if registry is not None:
            for state, spec in (comp.get("states") or {}).items():
                try:
                    states.append(_state_row(registry, relation, state, spec))
                except (KeyError, ValueError):
                    states.append({"state": state, "power_W": None, "grade": None})
        names = [s["state"] for s in states] or list(comp.get("states") or {})
        supported = names + ([] if "OFF" in names else ["OFF"])
        rail = comp.get("rail") or BUS
        supply = comp.get("supply_V")
        user = any(str(s.get("record") or "").startswith("user.") for s in states)
        rows.append(
            {
                "name": comp.get("name"),
                "catalogue": {"kind": kind, "key": key} if kind else None,
                "label": full_name(card)
                if card
                else ("Custom device" if user else comp.get("device") or comp.get("name")),
                "type": (card or {}).get("type") or comp.get("category"),
                "category": _category(card, comp),
                "model_category": comp.get("category"),
                "states": states,
                "supported_states": supported,
                "initial_state": comp.get("initial_state") or supported[0],
                "rail": rail,
                "supply_V": supply,
                "compatibility": _compatibility(supply, by_name.get(rail), rails),
                "grade": _worst([s.get("grade") for s in states])
                if comp.get("status", "configured") == "configured"
                else None,
                "status": comp.get("status", "configured"),
                "provenance": "User supplied" if user else ("Library" if card else "Profile"),
                "modem": comp.get("category") == "communications",
            }
        )
    return rows


def _category(card, comp):
    from .equipment import category_of

    if card:
        return category_of(card)
    return category_of({"type": comp.get("device") or "", "category": comp.get("category")})


def component_supply(robot, name):
    from .robots import resolve

    try:
        config = resolve(robot["document"])
    except CONFIG_ERRORS as exc:
        raise config_failure(exc) from exc
    for comp in config.get("components") or []:
        if comp.get("name") == name:
            return comp.get("supply_V")
    raise error(404, f"No installed equipment is called {name!r}.", "Reload the page.", name)
