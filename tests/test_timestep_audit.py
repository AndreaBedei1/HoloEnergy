"""Native timestep audit estimators on synthetic Chaos recursions; no Unreal launch."""

import importlib.util
import math
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


timestep = load("timestep_audit", "tools/audit_holoocean_timestep.py")

PARAMETERS = {
    "mass_kg": 11.5,
    "drag_coefficient": 0.8,
    "area_m2": 0.45,
    "density_kg_m3": 997.0,
    "linear_damping_per_s": 1.0,
    "fully_submerged_ratio": 1.0,
    "source_drag_scale_to_SI": 1.0,
}


def chaos_rows(case, tps, physics_dt, steps=6, v0=(0.0, 0.0, 0.0), accel=(0.0, 0.0, 0.0)):
    """Synthetic sensor rows from the UE 5.3 Chaos recursion with a known physics step."""
    c = PARAMETERS["linear_damping_per_s"]
    v, x, t = list(v0), [0.0, 0.0, 20.0], 0.0
    rows = []
    for step in range(-1, steps):
        if step >= 0:
            new_v = [
                (vi + ai * physics_dt) * (1 - c * physics_dt)
                for vi, ai in zip(v, accel, strict=True)
            ]
            x = [xi + vi * physics_dt for xi, vi in zip(x, new_v, strict=True)]
            sensor = [
                (nv - ov) * tps for nv, ov in zip(new_v, v, strict=True)
            ]  # dv / world DeltaTime
            v, t = new_v, t + 1 / tps
        else:
            sensor = [0.0, 0.0, 0.0]
        rows.append(
            {
                "case": case,
                "trial": 0,
                "ticks_per_sec": tps,
                "step": step,
                "time_s": t,
                "velocity_m_s": v,
                "position_m": x,
                "acceleration_sensor_m_s2": sensor,
                "angular_velocity_rad_s": [0.0, 0.0, 0.0],
                "collision": False,
            }
        )
    return rows


def test_predicted_physics_step_follows_the_ue_cap():
    assert timestep.predicted_physics_dt(20) == pytest.approx(1 / 30, rel=1e-7)
    assert timestep.predicted_physics_dt(30) == pytest.approx(1 / 30, rel=1e-7)
    assert timestep.predicted_physics_dt(100) == pytest.approx(0.01, rel=1e-7)


@pytest.mark.parametrize("tps,physics_dt", [(20, 1 / 30), (100, 0.01), (200, 0.005)])
def test_estimators_recover_the_integrated_step(tps, physics_dt):
    gravity = chaos_rows("gravity_air", tps, physics_dt, accel=(0, 0, -9.8))
    moving = chaos_rows("air_moving_x", tps, physics_dt, v0=(1.0, 0, 0), accel=(0, 0, -9.8))
    thrust = chaos_rows("thrust_x_10N_water", tps, physics_dt, accel=(10 / 11.5, 0, 0))
    for rows, key in (
        (gravity, "gravity_velocity"),
        (moving, "damping_ratio"),
        (thrust, "thrust_first_step"),
    ):
        values = timestep.estimates(rows, PARAMETERS)
        assert values[key], key
        assert all(math.isclose(v, physics_dt, rel_tol=1e-9) for v in values[key])
        assert all(math.isclose(v, physics_dt, rel_tol=1e-9) for v in values["kinematic_position"])
        assert all(
            math.isclose(v, 1 / tps, rel_tol=1e-9) for v in values["world_delta_from_sensor"]
        )


def test_evaluation_flags_a_capped_physics_step():
    rows = []
    for tps, dt in ((20, 1 / 30), (100, 0.01)):
        rows += chaos_rows("gravity_air", tps, dt, accel=(0, 0, -9.8))
        rows += chaos_rows("air_moving_x", tps, dt, v0=(1.0, 0, 0), accel=(0, 0, -9.8))
        rows += chaos_rows("thrust_x_10N_water", tps, dt, accel=(10 / 11.5, 0, 0))
    result = timestep.evaluate(rows, PARAMETERS, [20, 100])
    assert result["20"]["effective_to_client_ratio"] == pytest.approx(2 / 3, rel=1e-9)
    assert not result["20"]["physics_consistent_with_client_clock"]
    assert result["100"]["physics_consistent_with_client_clock"]
    assert result["20"]["world_delta_to_client_ratio"] == pytest.approx(1, rel=1e-9)


