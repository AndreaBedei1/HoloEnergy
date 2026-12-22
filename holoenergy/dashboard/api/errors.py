"""Errors, JSON-safety and input checks shared by every API module.

Every refusal is an :class:`ApiError` carrying a plain-language ``summary``, an optional
``fix`` and the ``technical`` message; the server sends it as ``{"error": payload}`` and never
a stack trace.
"""

from __future__ import annotations

import math
import re

from ..._validation import ConfigurationError

# Largest power a custom component may declare: far above any marine-robot payload, and it keeps
# typing slips such as 1e308 W out of the model.
MAX_COMPONENT_POWER_W = 1e6
MAX_YAML_NODES = 200_000
MAX_TEXT_BYTES = 2_000_000
SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")
STATE_NAME = re.compile(r"^[A-Z0-9_]+$")
IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")


class ApiError(Exception):
    def __init__(self, status, payload):
        super().__init__(payload.get("summary", "error"))
        self.status = status
        self.payload = payload


def plain(value):
    """JSON-safe copy: non-finite floats (NaN and infinities are not JSON) become ``None``."""
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if hasattr(value, "item") and callable(value.item) and not isinstance(value, (str, bytes)):
        return plain(value.item())
    return value


sanitize = plain


def is_number(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def error(status, summary, fix=None, technical=None, **extra):
    return ApiError(
        status, {"summary": summary, "fix": fix, "technical": technical or summary, **extra}
    )


# Fix hints for configuration messages that holoenergy.preflight.humanize leaves without one.
_EXTRA_FIXES = (
    (
        re.compile(r"thrust_N has \d+ values; the robot has \d+ actuators"),
        "Give one thrust value per actuator: open Mission, expand Propulsion for this phase and "
        "fill every actuator (missing values are zero), or remove the phase's propulsion.",
    ),
)


def with_fix(payload):
    if not isinstance(payload, dict) or payload.get("fix"):
        return payload
    text = str(payload.get("technical") or payload.get("summary") or "")
    for pattern, fix in _EXTRA_FIXES:
        if pattern.search(text):
            return {**payload, "fix": fix}
    return payload


def humanize(exc):
    from ...preflight import humanize as _humanize

    return with_fix(_humanize(exc))


CONFIG_ERRORS = (ConfigurationError, ValueError, TypeError, KeyError, AttributeError)


def config_failure(exc):
    """ApiError (422) for an exception raised while resolving a configuration or mission."""
    if isinstance(exc, (ConfigurationError, ValueError)):
        return ApiError(422, humanize(exc))
    return error(
        422,
        "The robot or mission document has a missing value or a value of the wrong type.",
        "Check the setting named in the technical detail, or reload a template.",
        f"{type(exc).__name__}: {exc}",
    )


_ROBOT_MAPPINGS = (
    "battery",
    "vehicle",
    "simulation",
    "environment",
    "thermal",
    "actuation",
    "hotel_load",
    "evidence",
)
_ROBOT_LISTS = ("actuators", "rails", "components")


def check_profiles(value, where="robot"):
    """The web application reads packaged profiles only: a file path in a document could
    make the server read (and echo) any local file."""
    if isinstance(value, dict):
        ref = value.get("profile")
        if ref is not None and not (isinstance(ref, str) and ref.startswith("package:")):
            raise error(
                422,
                "Only packaged profiles (package:...) can be referenced in the web application.",
                "Copy the profile's settings into the document, or load the file from Python.",
                f"{where}.profile is not a package reference",
            )
        for key, item in value.items():
            check_profiles(item, f"{where}.{key}")
    elif isinstance(value, list):
        for i, item in enumerate(value):
            check_profiles(item, f"{where}[{i}]")


def check_robot_shape(robot):
    """Plain-language rejection of wrongly typed top-level sections (e.g. ``battery: 5``)."""
    check_profiles(robot)
    for key in _ROBOT_MAPPINGS:
        if key in robot and not isinstance(robot[key], dict):
            raise error(
                422,
                f"The robot's '{key}' section must be a group of settings, not a single "
                f"{type(robot[key]).__name__} value.",
                f"Write '{key}:' followed by indented settings (for the battery, for example "
                "'profile: package:batteries/...'), or choose it again on the Robot page.",
                f"{key}: expected a mapping, got {type(robot[key]).__name__}",
            )
    for key in _ROBOT_LISTS:
        if key in robot and not isinstance(robot[key], list):
            raise error(
                422,
                f"The robot's '{key}' section must be a list.",
                f"Write each entry of '{key}' on its own line starting with '- '.",
                f"{key}: expected a list, got {type(robot[key]).__name__}",
            )
        for i, item in enumerate(robot.get(key) or []):
            if not isinstance(item, dict):
                raise error(
                    422,
                    f"Entry {i + 1} of the robot's '{key}' must be a group of settings.",
                    "Give the entry its settings (for example 'name:' and 'profile:').",
                    f"{key}[{i}]: expected a mapping, got {type(item).__name__}",
                )


def require_mapping(body, key):
    value = body.get(key) if isinstance(body, dict) else None
    if not isinstance(value, dict):
        raise error(400, f"'{key}' must be an object", None, f"missing or invalid {key}")
    return value


def require_robot(body):
    robot = require_mapping(body, "robot")
    check_robot_shape(robot)
    return robot


def require_number(value, label, *, minimum=None, maximum=None, positive=False, allow_none=False):
    """A finite number from user input (strings accepted), refused in plain language."""
    if value is None or (isinstance(value, str) and not value.strip()):
        if allow_none:
            return None
        raise error(422, f"{label} is required.", f"Enter {label.lower()} as a number.", label)
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise error(
            422, f"{label} is not a number.", "Enter a number, for example 2.5.", repr(value)
        ) from exc
    if isinstance(value, bool) or not math.isfinite(number):
        raise error(422, f"{label} must be a finite number.", "Enter a finite value.", repr(value))
    if positive and number <= 0:
        raise error(422, f"{label} must be greater than zero.", None, repr(value))
    if minimum is not None and number < minimum:
        raise error(422, f"{label} must be at least {minimum:g}.", None, repr(value))
    if maximum is not None and number > maximum:
        raise error(422, f"{label} must be at most {maximum:g}.", None, repr(value))
    return number


def require_identifier(value, label):
    text = str(value or "").strip()
    if not IDENTIFIER.match(text):
        raise error(
            422,
            f"{label} may only use letters, digits and underscores and must start with a letter.",
            "Use a name such as camera_front or H1 (at most 64 characters).",
            repr(text[:80]),
        )
    return text


def require_text(value, label, *, max_length=120, allow_empty=False):
    text = str(value if value is not None else "").strip()
    if not text and not allow_empty:
        raise error(422, f"{label} is empty.", f"Enter a {label.lower()}.", label)
    if len(text) > max_length or any(ord(c) < 32 for c in text):
        raise error(
            422,
            f"{label} is too long or contains control characters.",
            f"Use at most {max_length} printable characters.",
            repr(text[:80]),
        )
    return text
