"""Native HoloOcean verification runs of holoenergy.native (one instance at a time).

    uv run python tools/native_smoke.py                 # default inspection mission only
    uv run python tools/native_smoke.py --all           # every check, results in runs/native_dev
    uv run python tools/native_smoke.py --check drift_current station_current

Each check starts the real runner through :class:`holoenergy.native.NativeLauncher` (the
HoloOcean interpreter, the HoloEnergy patched package, a fresh uuid4), waits for it, reads the
run directory and returns measured numbers. Nothing is fitted; thresholds in the tests are
sanity bounds on these measurements. No sonar, viewport only for the manual check.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from holoenergy.native.coupling import component_states, resolve_robot  # noqa: E402
from holoenergy.native.launcher import LauncherSettings, NativeLauncher  # noqa: E402
from holoenergy.native.plan import default_inspection_mission  # noqa: E402

OUT = ROOT / "runs" / "native_dev"
RUNS = OUT / "runs"
HEAVY = {"profile": "package:vehicles/bluerov2_heavy_holoocean.yaml"}
SCENARIO = {"world": "SimpleUnderwater", "agent_type": "BlueROV2", "location": [0, 0, -5]}
CURRENT = [0.3, 0.0, 0.0]


def launcher():
    return NativeLauncher(LauncherSettings(runs_dir=str(RUNS)))


def wait(handle, timeout_s=900):
    deadline = time.monotonic() + timeout_s
    while handle.running and time.monotonic() < deadline:
        time.sleep(1.0)
    if handle.running:
        handle.stop()
    return handle.status()


def outputs(handle):
    run_dir = handle.run_dir
    native = json.loads((run_dir / "native.json").read_text(encoding="utf-8"))
    report_path = run_dir.parent / f"{handle.run_id}.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else None
    rows = [json.loads(x) for x in (run_dir / "energy.jsonl").read_text().splitlines() if x]
    return native, report, rows


def automatic(label, plan, robot=None, **extra):
    job = {
        "mode": "automatic",
        "label": label,
        "scenario_build": SCENARIO,
        "robot": robot or HEAVY,
        "mission": plan,
        "row_every_ticks": 1,
        **extra,
    }
    handle = launcher().start(job)
    status = wait(handle)
    native, report, rows = outputs(handle)
    if status["state"] != "completed":
        raise RuntimeError(f"{label}: {status['state']}: {status.get('last_error')}")
    return native, report, rows


def phase(name, objective, seconds=None, states=None, **transition):
    rule = {"type": "time", "duration_s": seconds} if seconds else {"type": "arrival", **transition}
    out = {"name": name, "objective": objective, "transition": rule}
    if states:
        out["component_states"] = states
    return out


def window(rows, name):
    return [r for r in rows if r["phase"] == name]


def row_dt(rows):
    """Time between stored rows (simulation step x row_every_ticks)."""
    return (rows[-1]["time_s"] - rows[0]["time_s"]) / (len(rows) - 1)


def energy_Wh(rows, key="power_propulsion_W"):
    """Rectangle rule over the stored rows (exact when rows are stored every tick)."""
    return sum(r[key] for r in rows) * row_dt(rows) / 3600


def displacement(rows):
    a, b = rows[0]["position_m"], rows[-1]["position_m"]
    return [b[i] - a[i] for i in range(3)]


def run_summary(native, report):
    return {
        "run_id": native["run_id"],
        "outcome": native["outcome"],
        "sim_time_s": native.get("sim_time_s"),
        "wall_time_s": native.get("wall_time_s"),
        "real_time_factor": native.get("real_time_factor"),
        "binary_sha256": native.get("binary_sha256"),
        "mapping": native.get("mapping"),
        "terminal_energy_Wh": None if report is None else report["terminal_energy_Wh"],
        "category_energy_Wh": None if report is None else report["category_energy_Wh"],
    }


# ---------------------------------------------------------------------------- checks
class TelemetryCapture:
    """Loopback UDP sink feeding the dashboard's own DashboardStore.accept (real parser)."""

    def __init__(self):
        import socket
        import threading

        from holoenergy.dashboard.server import DashboardStore

        self.store = DashboardStore()
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(("127.0.0.1", 0))
        self.socket.settimeout(0.2)
        self.port = self.socket.getsockname()[1]
        self.samples, self.events, self.native = 0, [], None
        self.max_bytes = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self):
        while not self._stop.is_set():
            try:
                data, _ = self.socket.recvfrom(65535)
            except OSError:
                continue
            message = json.loads(data)
            self.max_bytes = max(self.max_bytes, len(data))
            self.store.accept(message)
            if message.get("event") == "sample":
                self.samples += 1
                self.native = message.get("native")
            else:
                self.events.append(message.get("event"))

    def close(self):
        self._stop.set()
        self._thread.join(2)
        self.socket.close()


