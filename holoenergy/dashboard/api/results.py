"""Results view model and the comparison of two runs.

Everything the Results stage prints is formed here: tiles, chart series on one shared time
axis (with breaks at telemetry gaps, never interpolated), breakdowns with one unit per chart,
and display rounding (a floating-point residue such as -2e-15 % is shown as 0; the saved
report keeps the computed value). Missing values stay ``None`` and are shown as unavailable.
"""

from __future__ import annotations

import math
from collections import Counter

from . import wording
from .errors import CONFIG_ERRORS, is_number, plain

SUBSYSTEMS = (
    ("propulsion", "Propulsion"),
    ("sensors", "Sensors"),
    ("compute", "Computing"),
    ("communications", "Communications"),
    ("auxiliaries", "Auxiliary"),
    ("converters", "Converter losses"),
    ("battery_losses", "Battery losses"),
)
MAX_POINTS = 800


def clean(value, scale=1.0):
    """Display value: a residue below 1e-9 of the quantity's scale is shown as 0."""
    if not is_number(value):
        return None
    return 0.0 if abs(value) < 1e-9 * max(1.0, abs(scale or 0.0)) else float(value)


def quantity(value, unit, scale=None):
    """``{"value", "unit", "text"}`` with an SI prefix chosen from ``scale`` (or the value)."""
    if not is_number(value):
        return {"value": None, "unit": unit, "text": "unavailable"}
    factor, prefix = _prefix(abs(scale if is_number(scale) else value))
    shown = value * factor
    text = f"{shown:.3g}" if abs(shown) < 1e4 else f"{shown:,.0f}"
    return {"value": shown, "unit": f"{prefix}{unit}", "text": f"{text} {prefix}{unit}"}


def _prefix(magnitude):
    if magnitude == 0 or 1 <= magnitude < 1e3:
        return 1.0, ""
    if magnitude >= 1e3:
        return 1e-3, "k"
    return 1e3, "m"


def _sum(row, keys):
    values = [row.get(k) for k in keys]
    return sum(values) if all(is_number(v) for v in values) else None


