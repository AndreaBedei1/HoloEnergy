"""Offline run_job / NativeSession / launcher-kill tests (rigid-body double instead of HoloOcean)."""

import json
import os
import socket
import sys
import time

import pytest
from native_fakes import FakeOcean
from test_native_session import make

from holoenergy.dashboard import api
from holoenergy.native import runner
from holoenergy.native.control import ControlServer, Sender, StatusReceiver, new_token
from holoenergy.native.jobs import prepare_job
from holoenergy.native.launcher import LauncherSettings, NativeLauncher
from holoenergy.native.outputs import mission_mapping
from holoenergy.native.plan import manual_plan, validate_plan
from holoenergy.native.session import NativeTelemetry

pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")
HEAVY = {"profile": "package:vehicles/bluerov2_heavy_holoocean.yaml"}


class FakeBackend:
    """Replaces only the HoloOcean process; everything else is the real runner."""

    def __init__(self, before_env=None):
        self.before_env = before_env
        self.started = 0

    def preflight(self, binary):
        if self.before_env is not None:
            self.before_env()
        return {"identity": {"binary_sha256": "fake"}, "other_holodeck_processes": []}

    def make_env(self, scenario, binary, show_viewport):
        self.started += 1
        return FakeOcean(), "fake-uuid"


def document(tmp_path, **job):
    settings = LauncherSettings(runs_dir=str(tmp_path))
    base = {
        "mode": "automatic",
        "scenario_build": {"world": "SimpleUnderwater"},
        "robot": HEAVY,
        "row_every_ticks": 5,
    }
    doc, _ = prepare_job({**base, **job}, settings, f"run-{len(list(tmp_path.iterdir()))}")
    return doc


def drift_plan(*phases):
    return {
        "phases": [
            {
                "name": n,
                "objective": {"type": "drift"},
                "transition": {"type": "time", "duration_s": s},
                **x,
            }
            for n, s, x in phases
        ]
    }


def read(doc):
    run_dir = os.path.join(doc["runs_dir"], doc["run_id"])
    native = json.load(open(os.path.join(run_dir, "native.json"), encoding="utf-8"))
    report_path = run_dir + ".json"
    return native, (
        json.load(open(report_path, encoding="utf-8")) if os.path.exists(report_path) else None
    )


# ------------------------------------------------------------------ run_job outputs
def test_completed_run_writes_provenance_and_a_dashboard_readable_report(tmp_path):
    doc = document(
        tmp_path,
        mission=drift_plan(("a", 0.5, {}), ("b", 0.5, {"component_states": {"light_1": "ACTIVE"}})),
    )
    native = runner.run_job(doc, new_token(), backend=FakeBackend())
    assert native["outcome"] == "completed" and native["partial"] is False
    assert [p["outcome"] for p in native["phase_log"]] == ["time", "time"]
    result = api.result(doc["runs_dir"], doc["run_id"] + ".json")
    assert result["report"]["outcome"] == "completed" and len(result["series"]["time_s"]) > 10
    assert result["report"]["mission"]["phases"][1]["component_states"] == {"light_1": "ACTIVE"}


def test_failed_run_keeps_partial_report_and_closes_the_open_phase(tmp_path):
    class Boom:
        def on_tick(self, state, t):
            if t > 0.3:
                raise RuntimeError("sensor exploded")

    doc = document(tmp_path, mission=drift_plan(("a", 5.0, {})))
    native = runner.run_job(doc, new_token(), hooks=[Boom()], backend=FakeBackend())
    assert native["outcome"] == "failed" and "sensor exploded" in native["error"]
    assert native["phase_log"][-1]["outcome"] == "failed" and native["phase_log"][-1]["end_s"] > 0.3
    _, report = read(doc)
    assert report["partial"] is True and report["mission"]["phases"][0]["duration_s"] > 0.3