def check_default_mission():
    allowed = component_states(resolve_robot(HEAVY)[0])
    plan = default_inspection_mission(
        allowed, depth_change_m=1.0, transit_m=2.0, inspect_s=5.0, final_hold_s=3.0
    )
    capture = TelemetryCapture()
    try:
        native, report, rows = automatic("default-mission", plan, telemetry_port=capture.port)
    finally:
        time.sleep(0.5)
        capture.close()
    snapshot = capture.store.snapshot()
    return {
        **run_summary(native, report),
        "phase_log": native["phase_log"],
        "soc_loss": report["soc_loss"],
        "report_has_mission": bool(report["mission"]["phases"]),
        "final_position_m": rows[-1]["position_m"],
        "telemetry": {
            "runner_counters": native.get("telemetry"),
            "samples_received": capture.samples,
            "events_received": capture.events,
            "max_datagram_bytes": capture.max_bytes,
            "dashboard_status": snapshot["status"],
            "dashboard_history_points": len(snapshot["history"]),
            "native_block_keys": sorted(capture.native or {}),
            "sample_rate_hz": capture.samples / native["wall_time_s"],
        },
    }


@lru_cache(maxsize=1)
def still_water():
    """Zero wrench (lights off then on), then station keeping, in still water."""
    lights = {"light_1": "ACTIVE", "light_2": "ACTIVE"}
    off = {"light_1": "OFF", "light_2": "OFF"}
    plan = {
        "name": "still water",
        "environment": {"current_m_s": [0, 0, 0]},
        "phases": [
            phase("drift_lights_off", {"type": "drift"}, 10.0, off),
            phase("drift_lights_on", {"type": "drift"}, 5.0, lights),
            phase("hold", {"type": "hold"}, 20.0, off),
        ],
    }
    return automatic("still-water", plan)


def check_still_neutral():
    native, report, rows = still_water()
    drift = window(rows, "drift_lights_off") + window(rows, "drift_lights_on")
    d = displacement(drift)
    duration = drift[-1]["time_s"] - drift[0]["time_s"]
    return {
        **run_summary(native, report),
        "drift_duration_s": duration,
        "drift_propulsion_Wh": energy_Wh(drift),
        "drift_max_abs_applied_force_N": max(
            abs(a["applied_N"]) for r in drift for a in r["actuators"].values()
        ),
        "drift_displacement_m": d,
        "residual_vertical_speed_m_s": d[2] / duration,
        "final_vertical_velocity_m_s": drift[-1]["velocity_m_s"][2],
        "max_abs_roll_pitch_deg": max(abs(v) for r in drift for v in r["rpy_deg"][:2]),
    }


def check_components():
    native, report, rows = still_water()
    from holoenergy.evidence import default_registry

    off, on = window(rows, "drift_lights_off")[-1], window(rows, "drift_lights_on")[-1]
    profile = default_registry().get("bluerobotics_lumen.power_full").value
    delta = on["power_payload_W"] - off["power_payload_W"]
    return {
        "run_id": native["run_id"],
        "lumen_profile_power_W": profile,
        "payload_power_lights_off_W": off["power_payload_W"],
        "payload_power_lights_on_W": on["power_payload_W"],
        "delta_W": delta,
        "expected_delta_W": 2 * profile,
        "light_1_power_on_W": on["component_power_W"]["light_1"],
        "events": [e for e in native["events"] if e["type"].startswith("state")],
    }


