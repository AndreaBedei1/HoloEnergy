"""L2 Thevenin battery: Rint plus first-order RC branches (synthetic fixtures, no measured data)."""

import copy
from math import exp

import pytest

from holoenergy import EnergyAwareEnv
from holoenergy._validation import ConfigurationError
from holoenergy.config import load_config, with_fidelity
from holoenergy.models.battery import RintBattery, TheveninBattery, make_battery

FLAT = [[0, 15], [1, 15]]


def thevenin(battery_config, branches, **changes):
    cfg = {**copy.deepcopy(battery_config), "model": "thevenin", "rc_branches": branches}
    cfg.update(changes)
    return make_battery(cfg)


def drive_current(batt, current_A, dt, steps):
    volts = []
    for _ in range(steps):
        u, r = batt.interval_model(25, dt)
        volts.append(batt.step(current_A * (u - current_A * r), dt, 25).voltage_V)
    return volts


def average_weight(dt, tau):
    """Interval-average weight of the starting branch voltage, tau (1 - e^(-dt/tau)) / dt."""
    return tau * (1 - exp(-dt / tau)) / dt


def test_make_battery_selects_thevenin(battery_config):
    batt = thevenin(battery_config, [{"resistance_ohm": 0.05, "time_constant_s": 10}])
    assert isinstance(batt, TheveninBattery)
    assert batt.polarisation_V() == 0.0


def test_zero_resistance_branch_reproduces_rint_exactly(battery_config):
    rint = RintBattery(battery_config)
    l2 = thevenin(battery_config, [{"resistance_ohm": 0.0, "time_constant_s": 5}])
    for power in (0, 40, 120, 60, 0, 150):
        a, b = rint.step(power, 0.5, 25), l2.step(power, 0.5, 25)
        assert b.voltage_V == pytest.approx(a.voltage_V, abs=1e-12)
        assert b.current_A == pytest.approx(a.current_A, abs=1e-12)
    assert l2.soc == pytest.approx(rint.soc, abs=1e-15)


def test_step_response_matches_the_exact_first_order_solution(battery_config):
    r0, r1, tau, current, dt = 0.1, 0.05, 4.0, 5.0, 0.5
    batt = thevenin(
        battery_config,
        [{"resistance_ohm": r1, "time_constant_s": tau}],
        ocv_curve=FLAT,
        capacity_Ah=1000,
    )
    volts = drive_current(batt, current, dt, 40)
    b = average_weight(dt, tau)
    for k, v in enumerate(volts):
        start = current * r1 * (1 - exp(-k * dt / tau))  # branch voltage at the step start
        average = current * r1 + (start - current * r1) * b
        assert v == pytest.approx(15 - current * r0 - average, abs=1e-9)
    assert batt.polarisation_V() == pytest.approx(current * r1 * (1 - exp(-40 * dt / tau)))


def test_polarisation_relaxes_at_rest_and_voltage_recovers(battery_config):
    batt = thevenin(
        battery_config,
        [{"resistance_ohm": 0.05, "time_constant_s": 2.0}],
        ocv_curve=FLAT,
        capacity_Ah=1000,
    )
    drive_current(batt, 8.0, 0.5, 30)
    loaded = batt.polarisation_V()
    rest = [batt.step(0, 0.5, 25).voltage_V for _ in range(20)]
    assert rest[0] == pytest.approx(15 - loaded * average_weight(0.5, 2.0))
    assert batt.polarisation_V() == pytest.approx(loaded * exp(-20 * 0.5 / 2.0))
    assert rest[-1] > rest[0] and rest[-1] < 15


def test_two_branches_add(battery_config):
    branches = [
        {"resistance_ohm": 0.02, "time_constant_s": 1.0},
        {"resistance_ohm": 0.03, "time_constant_s": 50.0},
    ]
    batt = thevenin(battery_config, branches, ocv_curve=FLAT, capacity_Ah=1000)
    drive_current(batt, 4.0, 0.1, 100)
    t = 100 * 0.1
    expected = 4.0 * (0.02 * (1 - exp(-t / 1.0)) + 0.03 * (1 - exp(-t / 50.0)))
    assert batt.polarisation_V() == pytest.approx(expected, rel=1e-9)


def test_energy_balance_closes_every_step(battery_config):
    batt = thevenin(battery_config, [{"resistance_ohm": 0.08, "time_constant_s": 3.0}])
    for power in (100, 100, 20, 0, 140, 60):
        point = batt.step(power, 0.5, 25)
        assert point.chemical_power_W == pytest.approx(point.power_W + point.resistive_loss_W)
        assert point.resistive_loss_W >= 0


