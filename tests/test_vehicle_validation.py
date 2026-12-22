"""Vehicle power comparison (experiments/vehicle_validation) on synthetic recordings."""

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
STUDY = ROOT / "experiments" / "vehicle_validation"
DT_CMD, DT_BAT, HOTEL = 0.02, 0.1, 20.0


def load(name):
    sys.path.insert(0, str(STUDY))
    try:
        spec = importlib.util.spec_from_file_location(f"vv_{name}", STUDY / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(STUDY))


vp = load("validate_power")
eb = load("extract_bags")


class LinearThruster:
    """Zero power inside the band |u| < 0.07, then 200 W per unit command."""

    def power(self, u, voltage, units):
        assert units == "normalized_command" and 10 <= voltage <= 20
        return 0.0 if abs(u) < 0.07 else 200.0 * abs(u)


class VoltageThruster(LinearThruster):
    """LinearThruster scaled by voltage / 16 V."""

    def power(self, u, voltage, units):
        return super().power(u, voltage, units) * voltage / 16.0


def within(t, spans):
    spans = list(spans)
    if not spans:
        return np.zeros(np.shape(t), bool)
    return np.any([(t >= a - 1e-9) & (t < b - 1e-9) for a, b in spans], axis=0)


def recording(push=((20, 60),), joystick=(), measured=None, extra=(), **options):
    """MPC commands, thruster 1 at 1700 us (100 W) during `push` and (column, start, end, pwm)
    for each item of `extra`, except during the `joystick` spans."""
    duration = options.get("duration", 60)
    tp = np.round(np.arange(0, duration + 1e-9, DT_CMD), 6)
    tb = np.round(np.arange(0, duration + 1e-9, DT_BAT), 6)
    ch = np.full((tp.size, 18), 1500.0)
    joy = within(tp, joystick)
    ch[~joy, 9:17] = vp.MPC_TAIL_US  # the MPC signature, channels 15-16 included
    ch[:, 8] = np.where(joy, options.get("joystick_light", 1300.0), options.get("light", 1300.0))
    ch[~joy & within(tp, push), 0] = 1700.0
    for col, a, b, pwm in extra:
        ch[~joy & within(tp, [(a, b)]), col] = pwm
    power = measured(tb) if measured else HOTEL + 100.0 * within(tb, push)
    volts = np.full(tb.size, 16.0)
    battery = {"time_s": tb, "voltage_V": volts, "current_A": -power / volts}
    return battery, {"time_s": tp, **{f"pwm{k + 1}_us": ch[:, k] for k in range(18)}}


def analyse(*runs, model=None):
    return vp.analyse(model or LinearThruster(), {f"run{i}": r for i, r in enumerate(runs)})


def run0(doc, mapping="ch7_8"):
    return doc["mappings"][mapping]["runs"]["run0"]


def summary(doc, mapping="ch7_8"):
    return doc["mappings"][mapping]["summary"]


def test_matching_recording_recovers_the_hotel_load_and_a_unit_ratio():
    doc = analyse(recording())
    assert doc["hotel_by_light_us"]["ch7_8"]["1300"]["median_W"] == pytest.approx(HOTEL)
    assert doc["runs"]["run0"]["lag_s"] == 0.0
    r = run0(doc)
    assert r["propulsion_energy_ratio"] == pytest.approx(1.0, abs=1e-3)
    assert r["energy_error_pct"] == pytest.approx(0.0, abs=0.05)
    assert r["compared_s"] == pytest.approx(59.0, abs=0.11)  # 1 s guard after the MPC start


def test_joystick_commands_are_never_fed_to_the_model_nor_compared():
    def measured(tb):  # 500 W under the joystick, lagging 0.5 s into the MPC segment
        return np.where(within(tb, [(5, 15.5)]), 500.0, HOTEL + 100.0 * within(tb, [(20, 60)]))

    battery, commands = recording(joystick=[(5, 15)], measured=measured)
    commands["pwm3_us"] = np.where(within(commands["time_s"], [(5, 15)]), 1700.0, 1500.0)
    doc = analyse((battery, commands))
    r = run0(doc)
    assert r["propulsion_energy_ratio"] == pytest.approx(1.0, abs=1e-3)
    assert r["compared_s"] == pytest.approx(48.0, abs=0.21)  # 1 s guard after each MPC start
    sensitivity = summary(doc)["sensitivity"]
    assert sensitivity["guard_0s"] < 0.95  # without the guard the joystick's 500 W leaks in
    assert sensitivity["guard_2s"] == pytest.approx(1.0, abs=1e-3)


