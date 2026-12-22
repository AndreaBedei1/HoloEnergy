"""Offline tests of manual piloting (holoenergy.native.manual) on the real actuation layer."""

import warnings

import numpy as np
import pytest
from native_fakes import FakeOcean

from holoenergy import EnergyAwareEnv
from holoenergy.native.coupling import control_contract, native_energy_config
from holoenergy.native.manual import ManualInputError, ManualMapper, axis_limits, dead_zone
from holoenergy.native.scenario import build_scenario

pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")


def env_for(profile):
    agent = build_scenario("SimpleUnderwater")["agents"][0]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        config, _ = native_energy_config(
            {"profile": f"package:vehicles/{profile}.yaml"}, agent, 100
        )
    return EnergyAwareEnv(FakeOcean(), config=config, control_contract=control_contract(config))


LIMITS = {"surge": (40.0, 50.0), "sway": (40.0, 40.0), "heave": (60.0, 60.0), "yaw": (5.0, 5.0)}


def test_limits_are_the_allocatable_wrench_at_the_bus_voltage():
    env = env_for("bluerov2_heavy_holoocean")
    lo, hi = env.actuation.bounds(16.0)
    limits = axis_limits(env.actuation, 16.0)
    surge = env.actuation.allocator.max_wrench_along([1, 0, 0, 0, 0, 0], lo, hi)
    assert limits["surge"][1] == pytest.approx(surge)
    # the positive surge limit is exactly allocatable, slightly more is not
    ok = env.actuation.allocate([limits["surge"][1], 0, 0, 0, 0, 0], 16.0)
    over = env.actuation.allocate([limits["surge"][1] * 1.01, 0, 0, 0, 0, 0], 16.0)
    assert ok.residual_norm < 1e-6 < over.residual_norm
    # direct Heavy: every T200 is bounded by the HoloOcean clamp (28.75 N), 4 verticals
    assert limits["heave"][1] == pytest.approx(4 * 28.75, rel=1e-6)


def test_six_thruster_limits_follow_the_t200_bounds_at_the_voltage():
    env = env_for("bluerov2_standard_6t")
    vertical = env.propulsion.thrusters[-1]
    for voltage in (13.0, 16.0):
        limits = axis_limits(env.actuation, voltage)
        expected = 2 * vertical.max_force(voltage, "forward")
        assert limits["heave"][1] == pytest.approx(expected, rel=1e-6)
    assert (
        axis_limits(env.actuation, 13.0)["heave"][1] < axis_limits(env.actuation, 16.0)["heave"][1]
    )


def test_dead_zone_is_continuous_and_rescaled():
    assert dead_zone(0.04, 0.05) == 0.0
    assert dead_zone(0.05, 0.05) == 0.0
    assert dead_zone(1.0, 0.05) == pytest.approx(1.0)
    assert dead_zone(-0.525, 0.05) == pytest.approx(-0.5)


def test_axes_scale_by_sign_specific_limits_and_absolute_fraction():
    m = ManualMapper(LIMITS, rate_per_s=1e9, max_fraction=0.5)
    m.command({"surge": 1.0, "sway": -1.0, "heave": 0.0, "yaw": 1.0}, now=0.0)
    m.wrench(0.0)
    wrench, status, _ = m.wrench(0.01)
    assert status == "active"
    assert wrench == pytest.approx([25.0, -20.0, 0.0, 0.0, 0.0, 2.5])
    m.command({"surge": -1.0}, now=0.02)
    wrench, _, _ = m.wrench(0.03)
    assert wrench[0] == pytest.approx(-20.0)


def test_rate_limit_slews_output():
    m = ManualMapper(LIMITS, rate_per_s=2.0, dead_zone=0.0)
    m.command({"surge": 1.0}, now=0.0)
    m.wrench(0.0)
    _, _, out = m.wrench(0.1)
    assert out["surge"] == pytest.approx(0.2)
    for k in range(2, 10):
        m.command({"surge": 1.0}, now=k * 0.05)
        m.wrench(k * 0.05)
    assert m.output["surge"] == pytest.approx(0.9)


def test_watchdog_zeroes_wrench_after_half_a_second_and_recovers():
    m = ManualMapper(LIMITS, rate_per_s=1e9, dead_zone=0.0)
    assert m.wrench(0.0)[1] == "waiting_for_input"
    m.command({"heave": 1.0}, now=1.0)
    m.wrench(1.0)
    assert m.wrench(1.4)[0][2] == pytest.approx(60.0)
    wrench, status, _ = m.wrench(1.51)
    assert status == "input_lost" and wrench == [0.0] * 6
    m.command({"heave": 0.5}, now=2.0)
    m.wrench(2.0)
    assert m.wrench(2.01)[0][2] == pytest.approx(30.0)


def test_stop_latches_zero_and_ignores_later_input():
    m = ManualMapper(LIMITS, rate_per_s=1e9)
    m.command({"surge": 1.0}, now=0.0)
    m.stop()
    m.command({"surge": 1.0}, now=0.1)
    wrench, status, _ = m.wrench(0.1)
    assert status == "stopped" and not np.any(wrench)


def test_invalid_axes_are_refused():
    m = ManualMapper(LIMITS)
    for bad in ({"surge": 1.5}, {"roll": 0.1}, {"surge": float("nan")}, {"surge": True}, [0.1]):
        with pytest.raises(ManualInputError):
            m.command(bad, now=0.0)
