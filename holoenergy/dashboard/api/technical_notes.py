"""Technical notes of a saved run, as a Markdown document generated on demand.

The application keeps provenance and evidence commentary off the screen (grades, evidence
intervals, interpretation limits, scientific warnings, placeholder and proxy notes). This
module writes all of it for one run into a document the user downloads from Results
("Download technical notes"). Every statement comes from the saved report or from the
pre-flight check of the run's own robot; nothing is computed anew and no value is added.
"""

from __future__ import annotations

from . import wording
from .errors import is_number
from .results import clean, evidence_view, prescribed_propulsion, provenance_view

GRADE_WORDS = {
    "A": "measured or exact",
    "B": "representative",
    "C": "proxy",
    "D": "user value or assumption",
}


def _num(value, unit=""):
    if not is_number(value):
        return "unavailable"
    shown = clean(value)
    text = f"{shown:.4g}"
    return f"{text} {unit}".strip()


def _item(value):
    """One list entry in words: a mapping is ``name (key: value, ...)``, never an object."""
    if isinstance(value, dict):
        head = value.get("component") or value.get("subject") or value.get("name")
        rest = [
            f"{k.replace('_', ' ')}: {_item(v)}"
            for k, v in value.items()
            if k not in ("component", "subject", "name") and v not in (None, "", [], {})
        ]
        if head is None:
            return "; ".join(rest) or "-"
        return f"{head} ({'; '.join(rest)})" if rest else str(head)
    if isinstance(value, (list, tuple)):
        return ", ".join(_item(v) for v in value) or "-"
    if is_number(value):
        return _num(value)
    return wording.plain(str(value))


def _section(title, lines):
    lines = [line for line in lines if line is not None]
    return [f"## {title}", "", *(lines or ["None."]), ""]


def _bullets(values):
    return [f"- {_item(v)}" for v in values]


def _overview(report, run_file):
    p = provenance_view(report)
    rows = [
        ("Run file", run_file),
        ("Label", report.get("label")),
        ("Dynamics", p["label"]),
        ("Completed", "yes" if p["completed"] else "no (stopped: partial result)"),
        ("HoloOcean mode", p["mode"]),
        ("World", p["world"]),
        ("HoloEnergy version", p["holoenergy_version"]),
        ("HoloOcean version", p["holoocean_version"] or "not used"),
        ("Fidelity level", (report.get("provenance") or {}).get("fidelity_level")),
    ]
    return _section("Run", [f"- {k}: {v}" for k, v in rows if v not in (None, "")])


def _evidence(report):
    e = evidence_view(report)
    interval = e["interval"]
    raw = report.get("evidence") if isinstance(report.get("evidence"), dict) else {}
    high = "open (unknown contributions)" if interval["high"] is None else _num(interval["high"])
    lines = [
        f"Terminal energy {_num(interval['nominal'], 'Wh')}; range supported by the evidence "
        f"{_num(interval['low'], 'Wh')} to {high}{' Wh' if interval['high'] is not None else ''}.",
        "",
    ]
    if interval["open_high"]:
        lines.append(f"- Open above: {_item(interval['open_high'])}")
    if interval["open_low"]:
        lines.append(f"- Open below: {_item(interval['open_low'])}")
    lines += ["", "| Evidence grade | Meaning | Share of energy (%) |", "|---|---|---|"]
    for row in e["shares"]:
        share = "unavailable" if row["percent"] is None else f"{row['percent']:.3g}"
        lines.append(f"| {row['grade']} | {GRADE_WORDS[row['grade']]} | {share} |")
    lines.append("")
    if raw.get("definition"):
        lines.append(f"Grades: {raw['definition']}")
    if is_number(raw.get("upper_bound_share_percent")):
        lines.append(
            f"- {_num(raw['upper_bound_share_percent'])} % of the energy uses a published "
            f"maximum as its value ({raw.get('upper_bound_meaning') or 'an upper bound'})."
        )
    voltage = raw.get("voltage_dependence")
    if isinstance(voltage, dict) and voltage.get("note"):
        lines.append(f"- Battery voltage: {voltage['note']}.")
    for name, grade in sorted((raw.get("actuator_grades") or {}).items()):
        lines.append(f"- Actuator {name}: grade {grade}.")
    dyn = e["dynamics"]
    if isinstance(dyn, dict):
        lines.append(
            f"- Dynamics evidence: validation {dyn.get('validation') or 'absent'}"
            + (
                f", source: {dyn.get('source_text') or dyn.get('source')}"
                if dyn.get("source")
                else ""
            )
            + "."
        )
    if raw.get("excluded_from_coverage"):
        lines.append(f"- Not covered by the grades: {raw['excluded_from_coverage']}.")
    return _section("Evidence intervals and grades", lines)