def test_continuous_still_water_solution_limits():
    v = timestep.continuous_still_water_velocity(2.5, 0.0, PARAMETERS)
    assert v == pytest.approx(2.5)
    later = timestep.continuous_still_water_velocity(2.5, 0.5, PARAMETERS)
    assert 0 < later < 2.5
    no_drag = dict(PARAMETERS, source_drag_scale_to_SI=0.0)
    assert timestep.continuous_still_water_velocity(2.5, 1.0, no_drag) == pytest.approx(
        2.5 * math.exp(-1.0)
    )


def explicit_still_water_rows(tps, steps=6, v0=2.5):
    """Explicit-Euler drag + ether drag from the set state; the priming tick is step -1."""
    k = (
        0.5
        * PARAMETERS["density_kg_m3"]
        * PARAMETERS["drag_coefficient"]
        * PARAMETERS["area_m2"]
        / PARAMETERS["mass_kg"]
    )
    dt = timestep.predicted_physics_dt(tps)
    v, rows = v0, []
    for step in range(-1, steps):
        v = (v - k * v * abs(v) * dt) * (1 - PARAMETERS["linear_damping_per_s"] * dt)
        rows.append({"ticks_per_sec": tps, "step": step, "velocity_m_s": [v, 0.0, 0.0]})
    return rows


@pytest.mark.parametrize("tps,reversal", [(30, True), (100, False), (200, False)])
def test_drag_stability_starts_from_the_set_state(tps, reversal):
    result = timestep.drag_stability(explicit_still_water_rows(tps), PARAMETERS)
    k = 0.5 * 997 * 0.8 * 0.45 / 11.5
    assert result["initial_velocity_m_s"] == 2.5
    assert result["explicit_step_number_K_v_dt_over_m"] == pytest.approx(
        k * 2.5 * timestep.predicted_physics_dt(tps)
    )
    assert result["max_abs_error_vs_explicit_prediction_m_s"] < 1e-12
    assert result["sign_reversal_observed"] is reversal
    assert result["trace"][0]["physics_time_s"] == pytest.approx(timestep.predicted_physics_dt(tps))
    # Explicit integration under-predicts the speed against the continuous solution.
    assert result["first_step_relative_error_vs_continuous"] < 0


def test_continuous_solution_is_sign_symmetric():
    forward = timestep.continuous_still_water_velocity(1.2, 0.3, PARAMETERS)
    backward = timestep.continuous_still_water_velocity(-1.2, 0.3, PARAMETERS)
    assert backward == pytest.approx(-forward)


def assert_close(a, b):
    if isinstance(a, dict):
        assert a.keys() == b.keys()
        for key in a:
            assert_close(a[key], b[key])
    elif isinstance(a, list):
        assert len(a) == len(b)
        for x, y in zip(a, b, strict=True):
            assert_close(x, y)
    elif isinstance(a, float):
        assert a == pytest.approx(b, rel=1e-12, abs=1e-300)
    else:
        assert a == b


def test_archived_campaign_reanalyzes_without_a_source_checkout(tmp_path, monkeypatch):
    import gzip
    import json
    import shutil
    import sys

    archived = ROOT / "experiments/results/holoocean_backend/verified_backend/timestep_patched"
    work = tmp_path / "timestep_patched"
    shutil.copytree(archived, work)
    with gzip.open(work / "raw.jsonl.gz", "rb") as packed, (work / "raw.jsonl").open("wb") as raw:
        shutil.copyfileobj(packed, raw)
    monkeypatch.setattr(sys, "argv", ["audit", "--output-dir", str(work), "--reanalyze"])
    timestep.main()
    redone = json.loads((work / "report.json").read_text(encoding="utf-8"))
    original = json.loads((archived / "report.json").read_text(encoding="utf-8"))
    # Same raw data, same verdicts; floats agree to the last bits across Python versions.
    assert_close(redone["result_by_tick_rate"], original["result_by_tick_rate"])
    assert redone["verified_ticks_per_sec"] == [30, 40, 60, 100, 200]
    assert redone["rejected_ticks_per_sec"] == [20]
    monkeypatch.setattr(sys, "argv", ["audit", "--output-dir", str(work)])
    with pytest.raises(SystemExit):
        timestep.main()
