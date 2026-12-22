"""Regression tests for holoenergy.native: protocol, validation, isolation."""

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from holoenergy.native.backend import BackendError, check_allowed, holodeck_processes, instances_of
from holoenergy.native.control import (
    MAX_DATAGRAM,
    ControlServer,
    ProtocolError,
    Sender,
    StatusReceiver,
    encode,
    fit_status,
    from_loopback,
    new_token,
    validate_command,
)
from holoenergy.native.launcher import JobError, LauncherSettings, NativeLauncher
from holoenergy.native.plan_schema import PlanError, check_depths, validate_plan
from holoenergy.native.procs import InstanceLock, ProcessGroup, pid_alive, popen_options
from holoenergy.native.scenario import ScenarioError, build_scenario, prepare_for_energy

pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")
HEAVY = {"profile": "package:vehicles/bluerov2_heavy_holoocean.yaml"}
AUTO = {"mode": "automatic", "scenario_build": {"world": "SimpleUnderwater"}, "robot": HEAVY}
MANUAL = {**AUTO, "mode": "manual"}


def wait_for(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def raw_send(port, data):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.sendto(data, ("127.0.0.1", port))
    s.close()


# --------------------------------------------------------------------- B1 / M1 poison
POISON = [
    b'{"token": "\xc3\xa9", "type": "stop"}',  # non-ASCII token: compare_digest TypeError
    b"[" * 5000 + b"]" * 5000,  # deep nesting: RecursionError
]


@pytest.mark.parametrize("kind", [ControlServer, StatusReceiver])
def test_poison_datagrams_never_stop_the_receiver_thread(kind):
    token = new_token()
    receiver = kind(token)
    try:
        for data in POISON:
            raw_send(receiver.port, data)
        huge = '{"token": "%s", "type": "manual", "axes": {"surge": 1%s}}' % (token, "0" * 400)
        raw_send(receiver.port, huge.encode())
        assert wait_for(lambda: receiver.rejected >= 3)
        assert receiver.alive
        message = (
            {"type": "status", "state": "running"} if kind is StatusReceiver else {"type": "stop"}
        )
        raw_send(receiver.port, encode(message, token))
        assert wait_for(lambda: receiver.accepted == 1)
    finally:
        receiver.close()


def test_huge_integer_axis_is_a_protocol_error():
    with pytest.raises(ProtocolError, match="out of range"):
        validate_command({"type": "manual", "axes": {"surge": 10**400}})


def test_non_loopback_senders_are_rejected():
    assert not from_loopback(("192.168.1.5", 4000)) and from_loopback(("127.0.0.1", 4000))
    token = new_token()
    server = ControlServer(token)
    try:
        other = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            other.bind(("127.0.0.2", 0))
        except OSError:
            pytest.skip("127.0.0.2 not bindable here")
        other.sendto(encode({"type": "stop"}, token), ("127.0.0.1", server.port))
        other.close()
        assert wait_for(lambda: server.rejected == 1)
        assert server.last_rejection == "non-loopback sender" and not server.stop_requested.is_set()
    finally:
        server.close()


def test_stale_manual_sequence_numbers_are_dropped():
    token = new_token()
    server = ControlServer(token)
    try:
        sender = Sender(token, server.port)
        for seq in (5, 4, 5, 6):
            sender.send({"type": "manual", "seq": seq, "axes": {"surge": seq / 10}})
        assert wait_for(lambda: server.accepted + server.rejected == 4)
        assert [c["seq"] for c in server.drain()] == [5, 6]
        assert server.rejected == 2
        sender.close()
    finally:
        server.close()


# --------------------------------------------------------------------- M9 sizes
def test_status_is_fitted_into_one_datagram_and_sender_failures_are_counted():
    message = {"type": "status", "state": "running", "last_error": "x" * 20000, "phase": "p" * 500}
    fitted = fit_status(message)
    assert len(encode(fitted, new_token())) < MAX_DATAGRAM
    assert fitted["last_error"].endswith("...")
    sender = Sender(new_token(), 9)
    assert sender.send(message) is False
    assert sender.counters()["failed"] == 1 and "too large" in sender.counters()["last_failure"]
    with pytest.raises(ProtocolError):
        validate_command({"type": "state", "component": "c" * 65, "state": "ACTIVE"})
    with pytest.raises(PlanError, match="at most 64"):
        validate_plan(
            {
                "phases": [
                    {
                        "name": "n" * 65,
                        "objective": {"type": "drift"},
                        "transition": {"type": "time", "duration_s": 1},
                    }
                ]
            }
        )


# --------------------------------------------------------------------- M5 / M6 scenario
def test_all_camera_types_are_removed_and_allow_cameras_must_be_bool():
    scenario = build_scenario("SimpleUnderwater")
    scenario["agents"][0]["sensors"] += [
        {"sensor_type": "CameraSensor"},
        {"sensor_type": "SemanticSegmentationCamera"},
    ]
    out, notes, _ = prepare_for_energy(scenario)
    types = {s["sensor_type"] for s in out["agents"][0]["sensors"]}
    assert not types & {"CameraSensor", "SemanticSegmentationCamera"}
    with pytest.raises(ScenarioError, match="true or false"):
        prepare_for_energy(scenario, allow_cameras="no")


def test_control_sensor_rates_are_removed():
    scenario = build_scenario("SimpleUnderwater")
    scenario["agents"][0]["sensors"][0]["Hz"] = 10
    out, notes, _ = prepare_for_energy(scenario)
    assert "Hz" not in out["agents"][0]["sensors"][0]
    assert any("PoseSensor.Hz" in n for n in notes)


# --------------------------------------------------------------------- M7 / M12 / minor 2 jobs
def launcher(tmp_path, **kw):
    return NativeLauncher(
        LauncherSettings(runs_dir=str(tmp_path), lock_path=str(tmp_path / "lock"), **kw)
    )


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"manual_options": {"gain": 1}}, "unknown keys"),
        ({"manual_options": {"watchdog_s": 5}}, "watchdog_s"),
        ({"row_every_ticks": 0}, "row_every_ticks"),
        ({"telemetry_port": 70000}, "telemetry_port"),
        ({"publish_hz": 0}, "publish_hz"),
        ({"show_viewport": "yes"}, "show_viewport"),
        ({"allow_cameras": 1}, "allow_cameras"),
        ({"initial_component_states": {"light_1": "DIM"}}, "no state DIM"),
        ({"initial_component_states": ["light_1"]}, "must map"),
        ({"mission": {}}, "nonempty plan"),
        ({"environment": [0.1, 0, 0]}, "environment must be a mapping"),
        ({"environment": {"current_m_s": [2.5, 2.5, 0]}}, "magnitude"),
        ({"max_duration_s": 10**6}, "max_duration_s"),
        (
            {
                "binary": "D:/elsewhere/holoocean_patched_root_slot0/Ocean/Windows/Holodeck/Binaries/Win64/Holodeck.exe"
            },
            "another project",
        ),
        (
            {
                "mission": {
                    "phases": [
                        {
                            "name": "up",
                            "objective": {"type": "depth", "depth_change_m": -9, "speed_m_s": 0.2},
                        }
                    ]
                }
            },
            "above the surface",
        ),
    ],
)
def test_job_options_are_validated_before_spawning(tmp_path, change, message):
    with pytest.raises(JobError, match=message):
        launcher(tmp_path).validate({**AUTO, **change})


