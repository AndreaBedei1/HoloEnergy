"""Paper table: HoloEnergy L1 (primary) and L2 (thevenin_1rc) per validation profile, next to the values
REPORTED by gz_ecm_battery_plugin v1.3.0 (Zenodo archive, results/
validation_dynamic_profiles.csv; read as a data file, never executed).

    python -I summary_table.py <results_dir> <gz_results_csv>
"""

import csv
import json
import pathlib
import sys

GZ_NAME = {
    "US06": "US06",
    "UDDS": "UDDS",
    "LA92": "LA92",
    "HWFET": "HWFET",
    "Mixed1": "Mixed 1",
    "Mixed2": "Mixed 2",
}


def r1(value):
    return "" if value is None else round(value, 1)


def main():
    results, gz_csv = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    prim = json.loads((results / "metrics_primary.json").read_text())["profiles"]
    sens = {
        v: json.loads((results / f"metrics_{v}.json").read_text())["profiles"]
        for v in ("c20_ocv", "r_10s", "thevenin_1rc", "thevenin_2rc")
    }
    with gz_csv.open() as fh:
        gz = {r["profile"]: r for r in csv.DictReader(fh)}
    cols = [
        "profile",
        "kind",
        "duration_h",
        "peak_discharge_A",
        "regen_fraction",
        "rmse_mV",
        "mae_mV",
        "max_abs_mV",
        "bias_mV",
        "rmse_V",
        "mae_V",
        "max_abs_V",
        "rmse_soc_ge_10pct_mV",
        "max_abs_soc_ge_10pct_mV",
        "energy_error_pct",
        "sens_c20_ocv_rmse_mV",
        "sens_r10s_rmse_mV",
        "gz_reported_ecm_rmse_mV",
        "gz_reported_ecm_max_mV",
        "gz_reported_ecm_oracle_rmse_mV",
        "gz_reported_linear_rmse_mV",
        "transient_rmse_mV",
        "l2_rmse_mV",
        "l2_mae_mV",
        "l2_max_abs_mV",
        "l2_bias_mV",
        "l2_energy_error_pct",
        "l2_transient_rmse_mV",
        "sens_l2_2rc_rmse_mV",
        "gz_reported_ecm_transient_mV",
        "gz_reported_linear_transient_mV",
    ]
    rows = []
    for key, p in prim.items():
        a, w = p["all"], p["soc_ref_ge_10pct"]
        g = gz.get(GZ_NAME.get(key, ""), {})
        l2 = sens["thevenin_1rc"][key]
        rows.append(
            {
                "profile": p["label"],
                "kind": p["kind"],
                "duration_h": round(p["duration_h"], 3),
                "peak_discharge_A": round(p["peak_discharge_A"], 2),
                "regen_fraction": round(p["regen_sample_fraction"], 3),
                "rmse_mV": round(a["rmse_mV"], 1),
                "mae_mV": round(a["mae_mV"], 1),
                "max_abs_mV": round(a["max_abs_mV"], 1),
                "bias_mV": round(a["mean_mV"], 1),
                "rmse_V": round(a["rmse_mV"] / 1e3, 4),
                "mae_V": round(a["mae_mV"] / 1e3, 4),
                "max_abs_V": round(a["max_abs_mV"] / 1e3, 4),
                "rmse_soc_ge_10pct_mV": round(w["rmse_mV"], 1),
                "max_abs_soc_ge_10pct_mV": round(w["max_abs_mV"], 1),
                "energy_error_pct": round(p["energy_error_pct"], 2),
                "sens_c20_ocv_rmse_mV": round(sens["c20_ocv"][key]["all"]["rmse_mV"], 1),
                "sens_r10s_rmse_mV": round(sens["r_10s"][key]["all"]["rmse_mV"], 1),
                "gz_reported_ecm_rmse_mV": g.get("ecm_rmse_mV", ""),
                "gz_reported_ecm_max_mV": g.get("ecm_max_mV", ""),
                "gz_reported_ecm_oracle_rmse_mV": g.get("ecm_oracle_rmse_mV", ""),
                "gz_reported_linear_rmse_mV": g.get("linear_rmse_mV", ""),
                "transient_rmse_mV": r1(p["transient_top_decile_didt"]["rmse_mV"]),
                "l2_rmse_mV": round(l2["all"]["rmse_mV"], 1),
                "l2_mae_mV": round(l2["all"]["mae_mV"], 1),
                "l2_max_abs_mV": round(l2["all"]["max_abs_mV"], 1),
                "l2_bias_mV": round(l2["all"]["mean_mV"], 1),
                "l2_energy_error_pct": round(l2["energy_error_pct"], 2),
                "l2_transient_rmse_mV": r1(l2["transient_top_decile_didt"]["rmse_mV"]),
                "sens_l2_2rc_rmse_mV": round(sens["thevenin_2rc"][key]["all"]["rmse_mV"], 1),
                "gz_reported_ecm_transient_mV": g.get("ecm_transient_mV", ""),
                "gz_reported_linear_transient_mV": g.get("linear_transient_mV", ""),
            }
        )
    with (results / "summary_table.csv").open("w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=cols)
        wr.writeheader()
        wr.writerows(rows)
    for r in rows:
        print(" | ".join(str(r[c]) for c in cols))


if __name__ == "__main__":
    main()