def test_over_predicted_propulsion_shows_in_the_ratio_not_in_the_hotel():
    doc = analyse(recording(measured=lambda tb: HOTEL + 80.0 * within(tb, [(20, 60)])))
    assert doc["hotel_by_light_us"]["ch7_8"]["1300"]["median_W"] == pytest.approx(HOTEL)
    assert summary(doc)["propulsion_energy_ratio_pooled"] == pytest.approx(1.25, abs=2e-3)


def test_hotel_reference_waits_for_lagging_power_to_settle():
    pushes = [(0, 10), (13, 40), (43, 60)]

    def measured(tb):  # propulsion power trails the commands by 1.5 s
        return HOTEL + 100.0 * within(tb - 1.5, pushes)

    doc = analyse(recording(push=pushes, measured=measured))
    hotel = doc["hotel_by_light_us"]["ch7_8"]["1300"]
    assert hotel["median_W"] == pytest.approx(HOTEL)
    assert hotel["intervals"] == 2 * round((3 - vp.SETTLE_S) / DT_BAT)
    assert doc["runs"]["run0"]["lag_s"] == pytest.approx(1.5)
    assert run0(doc)["propulsion_energy_ratio"] == pytest.approx(1.0, abs=1e-3)


def test_hotel_is_read_from_the_unshifted_measurement():
    pushes = [(0, 10), (13, 40), (43, 60)]

    def measured(tb):  # reported 0.3 s late at the rise and 1.9 s late at the fall
        return HOTEL + 100.0 * within(tb, [(a + 0.3, b + 1.9) for a, b in pushes])

    doc = analyse(recording(push=pushes, measured=measured))
    # Shifted by the estimated lag, the neutral spells would read the next rise.
    assert doc["runs"]["run0"]["lag_s"] > 0.5
    hotel = doc["hotel_by_light_us"]["ch7_8"]["1300"]
    assert hotel["median_W"] == pytest.approx(HOTEL)
    assert hotel["p75_W"] == pytest.approx(HOTEL)  # no reading from the next rise


def test_battery_samples_outside_the_command_span_are_ignored():
    battery, commands = recording()
    early = np.round(np.arange(-5.0, 0.0, DT_BAT), 6)
    battery = {
        "time_s": np.r_[early, battery["time_s"]],
        "voltage_V": np.r_[np.full(early.size, 16.0), battery["voltage_V"]],
        "current_A": np.r_[np.full(early.size, -300.0 / 16.0), battery["current_A"]],
    }
    doc = analyse((battery, commands))
    assert doc["runs"]["run0"]["command_span_s"] == pytest.approx(60.0)
    assert run0(doc)["propulsion_energy_ratio"] == pytest.approx(1.0, abs=1e-3)


def test_table_voltage_is_read_with_the_measurement_lag():
    def volts_at(t):
        return np.where(t < 30.0, 16.0, 12.0)

    battery, commands = recording(push=[(10, 50)])
    tb = battery["time_s"]
    # The pack voltage drops at 30 s; the monitor reports voltage and power 0.5 s late.
    true_power = HOTEL + 100.0 * within(tb - 0.5, [(10, 50)]) * volts_at(tb - 0.5) / 16.0
    battery["voltage_V"] = volts_at(tb - 0.5)
    battery["current_A"] = -true_power / battery["voltage_V"]
    doc = analyse((battery, commands), model=VoltageThruster())
    assert doc["runs"]["run0"]["lag_s"] == pytest.approx(0.5)
    assert run0(doc)["propulsion_energy_ratio"] == pytest.approx(1.0, abs=1e-4)
    # A 0.1 V lower table voltage, read at the same lag: (15.9 + 11.9) / (16 + 12).
    drop = vp.VOLTAGE_DROP_V
    expected = (16.0 - drop + 12.0 - drop) / 28.0
    assert summary(doc)["sensitivity"]["voltage_drop"] == pytest.approx(expected, abs=2e-4)


