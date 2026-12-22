"""Plain wording for messages the engine writes for engineers (configuration keys, evidence
identifiers, "pack bus"). The engine's own text and the saved reports are unchanged; only what
the web application prints is reworded, and the original stays available as technical detail.
"""

from __future__ import annotations

import re

# holoenergy.evidence.runtime.DYNAMICS_SOURCES, in words (no numbers are added).
DYNAMICS_SOURCES = {
    "simulator_literal": "the simulator's own model coefficients",
    "published_measurement": "a published measurement on a physical vehicle",
    "identified_model": "a model identified from vehicle data",
    "proxy": "a different vehicle or condition (proxy)",
    "unsupported": "no supporting source",
}

_SOURCE = re.compile(r"\(source: (\w+)\)")
_SAME_RANGE = re.compile(r"\b(\d+(?:\.\d+)?)-\1 V\b")
_PLACEHOLDER = re.compile(r"^placeholder: ([\w.]+)$")


def config_key(key):
    """``battery.capacity_temperature_curve`` -> ``battery: capacity temperature curve``."""
    head, _, rest = str(key).partition(".")
    words = (rest or head).replace(".", ", ").replace("_", " ")
    return f"{head}: {words}" if rest else words


def source_text(source):
    return DYNAMICS_SOURCES.get(source, str(source).replace("_", " ")) if source else None


def plain(message):
    """The message with identifiers replaced by words; any other text is kept as it is."""
    if not isinstance(message, str):
        return message
    match = _PLACEHOLDER.match(message)
    if match:
        return f"Placeholder value, not calibrated: {config_key(match.group(1))}"
    text = _SOURCE.sub(lambda m: f"(source: {source_text(m.group(1))})", message)
    text = _SAME_RANGE.sub(r"\1 V", text)
    text = text.replace("(pack direct)", "(battery pack, no converter)")
    return text.replace("the pack bus", "the battery pack")


def plain_issue(issue):
    """A readiness issue with a plain ``message`` (the original kept as ``technical``)."""
    if not isinstance(issue, dict) or not isinstance(issue.get("message"), str):
        return issue
    text = plain(issue["message"])
    if text == issue["message"]:
        return issue
    return {**issue, "message": text, "technical": issue.get("technical") or issue["message"]}


# The robot-side scenario note (the robot moves no HoloOcean vehicle) in the application's
# words: the app has no dynamics choice; a robot started from a BlueROV2 base always runs in
# HoloOcean.
NO_VEHICLE = "This robot cannot move in HoloOcean."
NO_VEHICLE_FIX = (
    "On the Robot page choose the BlueROV2 Heavy base, then customise it; a robot imported "
    "without a HoloOcean vehicle cannot be simulated."
)


def plain_robot_note(note):
    """A scenario/robot note with the robot-side message reworded (the original is kept as
    ``technical``)."""
    if not isinstance(note, dict) or note.get("stage") != "robot":
        return note
    return {**note, "message": NO_VEHICLE, "fix": NO_VEHICLE_FIX, "technical": note["message"]}
