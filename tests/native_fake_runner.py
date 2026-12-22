"""Fake native runner for launcher/protocol tests: real control/status channels, no simulator.

Started by NativeLauncher(LauncherSettings(runner_module="tests.native_fake_runner")). It
records every accepted command to ``commands.jsonl`` in the run directory and stops on a
``stop`` command (or after 60 s), writing ``native.json`` like the real runner.
"""

import json
import os
import sys
import time
from pathlib import Path

from holoenergy.native.control import ControlServer, Sender
from holoenergy.native.outputs import write_json


def main():
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    token = os.environ["HOLOENERGY_NATIVE_TOKEN"]
    run_dir = Path(job["runs_dir"]) / job["run_id"]
    control, status = ControlServer(token), Sender(token, job["status_port"])
    log = (run_dir / "commands.jsonl").open("w", encoding="utf-8")
    t0, sim, outcome = time.monotonic(), 0.0, "completed"
    while time.monotonic() - t0 < 60:
        for command in control.drain():
            log.write(json.dumps(command) + "\n")
            log.flush()
            if command["type"] == "stop" and job.get("label") != "ignore-stop":
                outcome = "stopped_by_user"
        if outcome == "stopped_by_user":
            break
        sim += 0.05
        status.send(
            {
                "type": "status",
                "state": "running",
                "sim_time_s": sim,
                "phase": "manual",
                "control": {"port": control.port, **control.counters()},
            }
        )
        time.sleep(0.05)
    log.close()
    write_json(
        run_dir / "native.json",
        {
            "outcome": outcome,
            "partial": outcome != "completed",
            "sim_time_s": sim,
            "control_channel": control.counters(),
        },
    )
    status.send({"type": "status", "state": "stopped", "sim_time_s": sim})
    control.close()


if __name__ == "__main__":
    main()
