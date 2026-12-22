"""Energy assessment of a saved run: does the mission fit in the energy available?

The project stores the user's settings (``project["assessment"]``): the energy requirement
(the battery's rated energy less a reserve, or a fixed energy budget) and the evidence policy
of :func:`holoenergy.decision.assess_energy_requirement` (minimum accepted grade, dynamics
policy, rails whose conversion is treated as verified). The verdict, the supported interval
and the contributions without a published bound all come from that function, applied to the
evidence intervals the run saved; nothing is recomputed or replayed here.
"""

from __future__ import annotations

from .errors import CONFIG_ERRORS, ApiError, error, is_number, plain, require_number
from .results import clean, device_names

GRADES = ("A", "B", "C", "D")
POLICIES = ("conditional", "strict")
RAILS = ("payload", "hotel")
DEFAULTS = {
    "requirement": "battery",
    "requirement_Wh": None,
    "reserve_percent": 0.0,
    "min_grade": None,
    "dynamics_policy": "conditional",
    "assume_verified": [],
}

VERDICT_TEXT = {
    "SUPPORTED_PASS": "Fits: even the highest supported energy stays within the requirement.",
    "SUPPORTED_FAIL": "Does not fit: even the lowest supported energy exceeds the requirement.",
    "INDETERMINATE": "Not decided: the supported energy range crosses the requirement, or has "
    "no upper bound.",
}
# Short wording of holoenergy.evidence.GRADE_MEANING (that dictionary is the definition).
GRADE_TEXT = {
    "A": "exact hardware: experiments or primary manufacturer data",
    "B": "representative real component or closely matching vehicle",
    "C": "literature proxy or incomplete mapping",
    "D": "user-defined, unsupported or unconfigured",
}


def settings_of(project):
    """The project's assessment settings with the defaults filled in; a stored value that no
    longer validates (a hand-edited project file) falls back to the defaults."""
    stored = project.get("assessment")
    if not stored:
        return dict(DEFAULTS)
    try:
        return clean_assessment(stored)
    except ApiError:
        return dict(DEFAULTS)


def settings_arg(value):
    """The ``settings`` argument of the assessment.update op: a mapping (or nothing)."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise error(422, "The assessment settings must be a group of settings.")
    return value


def clean_assessment(value):
    """Validated settings (unknown keys refused, values range-checked)."""
    if not isinstance(value, dict):
        raise error(422, "The assessment settings must be a group of settings.")
    unknown = set(value) - set(DEFAULTS)
    if unknown:
        raise error(422, "Unknown assessment setting.", None, ", ".join(sorted(unknown))[:80])
    out = {**DEFAULTS, **value}
    if out["requirement"] not in ("battery", "budget"):
        raise error(422, "The requirement is the battery's energy or an energy budget.")
    out["reserve_percent"] = require_number(
        out["reserve_percent"], "Battery reserve (%)", minimum=0, maximum=90
    )
    out["requirement_Wh"] = require_number(
        out["requirement_Wh"],
        "Energy budget (Wh)",
        positive=True,
        maximum=1e7,
        allow_none=out["requirement"] == "battery",
    )
    if out["min_grade"] in ("", "any"):
        out["min_grade"] = None
    if out["min_grade"] not in (None, *GRADES):
        raise error(422, "The minimum grade is A, B, C or D.")
    if out["dynamics_policy"] not in POLICIES:
        raise error(422, "The dynamics policy is conditional or strict.")
    verified = out["assume_verified"]
    if not isinstance(verified, list) or any(r not in RAILS for r in verified):
        raise error(422, "Only the payload and hotel conversions can be treated as verified.")
    out["assume_verified"] = sorted(set(verified))
    return out


def rated_energy(report):
    """Rated energy (Wh) of the run's battery, from its saved robot document."""
    from ...config import load_config

    try:
        battery = load_config(data=report["robot"])["battery"]
    except (KeyError, TypeError) + CONFIG_ERRORS:
        return None
    if is_number(battery.get("capacity_Wh")):
        return float(battery["capacity_Wh"])
    if is_number(battery.get("capacity_Ah")) and is_number(battery.get("nominal_voltage_V")):
        return float(battery["capacity_Ah"]) * float(battery["nominal_voltage_V"])
    return None


def requirement(report, settings):
    """``{basis, rated_Wh, reserve_percent, requirement_Wh, text}``; ``requirement_Wh`` is
    ``None`` when the battery's rated energy is unknown."""
    rated = rated_energy(report)
    if settings["requirement"] == "budget":
        return {
            "basis": "budget",
            "rated_Wh": rated,
            "reserve_percent": None,
            "requirement_Wh": settings["requirement_Wh"],
            "text": "your energy budget",
        }
    reserve = settings["reserve_percent"]
    value = None if rated is None else rated * (1 - reserve / 100)
    return {
        "basis": "battery",
        "rated_Wh": rated,
        "reserve_percent": reserve,
        "requirement_Wh": value,
        "text": f"battery energy less a {reserve:g} % reserve" if reserve else "battery energy",
    }


