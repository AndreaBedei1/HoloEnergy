"""Custom hardware: the user's own device with a power or current per state. Provenance
defaults to "user supplied" (grade D, relation user); a documented source keeps the stricter
rules of :func:`holoenergy.robot.user_component`."""

from __future__ import annotations

import math
import re

from .equipment import CATEGORIES, PROFILE_CATEGORY, STANDARD_STATES
from .errors import (
    CONFIG_ERRORS,
    MAX_COMPONENT_POWER_W,
    STATE_NAME,
    config_failure,
    error,
    is_number,
    require_identifier,
)
from .rails import rails_of

URL = re.compile(r"^https?://[A-Za-z0-9.-]+(:\d{1,5})?(/\S*)?$")

SOURCE_TYPES = ("user_supplied", "datasheet", "measurement", "paper", "dataset", "assumption")


def _power(state, value, label="power"):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        watts = float(value)
    except (TypeError, ValueError) as exc:
        raise error(
            422,
            f"The {label} of state {state} is not a number.",
            "Enter a number, for example 2.5, or leave it empty if unknown.",
            repr(value),
        ) from exc
    if isinstance(value, bool) or not math.isfinite(watts):
        raise error(
            422,
            f"The {label} of state {state} must be a finite number.",
            "Enter a measured or published value, or leave it empty if unknown.",
            repr(value),
        )
    if watts < 0:
        raise error(
            422,
            f"The {label} of state {state} is negative ({watts:g}); a load draws power.",
            "Enter what the device draws as a positive number.",
            repr(value),
        )
    if label == "power" and watts > MAX_COMPONENT_POWER_W:
        raise error(
            422,
            f"The power of state {state} ({watts:g} W) is above {MAX_COMPONENT_POWER_W:g} W, "
            "which no robot component draws.",
            "Check the unit: the field takes watts (W), not milliwatts.",
            repr(value),
        )
    return watts


def parse_states(states):
    """``{"ACTIVE": watts}`` from ``{"Active": 2.5}``; names checked, powers finite >= 0."""
    if not isinstance(states, dict) or not states:
        raise error(400, "Give at least one state with its power in W.", None, "states missing")
    parsed = {}
    for key, value in states.items():
        name = str(key).strip().upper()
        if not name:
            raise error(
                422,
                "A state has no name.",
                "Name each state, for example ACTIVE or IDLE.",
                repr(key),
            )
        if not STATE_NAME.match(name):
            raise error(
                422,
                f"The state name {name!r} may only use letters, digits and underscores.",
                "Use a name such as ACTIVE, IDLE or PING_10HZ.",
                repr(key),
            )
        if name in parsed:
            raise error(
                422,
                f"The state {name} is given twice.",
                "Give each state a different name.",
                repr(key),
            )
        parsed[name] = _power(name, value)
    return parsed


def _supply(value):
    if value in (None, "", []):
        return None
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 2
        or not all(is_number(v) and v > 0 for v in value)
    ):
        raise error(
            422,
            "The supply range must be two positive voltages (low, high).",
            "Enter it as for example [5, 5] or leave it empty.",
            repr(value)[:80],
        )
    low, high = float(value[0]), float(value[1])
    if low > high:
        raise error(422, "The lowest supply voltage is above the highest.", "Swap the two values.")
    return [low, high]


def _url(value):
    """``http(s)://host/...`` with a host, else a plain refusal."""
    url = str(value or "").strip() or None
    if url is not None and (not URL.match(url) or len(url) > 500):
        raise error(
            422,
            "The source link must be a full web address (http:// or https:// and a host).",
            "Paste the full address of the datasheet or paper, or give its DOI instead.",
            repr(url[:200]),
        )
    return url


def custom_states(rows, supply):
    """States from dialog rows ``{state, power_W | current_A}``; current x supply voltage."""
    if not isinstance(rows, list) or not rows:
        raise error(422, "Give at least one state.", "Add a state and its power or current.")
    states = {}
    for row in rows:
        state = str((row or {}).get("state") or "").strip().upper()
        power = (row or {}).get("power_W")
        current = (row or {}).get("current_A")
        has_power = power not in (None, "")
        has_current = current not in (None, "")
        if has_power and has_current:
            raise error(
                422, f"State {state or '?'}: give the power or the current, not both.", None
            )
        if has_current:
            amps = _power(state, current, "current")
            if supply is None or supply[0] != supply[1]:
                raise error(
                    422,
                    f"State {state}: a current needs one supply voltage to give a power.",
                    "Enter a single supply voltage (low = high), or enter the power in W.",
                )
            power = amps * supply[0]
        if state in states:
            raise error(
                422, f"The state {state} is given twice.", "Give each state a different name."
            )
        states[state] = power
    return parse_states(states)


