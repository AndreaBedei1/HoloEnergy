"""Real-DESERT checks of the native communication coupling (HoloOcean replaced by a double).

    <HoloOcean python> tools/desert_check.py --port 5581 [--kill-port 5582 --kill-container NAME]

Runs the real native runner against a real DESERT engine (holo_desert NetworkSession, engine
started by the user on ``--port``; never 5555, never managed here) with the HoloOcean process
replaced by the test double ``tests/native_fakes.FakeOcean`` (one HoloOcean instance at a time
is allowed and the scenario verification uses it). For every case the modem energy charged to
the battery is recomputed independently from DESERT's own event log (``desert_events.zip``:
the vehicle's ``phy_*tx_start`` and synchronized ``phy_*rx_start`` intervals inside the phases
that send, LISTEN for the rest of those phases) and the electrical profile's evidence records,
plus the scheduled state of the silent phases. Results: ``runs/desert_check/summary.json``.
With ``--kill-container`` a second engine (on ``--kill-port``, owned by this check) is stopped
during a run to check the failure path. Physical gamepads are not involved: the manual case
uses the runner's manual path with no input (a hovering vehicle).

With ``--holoocean`` the checks run instead with the real HoloOcean (HoloEnergy build, one
instance at a time, window hidden) on jobs the application builds itself: a default project,
an EvoLogics S2C modem added through the Equipment operation, the out-and-back ready scenario,
and the Mission communication settings (destination fixed at the start while the vehicle goes
25 m away and back, messages only in the ``out`` and ``back`` phases). The manual case drives
the same project in manual mode with a deterministic stick script sent on the control channel
(synthetic commands, no physical gamepad).
"""

from __future__ import annotations

import argparse
import copy
import io
import json
import subprocess
import sys
import threading
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from native_fakes import FakeOcean  # noqa: E402

from holoenergy.config import load_config  # noqa: E402
from holoenergy.dashboard.api.equipment import modem_entry  # noqa: E402
from holoenergy.evidence import default_registry  # noqa: E402
from holoenergy.native import runner  # noqa: E402
from holoenergy.native.control import new_token  # noqa: E402
from holoenergy.native.jobs import prepare_job  # noqa: E402
from holoenergy.native.launcher import LauncherSettings  # noqa: E402

OUT = ROOT / "runs" / "desert_check"
HEAVY = {"profile": "package:vehicles/bluerov2_heavy_holoocean.yaml"}
MODEMS = {
    "acoustic": ("evologics-s2cm-18-34-1000m", "communications/evologics_s2cm_18_34_1000m.yaml"),
    "optical": ("hydromea-luma250lp-max", "communications/hydromea_luma250lp_max.yaml"),
    "em": ("semtech-sx1276-14dbm-upper", "communications/semtech_sx1276_14dbm_upper.yaml"),
}
DESTINATION = {"acoustic": [30.0, 0.0, -5.0], "optical": [5.0, 0.0, -5.0], "em": [2.0, 0.0, -5.0]}


class Backend:
    def preflight(self, binary):
        return {"identity": {"binary_sha256": "test-double"}, "other_holodeck_processes": []}

    def make_env(self, scenario, binary, show_viewport):
        return FakeOcean(start=tuple(scenario["agents"][0]["location"])), "double"


def robot(medium):
    base = load_config(data=copy.deepcopy(HEAVY))
    return {**HEAVY, "components": [*base["components"], modem_entry(*MODEMS[medium], "modem")]}


def plan():
    return {"phases": [
        {"name": "quiet", "objective": {"type": "hold"}, "transition": {"type": "time", "duration_s": 4},
         "component_states": {"modem": "SLEEP"}},
        {"name": "talk", "objective": {"type": "transit", "heading_deg": 0, "distance_m": 3.0,
                                       "speed_m_s": 0.3},
         "transition": {"type": "time", "duration_s": 12}},
        {"name": "rest", "objective": {"type": "hold"}, "transition": {"type": "time", "duration_s": 3}},
    ]}  # fmt: skip


def powers(profile):
    registry = default_registry()
    out = {}
    for state, spec in profile["states"].items():
        record = registry.get(spec["evidence"])
        out[state] = record.si(spec.get("use", "value"))
    return out


def events(zip_path):
    with zipfile.ZipFile(zip_path) as z:
        text = io.TextIOWrapper(z.open("events.jsonl"), encoding="utf-8")
        return [json.loads(line) for line in text if line.strip()]


def merged(intervals):
    out = []
    for a, b in sorted(intervals):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def overlap(intervals, window):
    a0, b0 = window
    return sum(max(0.0, min(b, b0) - max(a, a0)) for a, b in intervals)