def test_bootstrap_resamples_every_mpc_segment():
    pushes = [(5, 15), (25, 35), (45, 55)]
    ratios = (1.0, 1.1, 1.25)

    def measured(tb):
        return HOTEL + sum(
            100.0 / r * within(tb, [span]) for r, span in zip(ratios, pushes, strict=True)
        )

    joystick = [(18, 20), (38, 40)]
    doc = analyse(recording(push=pushes, joystick=joystick, measured=measured))
    boot = summary(doc)["bootstrap"]
    assert boot["segments"] == 3
    # Drawing the same spell three times has probability 1/27 > 2.5 %: the extremes are the
    # 2.5th and 97.5th percentiles (they are not the 5th and 95th).
    assert boot["ci95_segments"] == pytest.approx([1.0, 1.25], abs=2e-3)
    # One run: the two-stage draw resamples the same three spells.
    assert boot["ci95_two_stage"] == pytest.approx([1.0, 1.25], abs=2e-3)
    assert run0(doc)["segment_ratio_range"] == pytest.approx([1.0, 1.25], abs=2e-3)


def test_stale_neutral_commands_do_not_enter_the_hotel_load():
    battery, commands = recording()
    keep = ~within(commands["time_s"], [(4, 10)])  # the MPC stops sending, neutral, for 6 s
    commands = {k: v[keep] for k, v in commands.items()}
    tb = battery["time_s"]
    power = np.where(within(tb, [(4.5, 10)]), 60.0, HOTEL + 100.0 * within(tb, [(20, 60)]))
    battery["current_A"] = -power / battery["voltage_V"]
    hotel = analyse((battery, commands))["hotel_by_light_us"]["ch7_8"]["1300"]
    assert hotel["median_W"] == pytest.approx(HOTEL)
    # 2.0-4.2 s and 10-20 s, where commands are at most 0.3 s old; not 4.3-10 s.
    assert hotel["intervals"] == 22 + 100


def test_hotel_load_is_a_median():
    def measured(tb):
        return np.where(within(tb, [(5.0, 5.1)]), 900.0, HOTEL + 100.0 * within(tb, [(20, 60)]))

    doc = analyse(recording(measured=measured))
    assert doc["hotel_by_light_us"]["ch7_8"]["1300"]["median_W"] == pytest.approx(HOTEL)


def test_command_timestamps_must_increase():
    battery, commands = recording()
    commands["time_s"] = commands["time_s"].copy()
    commands["time_s"][100], commands["time_s"][101] = (
        commands["time_s"][101],
        commands["time_s"][100],
    )
    with pytest.raises(SystemExit, match="command timestamps"):
        analyse((battery, commands))


def test_main_needs_recordings(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["validate_power.py", str(tmp_path), str(tmp_path / "out")])
    with pytest.raises(SystemExit, match="no \\*.battery.csv"):
        vp.main()


def test_lag_alignment_recovers_push_energy_cut_at_a_handover():
    def measured(tb):  # the push power trails by 0.5 s, past the handover to the joystick
        return HOTEL + 100.0 * within(tb - 0.5, [(10, 50)])

    doc = analyse(recording(push=[(10, 50)], joystick=[(50, 60)], measured=measured))
    run = doc["runs"]["run0"]
    assert run["lag_s"] == pytest.approx(0.5)
    assert run["pearson_r_best_lag"] == pytest.approx(1.0, abs=1e-6)
    assert run["pearson_r_lag0"] < 0.99
    assert run0(doc)["propulsion_energy_ratio"] == pytest.approx(1.0, abs=1e-3)
    # Unaligned, the last 0.5 s of measured push power falls under the joystick.
    assert summary(doc)["sensitivity"]["lag_0.0s"] == pytest.approx(40 / 39.5, abs=1e-3)