def check_soc():
    native, report, rows = still_water()
    capacity = resolve_robot(HEAVY)[0]["battery"]["capacity_Ah"]
    charge_Ah = sum(r["current_A"] for r in rows) * 0.01 / 3600
    soc_drop = rows[0]["soc"] - rows[-1]["soc"]
    # rows hold the state after each tick: the first tick's charge is already in rows[0].
    charge_after_first = sum(r["current_A"] for r in rows[1:]) * 0.01 / 3600
    return {
        "run_id": native["run_id"],
        "capacity_Ah": capacity,
        "soc_drop_rows": soc_drop,
        "integrated_charge_Ah": charge_after_first,
        "soc_drop_expected": charge_after_first / capacity,
        "relative_error": abs(soc_drop - charge_after_first / capacity) / soc_drop,
        "report_soc_loss": report["soc_loss"],
        "report_soc_loss_expected": charge_Ah / capacity,
        "energy_Wh_integrated_power": energy_Wh(rows, "power_total_W"),
        "report_terminal_energy_Wh": report["terminal_energy_Wh"],
    }


def check_drift_current():
    plan = {
        "name": "drift in current",
        "environment": {"current_m_s": CURRENT},
        "phases": [phase("drift", {"type": "drift"}, 25.0)],
    }
    native, report, rows = automatic("drift-current", plan)
    tail = rows[-500:]
    return {
        **run_summary(native, report),
        "current_m_s": CURRENT,
        "displacement_m": displacement(rows),
        "mean_tail_velocity_m_s": [
            sum(r["velocity_m_s"][i] for r in tail) / len(tail) for i in range(3)
        ],
        "tail_velocity_spread_m_s": max(r["velocity_m_s"][0] for r in tail)
        - min(r["velocity_m_s"][0] for r in tail),
        "propulsion_Wh": report["category_energy_Wh"]["propulsion"],
        "max_abs_applied_force_N": max(
            abs(a["applied_N"]) for r in rows for a in r["actuators"].values()
        ),
    }


RHO, CD, AREA = 997.0, 0.8, 0.45  # HoloOcean BlueROV2 literals (agents_2.3.0.json, SI drag)
HOLD_S, TAIL_S = 60.0, 20.0


def _hold_metrics(rows):
    tail = rows[-round(TAIL_S / row_dt(rows)) :]
    fx = [r["applied_wrench"][0] for r in tail]
    start = rows[0]["position_m"]
    return {
        "tail_mean_applied_body_Fx_N": sum(fx) / len(fx),
        "tail_Fx_spread_N": max(fx) - min(fx),
        "tail_mean_propulsion_W": sum(r["power_propulsion_W"] for r in tail) / len(tail),
        "tail_max_position_error_m": max(math.dist(start, r["position_m"]) for r in tail),
        "tail_mean_yaw_deg": math.degrees(
            math.atan2(
                sum(math.sin(math.radians(r["rpy_deg"][2])) for r in tail),
                sum(math.cos(math.radians(r["rpy_deg"][2])) for r in tail),
            )
        ),
        "max_position_error_m": max(math.dist(start, r["position_m"]) for r in rows),
        "propulsion_Wh": energy_Wh(rows),
    }


def check_station_current():
    """60 s holds in a 0.3 m/s current, heading 0 (current astern) and 180 (facing it)."""
    _, _, still = still_water()
    still_hold = window(still, "hold")
    expected = 0.5 * RHO * CD * AREA * CURRENT[0] ** 2
    out = {
        "current_m_s": CURRENT,
        "expected_drag_N": expected,
        "still_water": _hold_metrics(still_hold),
    }
    for label, yaw in (("astern", 0.0), ("facing", 180.0)):
        plan = {
            "name": f"hold in current ({label})",
            "environment": {"current_m_s": CURRENT},
            "phases": [phase("hold", {"type": "hold", "yaw_deg": yaw}, HOLD_S)],
        }
        native, report, rows = automatic(f"hold-current-{label}", plan)
        out[label] = {**run_summary(native, report), **_hold_metrics(window(rows, "hold"))}
    return out


