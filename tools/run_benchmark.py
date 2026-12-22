"""Run the mission-energy benchmark (EXP15): the four preset scenarios, one HoloOcean run each.

    uv run python tools/run_benchmark.py                       # all four, window hidden
    uv run python tools/run_benchmark.py --preset seabed-survey
    uv run python tools/run_benchmark.py --preset default-inspection default-inspection

Each run uses a fresh default project (BlueROV2 Heavy, default equipment and battery) with the
preset applied exactly as the application applies it, and starts it through the application's
:class:`SimulationManager` (automatic mode, one instance at a time). Reports land in
``runs/benchmark/runs``; ``tools/summarise_native_runs.py collect runs/benchmark/runs`` copies
them into ``experiments/results/native_app/``. A run is accepted when it completes with no phase
ended on its timeout; the exit code is 0 only if every run is accepted (closure and stall are
checked on the collected reports by ``tests/test_native_app_summary.py``).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from holoenergy.dashboard.api import projects  # noqa: E402
from holoenergy.dashboard.api.presets import preset_ids, preset_mission  # noqa: E402
from holoenergy.dashboard.api.simulation import FINAL, SimulationManager  # noqa: E402

RUNS = ROOT / "runs" / "benchmark" / "runs"
TELEMETRY_PORT = 18795  # not the dashboard's ports; override with --telemetry-port
POLL_S = 5.0
MAX_WALL_S = 1800.0  # a run still going after this wall time is stopped and not accepted
DEFAULT_MISSION = "default-inspection"  # the new project's own mission, no preset applied
# the new project has no scenario; the application's own runs of it used this one
DEFAULT_SCENARIO = {
    "mode": "create",
    "world": "SimpleUnderwater",
    "agent_type": "BlueROV2",
    "location": [0.0, 0.0, -5.0],
    "rotation": [0.0, 0.0, 0.0],
}


def benchmark_project(preset_id):
    """A default project with the preset's mission, cleaned as the application cleans it."""
    project = projects.new_project(name=f"Benchmark {preset_id}")
    if preset_id == DEFAULT_MISSION:
        mission = {**project["mission"], "scenario": DEFAULT_SCENARIO}
    else:
        mission = preset_mission(project, preset_id)
    return {**project, "mission": projects.refit_mission(project, mission)}


def timed_out_phases(runs_dir, run_id):
    """Names of the phases that ended on their timeout (``None`` without a run record)."""
    path = Path(runs_dir) / str(run_id) / "native.json"
    if not run_id or not path.is_file():
        return None
    log = json.loads(path.read_text(encoding="utf-8")).get("phase_log") or []
    return [p["name"] for p in log if p.get("outcome") == "timeout"]


def run(preset_id, runs_dir=None, viewport=False, poll_s=None, max_wall_s=None, port=None):
    """One run; ``accepted`` means completed with no phase ended on its timeout."""
    runs_dir = Path(runs_dir or RUNS)
    poll_s = POLL_S if poll_s is None else poll_s
    max_wall_s = MAX_WALL_S if max_wall_s is None else max_wall_s
    manager = SimulationManager(runs_dir, telemetry_port=port or TELEMETRY_PORT)
    status = manager.start(benchmark_project(preset_id), "auto", f"benchmark-{preset_id}", viewport)
    print("started", status.get("run_id"), flush=True)
    deadline = time.monotonic() + max_wall_s
    while status.get("state") not in FINAL:
        if time.monotonic() > deadline:
            manager.stop()
            status = {**manager.status(), "state": "stopped"}
            break
        time.sleep(poll_s)
        status = manager.status()
    timed_out = timed_out_phases(runs_dir, status.get("run_id"))
    accepted = status.get("state") == "completed" and timed_out == []
    result = {**status, "phases_timed_out": timed_out, "accepted": accepted}
    keys = ("state", "run_id", "phases_timed_out", "accepted")
    print(preset_id, json.dumps({k: result.get(k) for k in keys}), flush=True)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--preset", nargs="*", choices=[*preset_ids(), DEFAULT_MISSION])
    parser.add_argument("--window", action="store_true", help="show the HoloOcean window")
    parser.add_argument("--telemetry-port", type=int, default=TELEMETRY_PORT)
    args = parser.parse_args(argv)
    results = [
        run(p, viewport=args.window, port=args.telemetry_port) for p in args.preset or preset_ids()
    ]
    return 0 if all(r["accepted"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
