"""Native verification of the ready scenarios: completion, tracking, collisions, clearance, energy.

    <HoloOcean python> tools/verify_scenarios.py --preset dam-inspection --repeat 3

Each run is the application's own job for a fresh default project (BlueROV2 Heavy) with the
preset applied, run in-process by the native runner with the HoloEnergy HoloOcean build (one
instance at a time, fresh instance uuid, window hidden). For the check only, the scenario gets
host-side instruments that are not vehicle hardware and not sonar:

* ``CollisionSensor`` - HoloOcean's contact flag of the agent (instrumented collision check);
* ``RangeFinderSensor`` rays from the vehicle centre: a horizontal ring of 16, a ring of 8 at
  45 degrees down, one straight down and one straight up (distance to the nearest surface of the
  world geometry; a negative value means no hit within ``LaserMaxDistance``).

Clearance = ray distance minus the vehicle's half extent, taken as the farthest thruster
position of HoloOcean's own BlueROV2 geometry (``profiles/holoocean/agents_2.3.0.json``): an
approximation of the hull, stated as such. The live-view capture keeps images of the start,
each phase, the closest approach and the end. Everything goes to
``runs/scenario_verification/<preset>/<run_id>/`` (git-ignored) and one summary JSON per run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from holoenergy.dashboard.api import projects  # noqa: E402
from holoenergy.dashboard.api.presets import PRESET_DIR, preset_ids, preset_mission  # noqa: E402
from holoenergy.dashboard.api.simulation import SimulationManager  # noqa: E402
from holoenergy.native import runner  # noqa: E402
from holoenergy.native.control import new_token  # noqa: E402
from holoenergy.native.coupling import agent_profile  # noqa: E402
from holoenergy.native.jobs import prepare_job  # noqa: E402
from holoenergy.native.launcher import LauncherSettings  # noqa: E402
from holoenergy.native.live_view import FRAME_FILE  # noqa: E402

OUT = ROOT / "runs" / "scenario_verification"
RANGE_HZ = 10
RANGES = {
    "RangeRing": {"LaserCount": 16, "LaserAngle": 0, "LaserMaxDistance": 40},
    "RangeDown45": {"LaserCount": 8, "LaserAngle": -45, "LaserMaxDistance": 40},
    "RangeDown": {"LaserCount": 1, "LaserAngle": -90, "LaserMaxDistance": 60},
    "RangeUp": {"LaserCount": 1, "LaserAngle": 90, "LaserMaxDistance": 60},
}
FRAME_EVERY_S = 0.0  # frames are copied at events only


def instruments():
    sensors = [{"sensor_type": "CollisionSensor", "sensor_name": "Collision"}]
    for name, cfg in RANGES.items():
        sensors.append(
            {"sensor_type": "RangeFinderSensor", "sensor_name": name, "Hz": RANGE_HZ,
             "configuration": {**cfg, "LaserDebug": False}}
        )  # fmt: skip
    return sensors


def half_extent_m(agent_type="BlueROV2"):
    geometry = agent_profile(agent_type)["geometry"]
    return max(math.hypot(*g["position_m"]) for g in geometry)


class Recorder:
    """Runner hook: contact flags every tick, ray distances at RANGE_HZ, frames at events."""

    def __init__(self, run_dir, out_dir, half):
        self.run_dir, self.out, self.half = Path(run_dir), Path(out_dir), half
        self.phase = None
        self.rows = []
        self.collisions = []
        self.closest = {}
        self.frames = []
        self.pending = []  # (due sim time, label)
        self.best_frame = math.inf

    def before_step(self, phase, sim_time_s):
        if phase != self.phase:
            self.phase = phase
            self.pending.append((sim_time_s + 3.0, f"phase-{phase}"))

    def _frame(self, label, fixed=False):
        src = self.run_dir / FRAME_FILE
        if not src.is_file():
            return False
        name = f"{label}.jpg" if fixed else f"{len(self.frames):02d}-{label}.jpg"
        dest = self.out / "frames" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copyfile(src, dest)
        except OSError:
            return False
        if dest.name not in self.frames:
            self.frames.append(dest.name)
        return True

    def on_tick(self, state, sim_time_s):
        pose = state["PoseSensor"]
        pos = [float(pose[0][3]), float(pose[1][3]), float(pose[2][3])]
        hit = state.get("Collision")
        if hit is not None and bool(hit[0]):
            self.collisions.append({"t_s": sim_time_s, "phase": self.phase, "position_m": pos})
        if sim_time_s >= 1.0 and not any(f.endswith("start.jpg") for f in self.frames):
            self._frame("start")
        while self.pending and sim_time_s >= self.pending[0][0]:
            self._frame(self.pending.pop(0)[1])
        if "RangeRing" not in state:
            return
        row = {"t_s": round(sim_time_s, 3), "phase": self.phase, "position_m": pos}
        for name in RANGES:
            values = [float(v) for v in state[name]]
            hits = [v for v in values if v > 0]
            row[name] = min(hits) if hits else None
        self.rows.append(row)
        for name in RANGES:
            value = row[name]
            if value is not None and value < self.closest.get(name, {}).get("range_m", math.inf):
                self.closest[name] = {"range_m": value, "clearance_m": value - self.half,
                                      "t_s": row["t_s"], "phase": self.phase, "position_m": pos}  # fmt: skip
        lateral = min((row[n] for n in ("RangeRing", "RangeDown45", "RangeDown") if row[n]),
                      default=math.inf)  # fmt: skip
        if lateral < self.best_frame - 0.1 and sim_time_s > 2.0:
            # the image of the closest approach so far (one file, overwritten)
            if self._frame("closest", fixed=True):
                self.best_frame = lateral

    def on_close(self):
        self._frame("end")


def git_commit():
    try:
        return subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def dirty():
    try:
        out = subprocess.check_output(["git", "-C", str(ROOT), "status", "--porcelain"], text=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return bool(out.strip())


def verification_project(preset_id):
    project = projects.new_project(name=f"Verify {preset_id}")
    return {
        **project,
        "mission": projects.refit_mission(project, preset_mission(project, preset_id)),
    }


def summarise(preset_id, native, report, rec, rows, half):
    phases = native.get("phase_log") or []
    tracking = [
        {
            k: p.get(k)
            for k in (
                "name",
                "objective",
                "outcome",
                "start_s",
                "end_s",
                "target_m",
                "end_position_m",
                "end_error_m",
            )
        }  # fmt: skip
        for p in phases
    ]
    derating = [
        r.get("derating_factor") for r in rows if isinstance(r.get("derating_factor"), (int, float))
    ]
    pitch = [abs(r["rpy_deg"][1]) for r in rows if r.get("rpy_deg")]
    roll = [abs(r["rpy_deg"][0]) for r in rows if r.get("rpy_deg")]
    categories = (report or {}).get("category_energy_Wh") or {}
    preset_file = next(PRESET_DIR.glob(f"{preset_id.replace('-', '_')}.json"), None)
    return {
        "preset": preset_id,
        "run_id": native.get("run_id"),
        "outcome": native.get("outcome"),
        "error": native.get("error"),
        "all_phases_arrived_or_timed": all(p.get("outcome") in ("arrived", "time") for p in phases),
        "phases_timed_out": [p["name"] for p in phases if p.get("outcome") == "timeout"],
        "phases": tracking,
        "sim_time_s": native.get("sim_time_s"),
        "wall_time_s": native.get("wall_time_s"),
        "collision": {
            "method": "HoloOcean CollisionSensor on the agent, read every tick",
            "ticks_in_contact": len(rec.collisions),
            "first": rec.collisions[0] if rec.collisions else None,
        },
        "clearance": {
            "method": (
                f"RangeFinderSensor rays from the vehicle centre at {RANGE_HZ} Hz; clearance = "
                f"distance - {half:.3f} m (farthest thruster of HoloOcean's BlueROV2 geometry)"
            ),
            "closest": rec.closest,
            "samples": len(rec.rows),
        },
        "attitude_max_deg": {"roll": max(roll, default=None), "pitch": max(pitch, default=None)},
        "min_derating_factor": min(derating, default=None),
        "energy": {
            "terminal_Wh": (report or {}).get("terminal_energy_Wh"),
            "propulsion_Wh": categories.get("propulsion"),
            "categories_Wh": categories,
            "soc_final": (report or {}).get("soc_final"),
            "minimum_voltage_V": (report or {}).get("minimum_voltage_V"),
        },
        "provenance": {
            "holoenergy_commit": git_commit(),
            "working_tree_dirty": dirty(),
            "preset_sha256": hashlib.sha256(preset_file.read_bytes()).hexdigest()
            if preset_file
            else None,
            "binary_sha256": native.get("binary_sha256"),
            "instance_uuid": native.get("instance_uuid"),
            "holoocean_version": native.get("holoocean_version"),
            "ticks_per_sec": native.get("ticks_per_sec"),
        },
        "frames": rec.frames,
    }


def run_one(preset_id, tag, frames=True):
    project = verification_project(preset_id)
    manager = SimulationManager(OUT / preset_id / "runs", telemetry_port=None)
    job = manager.build_job(project, "auto", f"verify-{preset_id}", viewport=frames)
    job.pop("telemetry_port", None)
    job["realtime"] = False  # as fast as it can (with frames the image is captured every tick)
    job["live_view"] = frames
    job["scenario"]["agents"][0].setdefault("sensors", []).extend(instruments())
    runs_dir = OUT / preset_id / "runs"
    run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{tag}"
    doc, _ = prepare_job(job, LauncherSettings(runs_dir=str(runs_dir)), run_id)
    out_dir = OUT / preset_id / run_id
    half = half_extent_m()
    rec = Recorder(runs_dir / run_id, out_dir, half)
    native = runner.run_job(doc, new_token(), hooks=[rec])
    report_path = runs_dir / f"{run_id}.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else None
    rows_path = runs_dir / run_id / "energy.jsonl"
    rows = (
        [json.loads(x) for x in rows_path.read_text(encoding="utf-8").splitlines() if x.strip()]
        if rows_path.is_file()
        else []
    )
    summary = summarise(preset_id, native, report, rec, rows, half)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    (out_dir / "ranges.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rec.rows), encoding="utf-8"
    )
    keys = ("outcome", "phases_timed_out", "sim_time_s")
    print(preset_id, run_id, json.dumps({k: summary[k] for k in keys}),
          "contact ticks", summary["collision"]["ticks_in_contact"],
          "closest", {k: round(v["clearance_m"], 2) for k, v in rec.closest.items()},
          "Wh", summary["energy"]["terminal_Wh"], flush=True)  # fmt: skip
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--preset", nargs="*", choices=preset_ids())
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--no-frames", action="store_true", help="no live-view images (faster)")
    parser.add_argument("--tag", default="run")
    args = parser.parse_args(argv)
    for preset_id in args.preset or preset_ids():
        for i in range(args.repeat):
            run_one(preset_id, f"{args.tag}-{i + 1}", frames=not args.no_frames)
    return 0


if __name__ == "__main__":
    sys.exit(main())