def check_power_limit():
    plan = {
        "name": "sprint",
        "phases": [phase("go", {"type": "goto", "target": [6, 0, -5], "speed_m_s": 0.6}, 15.0)],
    }
    out = {}
    for label, robot in (
        ("nominal", HEAVY),
        ("limited", {**HEAVY, "battery": {"max_current_A": 1.5}}),
    ):
        native, report, rows = automatic(f"power-limit-{label}", plan, robot)
        commanded = sum(sum(abs(a["command_N"]) for a in r["actuators"].values()) for r in rows)
        applied = sum(sum(abs(a["applied_N"]) for a in r["actuators"].values()) for r in rows)
        out[label] = {
            **run_summary(native, report),
            "min_derating_factor": min(r["derating_factor"] for r in rows),
            "limited_tick_fraction": sum(r["battery_state"] == "POWER_LIMITED" for r in rows)
            / len(rows),
            "applied_over_commanded_force": applied / commanded,
            "peak_current_A": max(r["current_A"] for r in rows),
            "distance_x_m": displacement(rows)[0],
        }
    return out


def _drive(handle, script, rate_hz=20):
    """Play a synthetic stick script [(t_start, t_end, axes | (component, state) | None)].

    Axes are re-sent at ``rate_hz`` during their segment (like a gamepad poll); ``None``
    sends nothing (released stick, the watchdog must neutralise); a tuple sends one state
    change at ``t_start``.
    """
    while handle.running and handle.status()["state"] != "running":
        time.sleep(0.2)
    t0 = time.monotonic()
    for start, end, item in script:
        while handle.running and time.monotonic() - t0 < start:
            time.sleep(0.01)
        if isinstance(item, tuple):
            handle.send({"type": "state", "component": item[0], "state": item[1]})
            continue
        while handle.running and time.monotonic() - t0 < end:
            if item is not None:
                handle.send({"type": "manual", "axes": item})
            time.sleep(1 / rate_hz)


def check_manual(show_viewport=True):
    job = {
        "mode": "manual",
        "label": "manual-synthetic",
        "scenario_build": SCENARIO,
        "robot": HEAVY,
        "show_viewport": show_viewport,
        "max_duration_s": 120.0,
        "row_every_ticks": 1,
    }
    handle = launcher().start(job)
    script = [
        (0, 3, None),  # no input: waiting_for_input, zero wrench
        (3, 9, {"surge": 0.6}),
        (9, 9, ("light_1", "ACTIVE")),
        (9, 9, ("light_1", "DIM")),  # not a profile state: must be rejected
        (9, 12, {"yaw": 0.5}),
        (12, 14, None),  # stick released without neutral command: watchdog
        (14, 17, {"heave": 0.5}),
    ]
    try:
        _drive(handle, script)
        final = handle.stop(timeout=60)
    finally:
        handle.close()
    native, report, rows = outputs(handle)
    statuses = [r["manual_status"] for r in rows]
    lost = [r for r in rows if r["manual_status"] == "input_lost"]
    active = [r for r in rows if r["manual_status"] == "active"]
    return {
        **run_summary(native, report),
        "final_state": final["state"],
        "partial": native["partial"],
        "status_sequence": [s for i, s in enumerate(statuses) if i == 0 or s != statuses[i - 1]],
        "input_lost_ticks": len(lost),
        "input_lost_max_abs_wrench": max(
            (abs(v) for r in lost for v in r["requested_wrench"]), default=None
        ),
        "active_max_surge_N": max((r["requested_wrench"][0] for r in active), default=None),
        "displacement_m": displacement(rows),
        "events": [e for e in native["events"] if e["type"].startswith("state")],
        "control_channel": native.get("control_channel"),
        "show_viewport": show_viewport,
        "input_device": "synthetic UDP commands (no physical gamepad tested)",
    }


CHECKS = {
    "default_mission": check_default_mission,
    "still_neutral": check_still_neutral,
    "components": check_components,
    "soc": check_soc,
    "drift_current": check_drift_current,
    "station_current": check_station_current,
    "power_limit": check_power_limit,
    "manual": check_manual,
}


def record(name, result):
    (OUT / "verification").mkdir(parents=True, exist_ok=True)
    path = OUT / "verification" / f"{name}.json"
    path.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--check", nargs="*", choices=sorted(CHECKS))
    args = parser.parse_args(argv)
    names = sorted(CHECKS) if args.all else (args.check or ["default_mission"])
    for name in names:
        result = CHECKS[name]()
        print(name, record(name, result))
        print(json.dumps(result, indent=1, default=str)[:3000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
