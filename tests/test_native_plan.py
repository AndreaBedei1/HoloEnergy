"""Offline tests of native controllers and plan transitions (no HoloOcean)."""

import math

import numpy as np
import pytest

from holoenergy.native.controllers import (
    MovingReference,
    Observation,
    Reference,
    WrenchController,
    rotation_z,
    trapezoid,
)
from holoenergy.native.plan import (
    MissionExecutor,
    PlanError,
    default_inspection_mission,
    manual_plan,
    validate_plan,
)

DT = 0.01
STATES = {"light_1": ["ACTIVE", "OFF"], "camera": ["ACTIVE", "OFF"]}


def obs(position=(0.0, 0.0, -5.0), yaw=0.0, velocity=(0.0, 0.0, 0.0)):
    return Observation(
        np.array(position, float), rotation_z(yaw), np.array(velocity, float), np.zeros(3)
    )


def ref(position=(0.0, 0.0, -5.0), yaw=0.0):
    return Reference(np.array(position, float), np.zeros(3), yaw, 0.0)


# ------------------------------------------------------------------------ controller signs
def test_position_error_gives_body_force_towards_reference():
    c = WrenchController(DT)
    w = c(obs(), ref((1.0, 0.0, -5.0)))
    assert w[0] > 0 and abs(w[1]) < 1e-12 and abs(w[2]) < 1e-12
    w = WrenchController(DT)(obs(), ref((0.0, 0.0, -4.0)))
    assert w[2] > 0  # reference above (z up) -> push up


def test_world_error_is_rotated_into_body_frame():
    w = WrenchController(DT)(obs(yaw=math.pi / 2), ref((1.0, 0.0, -5.0), yaw=math.pi / 2))
    assert w[1] < 0 and abs(w[0]) < 1e-9  # world +x is body -y when facing +y


def test_yaw_error_gives_positive_mz_for_counterclockwise_reference():
    w = WrenchController(DT)(obs(yaw=0.0), ref(yaw=0.2))
    assert w[5] > 0 and abs(w[3]) < 1e-12 and abs(w[4]) < 1e-12


def test_integral_is_clipped_and_reset():
    c = WrenchController(DT)
    for _ in range(10000):
        c(obs(), ref((100.0, 0.0, -5.0)))
    assert c.integral[0] == pytest.approx(c.gains["integral_clip_m_times_s"])
    c.reset()
    assert not c.integral.any()


def test_integral_is_held_while_the_reference_moves():
    c = WrenchController(DT)
    moving = Reference(np.array((5.0, 0.0, -5.0)), np.array((0.5, 0.0, 0.0)), 0.0, 0.0)
    for _ in range(500):  # 5 s lagging a moving reference: drag, not a steady disturbance
        c(obs(), moving)
    assert not c.integral.any()
    c(obs(), ref((5.0, 0.0, -5.0)))  # reference at rest: the integral acts again
    assert c.integral[0] == pytest.approx(5.0 * DT)


# ------------------------------------------------------------------------ reference shaping
def test_trapezoid_profile_reaches_distance_and_rests():
    total = 2 * 2.5 + (2.0 - 0.1 * 2.5**2) / 0.25
    s, v = trapezoid(2.0, 0.25, 0.1, total + 1)
    assert (s, v) == (2.0, 0.0)
    s, v = trapezoid(2.0, 0.25, 0.1, 5.0)
    assert v == pytest.approx(0.25)
    assert trapezoid(0.1, 1.0, 0.1, 100.0) == (0.1, 0.0)  # triangular case


def test_moving_reference_reached_and_yaw_rate_limited():
    gen = MovingReference([0, 0, 0], [1, 0, 0], 0.25, 0.0, math.pi / 2)
    assert gen(0.0).velocity.tolist() == [0, 0, 0]
    assert gen(1.0).yaw == pytest.approx(0.3)
    assert not gen.reached(gen.duration_s - 0.01)
    final = gen(gen.duration_s)
    assert np.allclose(final.position, [1, 0, 0]) and final.yaw == pytest.approx(math.pi / 2)


def test_a_leg_that_changes_heading_turns_on_the_spot_first():
    gen = MovingReference([0, 0, 0], [10, 0, 0], 0.5, math.radians(-135), 0.0)
    turn = math.radians(135) / 0.3
    assert gen.turn_s == pytest.approx(turn)
    for t in (0.0, turn / 2, turn - 0.01):  # turning: the position reference does not move
        r = gen(t)
        assert np.allclose(r.position, [0, 0, 0]) and not r.velocity.any()
    assert gen(turn).yaw == pytest.approx(0.0)
    assert gen(turn + 2.0).position[0] > 0  # then straight ahead, already on the new heading
    assert gen(turn + 2.0).yaw == pytest.approx(0.0)
    travel = MovingReference([0, 0, 0], [10, 0, 0], 0.5, 0.0, 0.0).duration_s
    assert gen.duration_s == pytest.approx(turn + travel)


def test_a_tiny_heading_correction_does_not_stop_the_leg():
    gen = MovingReference([0, 0, 0], [10, 0, 0], 0.5, math.radians(0.5), 0.0)
    assert gen.turn_s == 0.0 and gen(2.0).position[0] > 0


