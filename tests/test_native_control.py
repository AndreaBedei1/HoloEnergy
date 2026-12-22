"""Launcher, handle and UDP command protocol (fake runner process, no simulator)."""

import json
import socket
import sys
import time

import pytest

from holoenergy.native.control import (
    ControlServer,
    ProtocolError,
    Sender,
    authenticate,
    encode,
    new_token,
    validate_command,
)
from holoenergy.native.launcher import JobError, LauncherSettings, NativeLauncher

pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")
HEAVY = {"profile": "package:vehicles/bluerov2_heavy_holoocean.yaml"}
JOB = {"mode": "manual", "scenario_build": {"world": "SimpleUnderwater"}, "robot": HEAVY}


def wait_for(predicate, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("condition not reached")


def test_token_is_required_and_compared():
    token = new_token()
    assert authenticate(encode({"type": "stop"}, token), token) == {"type": "stop"}
    for data in (encode({"type": "stop"}, "wrong"), b'{"type": "stop"}', b"not json", b"[1]"):
        with pytest.raises(ProtocolError):
            authenticate(data, token)


def test_command_validation():
    assert validate_command({"type": "manual", "axes": {"surge": 0.5}})["axes"]["sway"] == 0.0
    assert (
        validate_command({"type": "state", "component": "light_1", "state": "ACTIVE"})["state"]
        == "ACTIVE"
    )
    for bad in (
        {"type": "fly"},
        {"type": "manual", "axes": {"surge": 2}},
        {"type": "state", "component": "light_1", "state": "on"},
        {"type": "state", "state": "ACTIVE"},
    ):
        with pytest.raises(ProtocolError):
            validate_command(bad)


def test_control_server_queues_only_authenticated_valid_commands():
    token = new_token()
    server = ControlServer(token)
    try:
        good, bad = Sender(token, server.port), Sender("other-token", server.port)
        good.send({"type": "manual", "axes": {"heave": -0.25}})
        bad.send({"type": "stop"})
        good.send({"type": "teleport"})
        raw = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        raw.sendto(b"x" * 9000, ("127.0.0.1", server.port))
        wait_for(lambda: server.accepted + server.rejected >= 4)
        drained = server.drain()
        assert [{k: v for k, v in c.items() if k != "received_s"} for c in drained] == [
            {"type": "manual", "axes": {"surge": 0.0, "sway": 0.0, "heave": -0.25, "yaw": 0.0}}
        ]
        assert drained[0]["received_s"] <= time.monotonic()
        assert server.rejected == 3
        raw.close()
        good.close()
        bad.close()
    finally:
        server.close()


def test_launcher_rejects_invalid_jobs_before_spawning(tmp_path):
    launcher = NativeLauncher(
        LauncherSettings(holoocean_python=sys.executable, runs_dir=str(tmp_path))
    )
    cases = [
        ({**JOB, "mode": "flying"}, "mode must be"),
        ({**JOB, "colour": "red"}, "unknown job fields"),
        (
            {**JOB, "scenario_build": {"world": "OpenWater", "agent_type": "TorpedoAUV"}},
            "TorpedoAUV",
        ),
        (
            {
                **JOB,
                "scenario_build": {
                    "world": "SimpleUnderwater",
                    "sensors": [{"sensor_type": "SidescanSonar"}],
                },
            },
            "sonar",
        ),
        (
            {**JOB, "scenario_build": {"world": "SimpleUnderwater", "agent_type": "HoveringAUV"}},
            "declared for HoloOcean agent",
        ),
    ]
    for job, message in cases:
        with pytest.raises(JobError, match=message):
            launcher.start(job)
    assert not any(tmp_path.iterdir())
    with pytest.raises(JobError, match="interpreter not found"):
        NativeLauncher(LauncherSettings(holoocean_python=str(tmp_path / "none.exe"))).start(JOB)


def test_validate_reports_mapping_and_states(tmp_path):
    launcher = NativeLauncher(LauncherSettings(runs_dir=str(tmp_path)))
    job = {
        **JOB,
        "robot": {"profile": "package:vehicles/bluerov2_standard_6t.yaml"},
        "mode": "automatic",
    }
    out = launcher.validate(job)
    assert out["compatibility"]["mapping"] == "wrench_equivalent"
    assert [p["name"] for p in out["plan"]["phases"]] == [
        "descend",
        "transit",
        "inspect",
        "return",
        "final_hold",
    ]
    assert out["component_states"]["light_1"] == ["ACTIVE", "OFF"]


def test_handle_commands_token_rejection_and_stop_with_fake_runner(tmp_path):
    settings = LauncherSettings(
        holoocean_python=sys.executable,
        runs_dir=str(tmp_path),
        runner_module="tests.native_fake_runner",
        check_instances=False,
        lock_path=str(tmp_path / "lock"),
    )
    launcher = NativeLauncher(settings)
    handle = launcher.start(JOB)
    try:
        assert handle._token not in (handle.run_dir / "job.json").read_text(encoding="utf-8")
        port = wait_for(lambda: handle.status()["control_port"])
        assert handle.status()["state"] == "running"
        with pytest.raises(JobError, match="still running"):
            launcher.start(JOB)
        handle.send({"type": "manual", "axes": {"surge": 0.5, "yaw": -0.1}})
        handle.send({"type": "state", "component": "light_1", "state": "ACTIVE"})
        with pytest.raises(ProtocolError):
            handle.send({"type": "manual", "axes": {"surge": 3}})
        intruder = Sender("not-the-token", port)
        intruder.send({"type": "stop"})
        intruder.close()
        wait_for(lambda: (handle.status()["control"] or {}).get("rejected", 0) >= 1)
        assert handle.running  # forged stop was ignored
        final = handle.stop(timeout=20)
    finally:
        handle.close()
    assert final["state"] == "stopped" and final["partial"] is True
    lines = [json.loads(x) for x in (handle.run_dir / "commands.jsonl").read_text().splitlines()]
    assert [c["type"] for c in lines] == ["manual", "state", "stop"]
    assert lines[0]["axes"] == {"surge": 0.5, "sway": 0.0, "heave": 0.0, "yaw": -0.1}
