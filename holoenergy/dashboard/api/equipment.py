"""Equipment stage: catalogue, installed instances, custom hardware and supply rails.

The catalogue lists whatever :func:`holoenergy.hardware.hardware_library` returns (components
and modems; propulsion and batteries belong to the Robot stage). Installed equipment lives in
the robot document's ``components`` list (the YAML schema); a modem is installed as a
``communications`` component carrying the modem profile's own state records.
"""

from __future__ import annotations

import copy
import re

from ...catalog import components as component_files
from ...catalog import modems as modem_files
from .errors import error, require_identifier
from .profiles_io import key_of, raw_profile

CATEGORIES = (
    ("sonar", "Sonar"),
    ("dvl", "DVL"),
    ("imu", "IMU / AHRS / INS"),
    ("gnss", "GNSS"),
    ("depth", "Depth, CTD, temperature"),
    ("cameras", "Cameras"),
    ("lighting", "Lighting"),
    ("computing", "Computing"),
    ("acoustic", "Acoustic comms"),
    ("optical", "Optical comms"),
    ("rf", "RF / EM comms"),
    ("converters", "Converters"),
    ("auxiliary", "Auxiliary"),
)
_RULES = (
    (r"acoustic modem", "acoustic"),
    (r"optical", "optical"),
    (r"\brf\b|\bem modem|radio", "rf"),
    (r"sonar|echosounder|altimeter", "sonar"),
    (r"\bdvl\b", "dvl"),
    (r"positioning|usbl", "auxiliary"),
    (r"imu|ahrs|\bins\b|gyro", "imu"),
    (r"gnss|gps", "gnss"),
    (r"depth|pressure|ctd|temperature", "depth"),
    (r"camera", "cameras"),
    # Word boundary: "Flight controller" (Navigator) is computing, not lighting.
    (r"\blights?\b|lamp|lumen", "lighting"),
    (r"computer|controller|processor", "computing"),
    (r"converter|dc/dc|regulator|bec", "converters"),
)
# Profile category of a custom device chosen by its catalogue category (model categories).
PROFILE_CATEGORY = {
    "computing": "compute",
    "acoustic": "communications",
    "optical": "communications",
    "rf": "communications",
    "lighting": "auxiliaries",
    "converters": "auxiliaries",
    "auxiliary": "auxiliaries",
}
STANDARD_STATES = ("OFF", "STANDBY", "IDLE", "ACTIVE", "SLEEP", "TRANSMIT", "RECEIVE")
COMMON_RAIL_V = (3.3, 5.0, 12.0, 15.0, 19.0, 24.0, 28.0, 48.0)
BUS = ""  # the pack bus: components without a rail (the model's legacy payload rail)


def category_of(card):
    text = f"{card.get('type', '')}".lower()
    for pattern, key in _RULES:
        if re.search(pattern, text):
            return key
    return {"compute": "computing", "communications": "acoustic"}.get(
        card.get("category"), "auxiliary"
    )


def has_power(card):
    """A catalogue item the energy model can use: at least one state with a power value."""
    states = card.get("states") or []
    return card.get("energy_model", "available") == "available" and any(
        s.get("power_W") is not None or s.get("max_W") is not None for s in states
    )


def catalogue():
    """Catalogue rows for the browser (no propulsion, no batteries, and no item without a
    power value: the energy model would exclude it)."""
    from .profiles_io import library_cards

    rows = []
    for card in library_cards():
        if card["kind"] not in ("component", "modem") or not has_power(card):
            continue
        rows.append(
            {
                "id": card["id"],
                "kind": card["kind"],
                "name": full_name(card),
                "manufacturer": card.get("manufacturer"),
                "model": card.get("model"),
                "type": card.get("type"),
                "category": category_of(card),
                "states": card.get("states", []),
                "supply_V": card.get("supply_V"),
                "power_range_W": card.get("power_range_W"),
                "grade": card.get("grade"),
                "relation": card.get("relation"),
                "energy_model": card.get("energy_model"),
                "simulation": card.get("simulation"),
                "upper_bound": card.get("upper_bound"),
                "source_count": len(card.get("sources") or []),
            }
        )
    counts = {key: sum(r["category"] == key for r in rows) for key, _ in CATEGORIES}
    return {
        "items": rows,
        "categories": [{"key": k, "label": label, "count": counts[k]} for k, label in CATEGORIES],
        "standard_states": list(STANDARD_STATES),
    }


