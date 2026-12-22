"""Wall-clock overhead of HoloEnergy on a native HoloOcean simulation.

The same BlueROV2 scenario is stepped with the same deterministic thruster commands in three
arms, each in a fresh simulator process:

* ``holoocean``: the unmodified simulator API, ``env.step(action)`` only;
* ``holoocean+holoenergy``: the same simulator wrapped by ``EnergyAwareEnv`` (allocation-free
  thruster control, electrical models, coupled battery solve, power limiting, evidence
  accounting; per-tick file logging off);
* ``holoocean+holoenergy+log``: as above with the per-tick JSON Lines log written to disk.

Arms are interleaved over the repetitions (use a multiple of three for a balanced order) so that slow drifts of the machine affect them
alike. Each tick is timed with ``time.perf_counter`` around the step call, and the simulator's
own ``step`` is timed inside it, so the time spent in HoloEnergy is measured per tick as the
difference (the whole-step difference between arms is dominated by the simulator's variance).
The first ``--warmup`` ticks of every run are discarded. The result records the executable SHA-256, the
commit and the machine.

    python experiments/benchmark_native_overhead.py --holoocean-binary <Holodeck.exe>

Without ``--holoocean-binary`` the installed HoloOcean package is started.
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from holoenergy import EnergyAwareEnv  # noqa: E402
from holoenergy.config import load_config  # noqa: E402
from tools.holoocean_backend import make_env, package_identity  # noqa: E402

ARMS = ("holoocean", "holoocean+holoenergy", "holoocean+holoenergy+log")
SCENARIO = {
    "name": "HoloEnergy-overhead-benchmark",
    "package_name": "Ocean",
    "world": "SimpleUnderwater",
    "main_agent": "rov0",
    "agents": [
        {
            "agent_name": "rov0",
            "agent_type": "BlueROV2",
            "control_scheme": 0,
            "location": [0.0, 0.0, -5.0],
            "rotation": [0.0, 0.0, 0.0],
            "sensors": [
                {"sensor_type": "PoseSensor"},
                {"sensor_type": "VelocitySensor"},
                {"sensor_type": "DynamicsSensor"},
            ],
        }
    ],
}


def commands(ticks, dt):
    """Deterministic, bounded thruster forces (N): slow sinusoids, 8 thrusters."""
    out = []
    for k in range(ticks):
        t = k * dt
        out.append([12.0 * math.sin(0.4 * t + 0.7 * i) for i in range(8)])
    return out


def summary(samples_s):
    ms = sorted(s * 1e3 for s in samples_s)
    return {
        "ticks": len(ms),
        "mean_ms": statistics.fmean(ms),
        "median_ms": statistics.median(ms),
        "p95_ms": ms[int(0.95 * (len(ms) - 1))],
        "stdev_ms": statistics.pstdev(ms),
    }


def run_arm(arm, args, config, actions):
    tps = round(1 / args.dt)
    if abs(tps * args.dt - 1) > 1e-9:
        raise SystemExit("--dt must be the reciprocal of an integer tick rate")
    scenario = copy.deepcopy(SCENARIO)
    scenario["ticks_per_sec"] = tps
    scenario["frames_per_sec"] = False
    base = make_env(scenario, tps, args.holoocean_binary)
    simulator_step = base.step
    sim_time = [0.0]

    def timed_step(*a, **kw):
        start = time.perf_counter()
        try:
            return simulator_step(*a, **kw)
        finally:
            sim_time[0] += time.perf_counter() - start

    base.step = timed_step
    times, sims = [], []
    env, log_dir = None, None
    try:
        base.reset()
        if arm == "holoocean":
            step = base.step
        else:
            cfg = copy.deepcopy(config)
            log_dir = Path(tempfile.mkdtemp(prefix="holoenergy-bench-"))
            cfg["logging"] = {
                "enabled": arm.endswith("+log"),
                "format": "jsonl",
                "path": str(log_dir / "ticks.jsonl"),
            }
            contract = {
                "agent_type": "BlueROV2",
                "agent_name": "rov0",
                "control_scheme": 0,
                "action_units": "force_N",
                "thruster_count": 8,
                "dt_s": args.dt,
            }
            env = EnergyAwareEnv(base, config=cfg, control_contract=contract)
            step = env.step
        for k, action in enumerate(actions):
            sim_time[0] = 0.0
            start = time.perf_counter()
            step(action)
            elapsed = time.perf_counter() - start
            if k >= args.warmup:
                times.append(elapsed)
                sims.append(sim_time[0])
        energy = env.energy.summary() if env is not None else None
    finally:
        if env is not None:
            env.close()  # closes the log and the simulator
        else:
            close = getattr(base, "close", None)
            if close is not None:
                close()
            else:
                base.__exit__(None, None, None)
        if log_dir is not None:
            shutil.rmtree(log_dir, ignore_errors=True)
    return times, sims, energy


def share(run):
    """Mean time outside the simulator step as a fraction of the mean tick, for one run."""
    outside = run["outside_simulator"]["mean_ms"]
    return outside / (run["simulator_step"]["mean_ms"] + outside)


def git(*cmd):
    try:
        return subprocess.run(
            ["git", *cmd], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--holoocean-binary", type=Path, help="Holodeck.exe of a built package")
    p.add_argument("--config", type=Path, default=ROOT / "configs/bluerov2_energy.yaml")
    p.add_argument("--dt", type=float, default=0.01, help="tick length in s (100 Hz default)")
    p.add_argument("--ticks", type=int, default=3200, help="ticks per run, warm-up included")
    p.add_argument("--warmup", type=int, default=200)
    p.add_argument("--repetitions", type=int, default=3)
    p.add_argument(
        "--output",
        type=Path,
        default=ROOT / "experiments/results/final/native_overhead.json",
    )
    args = p.parse_args(argv)
    if args.ticks <= args.warmup:
        p.error("--ticks must exceed --warmup")
    warnings.simplefilter("ignore", UserWarning)
    config = load_config(args.config)
    config["simulation"]["dt_s"] = args.dt
    config["power_manager"]["apply_derating_to_actions"] = True
    actions = commands(args.ticks, args.dt)
    runs = {arm: [] for arm in ARMS}
    energies = {}
    for rep in range(args.repetitions):
        order = ARMS[rep % len(ARMS) :] + ARMS[: rep % len(ARMS)]
        for arm in order:
            times, sims, energy = run_arm(arm, args, config, actions)
            run = summary(times)
            run["simulator_step"] = summary(sims)
            run["outside_simulator"] = summary([a - b for a, b in zip(times, sims, strict=True)])
            runs[arm].append(run)
            if energy is not None:
                energies.setdefault(arm, energy)
            print(f"rep {rep + 1} {arm}: median {runs[arm][-1]['median_ms']:.3f} ms", flush=True)
    pooled = {arm: statistics.median(r["median_ms"] for r in runs[arm]) for arm in ARMS}
    outside = {
        arm: {
            "median_ms": statistics.median(r["outside_simulator"]["median_ms"] for r in runs[arm]),
            "mean_ms": statistics.median(r["outside_simulator"]["mean_ms"] for r in runs[arm]),
            "p95_ms": statistics.median(r["outside_simulator"]["p95_ms"] for r in runs[arm]),
        }
        for arm in ARMS
    }
    sim_ms = statistics.median(r["simulator_step"]["median_ms"] for a in ARMS for r in runs[a])
    base_ms = pooled["holoocean"]
    result = {
        "description": __doc__.splitlines()[0],
        "scenario": SCENARIO,
        "dt_s": args.dt,
        "ticks_per_run": args.ticks,
        "warmup_ticks": args.warmup,
        "repetitions": args.repetitions,
        "per_run": runs,
        "median_of_run_medians_ms": pooled,
        "time_outside_simulator_step_ms": outside,
        "simulator_step_median_ms_all_arms": sim_ms,
        "holoenergy_share_of_tick": {
            arm: statistics.median(share(r) for r in runs[arm]) for arm in ARMS[1:]
        },
        "overhead_vs_holoocean": {
            arm: {
                "added_ms_per_tick": pooled[arm] - base_ms,
                "relative": (pooled[arm] - base_ms) / base_ms,
            }
            for arm in ARMS[1:]
        },
        "real_time_factor_at_dt": {arm: args.dt * 1e3 / pooled[arm] for arm in ARMS},
        "energy_summary_first_run": energies,
        "simulator": {
            k: v
            for k, v in package_identity(args.holoocean_binary, hash_debug_symbols=False).items()
            if not k.endswith(("_path", "_root"))
        },
        "commit": git("rev-parse", "HEAD"),
        "dirty": bool(git("status", "--porcelain")),
        "machine": {
            "platform": platform.platform(),
            "processor": platform.processor(),
            "python": sys.version.split()[0],
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=1, default=str) + "\n", encoding="utf-8")
    print(json.dumps({"median_ms": pooled, "outside_simulator": outside}, indent=1))


if __name__ == "__main__":
    main()
