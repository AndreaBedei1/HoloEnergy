"""Temperature study: the L1 and L2 cell models at 0 and 10 degC (Panasonic 18650PF).

Protocol, fixed before any run at these temperatures:

* Data at T in {0, 10} degC: the 5-pulse HPPC test at T (calibration only) and the six drive
  cycles used at 25 degC (US06, UDDS, LA92, HWFET, mixed cycles 1 and 2) at T (validation only).
* Variants:
  - ``transfer_l1``, ``transfer_l2``: the 25 degC calibrations (results/calibration.json,
    ``primary`` and ``thevenin_1rc``) unchanged and evaluated at 25 degC, i.e. a pack
    characterised at room temperature used in cold water without temperature data;
  - ``own_l1``, ``own_l2``: L1 (median instantaneous step resistance) and L2 (one RC branch)
    calibrated on the HPPC test at T with the procedure of calibrate.py, isothermal at T;
  - ``tables_l1_chamber``, ``tables_l1_cell``: one L1 pack with HoloEnergy temperature tables
    built only from the 0 and 25 degC calibrations: OCV(SOC_ref, T) per temperature, a
    resistance factor R(T)/R(25), and the accessible-capacity factor f(T) = Q_T / Q_25. It is
    evaluated at the chamber temperature T (``_chamber``) or at the measured cell temperature
    of each sample (``_cell``). At 10 degC this tests interpolation between calibration
    temperatures; at 0 degC the tables reproduce the 0 degC calibration.
  - ``tables_l2_chamber`` (added on 2026-12-11, after the results of the other variants were
    known): the same tables built from the two L2 calibrations (``own_l2`` at 0 degC and
    ``thevenin_1rc`` at 25 degC), with the RC branch's resistance and time constant
    interpolated linearly to the chamber temperature T. HoloEnergy's RC branches do not
    depend on temperature, so this is the recipe for a pack used at one known temperature.
* Metrics and windows as validate.py (error = model - measurement; samples where the model
  cannot follow the imposed current are excluded and counted).

    python -I temperature_study.py <derived_csv_dir> <results_dir>

Writes <results_dir>/temperature/{calibration.json, metrics.json, summary_table.csv}.
"""

import csv
import json
import pathlib
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import calibrate  # noqa: E402
import validate  # noqa: E402
from common import load_csv, write_json  # noqa: E402

TEMPERATURES_C = (0, 10)
HPPC = {0: "0degC_5pulse_HPPC_Pan18650PF.csv", 10: "10degC_5Pulse_HPPC_Pan18650PF.csv"}
DRIVE = (
    ("US06", "US06", "US06"),
    ("UDDS", "UDDS", "UDDS"),
    ("LA92", "LA92", "LA92"),
    ("HWFET", "HWFET", "HWFET"),
    ("Mixed1", "Cycle_1", "Mixed cycle 1"),
    ("Mixed2", "Cycle_2", "Mixed cycle 2"),
)
SOC_GRID = np.linspace(0.0, 1.0, 101)


def own_calibration(derived, temperature_C):
    d = load_csv(derived / HPPC[temperature_C])
    hppc = calibrate.hppc_calibration(d)
    windows = calibrate.pulse_windows(d, hppc["ocv_curve"], hppc["capacity_Ah"])
    rc = calibrate.fit_thevenin(windows, 1)
    base = {"capacity_Ah": hppc["capacity_Ah"], "ocv_curve": hppc["ocv_curve"]}
    return {
        "hppc": {k: v for k, v in hppc.items() if k != "pulses"},
        "rc_fit": rc,
        "variants": {
            "own_l1": {**base, "internal_resistance_ohm": hppc["r_inst_median_ohm"]},
            "own_l2": {
                **base,
                "internal_resistance_ohm": rc["internal_resistance_ohm"],
                "rc_branches": rc["rc_branches"],
            },
        },
    }


def ocv_on_reference(variant, q_ref):
    """OCV of a calibration on the reference-SOC axis: the accessible charge Q_T ends at
    SOC_ref = 1 - f, f = Q_T / Q_ref (HoloEnergy's accessible-capacity convention)."""
    f = variant["capacity_Ah"] / q_ref
    soc_t = np.clip((SOC_GRID - (1 - f)) / f, 0.0, 1.0)
    soc, ocv = np.array(variant["ocv_curve"]).T
    return np.interp(soc_t, soc, ocv), f


def table_pack(cold, warm, cold_C=0.0, warm_C=25.0):
    """L1 pack with temperature tables from two calibrations (reference capacity: warm)."""
    q_ref = warm["capacity_Ah"]
    ocv_cold, f_cold = ocv_on_reference(cold, q_ref)
    ocv_warm, _ = ocv_on_reference(warm, q_ref)
    extra = {
        "ocv_temperature_curves": [
            {
                "temperature_C": cold_C,
                "curve": [[float(s), float(v)] for s, v in zip(SOC_GRID, ocv_cold, strict=True)],
            },
            {
                "temperature_C": warm_C,
                "curve": [[float(s), float(v)] for s, v in zip(SOC_GRID, ocv_warm, strict=True)],
            },
        ],
        "resistance_temperature_curve": [
            [cold_C, cold["internal_resistance_ohm"] / warm["internal_resistance_ohm"]],
            [warm_C, 1.0],
        ],
        "capacity_temperature_curve": [[cold_C, f_cold], [warm_C, 1.0]],
    }
    return {
        "capacity_Ah": q_ref,
        "internal_resistance_ohm": warm["internal_resistance_ohm"],
        "battery_extra": extra,
    }