def _battery(report):
    robot = report.get("robot") if isinstance(report.get("robot"), dict) else {}
    section = robot.get("battery") if isinstance(robot.get("battery"), dict) else {}
    profile = str(section.get("profile") or "")
    metadata = section.get("metadata") if isinstance(section.get("metadata"), dict) else {}
    lines = [
        f"- Initial SOC: {_num(100 * report['soc_initial'], '%') if is_number(report.get('soc_initial')) else 'unavailable'}",
        f"- OCV work: {_num(report.get('total_ocv_work_Wh'), 'Wh')}",
        f"- Battery losses: {_num((report.get('category_energy_Wh') or {}).get('battery_losses'), 'Wh')}",
        f"- Peak current: {_num(report.get('peak_current_A'), 'A')}",
    ]
    if "proxy" in profile:
        lines.append(
            "- Literature-derived proxy: cell-level OCV data scaled to the pack (grade C)."
        )
    if metadata.get("user_supplied"):
        given = {k: v for k, v in metadata["user_supplied"].items() if v is not None}
        lines.append(
            f"- User-supplied pack (grade D, not measured): {_item(given)}. Values left empty "
            "were not filled in."
        )
        if section.get("model") == "energy_bucket":
            lines.append(
                "- Simulated as an energy store (capacity x nominal voltage): no voltage sag."
            )
        if "max_current_A" not in section:
            lines.append("- No maximum current given: no battery current limit was enforced.")
    if section.get("model") == "thevenin":
        lines.append(
            f"- Thevenin pack with {len(section.get('rc_branches') or [])} RC branch(es): "
            "voltage sag builds up under sustained current and recovers at rest."
        )
    return _section("Battery", lines)


def _preflight(report):
    """Interpretation limits and background of the run's robot (pre-flight, same mode)."""
    from ...preflight import preflight

    robot = report.get("robot")
    if not isinstance(robot, dict):
        return []
    native = provenance_view(report)["source"] == "native"
    try:
        if native:
            check = preflight(robot, mode="holoocean")
        else:
            check = preflight(robot, mission=report.get("mission"), mode="energy-only")
    except Exception:  # noqa: BLE001 - the notes stay available without the pre-flight
        return _section("Interpretation limits", ["The pre-flight check could not be repeated."])
    limits = [i for i in check.get("issues") or [] if i.get("category") == "limit"]
    detail = [i for i in check.get("issues") or [] if i.get("category") == "detail"]
    out = _section(
        f"Interpretation limits ({len(limits)})",
        [f"- {wording.plain(i.get('message'))}" for i in limits],
    )
    scope = check.get("scope") or {}
    background = [f"- {wording.plain(i.get('message'))}" for i in detail]
    if (check.get("backend") or {}).get("message"):
        background.append(f"- {check['backend']['message']}")
    if scope.get("establishes"):
        background.append(f"- Establishes: {'; '.join(scope['establishes'])}.")
    if scope.get("cannot_establish"):
        background.append(f"- Does not establish: {'; '.join(scope['cannot_establish'])}.")
    return out + _section("Technical background", background)


def _prescribed(report):
    rows = prescribed_propulsion(report) if provenance_view(report)["source"] != "native" else []
    if not rows:
        return []
    lines = []
    for row in rows:
        unit = "force and moment (N, N m)" if row["kind"] == "wrench" else "thrust per actuator (N)"
        values = ", ".join("0" if v is None else f"{v:.4g}" for v in row["values"]) or "0"
        lines.append(f"- {row['phase']}: {unit}: {values}")
    return _section("Prescribed propulsion (offline analysis)", lines)


def technical_notes(report, run_file):
    """The run's technical notes as Markdown text."""
    title = report.get("label") or run_file
    warnings = report.get("warnings") or []
    incomplete = report.get("incomplete") or []
    raw = report.get("evidence") if isinstance(report.get("evidence"), dict) else {}
    lines = [
        f"# Technical notes: {title}",
        "",
        "Provenance and evidence behind this run's numbers. The application does not show "
        "them; they are kept here for review.",
        "",
        *_overview(report, run_file),
        *_evidence(report),
        *_section(
            f"Scientific warnings ({len(warnings)})",
            [f"- {wording.plain(str(w))}" for w in warnings]
            + [f"- {_item(w)}" for w in raw.get("scientific_warnings") or []],
        ),
        *_section(
            f"Incomplete: devices without a power value, excluded ({len(incomplete)})",
            _bullets(incomplete),
        ),
        *_battery(report),
        *_preflight(report),
        *_prescribed(report),
        *_section("Report notes", _bullets(report.get("notes") or [])),
    ]
    return "\n".join(lines).rstrip() + "\n"


def notes_file(run_file):
    stem = str(run_file).removesuffix(".json")
    return f"{stem}.technical_notes.md"
