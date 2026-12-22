"""Helpers of the battery-validation study (experiments/battery_validation) on synthetic data."""

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
STUDY = ROOT / "experiments" / "battery_validation"


def load(name):
    sys.path.insert(0, str(STUDY))
    try:
        spec = importlib.util.spec_from_file_location(f"bv_{name}", STUDY / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(STUDY))


common = load("common")
calibrate = load("calibrate")
validate = load("validate")


def write_csv(path, rows):
    header = "time_s,voltage_V,current_A,ah_Ah,battery_temp_C,chamber_temp_C\n"
    path.write_text(header + "\n".join(",".join(map(str, r)) for r in rows) + "\n")


def test_repeated_timestamps_are_dropped_and_counted(tmp_path):
    rows = [(t, 4.0, -1.0, 0.0, 25.0, 25.0) for t in (0.0, 0.1, 0.1, 0.2, 0.3, 0.3)]
    write_csv(tmp_path / "x.csv", rows)
    d = common.load_csv(tmp_path / "x.csv")
    assert list(d["time_s"]) == [0.0, 0.1, 0.2, 0.3] and d["dropped_samples"] == 2


def test_metrics_and_monotone_fit():
    m = common.metrics([0.003, -0.004])
    assert m["rmse_mV"] == pytest.approx(np.sqrt((9 + 16) / 2))
    assert (m["mae_mV"], m["max_abs_mV"], m["mean_mV"]) == pytest.approx((3.5, 4.0, -0.5))
    assert list(calibrate.isotonic_increasing([1.0, 3.0, 2.0, 4.0])) == [1.0, 2.5, 2.5, 4.0]


def test_pulse_segments_and_step_resistance():
    assert calibrate.segments(np.array([0, 0, -2, -2, -2, 0, 0, -4, -4, 0])) == [(2, 5), (7, 9)]
    i = np.array([0] * 3 + [-2] * 12 + [0] * 3 + [-4] * 12 + [0] * 3)
    t = np.arange(i.size) * 1.0
    v = np.where(i == 0, 4.0, 4.0 + i * 0.025)  # R = 25 mOhm
    d = {"time_s": t, "voltage_V": v, "current_A": i.astype(float),
         "ah_Ah": np.cumsum(i * 1.0) / 3600, "battery_temp_C": np.full(i.size, 25.0)}  # fmt: skip
    cal = calibrate.hppc_calibration(d)
    assert cal["n_pulses"] == 2
    assert cal["r_inst_median_ohm"] == pytest.approx(0.025)
    assert cal["r_10s_median_ohm"] == pytest.approx(0.025)


def test_simulated_voltage_follows_the_rint_equation_under_imposed_current():
    variant = {"capacity_Ah": 2.0, "internal_resistance_ohm": 0.05,
               "ocv_curve": [[0.0, 3.0], [1.0, 4.2]]}  # fmt: skip
    t = np.arange(200) * 1.0
    i_dataset = -np.where((t >= 10) & (t < 150), 2.0, 0.0)  # discharge is negative in the data
    d = {"time_s": t, "voltage_V": np.full(t.size, 4.2), "current_A": i_dataset}
    res = validate.simulate(variant, d)
    soc = res["soc"]
    expected = 3.0 + 1.2 * soc - (-i_dataset) * 0.05
    assert np.allclose(res["v_sim"], expected, atol=1e-9)
    assert soc[-1] == pytest.approx(1 - 2.0 * 140 / 3600 / 2.0)


def synthetic_hppc(r0, branches, gap_after=None):
    """Pulses of 10 s at 0.1 s sampling, 1200 s rests at 1 s; voltage from the exact
    interval-average solution (the form HoloEnergy reports)."""
    t, i = [0.0], [0.0]
    for amps in (-1.0, -2.0, -4.0, -6.0):
        t += list(t[-1] + 0.1 * np.arange(1, 101))
        i += [amps] * 100
        t += list(t[-1] + np.arange(1, 1201))
        i += [0.0] * 1200
    t, i = np.array(t), np.array(i)
    ih = -i
    v = 4.0 - r0 * ih
    for r, tau in branches:
        v -= r * calibrate.interval_average(t, ih, tau)
    ah = np.r_[0.0, np.cumsum(i[:-1] * np.diff(t))] / 3600
    return {"time_s": t, "voltage_V": v, "current_A": i, "ah_Ah": ah}