def test_a_leg_starts_from_the_planned_end_of_the_previous_one():
    plan = validate_plan({"phases": [
        {"name": "a", "objective": {"type": "goto", "target": [10, 0, -5], "speed_m_s": 0.5},
         "transition": {"type": "arrival", "tolerance_m": 0.5, "timeout_s": 120}},
        {"name": "b", "objective": {"type": "goto", "target": [10, -10, -5], "speed_m_s": 0.5},
         "transition": {"type": "arrival", "tolerance_m": 0.5, "timeout_s": 120}},
    ]})  # fmt: skip
    ex = MissionExecutor(plan, DT)
    ex.step(obs())
    first = ex.generator
    for _ in range(int(first.duration_s / DT) + 1):
        ex.step(obs(position=(10.45, 0.0, -5.0)))  # arrived 0.45 m past A, still drifting on
    ex.step(obs(position=(10.45, 0.0, -5.0)))
    leg = ex.generator
    assert ex.current_phase == "b"
    assert np.allclose(leg.start, [10, 0, -5])  # from A as planned, not from 10.45
    assert leg(0.5).position[0] == pytest.approx(10.0)  # on the line A-B, pulled back from 10.45


# ------------------------------------------------------------------------ plan validation
def test_plan_validation_messages():
    with pytest.raises(PlanError, match="objective.type"):
        validate_plan({"phases": [{"name": "a", "objective": {"type": "fly"}}]})
    with pytest.raises(PlanError, match="transition is required"):
        validate_plan({"phases": [{"name": "a", "objective": {"type": "hold"}}]})
    with pytest.raises(PlanError, match="arrival transitions need"):
        hold = {"name": "a", "objective": {"type": "hold"}, "transition": {"type": "arrival"}}
        validate_plan({"phases": [hold]})
    with pytest.raises(PlanError, match="speed_m_s"):
        validate_plan(
            {"phases": [{"name": "a", "objective": {"type": "goto", "target": [0, 0, 0]}}]}
        )
    with pytest.raises(PlanError, match="no state HIGH"):
        phase = {
            "name": "a",
            "objective": {"type": "drift"},
            "transition": {"type": "time", "duration_s": 1},
            "component_states": {"light_1": "HIGH"},
        }
        validate_plan({"phases": [phase]}, STATES)
    with pytest.raises(PlanError, match="no component"):
        phase["component_states"] = {"sonar": "ACTIVE"}
        validate_plan({"phases": [phase]}, STATES)


def run_until_done(executor, observe, limit=100000):
    commands = []
    o = observe(None)
    for _ in range(limit):
        c = executor.step(o)
        if c.done:
            return commands
        commands.append(c)
        o = observe(c)
    raise AssertionError("plan did not finish")


def test_time_transition_lasts_exactly_rounded_ticks():
    plan = validate_plan(
        {
            "phases": [
                {
                    "name": "drift",
                    "objective": {"type": "drift"},
                    "transition": {"type": "time", "duration_s": 1.234},
                }
            ]
        }
    )
    commands = run_until_done(MissionExecutor(plan, DT), lambda c: obs())
    assert len(commands) == 123
    assert all(c.reference is None for c in commands)


def goto_plan(timeout):
    return validate_plan(
        {
            "phases": [
                {
                    "name": "go",
                    "objective": {"type": "goto", "target": [1, 0, -5], "speed_m_s": 0.5},
                    "transition": {"type": "arrival", "tolerance_m": 0.05, "timeout_s": timeout},
                },
                {
                    "name": "hold",
                    "objective": {"type": "hold"},
                    "transition": {"type": "time", "duration_s": 0.5},
                },
            ]
        }
    )


def test_arrival_ends_phase_when_reference_reached_and_vehicle_within_tolerance():
    ex = MissionExecutor(goto_plan(60), DT)
    perfect = lambda c: obs() if c is None or c.reference is None else obs(c.reference.position)  # noqa: E731
    run_until_done(ex, perfect)
    go = ex.log[0]
    assert go["outcome"] == "arrived"
    expected = MovingReference([0, 0, -5], [1, 0, -5], 0.5, 0.0, 0.0).duration_s
    assert go["end_s"] == pytest.approx(expected, abs=2 * DT)
    assert ex.log[1]["outcome"] == "time"


def test_arrival_times_out_when_vehicle_never_moves():
    ex = MissionExecutor(goto_plan(3.0), DT)
    run_until_done(ex, lambda c: obs())
    assert ex.log[0]["outcome"] == "timeout"
    assert ex.log[0]["end_s"] == pytest.approx(3.0, abs=DT)


def test_hold_after_goto_holds_previous_target_not_vehicle_position():
    ex = MissionExecutor(goto_plan(2.0), DT)
    run_until_done(ex, lambda c: obs())
    assert ex.log[1]["name"] == "hold"
    assert ex.generator.target.tolist() == [1.0, 0.0, -5.0]


def test_component_states_are_reported_on_phase_entry_only():
    plan = default_inspection_mission(STATES, inspect_s=1.0, final_hold_s=0.5)
    ex = MissionExecutor(plan, DT)
    perfect = lambda c: obs() if c is None or c.reference is None else obs(c.reference.position)  # noqa: E731
    commands = run_until_done(ex, perfect)
    entries = [c for c in commands if c.component_states]
    assert [c.phase for c in entries] == ["inspect", "return"]
    assert entries[0].component_states == {"camera": "ACTIVE", "light_1": "ACTIVE"}
    assert entries[1].component_states == {"light_1": "OFF"}
    assert [p["outcome"] for p in ex.log] == ["arrived", "arrived", "time", "arrived", "time"]


def test_manual_plan_runs_until_limit():
    plan = manual_plan(max_duration_s=0.5)
    ex = MissionExecutor(plan, DT)
    commands = run_until_done(ex, lambda c: obs())
    assert len(commands) == 50 and {c.objective for c in commands} == {"manual"}
    assert ex.log[0]["outcome"] == "max_duration"
