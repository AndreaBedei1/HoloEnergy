"""EXP12: a 60-minute inspection mission as a decision case.

EXP11 decided on a 77 s cycle, where sonar differences were hundredths of a Wh. Here the
recorded native 77 s cycle of EXP6 (transit out, stop, inspection hold, yaw, return, 100 Hz,
HoloOcean dynamics) is repeated to a 60-minute survey, so the choices differ by tens of Wh,
which is what an operator actually trades:

D1. Sensor suite: Gemini 720is, Oculus M750d or Ping360 (ranking and feasibility).
D2. Battery voltage model: the placeholder OCV (grade D) against the 30Q cell-level proxy (C):
    does the choice of curve change the energy, the minimum voltage or a verdict?
D3. Dynamics: how far does a decision survive the published alternative hydrodynamics?

Each decision is assessed under three policies: nominal (point values), evidence-aware
(published ranges, unknown contributions open) and strict (grade A/B bounds only, strict
dynamics with the EXP10 propulsion bracket). The recorded wrench is averaged over 10 native
ticks to run at 10 Hz; the approximation is measured against the 100 Hz cycle and reported.

Scenario choices (grade D, declared): 60 min = 47 cycles, reserve 30 %, payload on during the
inspection phases only, cycle repeated identically. Hypothetical converter efficiencies are what
a measurement would have to show, not evidence.

    uv run python experiments/run_decision_case2.py
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "experiments"))
sys.path.insert(0, str(ROOT))

from run_decision_case import (  # noqa: E402
    HYPOTHETICAL_ETA,
    PROPULSION_RANGE,
    PROPULSION_RANGE_SOURCE,
    RESERVE,
    SHARED_SCHEDULED,
    load_trace,
    provenance,
    variants,
)
from run_final_experiments import INSPECTION_PHASES  # noqa: E402
from run_native_campaign import layout_config  # noqa: E402

from holoenergy import EnergyAwareEnv  # noqa: E402
from holoenergy.analysis.replay import ReplayBackend  # noqa: E402
from holoenergy.catalog import profile_reference  # noqa: E402
from holoenergy.config import _resolve  # noqa: E402
from holoenergy.decision import assess_energy_requirement, compare_energy  # noqa: E402
from holoenergy.evidence import default_registry  # noqa: E402

FINAL = ROOT / "experiments/results/final"
MISSION = "EXP6-S5-inspection-scheduled"
CYCLES = 47  # 47 x 77 s = 3619 s
DT = 0.1
DECIMATE = 10  # native ticks per 10 Hz step
BATTERIES = {
    "placeholder OCV (D)": "bluerobotics-4s-18ah",
    "30Q cell-level OCV proxy (C)": "bluerobotics-4s-18ah-30q-proxy",
}


def resample(rows):
    """Mean requested wrench over DECIMATE native ticks; the phase of the first tick."""
    out = []
    for i in range(0, len(rows) - DECIMATE + 1, DECIMATE):
        chunk = rows[i : i + DECIMATE]
        wrench = [sum(r["requested_wrench"][k] for r in chunk) / DECIMATE for k in range(6)]
        out.append((chunk[0]["phase"], wrench))
    return out


def set_battery(config, battery):
    config = copy.deepcopy(config)
    config["battery"] = _resolve({"profile": profile_reference(battery, "battery")}, ROOT)
    return config


def replay_long(config, steps, scheduled, cycles):
    """Energy-only replay of ``cycles`` repetitions of the cycle at DT (no feedback to dynamics)."""
    config = copy.deepcopy(config)
    config["simulation"] = {**config["simulation"], "dt_s": DT}
    env = EnergyAwareEnv(ReplayBackend(config), config=config)
    names = {c["name"]: c for c in env.config.get("components", []) if c.get("device") in scheduled}
    phase, min_v = None, float("inf")
    for _ in range(cycles):
        for name_, wrench in steps:
            if name_ != phase:
                phase = name_
                env.energy.mark_phase(phase)
                for name, comp in names.items():
                    on = comp.get("initial_state", "ACTIVE")
                    on = "ACTIVE" if on == "OFF" else on
                    env.set_payload_state(name, on if phase in INSPECTION_PHASES else "OFF")
            state = env.step(wrench)
            min_v = min(min_v, state["Energy"]["voltage_V"])
    report = env.energy.report()
    env.close()
    return report, min_v


def requirement_rows(report, available):
    """One row per policy: the verdict on 'mission energy <= available'."""
    rows = {}
    nominal = report.terminal_energy_Wh
    rows["nominal"] = {"verdict": "PASS" if nominal <= available else "FAIL", "energy_Wh": nominal}
    aware = assess_energy_requirement(report, available)
    rows["evidence-aware"] = {
        "verdict": aware.verdict,
        "supported_low_Wh": aware.supported_low_Wh,
        "supported_high_Wh": aware.supported_high_Wh,
        "open_high": list(aware.open_high),
        "unknown": list(aware.unknown_contributions),
    }
    strict = assess_energy_requirement(
        report,
        available,
        min_grade="B",
        dynamics_policy="strict",
        propulsion_factor_range=PROPULSION_RANGE,
        dynamics_source=PROPULSION_RANGE_SOURCE,
    )
    rows["strict (grade B, strict dynamics, propulsion bracket)"] = {
        "verdict": strict.verdict,
        "supported_low_Wh": strict.supported_low_Wh,
        "supported_high_Wh": strict.supported_high_Wh,
        "open_high": list(strict.open_high),
        "unknown": list(strict.unknown_contributions),
    }
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, default=FINAL / "decision_case2.json")
    parser.add_argument("--cycles", type=int, default=CYCLES)
    args = parser.parse_args(argv)
    registry = default_registry()
    summary, rows, resolution = load_trace(MISSION)
    steps = resample(rows)
    config, _ = layout_config("L8-HV", "direct", suite="S5-inspection")
    rated_Wh = registry.get("bluerobotics_4s_18ah.energy_nominal").si() / 3600
    available = (1 - RESERVE) * rated_Wh
    out = {
        "mission": f"{MISSION} x {args.cycles} cycles at {DT} s ({args.cycles * 77} s)",
        "trace": resolution,
        "rated_pack_Wh": rated_Wh,
        "available_Wh": available,
        "scenario_choices": {
            "reserve": RESERVE,
            "cycles": args.cycles,
            "dt_s": DT,
            "inspection_phases": INSPECTION_PHASES,
        },
        "provenance": provenance(
            [FINAL / "sensitivity.json", FINAL / f"native/EXP6/{MISSION}.summary.json"]
        ),
        "runs": {},
    }
    reports = {}
    suites = variants(config["components"])
    # Cost of running at 10 Hz on the wrench averaged over 10 native ticks: one cycle against the
    # native 100 Hz run of the same suite (Gemini, placeholder battery).
    check_cfg = set_battery(config, BATTERIES["placeholder OCV (D)"])
    check_cfg["components"] = suites["Gemini 720is (multibeam)"][0]
    one_cycle, _ = replay_long(check_cfg, steps, (*SHARED_SCHEDULED, "tritech_gemini_720is"), 1)
    native = summary["metrics"]["terminal_Wh"]
    out["decimation_check"] = {
        "native_100Hz_terminal_Wh": native,
        "ten_Hz_averaged_wrench_Wh": one_cycle.terminal_energy_Wh,
        "relative_difference": one_cycle.terminal_energy_Wh / native - 1,
        "note": "10 Hz run on the wrench averaged over 10 native ticks; the relative difference to "
        "the 100 Hz native run of the same cycle is reported above and applies to every "
        "configuration alike",
    }
    print("decimation check", out["decimation_check"], flush=True)
    for bname, battery in BATTERIES.items():
        for sname, (components, sonar) in suites.items():
            cfg = set_battery(config, battery)
            cfg["components"] = components
            report, min_v = replay_long(cfg, steps, (*SHARED_SCHEDULED, sonar), args.cycles)
            key = f"{sname} | {bname}"
            reports[key] = report
            out["runs"][key] = {
                "battery": bname,
                "suite": sname,
                "terminal_Wh": report.terminal_energy_Wh,
                "soc_used": report.soc_loss,
                "minimum_voltage_V": min_v,
                "propulsion_Wh": report.category_energy_Wh["propulsion"],
                "payload_rail_Wh": sum(
                    sum(v.values())
                    for d, v in report.device_state_energy_Wh.items()
                    if d not in report.evidence.get("actuator_grades", {}) and d != "hotel_constant"
                ),
                "requirement": requirement_rows(report, available),
                "warnings": [
                    (w["kind"], w["subject"]) for w in report.evidence["scientific_warnings"]
                ],
                "unknown": report.intervals["terminal_energy_Wh"]["unknown_contributions"],
            }
            print(key, f"{report.terminal_energy_Wh:.1f} Wh", f"Vmin {min_v:.2f}", flush=True)
    # D1: ranking of suites on each battery model (same battery in both runs).
    out["ranking"] = []
    for bname in BATTERIES:
        names = [k for k in reports if k.endswith(f"| {bname}")]
        for x in names:
            for y in names:
                if x < y:
                    row = {
                        "battery": bname,
                        "a": x.split(" | ")[0],
                        "b": y.split(" | ")[0],
                        "nominal_a_lower": reports[x].terminal_energy_Wh
                        < reports[y].terminal_energy_Wh,
                    }
                    for label, kw in (
                        ("evidence-aware", {}),
                        ("strict grade B", {"min_grade": "B"}),
                    ):
                        c = compare_energy(reports[x], reports[y], **kw)
                        row[label] = {
                            "verdict": c.verdict,
                            "difference_low_Wh": c.difference_low_Wh,
                            "difference_high_Wh": c.difference_high_Wh,
                        }
                    out["ranking"].append(row)
    # D2: the battery model, suite held fixed.
    out["battery_model"] = []
    for sname in suites:
        a, b = (reports[f"{sname} | {n}"] for n in BATTERIES)
        c = compare_energy(a, b)
        out["battery_model"].append(
            {
                "suite": sname,
                "terminal_Wh": [a.terminal_energy_Wh, b.terminal_energy_Wh],
                "difference_percent": 100 * (b.terminal_energy_Wh / a.terminal_energy_Wh - 1),
                "verdict_placeholder_vs_proxy": c.verdict,
            }
        )
    # D3: dynamics bracket on the nominal-best suite, assessed against the requirement.
    out["dynamics_bracket"] = {
        "range": PROPULSION_RANGE,
        "source": PROPULSION_RANGE_SOURCE,
        "rows": [],
    }
    for key, report in reports.items():
        if not key.endswith("| 30Q cell-level OCV proxy (C)"):
            continue
        prop = report.category_energy_Wh["propulsion"]
        rest = report.terminal_energy_Wh - prop
        out["dynamics_bracket"]["rows"].append(
            {
                "run": key,
                "propulsion_Wh": prop,
                "other_Wh": rest,
                "terminal_Wh_at_low": rest + PROPULSION_RANGE[0] * prop,
                "terminal_Wh_at_high": rest + PROPULSION_RANGE[1] * prop,
                "fits_at_low": rest + PROPULSION_RANGE[0] * prop <= available,
                "fits_at_nominal": report.terminal_energy_Wh <= available,
                "fits_at_high": rest + PROPULSION_RANGE[1] * prop <= available,
            }
        )
    # What a measurement would have to show (hypothetical, not evidence).
    out["what_if_eta"] = {}
    for key, report in reports.items():
        if not key.endswith("| 30Q cell-level OCV proxy (C)"):
            continue
        rail = out["runs"][key]["payload_rail_Wh"]
        t = report.terminal_energy_Wh
        out["what_if_eta"][key] = {str(e): t + rail * (1 / e - 1) for e in HYPOTHETICAL_ETA}
    args.output.write_text(json.dumps(out, indent=2, default=str) + "\n", encoding="utf-8")
    print("written", args.output)


if __name__ == "__main__":
    main()
