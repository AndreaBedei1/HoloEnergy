"""Calibrate a HoloEnergy L1 (Rint) cell from the CALIBRATION files only.

Calibration files (Panasonic 18650PF, 25 degC, Kollmeyer 2018):
  * 25degC_5Pulse_HPPC_Pan18650PF.csv  -> capacity, OCV(SOC) from rest voltages, R
  * C20_OCV_Test_C20_25dC.csv          -> alternative pseudo-OCV (declared sensitivity)

No validation file is read here. Usage (HoloEnergy venv, isolated mode):

    python -I calibrate.py <derived_csv_dir> <results_dir>

Variants (all declared before any validation run):
  primary      : Q = total Ah discharged in the HPPC session (to 2.5 V);
                 OCV = rest voltage just before every HPPC pulse vs. SOC;
                 R   = median instantaneous step resistance (first 0.1 s sample).
  c20_ocv      : Q and OCV from the C/20 discharge branch (IR-corrected); R as primary.
  r_10s        : as primary but R = median 10-s pulse resistance (includes fast
                 polarisation, the usual DC-resistance definition for Rint models).
  thevenin_1rc : L2 (Thevenin) cell with the primary Q and OCV; R0, R1 and tau1 fitted
                 jointly to the HPPC pulse responses (see fit_thevenin).
  thevenin_2rc : as thevenin_1rc with two RC branches (sensitivity: model order).
"""

import pathlib
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from common import load_csv, write_json  # noqa: E402

I_ACTIVE_A = 0.05


def segments(i):
    active = np.abs(i) > I_ACTIVE_A
    edges = np.diff(active.astype(int))
    starts = np.where(edges == 1)[0] + 1
    ends = np.where(edges == -1)[0] + 1
    if active[0]:
        starts = np.r_[0, starts]
    if active[-1]:
        ends = np.r_[ends, len(i)]
    return list(zip(starts, ends, strict=True))


def isotonic_increasing(y):
    """Pool-adjacent-violators: least-squares nondecreasing fit (equal weights)."""
    blocks = []
    for v in y:
        blocks.append([float(v), 1])
        while len(blocks) > 1 and blocks[-2][0] > blocks[-1][0]:
            v2, n2 = blocks.pop()
            v1, n1 = blocks.pop()
            blocks.append([(v1 * n1 + v2 * n2) / (n1 + n2), n1 + n2])
    out = []
    for v, n in blocks:
        out.extend([v] * n)
    return np.array(out)


def hppc_calibration(d):
    t, v, i, ah = d["time_s"], d["voltage_V"], d["current_A"], d["ah_Ah"]
    capacity = float(-ah.min())
    pulses = []
    for s, e in segments(i):
        if s == 0:
            continue
        dt_step = t[s] - t[s - 1]
        i_nom = float(np.median(i[s:e]))
        rec = {
            "t_start_s": float(t[s]),
            "current_A": i_nom,
            "c_rate": abs(i_nom) / 2.9,
            "duration_s": float(t[e - 1] - t[s]),
            "v_rest_V": float(v[s - 1]),
            "ah_before_Ah": float(ah[s - 1]),
            "sample_gap_s": float(dt_step),
            # instantaneous step: first loaded sample (~0.1 s after the step)
            "r_inst_ohm": float((v[s - 1] - v[s]) / abs(i[s])),
        }
        k10 = np.searchsorted(t, t[s] + 10.0) - 1
        if t[e - 1] - t[s] >= 9.8 and k10 < e:
            rec["r_10s_ohm"] = float((v[s - 1] - v[k10]) / abs(i_nom))
        pulses.append(rec)
    if not pulses:
        sys.exit("No pulses found in HPPC file")
    soc = np.array([1 + p["ah_before_Ah"] / capacity for p in pulses] + [1 + ah[-1] / capacity])
    ocv = np.array([p["v_rest_V"] for p in pulses] + [float(v[-1])])
    order = np.argsort(soc, kind="stable")
    soc, ocv = soc[order], isotonic_increasing(ocv[order])
    # collapse equal SOC abscissae (same Ah reading) to their mean voltage
    xs, ys = [], []
    for x in np.unique(np.round(soc, 6)):
        xs.append(float(x))
        ys.append(float(ocv[np.isclose(np.round(soc, 6), x)].mean()))
    xs[0], xs[-1] = 0.0, 1.0  # endpoints are SOC 0 (end of session) and 1 (start)
    r_inst = np.array([p["r_inst_ohm"] for p in pulses])
    r_10 = np.array([p["r_10s_ohm"] for p in pulses if "r_10s_ohm" in p])
    gaps = np.array([p["sample_gap_s"] for p in pulses])
    return {
        "capacity_Ah": capacity,
        "ocv_curve": [[x, y] for x, y in zip(xs, ys, strict=True)],
        "r_inst_median_ohm": float(np.median(r_inst)),
        "r_inst_iqr_ohm": [float(np.percentile(r_inst, 25)), float(np.percentile(r_inst, 75))],
        "r_10s_median_ohm": float(np.median(r_10)),
        "r_10s_iqr_ohm": [float(np.percentile(r_10, 25)), float(np.percentile(r_10, 75))],
        "n_pulses": len(pulses),
        "n_pulses_10s": int(r_10.size),
        "step_sample_gap_s_max": float(gaps.max()),
        "battery_temp_C_mean": float(np.mean(d["battery_temp_C"])),
        "pulses": pulses,
    }