def test_report_failure_still_writes_native_json(tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise KeyError("report boom")

    monkeypatch.setattr(runner, "build_report", broken)
    doc = document(tmp_path, mission=drift_plan(("a", 0.2, {})))
    runner.run_job(doc, new_token(), backend=FakeBackend())
    native, report = read(doc)
    assert native["outcome"] == "completed" and "report boom" in native["report_error"]
    assert report is None


def test_stop_during_startup_never_starts_the_simulator(tmp_path):
    token = new_token()
    receiver = StatusReceiver(token)

    def stop_now():
        assert wait_for(lambda: (receiver.snapshot() or {}).get("control"))
        Sender(token, receiver.snapshot()["control"]["port"]).send({"type": "stop"})
        time.sleep(0.3)

    backend = FakeBackend(stop_now)
    doc = {**document(tmp_path), "status_port": receiver.port}
    try:
        native = runner.run_job(doc, token, backend=backend)
        assert wait_for(lambda: (receiver.snapshot() or {}).get("state") == "stopped")
    finally:
        receiver.close()
    assert native["outcome"] == "stopped_by_user" and native["partial"] is True
    assert backend.started == 0


def test_launcher_heartbeat_loss_stops_the_runner(tmp_path):
    doc = {**document(tmp_path, mode="manual", max_duration_s=60), "heartbeat_timeout_s": 0.5}
    started = time.monotonic()
    native = runner.run_job(doc, new_token(), backend=FakeBackend())
    assert native["outcome"] == "stopped_launcher_lost" and time.monotonic() - started < 15


def test_global_sim_time_cap_applies_to_automatic_runs(tmp_path):
    doc = document(tmp_path, mission=drift_plan(("long", 100.0, {})), max_duration_s=1.0)
    native = runner.run_job(doc, new_token(), backend=FakeBackend())
    assert native["outcome"] == "stopped_at_limit"
    assert native["sim_time_s"] == pytest.approx(1.01, abs=0.011)


def test_completed_run_final_status_has_no_sticky_command_error(tmp_path):
    token = new_token()
    receiver = StatusReceiver(token)

    def reject_a_state():
        assert wait_for(lambda: (receiver.snapshot() or {}).get("control"))
        port = receiver.snapshot()["control"]["port"]
        Sender(token, port).send({"type": "state", "component": "light_1", "state": "DIM"})
        time.sleep(0.2)

    doc = {**document(tmp_path, mission=drift_plan(("a", 0.3, {}))), "status_port": receiver.port}
    try:
        native = runner.run_job(doc, token, backend=FakeBackend(reject_a_state))
        assert wait_for(lambda: (receiver.snapshot() or {}).get("state") == "completed")
        assert receiver.snapshot()["last_error"] is None
    finally:
        receiver.close()
    assert native["error"] is None and "DIM" in native["last_command_error"]


def test_runner_main_removes_the_token_from_its_environment(tmp_path, monkeypatch):
    monkeypatch.setenv(runner.TOKEN_ENV, "secret")
    with pytest.raises(FileNotFoundError):
        runner.main([str(tmp_path / "missing.json")])
    assert runner.TOKEN_ENV not in os.environ


# ------------------------------------------------------------------ session behaviour
def wait_for(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_phase_current_does_not_persist_and_is_reported_per_phase():
    plan = validate_plan(drift_plan(("push", 1.0, {"current_m_s": [0.3, 0, 0]}), ("calm", 1.0, {})))
    env, fake, session = make(plan=plan)
    session.run(fake.reset())
    assert fake.current.tolist() == [0.0, 0.0, 0.0]
    phases = mission_mapping(plan, session.executor.log)["phases"]
    assert phases[0]["current_m_s"] == [0.3, 0.0, 0.0] and phases[1]["current_m_s"] == [
        0.0,
        0.0,
        0.0,
    ]


def test_stop_command_ends_session_as_stopped_by_user():
    token = new_token()
    control = ControlServer(token)
    try:
        Sender(token, control.port).send({"type": "stop"})
        assert wait_for(control.stop_requested.is_set)
        env, fake, session = make(plan=validate_plan(drift_plan(("a", 10.0, {}))), control=control)
        assert session.run(fake.reset()) == "stopped_by_user" and session.ticks == 0
    finally:
        control.close()


def test_integrator_does_not_wind_up_while_power_limited():
    goto = {
        "name": "go",
        "objective": {"type": "goto", "target": [3, 0, -5], "speed_m_s": 1.0},
        "transition": {"type": "time", "duration_s": 10},
    }
    robot = {**HEAVY, "battery": {"max_current_A": 0.8}}
    env, fake, session = make(robot, validate_plan({"phases": [goto]}))
    session.run(fake.reset())
    assert abs(session.controller.integral[0]) < 1.0  # 5.25 m*s without anti-windup


def test_a_survey_lane_does_not_overshoot_its_end():
    # Regression: the integral wound up on the drag of a 0.5 m/s lane and carried the
    # vehicle past the waypoint (0.53 m on this plant, 1.4 m in HoloOcean's OpenWater).
    lane = {
        "name": "lane",
        "objective": {"type": "goto", "target": [15, 0, -5], "speed_m_s": 0.5},
        "transition": {"type": "arrival", "tolerance_m": 0.5, "timeout_s": 100},
    }
    env, fake, session = make(HEAVY, validate_plan({"phases": [lane]}))
    xs, step = [], fake.step
    fake.step = lambda action: (xs.append(float(fake.p[0])), step(action))[1]
    assert session.run(fake.reset()) == "completed"
    assert session.executor.log[0]["outcome"] == "arrived"
    assert max(xs) < 15.05


def test_native_telemetry_block_matches_the_energy_row():
    sink = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sink.bind(("127.0.0.1", 0))
    sink.settimeout(0.5)
    telemetry = NativeTelemetry(sink.getsockname()[1], publish_hz=100)
    env, fake, session = make(plan=validate_plan(drift_plan(("a", 0.5, {}))))
    session.telemetry = telemetry
    env.telemetry = telemetry
    session.run(fake.reset())
    message = json.loads(sink.recvfrom(65535)[0])
    sink.close()
    assert message["native"]["sim_time_s"] == pytest.approx(message["energy"]["time_s"])


@pytest.mark.parametrize(
    ("axes", "check"),
    [
        ({"sway": 1.0}, lambda f, yaw: f.p[1] - f.start[1] > 0.05),
        ({"heave": 1.0}, lambda f, yaw: f.p[2] - f.start[2] > 0.05),
        ({"yaw": 1.0}, lambda f, yaw: f.yaw > 0.05),
        ({"surge": -1.0}, lambda f, yaw: f.p[0] - f.start[0] < -0.05),
    ],
)
def test_manual_axis_signs_end_to_end(axes, check):
    token = new_token()
    control = ControlServer(token)
    try:
        env, fake, session = make(
            plan=manual_plan(max_duration_s=1.0),
            job={"mode": "manual", "realtime": True, "manual_options": {"watchdog_s": 2.0}},
            control=control,
        )
        Sender(token, control.port).send({"type": "manual", "axes": axes})
        assert wait_for(lambda: control.commands.qsize() == 1)
        session.run(fake.reset())
    finally:
        control.close()
    assert check(fake, fake.yaw)


# ------------------------------------------------------------------ kill path
def test_stop_timeout_kills_only_the_runner_group(tmp_path):
    settings = LauncherSettings(holoocean_python=sys.executable, runs_dir=str(tmp_path), runner_module="tests.native_fake_runner",
                                check_instances=False, lock_path=str(tmp_path / "lock"))  # fmt: skip
    handle = NativeLauncher(settings).start(
        {
            "mode": "manual",
            "label": "ignore-stop",
            "scenario_build": {"world": "SimpleUnderwater"},
            "robot": HEAVY,
        }
    )
    try:
        assert wait_for(lambda: handle.status()["control_port"], 20)
        final = handle.stop(timeout=2)
        assert final["killed"] is True and not handle.running
        assert final["state"] == "failed" and "killed" in final["last_error"]
        assert not (tmp_path / "lock").exists()  # released when the runner ended
    finally:
        handle.close()
