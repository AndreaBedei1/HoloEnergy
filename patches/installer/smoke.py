"""Run one off-screen engine and verify the installed client (and its sonar rebuild command)."""

import os
import sys
import threading
from pathlib import Path
from uuid import uuid4


def main(binary, sonar=True):
    import holoocean
    import numpy as np
    from holoocean.environments import HoloOceanEnvironment

    if holoocean.__version__ != "2.3.0":
        raise RuntimeError("Expected the HoloOcean 2.3.0 client")
    if sonar and not hasattr(HoloOceanEnvironment, "rebuild_sonar_octree"):
        raise RuntimeError("Expected the patched HoloOcean 2.3.0 client")
    scenario = {
        "name": "PatchSmoke", "world": "SimpleUnderwater", "package_name": "Ocean",
        "main_agent": "auv0", "lcm_provider": "",
        "env_min": [-3, -3, -8], "env_max": [3, 3, -2],
        "octree_min": 0.1, "octree_max": 1.6,
        "agents": [{"agent_name": "auv0", "agent_type": "HoveringAUV", "control_scheme": 0,
                    "location": [0, 0, -5], "sensors": [{"sensor_type": "PoseSensor"}]}],
    }
    env = HoloOceanEnvironment.__new__(HoloOceanEnvironment)

    def watchdog():
        process = getattr(env, "_world_process", None)
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        os._exit(124)

    timer = threading.Timer(155, watchdog)
    timer.daemon = True
    timer.start()
    try:
        env.__init__(binary_path=str(binary), scenario=scenario, uuid=str(uuid4()),
                     window_size=(180, 320), ticks_per_sec=60, frames_per_sec=False,
                     pre_start_steps=20, show_viewport=False, verbose=True)
        if sonar:
            # This scenario has no sonar or existing cache. The command must remove
            # a file from the isolated world cache, which an unpatched engine cannot do.
            cache = binary.parents[2] / "Octrees/SimpleUnderwater/min10_max160"
            cache.mkdir(parents=True, exist_ok=True)
            sentinel = cache / "smoke-sentinel.json"
            sentinel.write_text("{}", encoding="ascii")
            state = env.tick(num_ticks=env.rebuild_sonar_octree())
            if sentinel.exists():
                raise RuntimeError("The engine did not invalidate the isolated sonar cache")
        else:
            state = env.tick(num_ticks=20)
        pose = np.asarray(state["PoseSensor"])
        if pose.shape != (4, 4) or not np.isfinite(pose).all():
            raise RuntimeError("The engine did not produce a finite pose matrix")
        checked = "octree command and pose" if sonar else "pose"
        print(f"Smoke passed: 2.3.0 client, engine handshake, {checked}")
    finally:
        try:
            env.__on_exit__()
        finally:
            process = getattr(env, "_world_process", None)
            if process is not None and process.poll() is None:
                process.kill()
                process.wait(timeout=10)
            timer.cancel()


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3) or sys.argv[2:] not in ([], ["--no-sonar"]):
        sys.exit("usage: smoke.py <Holodeck.exe> [--no-sonar]")
    main(Path(sys.argv[1]).resolve(strict=True), sonar="--no-sonar" not in sys.argv[2:])