def _segments(rows):
    """Rows split where the sampling stops (a gap > 5 x the median step)."""
    times = [r["time_s"] for r in rows]
    steps = sorted(b - a for a, b in zip(times, times[1:], strict=False) if b > a)
    median = steps[len(steps) // 2] if steps else None
    segments, current = [], []
    for i, row in enumerate(rows):
        if current and median and times[i] - times[i - 1] > 5 * median:
            segments.append(current)
            current = []
        current.append(row)
    if current:
        segments.append(current)
    return segments


def chart_series(rows):
    """Aligned series; ``None`` separates segments so no line crosses a gap."""
    if not rows:
        return {"time_s": [], "points": 0}
    segments = _segments(rows)
    stride = max(1, len(rows) // MAX_POINTS)
    picked = []
    for k, segment in enumerate(segments):
        if k:
            picked.append(None)
        chosen = segment[::stride]
        if chosen[-1] is not segment[-1]:
            chosen.append(segment[-1])
        picked.extend(chosen)

    def column(fn):
        return [None if r is None else fn(r) for r in picked]

    def get(key, factor=1.0):
        return lambda r: r.get(key) * factor if is_number(r.get(key)) else None

    def current(part):
        def read(r):
            v = r.get("current_m_s")
            if not isinstance(v, (list, tuple)) or len(v) != 3 or not all(map(is_number, v)):
                return None
            # "speed": horizontal speed (the vertical part is its own series)
            return math.hypot(v[0], v[1]) if part == "speed" else float(v[2])

        return read

    return plain(
        {
            "time_s": column(lambda r: r["time_s"]),
            "power_total_W": column(get("power_total_W")),
            "power_propulsion_W": column(get("power_propulsion_W")),
            "power_equipment_W": column(
                lambda r: (
                    _sum(r, ("power_sensors_W", "power_compute_W", "power_auxiliary_W"))
                    if "power_sensors_W" in r
                    else r.get("power_equipment_W")
                )
            ),
            "power_communications_W": column(get("power_communications_W")),
            "energy_Wh": column(get("energy_used_Wh")),
            "soc_percent": column(get("soc", 100.0)),
            "voltage_V": column(get("voltage_V")),
            "depth_m": column(get("depth_m")),
            "current_speed_m_s": column(current("speed")),
            "current_vertical_m_s": column(current("vertical")),
            "points": len([r for r in picked if r is not None]),
            "gaps": len(segments) - 1,
        }
    )


def _bars(pairs, unit, scale_total=None):
    values = [v for _, v in pairs if is_number(v)]
    scale = max((abs(v) for v in values), default=0.0)
    factor, prefix = _prefix(scale)
    rows = []
    for label, value in pairs:
        shown = clean(value, scale_total or scale)
        rows.append(
            {
                "label": label,
                "value": None if shown is None else shown * factor,
                "text": "unavailable" if shown is None else f"{shown * factor:.3g} {prefix}{unit}",
            }
        )
    return {"unit": f"{prefix}{unit}", "rows": rows}


def device_names(report):
    """Display name of each installed device of a run: its catalogue name, with the instance
    name in brackets when two devices share that name (``light_1``, ``light_2``); devices
    outside the catalogue keep their instance name."""
    from .equipment import catalogue_key, entries, full_name
    from .equipment_view import _library

    robot = report.get("robot")
    if not isinstance(robot, dict):
        return {}
    try:
        items = [e for e in entries(robot) if isinstance(e, dict) and e.get("name")]
        library = _library()
    except (KeyError, TypeError, ValueError, OSError) + CONFIG_ERRORS:
        return {}  # the bars then show the instance names, which are always correct
    names = {}
    for entry in items:
        card = library.get(catalogue_key(entry))
        names[entry["name"]] = full_name(card) if card else entry["name"]
    counts = Counter(names.values())
    shown = {
        key: f"{label} ({key})" if counts[label] > 1 and label != key else label
        for key, label in names.items()
    }
    # The modem's messages charged from DESERT events (``comms.<medium>``): the same modem.
    desert = report.get("communications") if isinstance(report.get("communications"), dict) else {}
    modem = shown.get(desert.get("modem"))
    for key in report.get("device_energy_Wh") or {}:
        if key.startswith(("comms.", "communications.")):
            medium = key.split(".", 1)[1]
            shown[key] = f"{modem or f'{medium} modem'}, DESERT"
    return shown


def breakdowns(report):
    total = report.get("terminal_energy_Wh")
    categories = report.get("category_energy_Wh") or {}
    # Devices without a power value were excluded from the model: not shown as 0 Wh bars
    # (the technical notes list them).
    excluded = {
        u.get("component") for u in report.get("incomplete") or [] if isinstance(u, dict)
    } | {u for u in report.get("incomplete") or [] if isinstance(u, str)}
    devices = {k: v for k, v in (report.get("device_energy_Wh") or {}).items() if k not in excluded}
    states = report.get("device_state_energy_Wh") or {}
    actuators = [d for d in devices if "THRUST" in (states.get(d) or {})]
    loads = sorted((d for d in devices if d not in actuators), key=lambda d: -(devices[d] or 0))
    phases = report.get("phases") or {}
    names = device_names(report)
    return {
        "subsystem": _bars(
            [
                (label, categories.get(key))
                for key, label in SUBSYSTEMS
                # no empty Communications row without a modem, but never a hidden energy
                if key != "communications"
                or _comm_devices(report)
                or (is_number(categories.get(key)) and categories[key] > 0)
            ],
            "Wh",
            total,
        ),
        "device": _bars([(names.get(d, d), devices.get(d)) for d in loads], "Wh", total),
        "actuator": _bars([(d, devices.get(d)) for d in actuators], "Wh", total),
        "phase": _bars(
            [(name, (info or {}).get("terminal_energy_Wh")) for name, info in phases.items()],
            "Wh",
            total,
        ),
    }


def tiles(report, rows):
    duration = report.get("duration_s")
    energy = report.get("terminal_energy_Wh")
    powers = [r.get("power_total_W") for r in rows if is_number(r.get("power_total_W"))]
    average = (
        energy * 3600 / duration
        if is_number(energy) and is_number(duration) and duration > 0
        else None
    )
    soc = report.get("soc_final")
    return [
        {"key": "energy", "label": "Total energy", **quantity(clean(energy), "Wh")},
        {"key": "soc", "label": "Remaining SOC", **_percent(soc)},
        {"key": "average", "label": "Average power", **quantity(average, "W")},
        {"key": "peak", "label": "Peak power", **quantity(max(powers) if powers else None, "W")},
        {
            "key": "vmin",
            "label": "Minimum voltage",
            **quantity(report.get("minimum_voltage_V"), "V", 1),
        },
        {"key": "duration", "label": "Duration", **_duration(duration)},
    ]


def _percent(fraction):
    if not is_number(fraction):
        return {"value": None, "unit": "%", "text": "unavailable"}
    value = clean(100 * fraction, 100)
    return {"value": value, "unit": "%", "text": f"{value:.3g} %"}


def _duration(seconds):
    if not is_number(seconds):
        return {"value": None, "unit": "s", "text": "unavailable"}
    if seconds >= 120:
        return {"value": seconds / 60, "unit": "min", "text": f"{seconds / 60:.3g} min"}
    return {"value": seconds, "unit": "s", "text": f"{seconds:.3g} s"}


def evidence_view(report):
    evidence = report.get("evidence") or {}
    shares = evidence.get("share_percent") or {}
    interval = (report.get("intervals") or {}).get("terminal_energy_Wh") or {}
    return {
        "shares": [
            {"grade": g, "percent": clean(shares.get(g), 100)} for g in ("A", "B", "C", "D")
        ],
        "interval": {
            "nominal": clean(interval.get("nominal")),
            "low": clean(interval.get("low")),
            "high": None if interval.get("open_high") else clean(interval.get("high")),
            "open_low": interval.get("open_low") or [],
            "open_high": interval.get("open_high") or [],
        },
        "dynamics": _dynamics(evidence.get("dynamics_evidence")),
    }


def _dynamics(dyn):
    if not isinstance(dyn, dict):
        return dyn
    return {**dyn, "source_text": wording.source_text(dyn.get("source"))}


def provenance_view(report):
    from .runs import source_of

    source = source_of(report)
    native = report.get("native") if isinstance(report.get("native"), dict) else {}
    completed = not report.get("partial") and report.get("completed", True)
    return {
        "source": source,
        "label": "HoloOcean dynamics" if source == "native" else "offline (no HoloOcean dynamics)",
        "completed": completed,
        "partial_note": None if completed else "Stopped before the end: partial result.",
        "outcome": report.get("outcome"),
        "mode": report.get("native_mode") or native.get("mode"),
        "world": native.get("world"),
        "holoenergy_version": (report.get("provenance") or {}).get("holoenergy_version"),
        "holoocean_version": (report.get("provenance") or {}).get("holoocean_version"),
        "prescribed": prescribed_propulsion(report) if source != "native" else [],
    }


def prescribed_propulsion(report):
    """Offline runs: the force/moment or per-actuator thrust the user prescribed per phase
    (as recorded in the saved mission), so Results shows what was actually analysed."""
    mission = report.get("mission") if isinstance(report.get("mission"), dict) else {}
    out = []
    for phase in mission.get("phases") or []:
        if not isinstance(phase, dict):
            continue
        propulsion = phase.get("propulsion") if isinstance(phase.get("propulsion"), dict) else {}
        kind = "wrench_N" if "wrench_N" in propulsion else "thrust_N"
        values = propulsion.get(kind)
        out.append(
            {
                "phase": str(phase.get("name", "")),
                "kind": "wrench" if kind == "wrench_N" else "thrust",
                "values": [clean(v) for v in values] if isinstance(values, list) else [],
            }
        )
    return out


def battery_view(report):
    keys = ("soc_initial", "soc_final", "total_ocv_work_Wh", "peak_current_A", "minimum_voltage_V")
    out = {k: report.get(k) for k in keys}
    out["battery_losses_Wh"] = clean((report.get("category_energy_Wh") or {}).get("battery_losses"))
    return out


# Track rule shared with the live map (static/js/route.js extendTrack): a sample the vehicle
# cannot have reached at this speed since the previous one (a reset, a teleport) breaks the track.
TRACK_MAX_SPEED_M_S = 3.0
TRACK_JUMP_SLACK_M = 1.0
MAX_TRACK_POINTS = 1500


def _position(row):
    p = row.get("position_m")
    if not isinstance(p, (list, tuple)) or len(p) < 3:
        return None
    return [float(v) for v in p[:3]] if all(is_number(v) for v in p[:3]) else None


def track_points(rows):
    """``[[x, y, z] | None]`` of the recorded positions; ``None`` breaks the line where the
    vehicle would have moved faster than physically possible (or time went back)."""
    out, last, last_t = [], None, None
    picked = [(r.get("time_s"), _position(r)) for r in rows]
    picked = [(t, p) for t, p in picked if p is not None and is_number(t)]
    stride = max(1, len(picked) // MAX_TRACK_POINTS)
    for i, (t, p) in enumerate(picked):
        jump = last is not None and (
            t < last_t or _dist(p, last) > TRACK_JUMP_SLACK_M + TRACK_MAX_SPEED_M_S * (t - last_t)
        )
        if jump:
            if out and out[-1] is not last:
                out.append(last)  # the piece before the break ends where the vehicle was
            out.append(None)
        if jump or last is None or i % stride == 0 or i == len(picked) - 1:
            out.append(p)
        last, last_t = p, t
    return out


def _last_yaw(rows):
    """Yaw (degrees, world frame) of the last recorded row that has one, else ``None``."""
    for row in reversed(rows):
        rpy = row.get("rpy_deg")
        if isinstance(rpy, (list, tuple)) and len(rpy) >= 3 and is_number(rpy[2]):
            return float(rpy[2])
    return None


def _dist(a, b):
    return sum((x - y) ** 2 for x, y in zip(a, b, strict=True)) ** 0.5


def _planned_from_plan(plan, start, skip=0, point=None):
    """Planned points of the plan's objectives resolved from ``start`` (the spawn pose); with
    ``skip`` the first phases are left out and resolution continues from ``point``."""
    point = list(point if point is not None else start)
    points = [] if skip else [list(start)]
    for phase in ((plan or {}).get("phases") or [])[skip:]:
        obj = phase.get("objective") or {}
        kind = obj.get("type")
        # The saved plan is the runner's: application waypoints are "goto" with a "target".
        if kind in ("goto", "waypoint") and isinstance(obj.get("target"), list):
            point = [float(v) for v in obj["target"]]
        elif kind == "depth":
            depth = obj.get("depth_m")
            if depth is None and is_number(obj.get("depth_change_m")):
                depth = -point[2] + obj["depth_change_m"]
            if not is_number(depth):
                continue
            point = [point[0], point[1], -max(0.0, depth)]
        elif kind == "transit" and is_number(obj.get("distance_m")):
            a = math.radians(obj.get("heading_deg") or 0.0)
            point = [
                point[0] + obj["distance_m"] * math.cos(a),
                point[1] + obj["distance_m"] * math.sin(a),
                point[2],
            ]
        elif kind == "return":
            point = list(start)
        else:
            continue
        points.append(point)
    return points


def _comm_devices(report):
    """Names under which the run charged communication devices: the DESERT adapter's
    ``comms.<medium>`` devices, the communication adapter's ``communications.<medium>`` ones,
    or the installed modems charged by their scheduled state."""
    devices = report.get("device_energy_Wh") or {}
    names = [d for d in devices if d.startswith(("comms.", "communications."))]
    robot = report.get("robot") if isinstance(report.get("robot"), dict) else {}
    for entry in robot.get("components") or []:
        if isinstance(entry, dict) and entry.get("category") == "communications":
            if entry.get("name") in devices and entry["name"] not in names:
                names.append(entry["name"])
    return names


def communications_view(report, rows):
    """Communication energy of a run with a modem (``None`` without one): total energy, power
    (average and peak), share of the mission energy, energy per device and state."""
    devices = _comm_devices(report)
    if not devices:
        return None
    total = (report.get("category_energy_Wh") or {}).get("communications")
    mission = report.get("terminal_energy_Wh")
    duration = report.get("duration_s")
    powers = [r.get("power_communications_W") for r in rows]
    powers = [p for p in powers if is_number(p)]
    desert = (
        report.get("communications") if isinstance(report.get("communications"), dict) else None
    )
    states = report.get("device_state_energy_Wh") or {}
    names = device_names(report)
    by_state = [
        (f"{names.get(d, d)} ({s})", e)
        for d in devices
        for s, e in sorted((states.get(d) or {}).items())
        if is_number(e) and e > 0
    ]
    return plain(
        {
            "source": "desert" if desert else "scheduled",
            "modem": (desert or {}).get("modem"),
            "modem_name": names.get((desert or {}).get("modem")),
            "medium": (desert or {}).get("medium"),
            "tiles": [
                {
                    "key": "comm_energy",
                    "label": "Communication energy",
                    **quantity(clean(total), "Wh"),
                },
                {
                    "key": "comm_average",
                    "label": "Average communication power",
                    **quantity(
                        total * 3600 / duration
                        if is_number(total) and is_number(duration) and duration > 0
                        else None,
                        "W",
                    ),
                },
                {
                    "key": "comm_peak",
                    "label": "Peak communication power",
                    **quantity(max(powers) if powers else None, "W"),
                },
                {
                    "key": "comm_share",
                    "label": "Share of mission energy",
                    **_percent(
                        total / mission
                        if is_number(total) and is_number(mission) and mission > 0
                        else None
                    ),
                },
            ],
            "by_state": _bars(by_state, "Wh", mission),
            "network": {
                "messages_sent": (desert or {}).get("messages_sent"),
                "deliveries": ((desert or {}).get("network") or {}).get("delivered"),
                "transmissions": (((desert or {}).get("phy") or {}).get("event_counts") or {}).get(
                    "phy_tx_start"
                ),
                "events_export": bool((desert or {}).get("events_export")),
            }
            if desert
            else None,
        }
    )


def _is_native(report):
    from .runs import source_of

    return source_of(report) == "native"


def route_view(report, rows):
    """Planned route (start and phase targets) and recorded track of a native run."""
    track = track_points(rows)
    first = next((p for p in track if p is not None), None)
    route = report.get("route") if isinstance(report.get("route"), dict) else None
    if route and route.get("phases") is not None:
        start = route.get("start_m") or first
        entered = [p for p in route["phases"] if isinstance(p, dict)]
        planned = [list(start)] if start else []
        for target in (p.get("target_m") for p in entered):
            if target and (not planned or _dist(target, planned[-1]) > 1e-3):
                planned.append([float(v) for v in target])
        # A stopped or failed run entered only some phases: the rest of the plan is still
        # drawn, resolved from the last planned point.
        if start and len(entered) < len((report.get("native_plan") or {}).get("phases") or []):
            rest = _planned_from_plan(
                report.get("native_plan"), start, skip=len(entered), point=planned[-1]
            )
            planned += [p for p in rest if _dist(p, planned[-1]) > 1e-3]
        phases = [
            {
                "name": p.get("name"),
                "outcome": p.get("outcome"),
                "end_error_m": clean(p.get("end_error_m")),
            }
            for p in route["phases"]
            if isinstance(p, dict)
        ]
        basis = "phase targets recorded by the runner"
    else:
        planned = _planned_from_plan(report.get("native_plan"), first) if first else []
        phases = []
        basis = "plan resolved from the first recorded position"
    walked = [p for p in track if p is not None]
    return plain(
        {
            "planned": planned,
            "track": track,
            "start": walked[0] if walked else None,
            "end": walked[-1] if walked else None,
            "end_yaw_deg": _last_yaw(rows) if walked else None,
            "breaks": track.count(None),
            "phases": phases,
            "basis": basis,
        }
    )


def _with_load_powers(rows, comm_devices):
    """Native rows carry each device's power in ``component_power_W`` (communication devices,
    the DESERT ``comms.<medium>`` included, next to the others) instead of the per-category
    fields of offline rows: the charts get the equipment and communication power from it."""
    comm = set(comm_devices)
    out = []
    for row in rows:
        devices = row.get("component_power_W")
        if "power_sensors_W" in row or not isinstance(devices, dict):
            out.append(row)
            continue
        powers = [(k, v) for k, v in devices.items() if is_number(v)]
        extra = {"power_equipment_W": sum(v for k, v in powers if k not in comm)}
        if not is_number(row.get("power_communications_W")):
            extra["power_communications_W"] = sum(v for k, v in powers if k in comm)
        out.append({**row, **extra})
    return out


def result_view(report, rows):
    from .currents_view import currents_view, with_currents

    rows = with_currents(_with_load_powers(rows, _comm_devices(report)), report)
    series = chart_series(rows)
    times = [t for t in series.get("time_s", []) if t is not None]
    return plain(
        {
            "label": report.get("label"),
            "project_id": report.get("project_id"),
            "tiles": tiles(report, rows),
            "series": series,
            "time_axis": {"min": times[0] if times else 0.0, "max": times[-1] if times else 0.0},
            "breakdowns": breakdowns(report),
            "route": route_view(report, rows) if _is_native(report) else None,
            "communications": communications_view(report, rows),
            "currents": currents_view(report, rows) if _is_native(report) else None,
            "evidence": evidence_view(report),
            "battery": battery_view(report),
            "warnings": [wording.plain(w) for w in report.get("warnings") or []],
            "incomplete": report.get("incomplete") or [],
            "provenance": provenance_view(report),
        }
    )


# ---------------------------------------------------------------- comparison