def test_stale_commands_before_a_handover_are_not_compared():
    battery, commands = recording(push=[(10, 50)], joystick=[(50, 60)])
    keep = ~within(commands["time_s"], [(49, 50)])  # no command for the last MPC second
    commands = {k: v[keep] for k, v in commands.items()}
    doc = analyse((battery, commands))
    # Commands older than 0.3 s from 49.28 s on: compared span 1.0-49.2 s.
    assert run0(doc)["compared_s"] == pytest.approx(48.2, abs=0.05)
    assert doc["runs"]["run0"]["stale_mpc_s"] == pytest.approx(0.8, abs=0.05)


def test_two_runs_two_lights_pool_their_hotel_loads_and_ratios():
    a = recording()
    b = recording(light=1250.0, measured=lambda tb: 18.0 + 80.0 * within(tb, [(20, 60)]))
    doc = analyse(a, b)
    hotels = doc["hotel_by_light_us"]["ch7_8"]
    assert hotels["1300"]["median_W"] == pytest.approx(HOTEL)
    assert hotels["1250"]["median_W"] == pytest.approx(18.0)
    s = summary(doc)
    assert s["propulsion_energy_ratio_runs"] == pytest.approx([1.0, 1.25], abs=2e-3)
    assert s["propulsion_energy_ratio_pooled"] == pytest.approx(8000 / 7200, abs=2e-3)
    hotel_energy = 2.0 * 59.0 * 2  # W s: 2 W over the 59 s compared in each run
    assert s["sensitivity"]["hotel_plus_2W"] == pytest.approx(8000 / (7200 - hotel_energy), 2e-3)
    assert s["sensitivity"]["hotel_minus_2W"] == pytest.approx(8000 / (7200 + hotel_energy), 2e-3)
    assert s["bootstrap"]["segments"] == 2
    assert s["bootstrap"]["ci95_segments"] == pytest.approx([1.0, 1.25], abs=2e-3)
    assert s["bootstrap"]["ci95_two_stage"] == pytest.approx([1.0, 1.25], abs=2e-3)
    assert s["propulsion_energy_ratio_leave_one_run_out"] == pytest.approx([1.0, 1.25], abs=2e-3)
    a_runs = doc["mappings"]["ch7_8"]["runs"]["run0"]  # 4000 W s predicted and measured
    assert a_runs["propulsion_energy_ratio_hotel_plus_2W"] == pytest.approx(4000 / 3882, 1e-3)
    assert a_runs["propulsion_energy_ratio_hotel_minus_2W"] == pytest.approx(4000 / 4118, 1e-3)
    # Spells settled 3 s, lights pooled: one hotel of 19 W for both runs, same total.
    assert s["sensitivity"]["hotel_settled_3s_lights_pooled"] == pytest.approx(8000 / 7200, 2e-3)


def test_voltage_drop_row_lowers_a_voltage_aware_prediction():
    doc = analyse(recording(), model=VoltageThruster())
    s = summary(doc)
    assert s["propulsion_energy_ratio_pooled"] == pytest.approx(1.0, abs=1e-3)
    expected = (16.0 - vp.VOLTAGE_DROP_V) / 16.0
    assert s["sensitivity"]["voltage_drop"] == pytest.approx(expected, abs=1e-3)


def test_command_level_split_with_a_lagged_measurement():
    extra = [(1, 30, 40, 1560.0)]  # thruster 2 at u = 0.15: 30 W, below the high threshold

    def measured(tb):
        late = tb - 0.5
        return HOTEL + 100.0 * within(late, [(10, 20)]) + 30.0 * within(late, [(30, 40)])

    doc = analyse(recording(push=[(10, 20)], extra=extra, measured=measured))
    split = summary(doc)["command_level_split"]
    assert split["high_commands"]["propulsion_energy_ratio"] == pytest.approx(1.0, abs=1e-3)
    assert split["other"]["propulsion_energy_ratio"] == pytest.approx(1.0, abs=1e-3)
    assert split["high_commands"]["propulsion_measured_Wh"] == pytest.approx(1000 / 3600, 1e-3)