def independent_Wh(log, phase_log, active, p):
    """Modem energy from DESERT's event log, only inside the phases that send."""
    tx = merged([(e["time"], e["time"] + e["duration_s"]) for e in log
                 if e.get("event") in ("phy_tx_start", "phy_control_tx_start")
                 and e.get("node_id") == "auv_01"])  # fmt: skip
    rx = merged([(e["time"], e["time"] + e["duration_s"]) for e in log
                 if e.get("event") in ("phy_rx_start", "phy_control_rx_start")
                 and e.get("node_id") == "auv_01" and e.get("outcome") == "synchronized"])  # fmt: skip
    total = {"TX": 0.0, "RX": 0.0, "LISTEN": 0.0}
    for phase in phase_log:
        if phase["name"] not in active or phase["end_s"] is None:
            continue
        window = (phase["start_s"], phase["end_s"])
        t_tx = overlap(tx, window)
        t_rx = max(0.0, overlap(rx, window) - sum(
            overlap([(max(a, c), min(b, d))], window) for a, b in rx for c, d in tx if min(b, d) > max(a, c)))  # fmt: skip
        total["TX"] += t_tx
        total["RX"] += t_rx
        total["LISTEN"] += (window[1] - window[0]) - t_tx - t_rx
    return sum(total[s] * p[s] for s in total) / 3600, total


def run_case(
    name, medium, port, *, mode="automatic", ack=False, max_s=None, hooks=(), active=("talk",)
):
    rob = robot(medium)
    block = {"enabled": True, "modem": "modem", "port": port, "destination_m": DESTINATION[medium],
             "message_bytes": 32, "interval_s": 2.0, "active_phases": list(active), "ack": ack}  # fmt: skip
    job = {"mode": mode, "scenario_build": {"world": "SimpleUnderwater"}, "robot": rob,
           "communications": block, "row_every_ticks": 10}  # fmt: skip
    if mode == "automatic":
        job["mission"] = plan()
    else:
        job.update(realtime=True, max_duration_s=max_s or 8.0)
    if max_s and mode == "automatic":
        job["max_duration_s"] = max_s
    doc, prepared = prepare_job(job, LauncherSettings(runs_dir=str(OUT / "runs")), f"{name}")
    if mode == "manual":
        doc["realtime"] = False  # no wall-clock pacing for a deterministic check
    native = runner.run_job(doc, new_token(), backend=Backend(), hooks=list(hooks))
    run_dir = OUT / "runs" / name
    report_path = OUT / "runs" / f"{name}.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
    c = native.get("communications") or {}
    result = {"case": name, "medium": medium, "outcome": native.get("outcome"),
              "error": native.get("error"), "messages_sent": c.get("messages_sent"),
              "network": c.get("network"), "max_clock_drift_s": c.get("max_clock_drift_s"),
              "desert_steps": c.get("desert_steps"), "sim_time_s": native.get("sim_time_s")}  # fmt: skip
    zip_path = run_dir / "desert_events.zip"
    if zip_path.is_file() and report:
        profile = prepared["plan"] and doc["communications"]["profile"]
        p = powers(profile)
        expected, durations = independent_Wh(events(zip_path), native["phase_log"], active, p)
        charged = (report.get("device_energy_Wh") or {}).get(f"comms.{medium}")
        result.update(independent_Wh=expected, charged_Wh=charged, state_durations_s=durations,
                      relative_error=None if not charged else abs(charged - expected) / expected,
                      modem_scheduled_Wh=(report.get("device_energy_Wh") or {}).get("modem"),
                      communications_category_Wh=(report.get("category_energy_Wh") or {}).get("communications"))  # fmt: skip
    print(json.dumps({k: result.get(k) for k in ("case", "outcome", "messages_sent", "network",
                                                 "independent_Wh", "charged_Wh", "relative_error",
                                                 "error")}), flush=True)  # fmt: skip
    return result


class StopEngine:
    """Hook: stops this check's own second engine container once, at ``at_s``."""

    def __init__(self, container, at_s=6.0):
        self.container, self.at_s, self.done = container, at_s, False

    def on_tick(self, state, t):
        if not self.done and t >= self.at_s:
            self.done = True
            threading.Thread(target=subprocess.run, args=(["docker", "stop", "-t", "0", self.container],),
                             kwargs={"capture_output": True}).start()  # fmt: skip


ACOUSTIC_KEY = "evologics-s2cm-18-34-1000m"
STICK = [  # (start s, end s, axes or None): None sends nothing (the watchdog must neutralise)
    (0, 3, None),
    (3, 15, {"surge": 0.5}),
    (15, 20, {"yaw": 0.4}),
    (20, 24, None),
    (24, 30, {"heave": 0.4}),
]


def app_project(port):
    """A project built with the application's own operations (what the pages send)."""
    from holoenergy.dashboard.api import project_ops, projects
    from holoenergy.dashboard.api.presets import preset_mission

    project = projects.new_project(name="DESERT native check")
    project = project_ops.apply(project, "equipment.add", {"kind": "modem", "key": ACOUSTIC_KEY})
    mission = preset_mission(project, "out-and-back")
    project = {**project, "mission": projects.refit_mission(project, mission)}
    comms = {"enabled": True, "modem": "modem", "port": port, "destination_m": [0.0, 0.0, -5.0],
             "message_bytes": 32, "interval_s": 3.0, "active_phases": ["out", "back"]}  # fmt: skip
    project = project_ops.apply(project, "mission.update", {"mission": {"communications": comms}})
    projects.validate_project(project)
    return project


