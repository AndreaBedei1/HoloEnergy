"""Native HoloOcean tests of holoenergy.native (real simulator; skipped unless enabled).

Run with ``HOLOENERGY_NATIVE=1 uv run pytest -q tests/test_native_holoocean.py``. Each test
starts one HoloOcean instance at a time through the launcher (patched HoloEnergy package,
fresh uuid4, no sonar) and records its measurements under ``runs/native_dev/verification``.
"""

import importlib.util
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("HOLOENERGY_NATIVE") != "1",
        reason="native HoloOcean tests need HOLOENERGY_NATIVE=1 and the HoloOcean interpreter",
    ),
    pytest.mark.filterwarnings("ignore::UserWarning"),
]


@pytest.fixture(scope="module")
def smoke():
    spec = importlib.util.spec_from_file_location("native_smoke", ROOT / "tools/native_smoke.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def checked(smoke, name):
    result = smoke.CHECKS[name]()
    smoke.record(name, result)
    return result


def test_default_bluerov2_mission_produces_a_report(smoke):
    r = checked(smoke, "default_mission")
    assert r["outcome"] == "completed" and r["report_has_mission"]
    assert [p["outcome"] for p in r["phase_log"]] == [
        "arrived",
        "arrived",
        "time",
        "arrived",
        "time",
    ]
    assert r["category_energy_Wh"]["propulsion"] > 0 and r["soc_loss"] > 0
    t = r["telemetry"]
    assert t["samples_received"] > 10 and t["runner_counters"]["dropped"] == 0
    assert t["dashboard_status"] == "ended" and t["dashboard_history_points"] > 10
    assert {"phase", "sim_time_s", "actuators", "components"} <= set(t["native_block_keys"])


def test_still_water_zero_wrench_spends_no_propulsion_energy(smoke):
    r = checked(smoke, "still_neutral")
    assert r["drift_propulsion_Wh"] == 0.0
    assert r["drift_max_abs_applied_force_N"] == 0.0
    # residual buoyancy is measured and reported, not asserted to be zero
    assert abs(r["residual_vertical_speed_m_s"]) < 0.05


def test_component_activation_changes_power_by_profile_value(smoke):
    r = checked(smoke, "components")
    assert r["delta_W"] == pytest.approx(r["expected_delta_W"], rel=1e-9)
    assert r["light_1_power_on_W"] == pytest.approx(r["lumen_profile_power_W"], rel=1e-9)


def test_soc_decreases_consistently_with_integrated_current(smoke):
    r = checked(smoke, "soc")
    assert r["relative_error"] < 1e-3
    assert r["report_soc_loss"] == pytest.approx(r["report_soc_loss_expected"], rel=1e-3)
    assert r["energy_Wh_integrated_power"] == pytest.approx(
        r["report_terminal_energy_Wh"], rel=1e-3
    )


def test_passive_drift_moves_with_current_without_propulsion_energy(smoke):
    r = checked(smoke, "drift_current")
    assert r["propulsion_Wh"] == 0.0 and r["max_abs_applied_force_N"] == 0.0
    assert r["displacement_m"][0] > 2.0
    # HoloOcean's steady drift speed is measured and reported (0 < v <= current), not assumed
    assert 0.0 < r["mean_tail_velocity_m_s"][0] <= r["current_m_s"][0]
    assert r["tail_velocity_spread_m_s"] < 1e-3  # steady state reached


def test_station_keeping_against_current_balances_the_drag(smoke):
    r = checked(smoke, "station_current")
    astern, facing, still = r["astern"], r["facing"], r["still_water"]
    assert still["propulsion_Wh"] == 0.0
    # settled: net applied body force equals the SI drag k U^2 (zero velocity: no damping)
    assert astern["tail_Fx_spread_N"] < 1.0 and facing["tail_Fx_spread_N"] < 1.0
    assert -astern["tail_mean_applied_body_Fx_N"] == pytest.approx(r["expected_drag_N"], rel=0.05)
    assert facing["tail_mean_applied_body_Fx_N"] == pytest.approx(r["expected_drag_N"], rel=0.05)
    assert astern["tail_max_position_error_m"] < 0.1 and facing["tail_max_position_error_m"] < 0.1
    assert astern["propulsion_Wh"] > 0.1 and facing["propulsion_Wh"] > 0.1


def test_power_limit_derates_applied_force_and_motion(smoke):
    r = checked(smoke, "power_limit")
    nominal, limited = r["nominal"], r["limited"]
    assert nominal["min_derating_factor"] == pytest.approx(1.0)
    assert limited["min_derating_factor"] < 0.9 and limited["limited_tick_fraction"] > 0.1
    assert limited["applied_over_commanded_force"] < nominal["applied_over_commanded_force"]
    assert limited["distance_x_m"] < nominal["distance_x_m"]


def test_manual_udp_path_with_watchdog(smoke):
    r = checked(smoke, "manual")
    assert r["outcome"] == "stopped_by_user" and r["partial"] is True
    assert r["status_sequence"][:2] == ["waiting_for_input", "active"]
    assert "input_lost" in r["status_sequence"]
    assert r["input_lost_max_abs_wrench"] == 0.0
    assert r["active_max_surge_N"] > 5.0
    assert r["displacement_m"][0] > 0.2
    kinds = [(e["type"], e["component"], e["state"]) for e in r["events"] if e["source"] == "user"]
    assert ("state", "light_1", "ACTIVE") in kinds and ("state_rejected", "light_1", "DIM") in kinds