# RC fit, declared before any validation run. Each HPPC pulse window runs from the rest sample
# before the pulse to the sample before the next pulse; a window also ends at a recording gap
# longer than WINDOW_GAP_S (the record omits the samples of the SOC-step discharges, whose
# charge appears only as a jump of the Ah counter). The branches start relaxed in every window
# (the preceding rest is at least 1200 s), so time constants are searched on bounded grids.
WINDOW_GAP_S = 5.0
TAU_GRID_1RC = np.geomspace(0.5, 300.0, 120)
TAU_GRID_2RC_FAST = np.geomspace(0.5, 25.0, 40)  # disjoint from the slow grid
TAU_GRID_2RC_SLOW = np.geomspace(30.0, 600.0, 40)


def filtered_current(t, i, tau):
    """Branch state x_k / R for a first-order lag driven by i with zero-order hold, x_0 = 0.

    x_k is the value at the start of sample k (before sample k's current acts), matching the
    start-of-interval terminal voltage of HoloEnergy's battery models.
    """
    x = np.zeros_like(i, dtype=float)
    a = np.exp(-np.diff(t) / tau)
    for k in range(1, len(i)):
        x[k] = x[k - 1] * a[k - 1] + (1 - a[k - 1]) * i[k - 1]
    return x


def interval_average(t, i, tau):
    """Branch regressor v/R averaged over each sample interval with the current held:
    i + (x - i) tau (1 - exp(-dt/tau)) / dt, the form of HoloEnergy's interval_model()."""
    x = filtered_current(t, i, tau)
    dt = np.diff(t, append=t[-1] + (t[-1] - t[-2] if len(t) > 1 else 1.0))
    b = tau * -np.expm1(-dt / tau) / dt
    return i + (x - i) * b


def pulse_windows(d, ocv_curve, capacity):
    """(t, i_discharge_positive, y) per HPPC pulse; y = local OCV - V (the polarisation)."""
    t, v, i, ah = d["time_s"], d["voltage_V"], d["current_A"], d["ah_Ah"]
    soc_grid, ocv_grid = np.array(ocv_curve).T
    segs = [(s, e) for s, e in segments(i) if s > 0 and t[e - 1] - t[s] >= 9.8]
    starts = [s for s, _ in segments(i) if s > 0]
    windows = []
    for s, _ in segs:
        later = [k for k in starts if k > s]
        end = later[0] - 1 if later else len(t)
        gaps = np.where(np.diff(t[s - 1 : end]) > WINDOW_GAP_S)[0]
        if gaps.size:
            end = s - 1 + gaps[0] + 1
        idx = np.arange(s - 1, end)
        soc = 1 + ah[idx] / capacity
        ocv_local = (
            v[s - 1] + np.interp(soc, soc_grid, ocv_grid) - np.interp(soc[0], soc_grid, ocv_grid)
        )
        windows.append((t[idx], -i[idx], ocv_local - v[idx]))
    return windows


def fit_thevenin(windows, n_branches):
    """Variable projection: grid over time constants, linear least squares for R0 and R_k."""
    if n_branches == 1:
        grids = [TAU_GRID_1RC]
    elif n_branches == 2:
        grids = [TAU_GRID_2RC_FAST, TAU_GRID_2RC_SLOW]
    else:
        raise ValueError("n_branches must be 1 or 2")
    current = np.concatenate([w[1] for w in windows])
    y = np.concatenate([w[2] for w in windows])
    columns = {
        float(tau): np.concatenate([interval_average(w[0], w[1], tau) for w in windows])
        for grid in grids
        for tau in grid
    }
    combos = (
        [(float(tau),) for tau in grids[0]]
        if n_branches == 1
        else [(float(a), float(b)) for a in grids[0] for b in grids[1]]
    )
    best = None
    for taus in combos:
        a = np.column_stack([current, *(columns[tau] for tau in taus)])
        coef = np.linalg.lstsq(a, y, rcond=None)[0]
        resid = y - a @ coef
        sse = float(resid @ resid)
        if np.all(coef >= 0) and (best is None or sse < best[2]):
            best = (taus, coef, sse, y.size)
    if best is None:
        sys.exit("No RC fit with non-negative resistances")
    taus, coef, sse, n = best
    return {
        "internal_resistance_ohm": float(coef[0]),
        "rc_branches": [
            {"resistance_ohm": float(r), "time_constant_s": float(tau)}
            for r, tau in zip(coef[1:], taus, strict=True)
        ],
        "fit_rmse_mV": float(np.sqrt(sse / n) * 1e3),
        "n_windows": len(windows),
        "n_samples": int(n),
        "tau_at_grid_edge": any(tau in (g[0], g[-1]) for tau, g in zip(taus, grids, strict=True)),
    }


