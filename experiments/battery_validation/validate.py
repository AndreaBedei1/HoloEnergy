"""Drive a HoloEnergy L1/L2 battery with measured current; score terminal voltage.

Validation files are never used for calibration. Usage (HoloEnergy venv):

    python -I validate.py <derived_csv_dir> <results_dir> [variant ...]

The cell is configured through HoloEnergy's generic battery API
(holoenergy.robot.BatteryProfile -> to_section() -> holoenergy.models.battery.make_battery),
as a 1S1P pack, from results/calibration.json.

Driving with measured current. step() takes a non-negative power demand. For a discharge
sample with current I >= 0 (HoloEnergy sign) held over dt_k = t_{k+1} - t_k we request
P = I * (U - I R), where V = U - I R is the model's interval-average terminal voltage
(interval_model(); for L1 U = OCV and R is the series resistance, for L2 the RC branches
enter exactly); the model's own high-voltage root inverts P to exactly I. The returned
terminal voltage is that interval average; SOC (and, for L2, the branch voltages) advance
over dt_k with the current held (zero-order hold).

Regenerative (charging) samples, I < 0, are outside the shipped models, which are
discharge-only. For those samples the SAME equations are applied symmetrically:
V = U - I R from interval_model(), SOC += |I| dt / (3600 Q) by writing the object's soc
attribute, and the branch voltages advance with the negative current (advance_polarisation()).
Metrics are reported on all samples and, separately, on discharge/rest samples only. The
transient metric uses the definition reported by gz_ecm_battery_plugin (load transients: top
decile of |dI/dt|, mean removed); here the top decile is the 10 % of valid samples with the
largest |dI/dt| (ranked, ties broken by order) and the mean removed is that of those samples.
It is computed for drive cycles only.
"""

import json
import pathlib
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from common import (  # noqa: E402
    import_holoenergy,
    load_csv,
    metrics,
    write_json,
    write_timeseries_gz,
)

TEMPERATURE_C = 25.0  # isothermal model at the calibration temperature
NOMINAL_V = 3.6  # Panasonic NCR18650PF datasheet nominal voltage
CUTOFF_V = 2.5  # datasheet / dataset discharge cut-off
# Protection limits must not override the imposed current: 25 A is the tester
# channel rating (dataset readme); the 10 A datasheet continuous rating would be
# exceeded by the measured profiles (peak 20.8 A).
MAX_CURRENT_A = 25.0
I_REST_A = 0.05
SOC_FLOOR_FOR_TRIMMED = 0.10  # declared secondary window: reference SOC >= 10 %

PROFILES = [
    # key, file, label, kind
    ("US06", "25degC_US06_Pan18650PF.csv", "US06", "drive cycle"),
    ("UDDS", "25degC_UDDS_Pan18650PF.csv", "UDDS", "drive cycle"),
    ("LA92", "25degC_LA92_Pan18650PF.csv", "LA92", "drive cycle"),
    ("HWFET", "25degC_HWFTa_Pan18650PF.csv", "HWFET", "drive cycle"),
    ("Mixed1", "25degC_Cycle_1_Pan18650PF.csv", "Mixed cycle 1", "drive cycle"),
    ("Mixed2", "25degC_Cycle_2_Pan18650PF.csv", "Mixed cycle 2", "drive cycle"),
    ("CC1C_a", "3349_Dis1C_1.csv", "1C constant-current discharge (a)", "constant current"),
    ("CC1C_b", "3349_Dis1C_2.csv", "1C constant-current discharge (b)", "constant current"),
]


def build_battery(variant, initial_soc):
    BatteryProfile, make_battery = import_holoenergy()
    branches = variant.get("rc_branches")
    profile = BatteryProfile(
        model="thevenin" if branches else "rint",
        rc_branches=tuple((b["resistance_ohm"], b["time_constant_s"]) for b in branches)
        if branches
        else None,
        nominal_voltage_V=NOMINAL_V,
        capacity_Ah=variant["capacity_Ah"],
        initial_soc=initial_soc,
        max_current_A=MAX_CURRENT_A,
        internal_resistance_ohm=variant["internal_resistance_ohm"],
        cutoff_voltage_V=CUTOFF_V,
        ocv_curve=tuple(tuple(p) for p in variant["ocv_curve"]),
    )
    # Optional temperature tables (temperature_study.py): merged into the battery section.
    return make_battery({**profile.to_section(), **variant.get("battery_extra", {})})