def test_polarisation_lowers_the_current_limit(battery_config):
    branch = [{"resistance_ohm": 1.0, "time_constant_s": 1000.0}]
    batt = thevenin(battery_config, branch, ocv_curve=FLAT, capacity_Ah=1000, cutoff_voltage_V=13.5)
    fresh = batt.current_limit(25, 1.0)
    # Voltage-limited at the end of the interval, where the branch has grown for 1 s.
    assert fresh == pytest.approx(1.5 / (0.1 + 1.0 * (1 - exp(-1 / 1000))))
    drive_current(batt, 2.0, 1.0, 200)
    assert batt.polarisation_V() > 0.3
    limit = batt.current_limit(25, 1.0)
    assert limit < fresh
    for u, r in batt.voltage_constraints(25, 1.0):
        assert u - limit * r >= batt.cutoff_V - 1e-9


def test_reset_clears_polarisation(battery_config):
    batt = thevenin(battery_config, [{"resistance_ohm": 0.05, "time_constant_s": 2.0}])
    drive_current(batt, 5.0, 0.5, 10)
    assert batt.polarisation_V() > 0
    batt.reset()
    assert batt.polarisation_V() == 0 and batt.soc == battery_config["initial_soc"]


@pytest.mark.parametrize(
    "branches",
    [
        [],
        [{"resistance_ohm": -0.01, "time_constant_s": 1}],
        [{"resistance_ohm": 0.01, "time_constant_s": 0}],
        [{"resistance_ohm": 0.01}],
        [{"resistance_ohm": 0.01, "time_constant_s": 1, "capacitance_F": 100}],
        [{"resistance_ohm": 0.01, "time_constant_s": 1}] * 4,
        "not a list",
    ],
)
def test_invalid_branches_rejected(battery_config, branches):
    with pytest.raises(ConfigurationError):
        thevenin(battery_config, branches)


def test_rc_branches_only_valid_for_thevenin(battery_config):
    cfg = {**battery_config, "rc_branches": [{"resistance_ohm": 0.01, "time_constant_s": 1}]}
    with pytest.raises(ConfigurationError):
        RintBattery(cfg)


def test_config_maps_thevenin_to_l2(config):
    config["battery"] = {
        **config["battery"],
        "model": "thevenin",
        "rc_branches": [{"resistance_ohm": 0.05, "time_constant_s": 10}],
    }
    loaded = load_config(data=copy.deepcopy(config))
    assert loaded["fidelity_level"] == "L2"
    config["fidelity_level"] = "L1"
    with pytest.raises(ConfigurationError, match="fidelity"):
        load_config(data=config)


def test_l2_baselines_drop_branches_without_inventing_parameters(config):
    config["battery"] = {
        **config["battery"],
        "model": "thevenin",
        "rc_branches": [{"resistance_ohm": 0.05, "time_constant_s": 10}],
    }
    l2 = load_config(data=config)
    l1 = with_fidelity(l2, "L1")
    assert l1["fidelity_level"] == "L1" and l1["battery"]["model"] == "rint"
    assert "rc_branches" not in l1["battery"]
    assert l1["battery"]["internal_resistance_ohm"] == l2["battery"]["internal_resistance_ohm"]
    l0 = with_fidelity(l2, "L0")
    assert l0["battery"]["model"] == "energy_bucket"
    assert with_fidelity(l2, "L2")["battery"]["rc_branches"] == l2["battery"]["rc_branches"]
    rint = load_config(data={**config, "battery": {**config["battery"], "model": "rint"}})
    rint["battery"].pop("rc_branches")
    with pytest.raises(ConfigurationError):
        with_fidelity(rint, "L2")


def test_cutoff_holds_inside_the_step_and_power_does_not_chatter(battery_config):
    # Fast, strong branch at low SOC: polarisation grows a lot within one 1 s step.
    batt = thevenin(
        battery_config,
        [{"resistance_ohm": 1.0, "time_constant_s": 0.5}],
        initial_soc=0.1,
    )
    powers = []
    for _ in range(12):
        ocv, before = batt.ocv(25), batt.polarisation_V()
        point = batt.step(1000, 1.0, 25)
        powers.append(point.power_W)
        end_voltage = ocv - batt.polarisation_V() - point.current_A * batt.resistance(25)
        assert ocv - before - point.current_A * batt.resistance(25) >= batt.cutoff_V - 1e-9
        assert end_voltage >= batt.cutoff_V - 1e-9
    # Voltage-limited operation settles: no on/off switching between full power and zero.
    assert not batt.cutoff and min(powers) > 0
    assert max(powers[1:]) / min(powers[1:]) < 1.01