def test_manual_job_rules(tmp_path):
    with pytest.raises(JobError, match="no mission"):
        launcher(tmp_path).validate({**MANUAL, "mission": {"phases": []}})
    with pytest.raises(JobError, match="realtime"):
        launcher(tmp_path).validate({**MANUAL, "realtime": False})
    out = launcher(tmp_path).validate({**MANUAL, "max_duration_s": 60})
    assert out["plan"]["phases"][0]["transition"]["max_duration_s"] == 60
    assert out["max_duration_s"] == 60


def test_plan_bounds():
    drift = {"name": "d", "objective": {"type": "drift"}}
    with pytest.raises(PlanError, match="needs max_duration_s"):
        validate_plan(
            {
                "phases": [
                    {"name": "m", "objective": {"type": "manual"}, "transition": {"type": "manual"}}
                ]
            }
        )
    with pytest.raises(PlanError, match="<= 14400"):
        validate_plan({"phases": [{**drift, "transition": {"type": "time", "duration_s": 1e6}}]})
    with pytest.raises(PlanError, match="must map"):
        validate_plan(
            {
                "phases": [
                    {
                        **drift,
                        "transition": {"type": "time", "duration_s": 1},
                        "component_states": [],
                    }
                ]
            }
        )
    with pytest.raises(PlanError, match="at most 2000"):
        validate_plan(
            {
                "description": "d" * 3000,
                "phases": [{**drift, "transition": {"type": "time", "duration_s": 1}}],
            }
        )
    plan = validate_plan(
        {
            "phases": [
                {"name": "a", "objective": {"type": "depth", "depth_change_m": 2, "speed_m_s": 0.1}}
            ]
        }
    )
    assert check_depths(plan, 5.0) == [7.0]


