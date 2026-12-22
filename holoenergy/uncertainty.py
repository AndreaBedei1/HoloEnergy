"""Propagate published parameter ranges to mission energy (deterministic interval analysis).

State loads draw constant power while in a state, so their energy scales exactly with
the power value: ``E_state = P_state * t_state``.  A published range [P_min, P_max] for
the power that produced ``E_state`` therefore gives the exact energy interval for the
recorded state durations.  An upper-bound-only value leaves the lower side *open*
(reported as such, not filled with an invented minimum).  Battery resistive losses are
scaled with the resistance range at fixed current, a first-order approximation that
ignores the small feedback of resistance on current.  Dynamics are not re-simulated:
these intervals are valid for the recorded actuator efforts and state timelines.
"""

from __future__ import annotations

from .evidence import default_registry


def _ratio_interval(record, used_value):
    """(low_ratio, high_ratio) relative to the value used; None = open side."""
    if used_value is None or used_value == 0:
        return None
    lo = record.si("value_min")
    hi = record.si("value_max")
    if record.bound == "upper_bound":
        hi = hi if hi is not None else record.si("value")
    if record.bound == "lower_bound":
        # The quantity is at least this large: no published upper side.
        lo = lo if lo is not None else record.si("value")
        hi = None
    if lo is None and hi is None:
        return (1.0, 1.0) if record.bound in ("exact", "measured_mean") else None
    return (None if lo is None else lo / used_value, None if hi is None else hi / used_value)


def energy_intervals(summary, evidence_map, registry=None, used_values=None):
    """Interval of terminal and total energy from evidence ranges.

    ``used_values`` maps (device, state) -> value (SI) actually used by the model; by
    default it is read from the component evidence records (``use: value``). Every contribution
    row states its rail and its bus-side scale (1 / converter efficiency of that rail), so that
    a consumer can compare configurations on the bus side.
    """
    registry = registry or getattr(evidence_map, "registry", None) or default_registry()
    device_states = summary["device_state_energy_Wh"]
    nominal_terminal = summary["terminal_energy_Wh"]
    nominal_total = summary["total_ocv_work_Wh"]
    low_delta = high_delta = 0.0
    open_low, open_high, rows = [], [], []
    points, opens = [], []  # complete the contribution list for paired comparisons

    def rail_of(device):
        return evidence_map.rail_of(device)

    # Bus-voltage evidence behind voltage-dependent actuator power (None for an L0 pack).
    voltage_grade = getattr(evidence_map, "ocv_grade", None)

    for device, states in device_states.items():
        for state, wh in states.items():
            if wh == 0:
                continue
            rail = rail_of(device)
            scale = 1.0 / evidence_map.efficiency_for(device)
            base = {
                "device": device,
                "state": state,
                "energy_Wh": wh,
                "rail": rail,
                "scale": scale,
                "grade": evidence_map.grade(device, state),
            }
            if rail == "propulsion" and voltage_grade is not None:
                # Actuator power is read from tables at the bus voltage, which follows the
                # battery OCV model: the contribution also rests on that evidence.
                base["voltage_grade"] = voltage_grade
            record_id = evidence_map.records.get(device, {}).get(state)
            if record_id is None:
                if rail != "propulsion":
                    open_low.append(f"{device}.{state}")
                    open_high.append(f"{device}.{state}")
                    opens.append(base)
                else:
                    points.append(base)
                continue
            record = registry.get(record_id)
            used = (used_values or {}).get((device, state))
            if used is None:  # the value the component actually used (e.g. use: value_max)
                used = evidence_map.used_powers.get(device, {}).get(state)
            if used is None:
                used = record.si("value")
                if used is None:
                    used = record.si("value_max")
            ratio = _ratio_interval(record, used)
            rows.append({**base, "record": record_id, "ratio": ratio})
            if ratio is None:
                open_low.append(f"{device}.{state}")
                open_high.append(f"{device}.{state}")
                continue
            lo, hi = ratio
            # Converter losses scale with the load they serve.
            if lo is None:
                open_low.append(f"{device}.{state}")
            else:
                low_delta += wh * (lo - 1) * scale
            if hi is None:
                open_high.append(f"{device}.{state}")
            else:
                high_delta += wh * (hi - 1) * scale
    # Unmodelled conversion and unconfigured loads open the upper side:
    # their energy is not zero, it is unknown.
    unknown = []
    for name in sorted(getattr(evidence_map, "supply_mismatches", {})):
        if sum(device_states.get(name, {}).values()) > 0:
            unknown.append(f"{name}.supply_conversion")
    rail_verified = dict(getattr(evidence_map, "rail_verified", {}))
    if hasattr(evidence_map, "rail_energy_Wh"):
        for rail, energy in evidence_map.rail_energy_Wh(device_states).items():
            if energy > 0 and not rail_verified.get(rail, True):
                unknown.append(f"conversion:{rail}")
    # A propulsion efficiency below 1 without evidence: the actuator
    # tables give battery-side power, so the extra conversion is unverified and opens the top.
    actuators = set(getattr(evidence_map, "actuators", ()))
    if not rail_verified.get("propulsion", True) and any(
        sum(device_states.get(a, {}).values()) > 0 for a in actuators
    ):
        unknown.append("conversion:propulsion")
    unknown += [f"{u['component']}.unconfigured" for u in getattr(evidence_map, "unconfigured", [])]
    open_high += unknown
    battery = {"record": evidence_map.battery_loss_record, "interval_Wh": None}
    loss = summary["category_energy_Wh"].get("battery_losses", 0.0)
    if evidence_map.battery_loss_record and loss:
        record = registry.get(evidence_map.battery_loss_record)
        ratio = _ratio_interval(record, record.si("value"))
        if ratio is not None:
            lo = None if ratio[0] is None else loss * ratio[0]
            hi = None if ratio[1] is None else loss * ratio[1]
            battery["interval_Wh"] = [lo, hi]
            battery["open_upper"] = record.bound == "lower_bound"
            battery["note"] = "first-order: resistive loss scaled with resistance at fixed current"
    return {
        "method": __doc__.strip().splitlines()[0],
        "terminal_energy_Wh": {
            "nominal": nominal_terminal,
            "low": nominal_terminal + low_delta,
            "high": nominal_terminal + high_delta,
            "open_low": sorted(set(open_low)),
            "open_high": sorted(set(open_high)),
            "unknown_contributions": unknown,
        },
        "total_ocv_work_Wh_nominal": nominal_total,
        "battery_losses": battery,
        "contributions": rows,
        # Actuator energy is a point value (no published uncertainty; dynamics excluded);
        # loads without a record have both sides open.
        "point_contributions": points,
        "open_contributions": opens,
        "rail_efficiency": dict(getattr(evidence_map, "efficiencies", {})),
        "rail_verified": rail_verified,
        "battery_voltage": {
            "signature": getattr(evidence_map, "battery_signature", None),
            "ocv_grade": voltage_grade,
            "ocv_record": getattr(evidence_map, "ocv_record", None),
        },
        "excluded": (
            "propulsion (manufacturer curve without published measurement uncertainty) and "
            "dynamics (simulator-owned); unconfigured loads and unmodelled conversion open the "
            "upper side (unknown_contributions)"
        ),
    }