def test_thermal_limiter_accounts_for_branch_heat(config, fake):
    config["thermal"].update(
        thermal_capacity_J_per_C=50,
        cooling_coeff_W_per_C=0.1,
        derating_temperature_C=29.9,
        cutoff_temperature_C=30,
    )
    cfg = _l2_config_data(config, rc_branches=[{"resistance_ohm": 0.3, "time_constant_s": 5}])
    with EnergyAwareEnv(fake, config=cfg) as env:
        peak = 0.0
        for _ in range(300):
            env.step([40] * 8)
            peak = max(peak, env.thermal.temperature_C)
        # The anticipatory limit includes the branch heat I sum(v_k): no overshoot (a limiter
        # that saw only I^2 R0 lets this pack reach 30.05 degC).
        assert peak <= 30 + 1e-9


def test_wrapper_runs_l2_and_sags_more_than_l1_under_sustained_load(config, fake):
    l1_cfg = load_config(data=copy.deepcopy(config))
    l2_data = copy.deepcopy(config)
    l2_data["battery"].update(
        model="thevenin", rc_branches=[{"resistance_ohm": 0.2, "time_constant_s": 1.0}]
    )
    l2_cfg = load_config(data=l2_data)
    out = {}
    for name, cfg in (("L1", l1_cfg), ("L2", l2_cfg)):
        with EnergyAwareEnv(copy.deepcopy(fake), config=cfg) as env:
            for _ in range(50):
                energy = env.step([8] * 8)["Energy"]
        out[name] = energy
    assert out["L2"]["fidelity_level"] == "L2"
    assert out["L2"]["voltage_V"] < out["L1"]["voltage_V"] - 0.05
    assert out["L2"]["power_battery_loss_W"] > out["L1"]["power_battery_loss_W"]


def _l2_config_data(config, **battery):
    data = copy.deepcopy(config)
    data["battery"].update(
        {
            "model": "thevenin",
            "rc_branches": [{"resistance_ohm": 0.05, "time_constant_s": 0.2}],
            **battery,
        }
    )
    return load_config(data=data)


_l2_config = _l2_config_data


def test_polarisation_below_the_thruster_tables_stops_thrust_instead_of_crashing(config, fake):
    # OCV 13 V is inside the 10-20 V thruster tables; a 4.5 V polarisation puts the
    # interval-average source voltage near 9.5 V, below them. Thrust must stop (no
    # extrapolation) and resume once the branch relaxes; L1 cannot reach this state because
    # its source voltage is the OCV.
    cfg = _l2_config(config, initial_soc=0.5, internal_resistance_ohm=0.01, max_current_A=200)
    with EnergyAwareEnv(fake, config=cfg) as env:
        env.battery.branch_voltages_V = [4.5]
        first = env.step([10] * 8)["Energy"]
        for _ in range(20):
            env.step([10] * 8)
        assert env.battery.ocv(25) >= 10 and not env.battery.cutoff
    assert not any(fake.actions[0]) and first["voltage_V"] < 10
    assert any(fake.actions[-1])


def test_battery_signature_distinguishes_rc_branches(config, fake):
    signatures = set()
    for r in (0.05, 0.08):
        cfg = _l2_config(config)
        cfg["battery"]["rc_branches"][0]["resistance_ohm"] = r
        with EnergyAwareEnv(copy.deepcopy(fake), config=cfg) as env:
            signatures.add(env.evidence_map.battery_signature)
    assert len(signatures) == 2


def test_compare_models_runs_every_level_up_to_the_configured_one(config, tmp_path):
    from holoenergy.analysis.replay import compare_models

    calls = []

    def fake_run(cfg, commands, out, **kwargs):
        calls.append(cfg["fidelity_level"])
        return {"metrics": {"energy_Wh": 1.0}}

    import holoenergy.analysis.replay as replay

    original = replay.run_mission
    replay.run_mission = fake_run
    try:
        compare_models(_l2_config(config), [], tmp_path)
        compare_models(load_config(data=copy.deepcopy(config)), [], tmp_path / "l1")
    finally:
        replay.run_mission = original
    assert calls == ["L0", "L1", "L2", "L0", "L1"]


def test_a_thevenin_battery_profile_can_replace_a_vehicle_battery(tmp_path):
    from holoenergy.catalog import vehicle_config

    base = load_config(data=vehicle_config("bluerov2-heavy"))["battery"]
    pack = {k: v for k, v in base.items() if k != "metadata"}
    pack.update(model="thevenin", rc_branches=[{"resistance_ohm": 0.02, "time_constant_s": 30}])
    path = tmp_path / "pack.yaml"
    import yaml

    path.write_text(yaml.safe_dump(pack))
    with pytest.warns(UserWarning):
        cfg = load_config(data=vehicle_config("bluerov2-heavy", battery_profile=str(path)))
    assert cfg["fidelity_level"] == "L2"
