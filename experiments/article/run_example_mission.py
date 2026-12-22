"""Run the illustrative mission with an acoustic modem natively, as the application does.

The project (``example_project.json``, saved by the application) is the BlueROV2 Heavy reference
profile with an EvoLogics S2C M 18/34 modem, the ready out-and-back scenario without current and
32-byte messages every 3 s during the two legs (CSMA-ALOHA, no acknowledgements). The job is
built by the application's own job builder and run by the native runner with the HoloOcean
build configured for the application (``holoenergy.local.json`` or the environment variables).
A DESERT Underwater engine must be reachable on ``--port``.

    <HoloOcean python> experiments/article/run_example_mission.py --port 5571

The report and the per-tick rows go to ``runs/example_mission/runs/`` (git-ignored);
``collect_run_numbers.py`` then reads them.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from holoenergy.dashboard.api.simulation import SimulationManager  # noqa: E402
from holoenergy.native import runner  # noqa: E402
from holoenergy.native.control import new_token  # noqa: E402
from holoenergy.native.jobs import prepare_job  # noqa: E402
from holoenergy.native.launcher import LauncherSettings  # noqa: E402

PROJECT = Path(__file__).resolve().parent / "example_project.json"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, required=True, help="DESERT engine port")
    ap.add_argument("--runs", type=Path, default=ROOT / "runs/example_mission/runs")
    ap.add_argument("--tag", default="example")
    args = ap.parse_args(argv)
    project = json.loads(PROJECT.read_text(encoding="utf-8"))
    project["mission"]["communications"]["port"] = args.port
    manager = SimulationManager(args.runs, telemetry_port=None)
    job = manager.build_job(project, "auto", "out-and-back-modem")
    job.pop("telemetry_port", None)
    job["realtime"] = False
    job["live_view"] = False
    run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{args.tag}"
    doc, _ = prepare_job(job, LauncherSettings(runs_dir=str(args.runs)), run_id)
    native = runner.run_job(doc, new_token())
    print(json.dumps({k: native.get(k) for k in ("run_id", "outcome", "error", "sim_time_s")}))
    return 0 if native.get("outcome") == "completed" else 1


if __name__ == "__main__":
    sys.exit(main())