def full_name(card):
    maker, model = card.get("manufacturer"), str(card.get("model") or card.get("id"))
    return f"{maker} {model}" if maker and not model.startswith(maker) else model


# ---------------------------------------------------------------- installed instances


def entries(document):
    """Explicit components list of a robot document (inherited from the profile if absent)."""
    if "components" in document:
        return copy.deepcopy(document["components"])
    if "profile" in document:
        return copy.deepcopy(raw_profile(document["profile"]).get("components") or [])
    return []


def _with_components(robot, items):
    document = copy.deepcopy(robot["document"])
    document["components"] = items
    return {**robot, "document": document}


def _unique(name, taken):
    stem = re.sub(r"[^A-Za-z0-9_]", "_", name).strip("_") or "device"
    if not stem[0].isalpha():
        stem = f"d_{stem}"
    candidate, n = stem, 2
    while candidate in taken:
        candidate, n = f"{stem}_{n}", n + 1
    return candidate


def _names(robot):
    from .robots import resolve

    try:
        return {c.get("name") for c in resolve(robot["document"]).get("components") or []}
    except Exception:  # noqa: BLE001 - names from the raw list when the robot does not resolve
        return {c.get("name") for c in entries(robot["document"])}


def add_item(robot, kind, key):
    """Append one instance of a catalogue item with a unique name (no rail: the pack bus)."""
    items = entries(robot["document"])
    taken = _names(robot) | {c.get("name") for c in items}
    if kind == "component":
        files = component_files()
        if key not in files:
            raise error(404, f"Unknown catalogue item {key!r}.", "Choose an item from the list.")
        ref = "package:" + files[key]
        base = raw_profile(ref).get("name") or key
        items.append({"profile": ref, "name": _unique(base, taken)})
    elif kind == "modem":
        files = modem_files()
        if key not in files:
            raise error(404, f"Unknown modem {key!r}.", "Choose a modem from the list.")
        items.append(modem_entry(key, files[key], _unique("modem", taken)))
    else:
        raise error(400, "Only components and modems are added here.", None, repr(kind))
    return _with_components(robot, items), items[-1]["name"]


def modem_entry(key, path, name):
    data = raw_profile("package:" + path)
    entry = {
        "name": name,
        "category": "communications",
        "device": data.get("name") or key,
        "states": copy.deepcopy(data.get("states") or {}),
        "initial_state": data.get("idle_state") or next(iter(data.get("states") or {"OFF": 0})),
        "notes": f"{data.get('medium', '')} modem".strip(),
    }
    for field in ("relation", "supply_V", "includes"):
        if data.get(field) is not None:
            entry[field] = copy.deepcopy(data[field])
    return entry


def _find(items, name):
    for i, item in enumerate(items):
        if item.get("name") == name or (
            "name" not in item and raw_profile(item["profile"]).get("name") == name
        ):
            return i
    raise error(404, f"No installed equipment is called {name!r}.", "Reload the page.", name)


def remove_item(robot, name):
    items = entries(robot["document"])
    del items[_find(items, name)]
    out = _with_components(robot, items)
    return _drop_user_evidence(out, name)


