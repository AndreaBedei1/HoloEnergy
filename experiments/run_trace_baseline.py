"""EXP13: a strong baseline for the tool comparison.

The constant-power comparisons (EXP tool comparison) are weak baselines: they discard the
dynamics. This one keeps everything the simulator provides and removes only what HoloEnergy adds:

* the same HoloOcean 100 Hz trace (per-actuator thrust of the native run);
* the same manufacturer T200 force-power curve;
* simple integration, sum_i P(F_i, V_nominal) dt at the nominal 14.8 V, plus the constant
  avionics hotel load.

Without battery voltage coupling, power-limit derating, converter and battery losses, component
schedules and evidence. The difference to HoloEnergy then separates "benefit of HoloOcean
dynamics" (shared) from "benefit introduced by HoloEnergy" (the differences listed here). It is a
structure comparison, not an accuracy ranking: no measured energy exists.

    uv run python experiments/run_trace_baseline.py
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from holoenergy.config import load_config  # noqa: E402
from holoenergy.models.propulsion import ThrusterModel  # noqa: E402

FINAL = ROOT / "experiments/results/final"
NOMINAL_V = 14.8
HOTEL_W = 5.75  # navigator + companion computer + camera, as in tool_comparison.py
# The propulsion-only suite of EXP6 has no avionics; the baseline gets the same constant load as
# the run it is compared with. Payload that HoloEnergy schedules (sonar, lights) is not
# representable without a component model and is left out of the baseline (stated in the output).
HOTEL_BY_RUN = {"EXP6-S0-propulsion-only": 0.0}
RUNS = (
    ("EXP3", "EXP3-L8-HV-headon0.2"),
    ("EXP3", "EXP3-L8-HV-headon0.5"),
    ("EXP3", "EXP3-L8-HV-headon0.8"),
    ("EXP3", "EXP3-L8-HV-sway0.5"),
    ("EXP3", "EXP3-L8-HV-oblique0.5"),
    ("EXP3", "EXP3-L8-HV-heave"),
    ("EXP5", "EXP5-transit-c0"),
    ("EXP5", "EXP5-transit-c0.4"),
    ("EXP5", "EXP5-station-c0"),
    ("EXP6", "EXP6-S0-propulsion-only"),
    ("EXP6", "EXP6-S5-inspection-scheduled"),
)


def load_rows(group, label):
    summary = json.loads((FINAL / f"native/{group}/{label}.summary.json").read_text("utf-8"))
    path = ROOT / "logs/final/full" / f"{label}.trace.jsonl.gz"
    content = gzip.decompress(path.read_bytes())
    if hashlib.sha256(content).hexdigest() != summary["traces"]["full_per_tick"]["content_sha256"]:
        raise SystemExit(f"{path}: content SHA256 differs from the recorded value")
    return summary, [json.loads(x) for x in content.decode("utf-8").splitlines() if x]


def t200():
    config = load_config(data={"profile": "package:vehicles/bluerov2_heavy_holoocean.yaml"})
    return ThrusterModel(config["propulsion"]["thruster"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, default=FINAL / "trace_baseline.json")
    args = parser.parse_args(argv)
    model = t200()
    rows_out, inputs = [], []
    for group, label in RUNS:
        summary, rows = load_rows(group, label)
        inputs.append(FINAL / f"native/{group}/{label}.summary.json")
        holo_prop = base_prop = control_prop = hotel = 0.0
        v_sum = 0.0
        for r in rows:
            dt = r["dt_s"]
            holo_prop += r["power_propulsion_W"] * dt / 3600
            base_prop += sum(model.power(f, NOMINAL_V) for f in r["applied_N"]) * dt / 3600
            # Control: same integration at the recorded bus voltage of the tick. If this equals
            # HoloEnergy's propulsion energy, the baseline difference is due to the voltage alone.
            control_prop += sum(model.power(f, r["voltage_V"]) for f in r["applied_N"]) * dt / 3600
            hotel += HOTEL_BY_RUN.get(label, HOTEL_W) * dt / 3600
            v_sum += r["voltage_V"]
        metrics = summary["metrics"]
        cats = metrics["category_energy_Wh"]
        terminal = metrics["terminal_Wh"]
        baseline_total = base_prop + hotel
        rows_out.append(
            {
                "run": label,
                "duration_s": rows[-1]["time_s"],
                "mean_bus_voltage_V": v_sum / len(rows),
                "holoenergy_propulsion_Wh": holo_prop,
                "baseline_propulsion_Wh": base_prop,
                "baseline_over_holoenergy_propulsion": base_prop / holo_prop if holo_prop else None,
                "control_recorded_voltage_over_holoenergy_propulsion": (
                    control_prop / holo_prop if holo_prop else None
                ),
                "holoenergy_terminal_Wh": terminal,
                "baseline_hotel_W": HOTEL_BY_RUN.get(label, HOTEL_W),
                "baseline_total_Wh": baseline_total,
                "baseline_over_holoenergy_total": baseline_total / terminal if terminal else None,
                "holoenergy_only_Wh": {
                    "battery_losses": cats.get("battery_losses"),
                    "converters": cats.get("converters"),
                },
            }
        )
        print(
            f"{label:34s} V {v_sum / len(rows):5.2f} prop holo {holo_prop:8.4f} base {base_prop:8.4f}"
            f" ({base_prop / holo_prop if holo_prop else float('nan'):.3f})  total {terminal:8.4f}"
            f" vs {baseline_total:8.4f}"
        )
    out = {
        "kind": "structure comparison on the same HoloOcean traces; not an accuracy ranking",
        "baseline": {
            "thrust": "per-actuator applied thrust of the native 100 Hz trace",
            "curve": "manufacturer T200 table (same profile as HoloEnergy)",
            "voltage_V": NOMINAL_V,
            "hotel_W": HOTEL_W,
            "hotel_W_by_run": HOTEL_BY_RUN,
            "payload": "scheduled sonar/lights (EXP6 S5) are not representable without a component "
            "model and are excluded from the baseline total",
            "excludes": [
                "battery voltage coupling",
                "derating",
                "converter and battery losses",
                "component schedules",
                "evidence grades",
                "decisions",
            ],
        },
        "control": "the same integration at the per-tick recorded bus voltage instead of 14.8 V; "
        "a ratio of 1 attributes the whole baseline difference to the bus voltage",
        "rows": rows_out,
        "provenance": provenance(inputs),
    }
    args.output.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


def provenance(inputs):
    from holoenergy.provenance import git_state

    git = git_state()
    return {
        "git": {"commit": git.get("commit"), "dirty": git.get("dirty")},
        "inputs": {
            str(p.relative_to(ROOT)).replace("\\", "/"): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in inputs
        },
    }


if __name__ == "__main__":
    main()
