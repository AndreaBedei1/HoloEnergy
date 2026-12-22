"""Second dynamic class: a REMUS-derived energy profile on HoloOcean's TorpedoAUV.

Demonstrates the generic coupling (one propeller instead of eight thrusters, a different
actuator model, a different hotel load, a cruise mission instead of an ROV survey). It is not a
validation: the electrical models are literature proxies (grade C) and the drag of the
TorpedoAUV agent is not covered by the BlueROV2 backend verification (EXP1), so the energy of
this run is reported as a coupling check, not as a physical result.

The smallest adapter is ``TorpedoThrustAdapter``: HoloOcean's TorpedoAUV (control scheme 0) takes
``[fin1, fin2, fin3, fin4, thrust]``; the energy layer commands the propeller only, the fins stay at 0.

    python examples/native_torpedo_cruise.py --holoocean-binary <patched Holodeck.exe>
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from holoenergy import EnergyAwareEnv  # noqa: E402
from holoenergy.catalog import vehicle_config  # noqa: E402
from holoenergy.config import load_config  # noqa: E402
from holoenergy.provenance import file_hash, git_state  # noqa: E402

DT = 0.01
FINS = 4


class _ThrustSpace:
    """Public bounds of the propeller entry of the native action space."""

    shape = (1,)

    def __init__(self, low, high):
        self._low, self._high = [float(low)], [float(high)]

    def get_low(self):
        return self._low

    def get_high(self):
        return self._high


class TorpedoThrustAdapter:
    """Expose the TorpedoAUV propeller as a one-actuator backend (fins fixed at zero)."""

    def __init__(self, env, dt_s=DT):
        self.env = env
        native = getattr(env, "action_space", None)
        if native is not None:
            self.action_space = _ThrustSpace(native.get_low()[-1], native.get_high()[-1])
        self.energy_action_contract = {
            "agent_type": "TorpedoAUV",
            "control_scheme": 0,
            "action_units": "force_N",
            "thruster_count": 1,
            "dt_s": dt_s,
        }

    def step(self, action, **kwargs):
        if len(action) != 1:
            raise ValueError("TorpedoThrustAdapter takes the propeller thrust only")
        return self.env.step([0.0] * FINS + [float(action[0])], **kwargs)

    def reset(self):
        return self.env.reset()

    def close(self):
        close = getattr(self.env, "close", None)
        if close is not None:
            close()

    def __getattr__(self, name):
        return getattr(self.env, name)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--holoocean-binary", type=Path, required=True)
    parser.add_argument("--scenario", type=Path, default=ROOT / "configs/torpedo_holoocean.json")
    parser.add_argument("--steps", type=int, default=6000)
    parser.add_argument(
        "--thrust", type=float, default=15.0, help="N; the proxy table covers 7.1-24.8 N"
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "experiments/results/final/native/EXP14/torpedo_cruise.json",
    )
    args = parser.parse_args()
    from tools.holoocean_backend import make_env

    scenario = json.loads(args.scenario.read_text(encoding="utf-8"))
    config = load_config(data=vehicle_config("torpedo-remus-like"))
    config["simulation"]["dt_s"] = DT
    base = make_env(scenario, round(1 / DT), args.holoocean_binary)
    state = base.reset()
    start = [float(v) for v in state["PoseSensor"][:3, 3]]
    with EnergyAwareEnv(TorpedoThrustAdapter(base), config=config) as env:
        env.energy.mark_phase("cruise")
        speeds = []
        for _ in range(args.steps):
            state = env.step([args.thrust])
            speeds.append(float((sum(float(v) ** 2 for v in state["VelocitySensor"])) ** 0.5))
        report = env.energy.report()
        pose = [float(v) for v in state["PoseSensor"][:3, 3]]
    distance = sum((a - b) ** 2 for a, b in zip(pose, start, strict=True)) ** 0.5
    out = {
        "agent": "TorpedoAUV (HoloOcean 2.3.0, patched build; drag not verified for this agent)",
        "profile": "torpedo-remus-like (literature proxy, grade C)",
        "thrust_N": args.thrust,
        "duration_s": args.steps * DT,
        "distance_m": distance,
        "final_speed_m_s": speeds[-1],
        "mean_speed_m_s": sum(speeds) / len(speeds),
        "terminal_energy_Wh": report.terminal_energy_Wh,
        "category_energy_Wh": report.category_energy_Wh,
        "evidence_share_percent": report.evidence["share_percent"],
        "warnings": [(w["kind"], w["subject"]) for w in report.evidence["scientific_warnings"]],
        "dynamics": report.evidence.get("dynamics_evidence") or report.evidence.get("dynamics"),
        "provenance": {
            "git": {k: git_state().get(k) for k in ("commit", "dirty")},
            "scenario_sha256": file_hash(args.scenario),
            "holoocean_binary": str(args.holoocean_binary),
            "holoocean_binary_sha256": file_hash(args.holoocean_binary),
            "purpose": "coupling demonstration on a second dynamic class; no physical claim",
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(out, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    main()
