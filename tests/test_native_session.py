"""Offline tests of the native tick loop (NativeSession) on a rigid-body test double.

The test double replaces HoloOcean only; the energy chain (EnergyAwareEnv in wrench mode with
derating), the plan, the controller, the manual mapper and the UDP control channel are real.
"""

import json
import time
import warnings

import numpy as np
import pytest
from native_fakes import FakeOcean

from holoenergy import EnergyAwareEnv
from holoenergy.native.control import ControlServer, Sender, new_token
from holoenergy.native.coupling import component_states, control_contract, native_energy_config
from holoenergy.native.outputs import RunWriter
from holoenergy.native.plan import default_inspection_mission, manual_plan, validate_plan
from holoenergy.native.scenario import build_scenario, prepare_for_energy
from holoenergy.native.session import NativeSession

pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")
SCENARIO, _, KEYS = prepare_for_energy(build_scenario("SimpleUnderwater"))
AGENT = SCENARIO["agents"][0]


class Rows:
    """Runner hook that keeps every tick's energy row."""

    def __init__(self):
        self.rows = []

    def on_tick(self, state, sim_time_s):
        self.rows.append(state["Energy"])


def make(robot=None, plan=None, job=None, control=None, writer=None, hooks=()):
    robot = robot or {"profile": "package:vehicles/bluerov2_heavy_holoocean.yaml"}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        config, _ = native_energy_config(robot, AGENT, 100)
    allowed = component_states(config)
    fake = FakeOcean()
    env = EnergyAwareEnv(fake, config=config, control_contract=control_contract(config))
    job = {"run_id": "test", "mode": "automatic", **(job or {})}
    session = NativeSession(
        env,
        plan,
        job=job,
        sensor_keys=KEYS,
        allowed_states=allowed,
        control=control,
        writer=writer,
        hooks=hooks,
    )
    return env, fake, session


def drift(seconds, current=(0.0, 0.0, 0.0), states=None):
    phase = {
        "name": "drift",
        "objective": {"type": "drift"},
        "transition": {"type": "time", "duration_s": seconds},
    }
    if states:
        phase["component_states"] = states
    return validate_plan({"environment": {"current_m_s": list(current)}, "phases": [phase]})


def test_drift_sends_zero_forces_and_spends_no_propulsion_energy_in_a_current():
    env, fake, session = make(plan=drift(5.0, current=(0.3, 0.0, 0.0)))
    assert session.run(fake.reset()) == "completed"
    assert not np.any(fake.actions)
    assert env.energy.summary()["category_energy_Wh"]["propulsion"] == 0.0
    assert fake.v[0] == pytest.approx(0.3, rel=0.02)  # carried by the (native) current
    assert env.environment["current_mode"] == "native"


def test_station_keeping_against_current_costs_propulsion_energy():
    hold = {
        "name": "hold",
        "objective": {"type": "hold"},
        "transition": {"type": "time", "duration_s": 10.0},
    }
    results = {}
    for current in (0.0, 0.3):
        env, fake, session = make(
            plan=validate_plan({"environment": {"current_m_s": [current, 0, 0]}, "phases": [hold]})
        )
        session.run(fake.reset())
        results[current] = env.energy.summary()["category_energy_Wh"]["propulsion"]
        assert np.linalg.norm(fake.p - fake.start) < 0.3
    assert results[0.0] == pytest.approx(0.0, abs=1e-12)
    assert results[0.3] > 1e-3


def test_component_state_changes_power_by_the_profile_value():
    env, fake, session = make(plan=drift(0.5))
    session.run(fake.reset())
    before = env.energy.latest["power_payload_W"]
    session.set_state("light_1", "ACTIVE", "test")
    state = env.step([0.0] * 6)
    delta = state["Energy"]["power_payload_W"] - before
    assert delta == pytest.approx(
        env.payload.components["light_1"].state_powers["ACTIVE"], rel=1e-12
    )
    assert state["Energy"]["component_power_W"]["light_1"] == pytest.approx(delta, rel=1e-12)
    assert not session.set_state("light_1", "DIM", "test")
    assert "no state DIM" in session.last_error


def test_soc_decrease_matches_integrated_current():
    hook = Rows()
    plan = default_inspection_mission(
        {}, depth_change_m=0.5, transit_m=1.0, inspect_s=2, final_hold_s=1
    )
    env, fake, session = make(plan=plan, hooks=[hook])
    session.run(fake.reset())
    rows = hook.rows
    charge_Ah = sum(r["current_A"] * r["dt_s"] for r in rows) / 3600
    capacity = env.battery.capacity_Ah
    assert env.battery.initial_soc - env.battery.soc == pytest.approx(
        charge_Ah / capacity, rel=1e-6
    )


def test_low_current_limit_derates_applied_force():
    goto = {
        "name": "go",
        "objective": {"type": "goto", "target": [3, 0, -5], "speed_m_s": 1.0},
        "transition": {"type": "time", "duration_s": 6},
    }
    plan = validate_plan({"phases": [goto]})
    results = {}
    for label, battery in (("nominal", None), ("limited", {"max_current_A": 0.8})):
        robot = {"profile": "package:vehicles/bluerov2_heavy_holoocean.yaml"}
        if battery:
            robot["battery"] = battery
        hook = Rows()
        env, fake, session = make(robot, plan, hooks=[hook])
        session.run(fake.reset())
        rows = hook.rows
        results[label] = (min(r["derating_factor"] for r in rows), fake.p[0] - fake.start[0])
    assert results["nominal"][0] == pytest.approx(1.0)
    assert results["limited"][0] < 0.9
    assert results["limited"][1] < results["nominal"][1]


def test_manual_session_over_udp_with_watchdog(tmp_path):
    token = new_token()
    control = ControlServer(token)
    writer = RunWriter(tmp_path, "manual", every_ticks=1)
    try:
        plan = manual_plan(max_duration_s=1.2)
        env, fake, session = make(
            plan=plan, job={"mode": "manual", "realtime": True}, control=control, writer=writer
        )
        sender = Sender(token, control.port)
        sender.send({"type": "manual", "axes": {"surge": 1.0}})
        sender.send({"type": "state", "component": "light_1", "state": "ACTIVE"})
        deadline = time.monotonic() + 5
        while control.commands.qsize() < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert session.run(fake.reset()) == "completed"
        writer.close()
    finally:
        control.close()
    rows = [json.loads(x) for x in (tmp_path / "manual" / "energy.jsonl").read_text().splitlines()]
    statuses = [r["manual_status"] for r in rows]
    assert statuses[1] == "active" and statuses[-1] == "input_lost"
    active = [r for r in rows if r["manual_status"] == "active"]
    lost = [r for r in rows if r["manual_status"] == "input_lost"]
    assert max(r["requested_wrench"][0] for r in active) > 10
    assert all(r["requested_wrench"] == [0.0] * 6 for r in lost)
    # The watchdog counts 0.5 s of wall time from the datagram's arrival, which precedes the
    # session start by the set-up time, so only the upper bound is deterministic.
    assert 0.0 < lost[0]["time_s"] < 0.75
    assert rows[-1]["component_states"]["light_1"] == "ACTIVE"
    assert fake.p[0] > fake.start[0]