def checked(name, native, report, run_dir, profile, active):
    c = native.get("communications") or {}
    result = {"case": name, "outcome": native.get("outcome"), "error": native.get("error"),
              "sim_time_s": native.get("sim_time_s"), "ticks": native.get("ticks"),
              "messages_sent": c.get("messages_sent"), "network": c.get("network"),
              "desert_steps": c.get("desert_steps"), "max_clock_drift_s": c.get("max_clock_drift_s"),
              "phases": [(p["name"], p["outcome"]) for p in native.get("phase_log") or []]}  # fmt: skip
    zip_path = run_dir / "desert_events.zip"
    if zip_path.is_file() and report:
        expected, durations = independent_Wh(
            events(zip_path), native["phase_log"], active, powers(profile)
        )
        charged = (report.get("device_energy_Wh") or {}).get("comms.acoustic")
        result.update(independent_Wh=expected, charged_Wh=charged, state_durations_s=durations,
                      relative_error=None if not charged else abs(charged - expected) / expected,
                      modem_scheduled_Wh=(report.get("device_energy_Wh") or {}).get("modem"),
                      communications_category_Wh=(report.get("category_energy_Wh") or {}).get("communications"),
                      terminal_Wh=report.get("terminal_energy_Wh"))  # fmt: skip
    print(json.dumps({k: result.get(k) for k in ("case", "outcome", "messages_sent", "network",
                                                 "desert_steps", "ticks", "max_clock_drift_s",
                                                 "independent_Wh", "charged_Wh", "relative_error",
                                                 "error")}), flush=True)  # fmt: skip
    return result


def native_cases(port):
    """Automatic and manual runs with the real HoloOcean on jobs the application builds."""
    import time

    from holoenergy.dashboard.api.simulation import SimulationManager
    from holoenergy.native.launcher import NativeLauncher

    runs = OUT / "native"
    project = app_project(port)
    manager = SimulationManager(runs, telemetry_port=None)
    results = []

    job = manager.build_job(project, "auto", "desert-native-auto", viewport=False)
    job.pop("telemetry_port", None)
    job["realtime"], job["live_view"] = False, False
    doc, _ = prepare_job(job, LauncherSettings(runs_dir=str(runs)), "desert-native-auto")
    native = runner.run_job(doc, new_token())
    report_path = runs / "desert-native-auto.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
    results.append(checked("native-auto", native, report, runs / "desert-native-auto",
                           doc["communications"]["profile"], ("out", "back")))  # fmt: skip

    job = manager.build_job(project, "manual", "desert-native-manual", viewport=False)
    job.pop("telemetry_port", None)
    job["live_view"] = False
    handle = NativeLauncher(LauncherSettings(runs_dir=str(runs))).start(job)
    try:
        while handle.running and handle.status()["state"] != "running":
            time.sleep(0.2)
        t0 = time.monotonic()
        for start, end, axes in STICK:
            while handle.running and time.monotonic() - t0 < start:
                time.sleep(0.01)
            while handle.running and time.monotonic() - t0 < end:
                if axes is not None:
                    handle.send({"type": "manual", "axes": axes})
                time.sleep(0.05)
        handle.stop(timeout=60)
    finally:
        handle.close()
    run_dir = handle.run_dir
    native = json.loads((run_dir / "native.json").read_text(encoding="utf-8"))
    report_path = run_dir.parent / f"{handle.run_id}.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
    saved = (
        json.loads((run_dir / "job.json").read_text(encoding="utf-8"))
        if (run_dir / "job.json").is_file()
        else {}
    )
    profile = (saved.get("communications") or {}).get("profile") or doc["communications"]["profile"]
    results.append(checked("native-manual", native, report, run_dir, profile, ("manual",)))
    results[-1]["input_device"] = "synthetic control-channel commands (no physical gamepad tested)"
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--kill-port", type=int)
    parser.add_argument("--kill-container")
    parser.add_argument("--holoocean", action="store_true", help="real HoloOcean, app-built jobs")
    args = parser.parse_args(argv)
    if args.port == 5555:
        raise SystemExit("never holo_desert's default engine")
    OUT.mkdir(parents=True, exist_ok=True)
    if args.holoocean:
        results = native_cases(args.port)
        (OUT / "native_summary.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
        return 0 if all(r["outcome"] in ("completed", "stopped_by_user") for r in results) else 1
    results = [
        run_case("acoustic-phases", "acoustic", args.port),
        run_case("acoustic-ack", "acoustic", args.port, ack=True),
        run_case("optical", "optical", args.port),
        run_case("em", "em", args.port),
        run_case("manual", "acoustic", args.port, mode="manual", max_s=8.0, active=("manual",)),
        run_case("stopped-at-limit", "acoustic", args.port, max_s=9.0),
        run_case("engine-unavailable", "acoustic", 5599),
    ]
    if args.kill_port and args.kill_container:
        results.append(run_case("engine-lost", "acoustic", args.kill_port,
                                hooks=[StopEngine(args.kill_container)]))  # fmt: skip
    (OUT / "summary.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