def custom_hardware(robot, body):
    """User hardware: provenance defaults to 'user supplied' (grade D, relation user)."""
    from ...robot import user_component

    name = require_identifier(body.get("name"), "Device name")
    category = body.get("category") or "auxiliary"
    if category not in dict(CATEGORIES):
        raise error(422, "Choose a category from the list.", None, repr(category))
    supply = _supply(body.get("supply_V"))
    states = custom_states(body.get("states"), supply)
    missing = [state for state, watts in states.items() if watts is None]
    if missing:
        # A state without a value would leave the part out of the energy model (and the
        # application does not show such parts), so every state needs its consumption.
        raise error(
            422,
            f"State {missing[0]} has no power or current.",
            "Enter what the part draws in each state, or remove the state.",
            f"states without a value: {', '.join(missing)}",
        )
    initial = str(body.get("initial_state") or next(iter(states))).upper()
    if initial not in states and initial != "OFF":
        raise error(422, f"The initial state {initial} is not one of the device's states.", None)
    if initial != "OFF" and states.get(initial) is None:
        raise error(
            422,
            f"The initial state {initial} has no power value.",
            "Enter its power or current, or choose another initial state.",
        )
    source = body.get("source") or {}
    if not isinstance(source, dict):
        raise error(422, "The provenance must be a group of fields.", None, type(source).__name__)
    source_type = source.get("type") or "user_supplied"
    if source_type not in SOURCE_TYPES:
        raise error(
            422, "Unknown source type.", "Choose one of the listed source types.", repr(source_type)
        )
    url = _url(source.get("url"))
    rail = str(body.get("rail") or "")
    if rail and rail not in {r.get("name") for r in rails_of(robot["document"])}:
        raise error(
            422, f"There is no rail called {rail!r}.", "Choose an existing rail or the pack bus."
        )
    try:
        made = user_component(
            name,
            PROFILE_CATEGORY.get(category, "sensors"),
            states,
            source_type=source_type,
            citation=source.get("citation") or None,
            locator=source.get("locator") or None,
            rail=rail or None,
            supply_V=supply,
            doi=str(source.get("doi") or "").strip() or None,
            url=url,
        )
    except CONFIG_ERRORS as exc:
        raise config_failure(exc) from exc
    component = dict(made["component"])
    if initial in (component.get("states") or {}) or initial == "OFF":
        component["initial_state"] = initial
    if source_type == "user_supplied":
        noted = [
            f"{label}: {str(source.get(key)).strip()[:200]}"
            for key, label in (("citation", "reference"), ("url", "link"), ("doi", "DOI"))
            if str(source.get(key) or "").strip()
        ]
        if noted:  # recorded with the device; the values stay user supplied (grade D)
            component["notes"] = "User supplied; " + "; ".join(noted)
    return {**made, "component": component}


def legacy_custom_component(body):
    """``POST /api/component/custom`` (kept): ``{name, states: {STATE: W}, source_type, ...}``."""
    from ...robot import user_component

    parsed = parse_states(body.get("states"))
    supply = _supply(body.get("supply_V"))
    url = _url(body.get("url"))
    try:
        return user_component(
            str(body.get("name", "")).strip(),
            body.get("category", "sensors"),
            parsed,
            source_type=body.get("source_type", "user_supplied"),
            citation=body.get("citation"),
            locator=body.get("locator"),
            rail=body.get("rail") or None,
            supply_V=supply,
            doi=str(body.get("doi") or "").strip() or None,
            url=url,
        )
    except CONFIG_ERRORS as exc:
        raise config_failure(exc) from exc


def standard_states():
    return list(STANDARD_STATES)


def require_state_name(value):
    name = str(value or "").strip().upper()
    if not STATE_NAME.match(name):
        raise error(422, "State names use letters, digits and underscores.", None, repr(value))
    return name