def c20_calibration(d, r_ohm, n_grid=41):
    i, v, ah = d["current_A"], d["voltage_V"], d["ah_Ah"]
    k_end = int(np.argmin(ah))  # end of the C/20 discharge branch
    dis = (np.arange(len(i)) <= k_end) & (i < -I_ACTIVE_A)
    first = int(np.argmax(dis))
    ah0 = float(ah[max(first - 1, 0)])  # the Ah counter is not zero when the discharge starts
    capacity = float(ah0 - ah[k_end])
    soc = 1 - (ah0 - ah[dis]) / capacity
    v_ocv = v[dis] - i[dis] * r_ohm  # i < 0: adds |I| R back
    order = np.argsort(soc)
    grid = np.linspace(0, 1, n_grid)
    vg = isotonic_increasing(np.interp(grid, soc[order], v_ocv[order]))
    return {
        "capacity_Ah": capacity,
        "c20_current_A": float(np.median(i[dis])),
        "ocv_curve": [[float(x), float(y)] for x, y in zip(grid, vg, strict=True)],
    }


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    src, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    hppc_data = load_csv(src / "25degC_5Pulse_HPPC_Pan18650PF.csv")
    hppc = hppc_calibration(hppc_data)
    windows = pulse_windows(hppc_data, hppc["ocv_curve"], hppc["capacity_Ah"])
    rc = {n: fit_thevenin(windows, n) for n in (1, 2)}
    c20 = c20_calibration(load_csv(src / "C20_OCV_Test_C20_25dC.csv"), hppc["r_inst_median_ohm"])
    base = {"capacity_Ah": hppc["capacity_Ah"], "ocv_curve": hppc["ocv_curve"]}
    variants = {
        "primary": {**base, "internal_resistance_ohm": hppc["r_inst_median_ohm"]},
        "c20_ocv": {
            "capacity_Ah": c20["capacity_Ah"],
            "ocv_curve": c20["ocv_curve"],
            "internal_resistance_ohm": hppc["r_inst_median_ohm"],
        },
        "r_10s": {**base, "internal_resistance_ohm": hppc["r_10s_median_ohm"]},
        "thevenin_1rc": {
            **base,
            "internal_resistance_ohm": rc[1]["internal_resistance_ohm"],
            "rc_branches": rc[1]["rc_branches"],
        },
        "thevenin_2rc": {
            **base,
            "internal_resistance_ohm": rc[2]["internal_resistance_ohm"],
            "rc_branches": rc[2]["rc_branches"],
        },
    }
    write_json(
        out / "calibration.json",
        {
            "variants": variants,
            "hppc": hppc,
            "c20": c20,
            "rc_fit": {"1rc": rc[1], "2rc": rc[2]},
        },
    )
    print(f"Q_HPPC = {hppc['capacity_Ah']:.4f} Ah, Q_C20 = {c20['capacity_Ah']:.4f} Ah")
    print(
        f"R_inst median = {hppc['r_inst_median_ohm'] * 1e3:.2f} mOhm "
        f"(IQR {[round(x * 1e3, 2) for x in hppc['r_inst_iqr_ohm']]}), "
        f"R_10s median = {hppc['r_10s_median_ohm'] * 1e3:.2f} mOhm, n = {hppc['n_pulses']}"
    )
    for n in (1, 2):
        f = rc[n]
        branches = ", ".join(
            f"R={b['resistance_ohm'] * 1e3:.2f} mOhm tau={b['time_constant_s']:.1f} s"
            for b in f["rc_branches"]
        )
        print(
            f"{n}RC: R0 = {f['internal_resistance_ohm'] * 1e3:.2f} mOhm, {branches}; "
            f"fit RMSE {f['fit_rmse_mV']:.2f} mV over {f['n_windows']} pulses"
            + ("; a time constant is at its grid edge" if f["tau_at_grid_edge"] else "")
        )
    print(
        f"OCV points (HPPC) = {len(hppc['ocv_curve'])}; max step sample gap "
        f"{hppc['step_sample_gap_s_max']:.3f} s"
    )


if __name__ == "__main__":
    main()
