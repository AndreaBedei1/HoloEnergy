"""Robot energy configuration -> energy-coupled configuration for a HoloOcean agent.

The chain is the native campaign's (``experiments/run_native_campaign.py``): controller body
wrench -> allocation over the *configured* actuator layout (bounds at the allocation voltage)
-> per-actuator force -> electrical power -> battery / power limits -> applied (derated)
forces -> backend mapping -> HoloOcean. Two mappings exist:

* ``direct``: the configured layout is the HoloOcean agent's own thruster set (same
  positions and directions); forces are reordered by ``backend_index``.
* ``wrench_equivalent``: the configured layout differs (e.g. a 6-thruster BlueROV2 Standard
  on HoloOcean's 8-thruster BlueROV2). The wrench of the configured actuators is
  re-allocated on the native thrusters within the native clamp. The rigid body, mass and
  drag stay the HoloOcean agent's: this is an actuation-layout emulation, never a modified
  physical vehicle.
"""

from __future__ import annotations

import copy
import json
import warnings
from functools import lru_cache
from pathlib import Path

import numpy as np

from .._validation import ConfigurationError

AGENTS_FILE = Path(__file__).resolve().parents[1] / "profiles" / "holoocean" / "agents_2.3.0.json"
SUPPORTED_AGENTS = ("BlueROV2", "HoveringAUV")
UNSUPPORTED_REASONS = {
    "TorpedoAUV": "TorpedoAUV is driven by fin angles plus one propeller; HoloEnergy has no "
    "wrench allocation or electrical model for its fins",
    "SurfaceVessel": "SurfaceVessel is not an underwater wrench-controlled agent",
}
POSITION_TOL_M = 1e-4
DIRECTION_TOL = 1e-6


class CompatibilityError(ConfigurationError):
    """The robot energy configuration cannot drive the chosen HoloOcean agent."""


@lru_cache(maxsize=1)
def _agents():
    return json.loads(AGENTS_FILE.read_text(encoding="utf-8"))["agents"]


def agent_profile(agent_type):
    """Native actuator geometry (ordered by backend index), clamp and mass of an agent type."""
    agents = _agents()
    if agent_type not in agents:
        raise CompatibilityError(f"No HoloOcean geometry for agent type {agent_type!r}")
    data = agents[agent_type]
    actuators = sorted(data["actuators"], key=lambda a: a["backend_index"])
    return {
        "agent_type": agent_type,
        "actuator_count": data["actuator_count"],
        "clamp_N": data["per_thruster_clamp_N"],
        "mass_kg": data.get("mass_kg"),
        "geometry": [
            {
                "id": f"N{a['backend_index']}",
                "position_m": list(a["position_m"]),
                "direction": list(a["direction"]),
            }
            for a in actuators
        ],
    }


def resolve_robot(robot):
    """Resolved configuration of a robot document; returns (config, load warnings)."""
    from ..config import load_config

    if not isinstance(robot, dict):
        raise CompatibilityError("Robot energy configuration must be a mapping")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        config = load_config(data=copy.deepcopy(robot))
    return config, [str(w.message) for w in caught]


def match_direct(geometry, native):
    """``backend_index`` per configured actuator if the layout equals the native one."""
    if geometry is None or len(geometry) != len(native):
        return None
    free = list(range(len(native)))
    index = []
    for g in geometry:
        p, d = np.asarray(g["position_m"], float), np.asarray(g["direction"], float)
        d = d / np.linalg.norm(d)
        hit = next(
            (
                i
                for i in free
                if np.max(np.abs(p - native[i]["position_m"])) <= POSITION_TOL_M
                and np.max(np.abs(d - np.asarray(native[i]["direction"]))) <= DIRECTION_TOL
            ),
            None,
        )
        if hit is None:
            return None
        free.remove(hit)
        index.append(hit)
    return index


def _agent_errors(agent):
    errors = []
    kind = agent.get("agent_type")
    if kind not in SUPPORTED_AGENTS:
        errors.append(
            UNSUPPORTED_REASONS.get(kind, f"Agent type {kind!r} is not supported")
            + f"; supported: {list(SUPPORTED_AGENTS)}"
        )
    if agent.get("control_scheme", 0) != 0:
        errors.append("Control scheme 0 (per-thruster forces) is required for energy coupling")
    return errors


def _config_errors(config, agent_type):
    errors = []
    expected = config["simulation"].get("expected_agent_type")
    if expected and expected != agent_type:
        errors.append(
            f"The robot energy profile is declared for HoloOcean agent {expected}, "
            f"the scenario agent is {agent_type}"
        )
    if config["propulsion"].get("action_units") != "force_N":
        errors.append("Wrench allocation needs actuator profiles in force_N units")
    if not config.get("actuation", {}).get("geometry"):
        errors.append("Every actuator needs position_m and direction to allocate a wrench")
    return errors


