"""Water currents of a saved native run, for Results: the current HoloOcean applied in each
phase (recorded by the runner at phase entry, ``report["mission"]["phases"][i]["current_m_s"]``)
next to that phase's battery energy and recorded propulsion power.

Rows saved before the per-step current was recorded get the current of their phase (the
runner changes the current only when a phase starts)."""

from __future__ import annotations

import math

from .errors import is_number, plain
from .results import clean


def _vector(value):
    if isinstance(value, (list, tuple)) and len(value) == 3 and all(is_number(v) for v in value):
        return [float(v) for v in value]
    return None


def phase_currents(report):
    """Phase name -> applied current ``[x, y, z]`` (m/s), as the runner recorded it."""
    phases = (report.get("mission") or {}).get("phases") or []
    return {
        str(p.get("name")): _vector(p.get("current_m_s"))
        for p in phases
        if isinstance(p, dict) and _vector(p.get("current_m_s")) is not None
    }


def _phase_of(row):
    """Phase of a per-tick row: ``phase`` (native runner rows) or ``mission_phase`` (rows of
    the energy model's own log)."""
    return row.get("phase") or row.get("mission_phase")


def with_currents(rows, report):
    """Rows with ``current_m_s`` (their own, else their phase's)."""
    by_phase = phase_currents(report)
    if not by_phase:
        return rows
    return [
        row
        if _vector(row.get("current_m_s")) is not None
        else {**row, "current_m_s": by_phase.get(str(_phase_of(row)))}
        for row in rows
    ]


def describe(vector):
    """Speed (3-D), horizontal speed, direction the water flows to (deg, 0 = +x) and
    vertical speed (+ up) of a current vector."""
    x, y, z = vector
    horizontal = math.hypot(x, y)
    return {
        "vector_m_s": [clean(v, 1.0) for v in vector],
        "speed_m_s": clean(math.sqrt(x * x + y * y + z * z), 1.0),
        "horizontal_m_s": clean(horizontal, 1.0),
        "direction_deg": clean(math.degrees(math.atan2(y, x)), 360.0)
        if horizontal > 1e-9
        else None,
        "vertical_m_s": clean(z, 1.0),
    }


def currents_view(report, rows):
    """``None`` when the run recorded no current; else one row per phase entered."""
    by_phase = phase_currents(report)
    if not by_phase:
        return None
    energy = report.get("phases") or {}
    powers = {}
    for row in rows:
        value = row.get("power_propulsion_W")
        if is_number(value):
            powers.setdefault(str(_phase_of(row)), []).append(float(value))
    out = []
    for phase in (report.get("mission") or {}).get("phases") or []:
        if not isinstance(phase, dict):
            continue
        name = str(phase.get("name"))
        vector = by_phase.get(name)
        samples = powers.get(name) or []
        info = energy.get(name) or {}
        out.append(
            {
                "phase": name,
                "current": describe(vector) if vector else None,
                "duration_s": clean(phase.get("duration_s") or info.get("duration_s")),
                "energy_Wh": clean(info.get("terminal_energy_Wh")),
                "mean_propulsion_W": clean(sum(samples) / len(samples)) if samples else None,
                "peak_propulsion_W": clean(max(samples)) if samples else None,
            }
        )
    still = all(r["current"] is None or (r["current"]["speed_m_s"] or 0.0) == 0.0 for r in out)
    return plain({"phases": out, "any": not still})