def test_filtered_current_is_the_exact_zero_order_hold_response():
    t = np.arange(0, 50, 0.5)
    x = calibrate.filtered_current(t, np.ones_like(t), 4.0)
    assert x[0] == 0 and np.allclose(x, 1 - np.exp(-t / 4.0))
    # Interval average of 1 - exp(-t/tau) over [t_k, t_k + dt].
    avg = calibrate.interval_average(t, np.ones_like(t), 4.0)
    exact = 1 - 4.0 / 0.5 * (np.exp(-t / 4.0) - np.exp(-(t + 0.5) / 4.0))
    assert np.allclose(avg, exact)


@pytest.mark.parametrize("n", [1, 2])
def test_rc_fit_recovers_known_parameters(n):
    branches = [(0.015, 20.0)] if n == 1 else [(0.010, 3.0), (0.012, 150.0)]
    d = synthetic_hppc(0.020, branches)
    flat = [[0.0, 4.0], [1.0, 4.0]]
    windows = calibrate.pulse_windows(d, flat, capacity=100.0)
    assert len(windows) == 4
    fit = calibrate.fit_thevenin(windows, n)
    assert fit["internal_resistance_ohm"] == pytest.approx(0.020, rel=0.02)
    for got, (r, tau) in zip(fit["rc_branches"], branches, strict=True):
        assert got["resistance_ohm"] == pytest.approx(r, rel=0.05)
        assert got["time_constant_s"] == pytest.approx(tau, rel=0.06)
    assert fit["fit_rmse_mV"] < 0.5 and not fit["tau_at_grid_edge"]


def test_pulse_windows_stop_at_recording_gaps():
    d = synthetic_hppc(0.02, [(0.01, 10.0)])
    cut = np.searchsorted(d["time_s"], d["time_s"][0] + 500.0)
    d = {k: np.r_[v[:cut], v[cut + 50 :]] for k, v in d.items()}  # 50 s recording gap
    first = calibrate.pulse_windows(d, [[0.0, 4.0], [1.0, 4.0]], capacity=100.0)[0]
    assert first[0][-1] < d["time_s"][cut]


def test_l2_simulation_follows_the_thevenin_equations_with_charge_samples():
    variant = {"capacity_Ah": 1000.0, "internal_resistance_ohm": 0.05,
               "ocv_curve": [[0.0, 3.6], [1.0, 3.6]],
               "rc_branches": [{"resistance_ohm": 0.03, "time_constant_s": 5.0}]}  # fmt: skip
    t = np.arange(120) * 0.5
    ih = np.where(t < 20, 3.0, np.where(t < 40, -2.0, 0.0))  # discharge, charge, rest
    d = {"time_s": t, "voltage_V": np.full(t.size, 3.6), "current_A": -ih}
    res = validate.simulate(variant, d)
    expected = 3.6 - 0.05 * ih - 0.03 * calibrate.interval_average(t, ih, 5.0)
    assert np.allclose(res["v_sim"], expected, atol=1e-9)


def test_transient_metric_uses_the_top_decile_of_current_slew_and_removes_the_mean():
    t = np.arange(100.0)
    i = np.zeros(100)
    i[10::10] = 5.0  # nine one-sample spikes: 18 equally steep samples (rise and fall)
    e = np.full(100, 0.010)
    e[i != 0] = 0.030  # 30 mV on the rises, 10 mV on the falls and elsewhere
    m = validate.transient_metrics(t, i, e, np.ones(100, bool))
    assert m["n"] == 10  # exactly 10 % of the samples; ties taken in time order
    assert m["mean_mV"] == pytest.approx(0.0, abs=1e-9)  # mean removed (20 mV)
    assert m["rmse_mV"] == pytest.approx(10.0)
    assert validate.transient_metrics(t, np.zeros(100), e, np.ones(100, bool))["n"] == 0