def test_group_gains_recover_a_per_group_scaling():
    extra = [(4, 18, 30, 1700.0), (6, 35, 45, 1700.0)]  # thrusters 5 and 7

    def measured(tb):  # the joystick's 500 W trails 0.5 s into thruster 5's spell
        return np.where(
            within(tb, [(16, 18.5)]),
            500.0,
            HOTEL
            + 100.0 * within(tb, [(5, 15)])
            + 80.0 * within(tb, [(18, 30)])
            + 50.0 * within(tb, [(35, 45)]),
        )

    doc = analyse(recording(push=[(5, 15)], joystick=[(16, 18)], extra=extra, measured=measured))
    gains = summary(doc)["group_gains"]["all"]
    assert gains == pytest.approx({"1-4": 1.0, "5-6": 0.8, "7-8": 0.5}, abs=1e-3)


def test_channels_15_16_mapping_reads_the_mpc_tail_as_thrusters_7_and_8():
    doc = analyse(recording())
    # Channels 15-16 hold 1600 us under the MPC: 2 x 50 W more model power everywhere.
    assert doc["hotel_by_light_us"]["ch15_16"]["1300"]["median_W"] == pytest.approx(HOTEL - 100)
    assert doc["hotel_by_light_us"]["ch7_8"]["1300"]["median_W"] == pytest.approx(HOTEL)


def test_joystick_idle_power_is_reported_per_light_command():
    def measured(tb):
        return np.where(within(tb, [(5, 15)]), 28.0, HOTEL + 100.0 * within(tb, [(20, 60)]))

    doc = analyse(recording(joystick=[(5, 15)], measured=measured, joystick_light=1500.0))
    idle = doc["joystick_idle_by_light_us"]["1500"]
    assert idle["median_W"] == pytest.approx(28.0)
    assert idle["intervals"] == round((10 - vp.SETTLE_S) / DT_BAT)


@pytest.mark.parametrize("value", [0.0, 65535.0, 1000.0])
def test_released_unchanged_or_out_of_range_commands_stop_the_analysis(value):
    battery, commands = recording()
    commands["pwm2_us"] = commands["pwm2_us"].copy()
    commands["pwm2_us"][100] = value
    with pytest.raises(SystemExit, match="outside"):
        analyse((battery, commands))


def test_unknown_command_source_stops_the_analysis():
    battery, commands = recording()
    commands["pwm12_us"] = commands["pwm12_us"].copy()
    commands["pwm12_us"][50] = 65535.0
    with pytest.raises(SystemExit, match="neither"):
        analyse((battery, commands))


def test_mpc_light_command_must_be_constant():
    battery, commands = recording()
    commands["pwm9_us"] = commands["pwm9_us"].copy()
    commands["pwm9_us"][200:210] = 1250.0
    with pytest.raises(SystemExit, match="light"):
        analyse((battery, commands))


def test_duplicate_battery_timestamps_stop_the_analysis():
    battery, commands = recording()
    battery["time_s"] = battery["time_s"].copy()
    battery["time_s"][10] = battery["time_s"][9]
    with pytest.raises(SystemExit, match="strictly increasing"):
        analyse((battery, commands))


def test_hotel_load_needs_reference_intervals():
    extra = [(0, 30, 60, 1800.0)]
    with pytest.raises(SystemExit, match="reference intervals"):
        analyse(recording(push=[(0, 30)], extra=extra))


def test_constant_power_leaves_the_lag_undefined():
    with pytest.raises(SystemExit, match="lag"):
        analyse(recording(push=[(0, 60)]))


def test_mpc_message_count_check():
    mpc_row = (0.0, *([1500] * 9), *([1600] * 8), 1600)
    joystick_row = (0.0, *([1500] * 18))
    rows = [mpc_row] * 1000 + [joystick_row] * 500
    assert eb.check_mpc_count(rows, 1000, "bag") == 1000
    assert eb.check_mpc_count(rows, 1001, "bag") == 1000  # one missing counterpart tolerated
    for n_mpc in (999, 1003):
        with pytest.raises(SystemExit, match="MPC-signature"):
            eb.check_mpc_count(rows, n_mpc, "bag")


def test_packaged_t200_model_is_used_in_its_command_domain():
    model = vp.thruster_model()
    assert model.power(0.0, 16.0, "normalized_command") == 0.0
    full = model.power(1.0, 16.0, "normalized_command")
    assert 300 < full < 450  # manufacturer table at 16 V, full forward command