def table_pack_l2(cold, warm, temperature_C, cold_C=0.0, warm_C=25.0):
    """L2 pack: tables from two L2 calibrations, RC branches interpolated to temperature_C."""
    pack = with_start_curve(table_pack(cold, warm, cold_C, warm_C), temperature_C)
    w = float(np.clip((temperature_C - cold_C) / (warm_C - cold_C), 0.0, 1.0))
    branches = [
        {k: (1 - w) * c[k] + w * h[k] for k in ("resistance_ohm", "time_constant_s")}
        for c, h in zip(cold["rc_branches"], warm["rc_branches"], strict=True)
    ]
    return {**pack, "rc_branches": branches}


def with_start_curve(pack, temperature_C):
    """The OCV curve at the starting temperature, used only to invert the first voltage."""
    curves = pack["battery_extra"]["ocv_temperature_curves"]
    (t0, c0), (t1, c1) = [(c["temperature_C"], np.array(c["curve"])) for c in curves]
    w = float(np.clip((temperature_C - t0) / (t1 - t0), 0.0, 1.0))
    ocv = (1 - w) * c0[:, 1] + w * c1[:, 1]
    return {**pack, "ocv_curve": [[float(s), float(v)] for s, v in zip(c0[:, 0], ocv, strict=True)]}


def run_profile(variant, d, temperature):
    res = {**validate.simulate(variant, d, temperature), "kind": "drive cycle"}
    s = validate.score(res, variant["capacity_Ah"])
    s["fraction_scored"] = s["all"]["n"] / s["n_samples"]
    s["battery_temp_C_range"] = [float(d["battery_temp_C"].min()), float(d["battery_temp_C"].max())]
    return s


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    derived, results = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    warm = json.loads((results / "calibration.json").read_text())["variants"]
    cal = {t: own_calibration(derived, t) for t in TEMPERATURES_C}
    tables = table_pack(cal[0]["variants"]["own_l1"], warm["primary"])
    metrics, rows = {}, []
    for t in TEMPERATURES_C:
        variants = {
            "transfer_l1": (warm["primary"], 25.0),
            "transfer_l2": (warm["thevenin_1rc"], 25.0),
            "own_l1": (cal[t]["variants"]["own_l1"], float(t)),
            "own_l2": (cal[t]["variants"]["own_l2"], float(t)),
            "tables_l1_chamber": (with_start_curve(tables, t), float(t)),
            "tables_l1_cell": (tables, "cell"),
            "tables_l2_chamber": (
                table_pack_l2(cal[0]["variants"]["own_l2"], warm["thevenin_1rc"], float(t)),
                float(t),
            ),
        }
        for key, stem, label in DRIVE:
            d = load_csv(derived / f"{t}degC_{stem}_Pan18650PF.csv")
            for name, (variant, temp) in variants.items():
                if temp == "cell":
                    temperature = d["battery_temp_C"]
                    variant = with_start_curve(variant, float(temperature[0]))
                else:
                    temperature = temp
                s = run_profile(variant, d, temperature)
                metrics.setdefault(f"{t}degC", {}).setdefault(name, {})[key] = s
                a, tr = s["all"], s["transient_top_decile_didt"]
                rows.append(
                    {
                        "temperature_C": t,
                        "variant": name,
                        "profile": label,
                        "duration_h": round(s["duration_h"], 3),
                        "cell_temp_C_min": round(s["battery_temp_C_range"][0], 1),
                        "cell_temp_C_max": round(s["battery_temp_C_range"][1], 1),
                        "rmse_mV": round(a["rmse_mV"], 1),
                        "mae_mV": round(a["mae_mV"], 1),
                        "max_abs_mV": round(a["max_abs_mV"], 1),
                        "bias_mV": round(a["mean_mV"], 1),
                        "energy_error_pct": round(s["energy_error_pct"], 2),
                        "transient_rmse_mV": ""
                        if tr["rmse_mV"] is None
                        else round(tr["rmse_mV"], 1),
                        "fraction_scored": round(s["fraction_scored"], 4),
                    }
                )
                print(
                    f"{t:>2} degC {name:18s} {key:7s} RMSE {a['rmse_mV']:7.1f} mV  bias "
                    f"{a['mean_mV']:+7.1f}  dE {s['energy_error_pct']:+6.2f} %  scored "
                    f"{100 * s['fraction_scored']:5.1f} %"
                )
    out = results / "temperature"
    write_json(
        out / "calibration.json",
        {
            "protocol": __doc__.split("Protocol, fixed before any run at these temperatures:")[1]
            .split("    python -I")[0]
            .strip(),
            "per_temperature": {f"{t}degC": cal[t] for t in TEMPERATURES_C},
            "tables_l1": tables,
        },
    )
    write_json(out / "metrics.json", metrics)
    with (out / "summary_table.csv").open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    for t in TEMPERATURES_C:
        h, rc = cal[t]["hppc"], cal[t]["rc_fit"]
        print(
            f"{t} degC: Q {h['capacity_Ah']:.4f} Ah, R_inst {1e3 * h['r_inst_median_ohm']:.2f} mOhm, "
            f"L2 R0 {1e3 * rc['internal_resistance_ohm']:.2f} mOhm, R1 "
            f"{1e3 * rc['rc_branches'][0]['resistance_ohm']:.2f} mOhm, tau "
            f"{rc['rc_branches'][0]['time_constant_s']:.1f} s, fit {rc['fit_rmse_mV']:.1f} mV"
            + (" (tau at grid edge)" if rc["tau_at_grid_edge"] else "")
        )


if __name__ == "__main__":
    main()