def initial_soc(variant, v0, i0_holo):
    """Rest at t=0: invert OCV(V0). Under load at t=0: the dataset protocol charges
    the cell to 4.2 V / 50 mA before every test, so SOC0 = 1."""
    if abs(i0_holo) > I_REST_A:
        return 1.0, "protocol_full_charge"
    soc, ocv = np.array(variant["ocv_curve"]).T
    return float(np.clip(np.interp(v0, ocv, soc), 0, 1)), "ocv_inverse_of_V0"


def simulate(variant, d, temperature_C=TEMPERATURE_C):
    """``temperature_C``: model temperature, a constant or one value per sample."""
    t, v_meas = d["time_s"], d["voltage_V"]
    i = -d["current_A"]  # HoloEnergy sign: discharge positive
    dt = np.diff(t, append=t[-1] + np.median(np.diff(t)))
    temp = np.broadcast_to(np.asarray(temperature_C, float), t.shape)
    soc0, soc0_method = initial_soc(variant, v_meas[0], i[0])
    batt = build_battery(variant, soc0)
    q = variant["capacity_Ah"]
    n = len(t)
    v_sim, i_applied, soc = np.empty(n), np.empty(n), np.empty(n)
    clipped = 0
    cutoff_index = None
    for k in range(n):
        soc[k] = batt.soc
        u, r = batt.interval_model(temp[k], dt[k])
        if i[k] >= 0:
            power = i[k] * (u - i[k] * r)
            pt = batt.step(max(power, 0.0), dt[k], temp[k])
            v_sim[k], i_applied[k] = pt.voltage_V, pt.current_A
            if abs(pt.current_A - i[k]) > 1e-3:
                clipped += 1
                if batt.cutoff and cutoff_index is None:
                    cutoff_index = k
        else:  # symmetric extension of the same equations to charge
            v_sim[k], i_applied[k] = u - i[k] * r, i[k]
            batt.soc = min(1.0, batt.soc - i[k] * dt[k] / (3600 * q))
            batt.advance_polarisation(i[k], dt[k])
    return {
        "t": t,
        "v_meas": v_meas,
        "v_sim": v_sim,
        "i_meas": i,
        "i_applied": i_applied,
        "soc": soc,
        "dt": dt,
        "soc0": soc0,
        "soc0_method": soc0_method,
        "n_clipped": clipped,
        "cutoff_index": cutoff_index,
        "cutoff_reason": batt.cutoff_reason,
    }


def transient_metrics(t, i, e, valid):
    """Error with its mean removed, on the 10 % of valid samples with the largest |dI/dt|."""
    didt = np.abs(np.diff(i, prepend=i[0]) / np.diff(t, prepend=t[0] - 1.0))
    cand = np.flatnonzero(valid & np.isfinite(didt) & (didt > 0))
    n = int(np.ceil(0.1 * np.count_nonzero(valid)))
    if cand.size == 0 or n == 0:
        return metrics([])
    sel = cand[np.argsort(-didt[cand], kind="stable")[: min(n, cand.size)]]
    return metrics(e[sel] - np.mean(e[sel]))