def rename_item(robot, name, new_name):
    new_name = require_identifier(new_name, "Equipment name")
    items = entries(robot["document"])
    if new_name != name and new_name in _names(robot):
        raise error(
            422, f"Another device is already called {new_name}.", "Choose a different name."
        )
    i = _find(items, name)
    item = {**items[i], "name": new_name}
    old_prefix, new_prefix = f"user.{name}.", f"user.{new_name}."
    states = item.get("states")
    if isinstance(states, dict):  # the device's own records follow its name
        item["states"] = {
            s: {**spec, "evidence": new_prefix + spec["evidence"][len(old_prefix) :]}
            if isinstance(spec, dict) and str(spec.get("evidence", "")).startswith(old_prefix)
            else spec
            for s, spec in states.items()
        }
    items[i] = item
    out = _with_components(robot, items)
    document = copy.deepcopy(out["document"])
    evidence = document.get("evidence")
    if isinstance(evidence, dict):
        evidence["records"] = [
            {**r, "id": new_prefix + r["id"][len(old_prefix) :], "component": new_name}
            if str(r.get("id", "")).startswith(old_prefix)
            else r
            for r in evidence.get("records", [])
        ]
        for source in evidence.get("sources", []):
            if source.get("id") == f"USER-{name}":
                source["id"] = f"USER-{new_name}"
        for record in evidence.get("records", []):
            if record.get("sources") == [f"USER-{name}"]:
                record["sources"] = [f"USER-{new_name}"]
    return {**out, "document": document}


def set_initial_state(robot, name, state, supported):
    if state not in supported:
        raise error(
            422,
            f"{name} has no state {state!r}.",
            "Choose one of the states listed for this device.",
            f"supported: {sorted(supported)}",
        )
    items = entries(robot["document"])
    i = _find(items, name)
    items[i] = {**items[i], "initial_state": state}
    return _with_components(robot, items)


def set_rail(robot, name, rail):
    from .rails import rails_of

    rails = {r.get("name") for r in rails_of(robot["document"])}
    if rail and rail not in rails:
        raise error(
            422,
            f"There is no rail called {rail!r}.",
            "Create the rail in the Rails panel first, or use 'Create compatible rail'.",
            f"rails: {sorted(rails)}",
        )
    items = entries(robot["document"])
    i = _find(items, name)
    item = {k: v for k, v in items[i].items() if k != "rail"}
    if rail:
        item["rail"] = rail
    items[i] = item
    return _with_components(robot, items)


# ---------------------------------------------------------------- rails


def _drop_user_evidence(robot, name):
    document = copy.deepcopy(robot["document"])
    evidence = document.get("evidence")
    if not evidence:
        return robot
    prefix = f"user.{name}."
    evidence["records"] = [
        r for r in evidence.get("records", []) if not str(r.get("id", "")).startswith(prefix)
    ]
    evidence["sources"] = [s for s in evidence.get("sources", []) if s.get("id") != f"USER-{name}"]
    for key in ("records", "sources"):
        if not evidence[key]:
            del evidence[key]
    document["evidence"] = evidence
    if not evidence:
        del document["evidence"]
    return {**robot, "document": document}


def install_custom(robot, made):
    """Append the result of :func:`holoenergy.robot.user_component` to the robot document."""
    name = made["component"]["name"]
    if name in _names(robot):
        raise error(422, f"Another device is already called {name}.", "Choose a different name.")
    known = {r.get("id") for r in (robot["document"].get("evidence") or {}).get("records", [])}
    clash = sorted(known & {r["id"] for r in made["records"]})
    if clash:
        raise error(
            422,
            f"Evidence records {', '.join(clash)} exist already.",
            "Choose another device name.",
        )
    items = entries(robot["document"]) + [made["component"]]
    out = _with_components(robot, items)
    document = copy.deepcopy(out["document"])
    evidence = dict(document.get("evidence") or {})
    evidence["sources"] = list(evidence.get("sources", [])) + made["sources"]
    evidence["records"] = list(evidence.get("records", [])) + made["records"]
    evidence = {k: v for k, v in evidence.items() if v != []}
    if evidence:
        document["evidence"] = evidence
    return {**out, "document": document}


def catalogue_key(entry):
    """``(kind, key)`` of an installed entry in the catalogue, ``(None, None)`` if custom."""
    key = key_of(entry.get("profile"), "components")
    if key:
        return "component", key
    device = entry.get("device")
    if entry.get("category") == "communications" and device:
        candidate = str(device).replace("_", "-")
        if candidate in modem_files():
            return "modem", candidate
    return None, None