def dynamics_text(note):
    """Plain wording of the dynamics note of :func:`holoenergy.decision.assess_energy_requirement`."""
    note = str(note or "")
    if note.startswith("excluded"):
        return (
            "counted as the simulator computed it; the uncertainty of the vehicle dynamics "
            "is not in the range"
        )
    if note.startswith("strict"):
        return "no upper bound until the vehicle dynamics are validated"
    return note


def _label(key, names):
    """``(what, why)`` in plain words for an entry of the open / unknown lists of the evidence
    intervals; ``why`` is ``None`` when the side of the missing bound says it."""
    if key == "dynamics:propulsion":
        return "Propulsion", "vehicle dynamics not validated (strict policy)"
    if key.startswith("conversion:"):
        return f"Conversion losses, {key.split(':', 1)[1]} rail", "efficiency not verified"
    device, _, state = key.rpartition(".")
    if not device:
        return key, None
    shown = names.get(device, device)
    if state == "supply_conversion":
        return f"{shown}, supply converter", "efficiency not verified"
    if state == "unconfigured":
        return shown, "no power value configured"
    return f"{shown} ({state})", None


SIDE_TEXT = {
    frozenset({"unknown"}): "value unknown",
    frozenset({"high", "low"}): "no published bound",
    frozenset({"high"}): "no upper bound",
    frozenset({"low"}): "no lower bound",
}


def blocking(outcome, names):
    """The contributions that keep the verdict from being supported, one row each."""
    rows = {}
    for side, keys in (
        ("high", outcome["open_high"]),
        ("unknown", outcome["unknown_contributions"]),
        ("low", outcome["open_low"]),
    ):
        for key in keys:
            what, why = _label(key, names)
            row = rows.setdefault(key, {"key": key, "label": what, "why": why, "sides": []})
            if side not in row["sides"]:
                row["sides"].append(side)
    out = []
    for row in rows.values():
        sides = frozenset(row["sides"])
        side_text = SIDE_TEXT.get(sides) or SIDE_TEXT[frozenset({"unknown"})]
        why = row.pop("why")
        out.append({**row, "text": why or side_text})
    return out


def grade_view(report):
    evidence = report.get("evidence") or {}
    shares = evidence.get("share_percent") or {}
    energy = evidence.get("energy_Wh") or {}
    return [
        {
            "grade": g,
            "meaning": GRADE_TEXT[g],
            "percent": clean(shares.get(g), 100),
            "energy_Wh": clean(energy.get(g)),
        }
        for g in GRADES
    ]


def assess(report, settings):
    """The assessment view of one saved run under the given settings."""
    from ...decision import assess_energy_requirement

    need = requirement(report, settings)
    intervals = (report.get("intervals") or {}).get("terminal_energy_Wh") or {}
    view = {
        "settings": settings,
        "requirement": need,
        "grades": grade_view(report),
        "upper_bound_share_percent": clean(
            (report.get("evidence") or {}).get("upper_bound_share_percent"), 100
        ),
        "nominal_Wh": clean(intervals.get("nominal") or report.get("terminal_energy_Wh")),
        "partial": bool(report.get("partial")) or report.get("completed") is False,
    }
    if need["requirement_Wh"] is None:
        return plain(
            {
                **view,
                "verdict": None,
                "text": "Not assessed: the battery's rated energy is not known. "
                "Use an energy budget instead.",
            }
        )
    try:
        outcome = assess_energy_requirement(
            report,
            need["requirement_Wh"],
            min_grade=settings["min_grade"],
            dynamics_policy=settings["dynamics_policy"],
            assume_verified=tuple(settings["assume_verified"]),
        ).to_dict()
    except CONFIG_ERRORS as exc:
        return plain(
            {
                **view,
                "verdict": None,
                "text": "Not assessed: this run was saved without the evidence intervals.",
                "technical": f"{type(exc).__name__}: {exc}",
            }
        )
    return plain(
        {
            **view,
            "verdict": outcome["verdict"],
            "text": VERDICT_TEXT[outcome["verdict"]],
            "nominal_Wh": clean(outcome["nominal_Wh"]),
            "nominal_pass": outcome["nominal_pass"],
            "supported_low_Wh": clean(outcome["supported_low_Wh"]),
            "supported_high_Wh": clean(outcome["supported_high_Wh"]),
            "upper_bound_contribution_Wh": clean(outcome["upper_bound_contribution_Wh"]),
            "blocking": blocking(outcome, device_names(report)),
            "assumptions": outcome["assumptions"],
            "dynamics": dynamics_text(outcome["dynamics"]),
        }
    )