def score(res, capacity):
    t, e = res["t"], res["v_sim"] - res["v_meas"]
    i, dt = res["i_meas"], res["dt"]
    valid = np.abs(res["i_applied"] - i) <= 1e-3  # samples where the model followed I
    disch = valid & (i >= -I_REST_A)
    ah_ref = np.cumsum(i * dt) / 3600
    soc_ref = res["soc0"] - np.r_[0, ah_ref[:-1]] / capacity
    trimmed = valid & (soc_ref >= SOC_FLOOR_FOR_TRIMMED)
    e_meas_Wh = float(np.sum(res["v_meas"] * i * dt) / 3600)
    e_sim_Wh = float(np.sum(res["v_sim"] * res["i_applied"] * dt) / 3600)
    return {
        "duration_h": float((t[-1] - t[0]) / 3600),
        "n_samples": int(t.size),
        "dt_median_s": float(np.median(np.diff(t))),
        "peak_discharge_A": float(i.max()),
        "peak_charge_A": float(-min(i.min(), 0.0)),
        "regen_sample_fraction": float(np.mean(i < -I_REST_A)),
        "net_discharged_Ah": float(np.sum(i * dt) / 3600),
        "battery_temp_C_mean": None,
        "soc0": res["soc0"],
        "soc0_method": res["soc0_method"],
        "n_model_current_clipped": int(res["n_clipped"]),
        "model_cutoff_reason": res["cutoff_reason"],
        "all": metrics(e[valid]),
        "discharge_and_rest_only": metrics(e[disch]),
        "soc_ref_ge_10pct": metrics(e[trimmed]),
        "transient_top_decile_didt": transient_metrics(t, i, e, valid)
        if res["kind"] == "drive cycle"
        else metrics([]),
        "energy_measured_Wh": e_meas_Wh,
        "energy_model_Wh": e_sim_Wh,
        "energy_error_pct": float(100 * (e_sim_Wh - e_meas_Wh) / e_meas_Wh),
        "final_model_soc": float(res["soc"][-1]),
    }


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    src, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    cal = json.loads((out / "calibration.json").read_text())
    names = sys.argv[3:] or list(cal["variants"])
    ts_dir = out / "timeseries"
    ts_dir.mkdir(parents=True, exist_ok=True)
    all_rows = []
    for name in names:
        variant = cal["variants"][name]
        per_profile = {}
        for key, fname, label, kind in PROFILES:
            d = load_csv(src / fname)
            res = {**simulate(variant, d), "kind": kind}
            s = score(res, variant["capacity_Ah"])
            s["battery_temp_C_mean"] = float(np.mean(d["battery_temp_C"]))
            s["repeated_timestamps_dropped"] = d["dropped_samples"]
            s["samples_scored_all_window"] = s["all"]["n"]
            s.update({"profile": key, "label": label, "kind": kind, "file": fname})
            per_profile[key] = s
            if name in ("primary", "thevenin_1rc"):
                write_timeseries_gz(
                    ts_dir / f"{key}_{name}.csv.gz",
                    {
                        "time_s": res["t"],
                        "current_A_discharge_positive": res["i_meas"],
                        "voltage_measured_V": res["v_meas"],
                        "voltage_model_V": res["v_sim"],
                        "soc_model": res["soc"],
                    },
                )
            row = {
                "variant": name,
                "profile": key,
                "label": label,
                "kind": kind,
                "duration_h": s["duration_h"],
                "peak_discharge_A": s["peak_discharge_A"],
                "regen_fraction": s["regen_sample_fraction"],
                "n_clipped": s["n_model_current_clipped"],
            }
            for window in (
                "all",
                "discharge_and_rest_only",
                "soc_ref_ge_10pct",
                "transient_top_decile_didt",
            ):
                for m in ("rmse_mV", "mae_mV", "max_abs_mV", "mean_mV"):
                    row[f"{window}.{m}"] = s[window][m]
            row["energy_error_pct"] = s["energy_error_pct"]
            all_rows.append(row)
            a = s["all"]
            print(
                f"[{name:8s}] {key:7s} {s['duration_h']:5.2f} h  RMSE {a['rmse_mV']:6.1f}  "
                f"MAE {a['mae_mV']:6.1f}  max {a['max_abs_mV']:6.1f}  bias {a['mean_mV']:+6.1f} mV"
                f"  clipped {s['n_model_current_clipped']}  dE {s['energy_error_pct']:+.2f} %"
            )
        write_json(
            out / f"metrics_{name}.json",
            {
                "variant": name,
                "calibration": {k: v for k, v in variant.items() if k != "ocv_curve"},
                "temperature_C": TEMPERATURE_C,
                "cutoff_V": CUTOFF_V,
                "max_current_A": MAX_CURRENT_A,
                "profiles": per_profile,
            },
        )
    cols = list(all_rows[0])
    lines = [",".join(cols)]
    for r in all_rows:
        lines.append(
            ",".join(
                "" if r[c] is None else (f"{r[c]:.4f}" if isinstance(r[c], float) else str(r[c]))
                for c in cols
            )
        )
    (out / "metrics_all_variants.csv").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