def _mapping_note(mapping, count, native_count, agent_type):
    if mapping == "direct":
        return (
            f"direct: the configured {count} actuators are the HoloOcean {agent_type} "
            "thrusters (same positions and directions)"
        )
    return (
        f"wrench_equivalent: the configured {count}-actuator layout is emulated on the "
        f"HoloOcean {agent_type} body ({native_count} native thrusters) by re-allocating its "
        "wrench within the native clamp. Rigid body, mass and drag are the HoloOcean "
        "agent's; this is an actuation-layout emulation, not a modified physical vehicle."
    )


def compatibility(agent, robot):
    """Check a robot energy configuration against one scenario agent (no exception)."""
    result = {
        "ok": False,
        "agent_name": agent.get("agent_name"),
        "agent_type": agent.get("agent_type"),
        "control_scheme": agent.get("control_scheme", 0),
        "mapping": None,
        "configured_actuators": None,
        "native_actuators": None,
        "backend_index": None,
        "native_clamp_N": None,
        "vehicle_relation": None,
        "errors": _agent_errors(agent),
        "warnings": [],
        "notes": [],
    }
    if result["errors"]:
        return result
    try:
        config, load_warnings = resolve_robot(robot)
    except ConfigurationError as exc:
        result["errors"].append(f"Robot energy configuration is invalid: {exc}")
        return result
    result["warnings"].extend(load_warnings)
    result["errors"].extend(_config_errors(config, agent["agent_type"]))
    if result["errors"]:
        return result
    native = agent_profile(agent["agent_type"])
    geometry = config["actuation"]["geometry"]
    index = match_direct(geometry, native["geometry"])
    mapping = "direct" if index is not None else "wrench_equivalent"
    declared = config["actuation"].get("backend", {}).get("mapping")
    if declared and declared != mapping:
        result["warnings"].append(
            f"The robot declares mapping {declared}; its geometry gives {mapping}, which is used"
        )
    evidence = config.get("evidence") or {}
    result.update(
        ok=True,
        mapping=mapping,
        configured_actuators=len(geometry),
        native_actuators=native["actuator_count"],
        backend_index=index,
        native_clamp_N=native["clamp_N"],
        vehicle_relation=evidence.get("vehicle_relation"),
    )
    result["notes"].append(
        _mapping_note(mapping, len(geometry), native["actuator_count"], agent["agent_type"])
    )
    return result


def _backend(compat, native):
    backend = {
        "mapping": compat["mapping"],
        "native_clamp_N": native["clamp_N"],
        "agent_type": native["agent_type"],
    }
    if compat["mapping"] == "direct":
        backend["backend_index"] = compat["backend_index"]
    else:
        backend["native_geometry"] = copy.deepcopy(native["geometry"])
    return backend


def native_energy_config(robot, agent, ticks_per_sec):
    """Resolved configuration in wrench mode with derating applied; returns (config, compat)."""
    from ..config import load_config

    compat = compatibility(agent, robot)
    if not compat["ok"]:
        raise CompatibilityError("; ".join(compat["errors"]))
    config, _ = resolve_robot(robot)
    native = agent_profile(agent["agent_type"])
    actuation = config["actuation"]
    actuation["action_mode"] = "wrench"
    actuation.setdefault("allocation", {"method": "redistributed"})
    actuation["backend"] = _backend(compat, native)
    dt = 1.0 / ticks_per_sec
    if abs(config["simulation"]["dt_s"] - dt) > 1e-12:
        compat["notes"].append(
            f"simulation.dt_s {config['simulation']['dt_s']:g} s replaced by the scenario "
            f"step {dt:g} s"
        )
    config["simulation"] = {
        "dt_s": dt,
        "expected_agent_type": agent["agent_type"],
        "control_scheme": 0,
        "agent_name": agent["agent_name"],
    }
    config["power_manager"] = {"apply_derating_to_actions": True}
    config["logging"] = {"enabled": False}
    config.pop("telemetry", None)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_config(data=config), compat


def control_contract(config):
    """Explicit HoloOcean control contract for :class:`holoenergy.EnergyAwareEnv`."""
    simulation = config["simulation"]
    backend = config["actuation"]["backend"]
    count = (
        len(backend["native_geometry"])
        if backend["mapping"] == "wrench_equivalent"
        else len(config["actuation"]["geometry"])
    )
    return {
        "agent_type": simulation["expected_agent_type"],
        "agent_name": simulation["agent_name"],
        "control_scheme": 0,
        "action_units": "force_N",
        "thruster_count": count,
        "dt_s": simulation["dt_s"],
    }


def component_states(config):
    """Allowed states per component of a resolved configuration, as the profiles define them."""
    from ..evidence import registry_for
    from ..models.components import ComponentModel

    model = ComponentModel(
        config.get("sensors", {}), config.get("components", []), registry=registry_for(config)
    )
    return {name: sorted(item.state_powers) for name, item in model.components.items()}