def test_default_caps_bound_the_session(tmp_path):
    out = launcher(tmp_path).validate(AUTO)
    timeouts = sum(
        p["transition"].get("timeout_s") or p["transition"]["duration_s"]
        for p in out["plan"]["phases"]
    )
    assert out["max_duration_s"] == pytest.approx(timeouts)


def test_labels_never_end_with_a_dot():
    run_id = NativeLauncher.new_run_id("survey v2.")
    assert not run_id.endswith(".") and run_id.endswith("survey-v2")


def test_spawn_failures_are_job_errors(tmp_path):
    fake_python = tmp_path / "python.txt"
    fake_python.write_text("not an executable")
    with pytest.raises(JobError, match="cannot start the runner"):
        launcher(tmp_path, holoocean_python=str(fake_python), check_instances=False).start(MANUAL)
    with pytest.raises(JobError, match="job must be a mapping"):
        launcher(tmp_path, holoocean_python=sys.executable, check_instances=False).start(["x"])


# --------------------------------------------------------------------- isolation
def test_forbidden_roots_and_instance_prefix():
    # Another project's package root is refused wherever it is; the installed package
    # (LOCALAPPDATA) only exists on Windows.
    refused = [
        "D:/elsewhere/holoocean_patched_root_slot0/Ocean/Windows/Holodeck/Binaries/Win64/Holodeck.exe"
    ]
    if sys.platform == "win32":
        refused.append(
            str(
                Path(os.environ.get("LOCALAPPDATA", "C:/x"))
                / "holoocean/2.3.0/worlds/Ocean/Holodeck.exe"
            )
        )
    for path in refused:
        with pytest.raises(BackendError):
            check_allowed(path)
    packages = Path("D:/build/packages").resolve()  # native separators on every platform
    processes = [
        {"pid": 1, "path": str(packages / "patched-after" / "Ocean" / "Holodeck.exe")},
        {"pid": 2, "path": str(packages / "patched" / "Ocean" / "Holodeck.exe")},
    ]
    assert [p["pid"] for p in instances_of(packages / "patched", processes)] == [2]
    listed = holodeck_processes()
    assert isinstance(listed, list) and all({"pid", "path"} <= set(p) for p in listed)


CHILD = (
    "import subprocess, sys, time;"
    "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);"
    "print(p.pid, flush=True); time.sleep(60)"
)


def test_process_group_kills_runner_and_its_children_only():
    sibling = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    runner = subprocess.Popen(
        [sys.executable, "-c", CHILD], stdout=subprocess.PIPE, text=True, **popen_options()
    )
    group = ProcessGroup(runner)
    try:
        child = int(runner.stdout.readline())
        assert pid_alive(child) and pid_alive(runner.pid)
        group.kill()
        runner.wait(10)
        assert wait_for(lambda: not pid_alive(child))
        assert pid_alive(sibling.pid)  # never touches processes outside the group
    finally:
        group.close()
        sibling.kill()
        sibling.wait(10)


def test_instance_lock_is_exclusive_and_stale_locks_are_taken(tmp_path):
    path = tmp_path / "lock"
    first, second = InstanceLock(path), InstanceLock(path)
    assert first.acquire({"run_id": "a"})
    assert not second.acquire({"run_id": "b"})
    first.release()
    path.write_text(json.dumps({"launcher_pid": 2**31 - 7}))  # owner not running
    assert second.acquire({"run_id": "b"})
    second.release()