temperature_study = load("temperature_study")


def test_ocv_on_the_reference_axis_ends_where_the_cold_charge_ends():
    cold = {"capacity_Ah": 1.0, "ocv_curve": [[0.0, 3.0], [1.0, 4.0]]}
    ocv, f = temperature_study.ocv_on_reference(cold, q_ref=2.0)
    soc = temperature_study.SOC_GRID
    assert f == 0.5
    assert np.allclose(ocv[soc <= 0.5], 3.0)
    assert ocv[-1] == pytest.approx(4.0) and np.interp(0.75, soc, ocv) == pytest.approx(3.5)


def test_temperature_tables_reproduce_each_calibration_at_its_temperature():
    _, make_battery = common.import_holoenergy()
    cold = {"capacity_Ah": 2.0, "internal_resistance_ohm": 0.06,
            "ocv_curve": [[0.0, 3.0], [0.5, 3.6], [1.0, 4.1]]}  # fmt: skip
    warm = {"capacity_Ah": 2.5, "internal_resistance_ohm": 0.03,
            "ocv_curve": [[0.0, 3.1], [0.5, 3.7], [1.0, 4.2]]}  # fmt: skip
    pack = temperature_study.with_start_curve(temperature_study.table_pack(cold, warm), 0.0)
    section = {
        "model": "rint", "capacity_Ah": pack["capacity_Ah"], "nominal_voltage_V": 3.6,
        "initial_soc": 1.0, "max_current_A": 25, "cutoff_voltage_V": 2.5,
        "internal_resistance_ohm": pack["internal_resistance_ohm"],
        "ocv_curve": pack["ocv_curve"], **pack["battery_extra"],
    }  # fmt: skip
    batt = make_battery(section)
    assert batt.resistance(0) == pytest.approx(0.06) and batt.resistance(25) == pytest.approx(0.03)
    assert batt.available_charge_Ah(0) == pytest.approx(2.0)  # the cold accessible charge
    assert batt.available_charge_Ah(25) == pytest.approx(2.5)
    assert batt.ocv(0) == pytest.approx(4.1) and batt.ocv(25) == pytest.approx(4.2)
    batt.soc = 1 - 0.5 * 2.0 / 2.5  # half of the cold charge drawn
    assert batt.ocv(0) == pytest.approx(3.6)
    assert batt.ocv(12.5) == pytest.approx((3.6 + np.interp(0.6, [0, 0.5, 1], [3.1, 3.7, 4.2])) / 2)


@pytest.mark.parametrize(
    ("temperature_C", "expected"),
    [(0.0, (0.04, 40.0)), (10.0, (0.032, 36.0)), (25.0, (0.02, 30.0)), (-5.0, (0.04, 40.0))],
)
def test_l2_table_pack_interpolates_the_branch_to_the_chamber_temperature(temperature_C, expected):
    base = {"ocv_curve": [[0.0, 3.0], [1.0, 4.1]]}
    cold = {**base, "capacity_Ah": 2.0, "internal_resistance_ohm": 0.06,
            "rc_branches": [{"resistance_ohm": 0.04, "time_constant_s": 40.0}]}  # fmt: skip
    warm = {**base, "capacity_Ah": 2.5, "internal_resistance_ohm": 0.03,
            "rc_branches": [{"resistance_ohm": 0.02, "time_constant_s": 30.0}]}  # fmt: skip
    pack = temperature_study.table_pack_l2(cold, warm, temperature_C)
    (branch,) = pack["rc_branches"]
    assert (branch["resistance_ohm"], branch["time_constant_s"]) == pytest.approx(expected)
    # The rest is the L1 table pack: series resistance and capacity follow the two calibrations.
    assert pack["internal_resistance_ohm"] == 0.03 and pack["capacity_Ah"] == 2.5
    assert pack["battery_extra"]["resistance_temperature_curve"] == [[0.0, 2.0], [25.0, 1.0]]
