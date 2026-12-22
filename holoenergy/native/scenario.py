"""HoloOcean scenario documents: load, summarise, build, override, prepare, check.

No HoloOcean import. Every function returns a new mapping; unknown scenario fields are kept
verbatim (``apply_overrides`` and ``prepare_for_energy`` touch only the keys they name).

Sensor policy while other GPU workloads share the machine: sonar sensors are never added and
are stripped from imported scenarios; cameras are stripped unless explicitly allowed. The
controller needs ``PoseSensor``, ``VelocitySensor`` and ``DynamicsSensor`` (UseCOM, UseRPY),
which are added to the controlled agent when missing.
"""

from __future__ import annotations

import copy
import json
import math
from collections.abc import Mapping

SONAR_TYPES = frozenset({"ImagingSonar", "ProfilingSonar", "SidescanSonar", "SinglebeamSonar"})
CAMERA_TYPES = frozenset(
    {"RGBCamera", "DepthCamera", "ViewportCapture", "CameraSensor", "SemanticSegmentationCamera"}
)
CONTROL_SENSORS = (
    {"sensor_type": "PoseSensor"},
    {"sensor_type": "VelocitySensor"},
    {"sensor_type": "DynamicsSensor", "configuration": {"UseCOM": True, "UseRPY": True}},
)
BUILD_AGENTS = {"BlueROV2": "rov0", "HoveringAUV": "auv0"}
DEFAULT_TICKS_PER_SEC = 100
OVERRIDE_KEYS = frozenset({"location", "rotation", "ticks_per_sec"})


class ScenarioError(ValueError):
    """The scenario document is invalid or unusable for a HoloEnergy native run."""


def _vector3(value, name):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ScenarioError(f"{name} must be three numbers")
    out = []
    for v in value:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise ScenarioError(f"{name} must be three finite numbers")
        out.append(float(v))
    return out


def _ticks(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 1000:
        raise ScenarioError("ticks_per_sec must be an integer in [1, 1000]")
    return value


def _parse(source):
    if isinstance(source, (str, bytes)):
        try:
            return json.loads(source)
        except ValueError as exc:
            raise ScenarioError(f"Scenario is not valid JSON: {exc}") from exc
    if isinstance(source, Mapping):
        return copy.deepcopy(dict(source))
    raise ScenarioError("Scenario must be JSON text or a mapping")


def _check_agents(agents):
    if not isinstance(agents, list) or not agents:
        raise ScenarioError("Scenario needs a nonempty agents list")
    names = []
    for i, agent in enumerate(agents):
        if not isinstance(agent, dict):
            raise ScenarioError(f"agents[{i}] must be an object")
        for key in ("agent_name", "agent_type"):
            if not isinstance(agent.get(key), str) or not agent[key]:
                raise ScenarioError(f"agents[{i}] needs {key}")
        if not isinstance(agent.get("sensors", []), list):
            raise ScenarioError(f"agents[{i}].sensors must be a list")
        names.append(agent["agent_name"])
    if len(set(names)) != len(names):
        raise ScenarioError("Agent names must be unique")
    return names


def load_scenario(source):
    """Parse a scenario from JSON text or a mapping and validate its structure."""
    data = _parse(source)
    if not isinstance(data, dict):
        raise ScenarioError("Scenario must be a JSON object")
    if not isinstance(data.get("world"), str) or not data["world"]:
        raise ScenarioError("Scenario needs a world name")
    names = _check_agents(data.get("agents"))
    if "main_agent" in data and data["main_agent"] not in names:
        raise ScenarioError(f"main_agent {data['main_agent']!r} is not one of {names}")
    if "ticks_per_sec" in data:
        _ticks(data["ticks_per_sec"])
    return data


def list_agents(scenario):
    return [a["agent_name"] for a in load_scenario(scenario)["agents"]]


def _agent(scenario, agent_name):
    for agent in scenario["agents"]:
        if agent["agent_name"] == agent_name:
            return agent
    names = [a["agent_name"] for a in scenario["agents"]]
    raise ScenarioError(f"Agent {agent_name!r} not in scenario (agents: {names})")


def sensor_key(sensor):
    """State key HoloOcean uses for a sensor: its sensor_name, else its type."""
    return sensor.get("sensor_name") or sensor["sensor_type"]


def scenario_summary(scenario):
    data = load_scenario(scenario)
    agents = [
        {
            "name": a["agent_name"],
            "type": a["agent_type"],
            "location": a.get("location", [0.0, 0.0, 0.0]),
            "rotation": a.get("rotation", [0.0, 0.0, 0.0]),
            "control_scheme": a.get("control_scheme", 0),
            "sensors": [s.get("sensor_type") for s in a.get("sensors", [])],
        }
        for a in data["agents"]
    ]
    warnings = []
    for a in agents:
        sonar = sorted(set(a["sensors"]) & SONAR_TYPES)
        if sonar:
            warnings.append(f"{a['name']}: sonar sensors {sonar} will be removed (shared GPU)")
        cameras = sorted(set(a["sensors"]) & CAMERA_TYPES)
        if cameras:
            warnings.append(f"{a['name']}: cameras {cameras} are removed unless allowed")
    if len(agents) != 1:
        warnings.append("HoloEnergy couples energy to exactly one agent")
    return {
        "name": data.get("name"),
        "world": data["world"],
        "main_agent": data.get("main_agent", agents[0]["name"]),
        "ticks_per_sec": data.get("ticks_per_sec"),
        "agents": agents,
        "warnings": warnings,
    }


def _extra_sensors(sensors):
    extra = [copy.deepcopy(s) for s in (sensors or [])]
    for s in extra:
        if not isinstance(s, dict) or not isinstance(s.get("sensor_type"), str):
            raise ScenarioError("sensors must be objects with a sensor_type")
        if s["sensor_type"] in SONAR_TYPES:
            raise ScenarioError(f"{s['sensor_type']} refused: no sonar while the GPU is shared")
        if s["sensor_type"] in {c["sensor_type"] for c in CONTROL_SENSORS}:
            raise ScenarioError(f"{s['sensor_type']} is already part of the control sensors")
    return extra


def build_scenario(
    world,
    agent_type="BlueROV2",
    location=(0.0, 0.0, -5.0),
    rotation=(0.0, 0.0, 0.0),
    ticks_per_sec=DEFAULT_TICKS_PER_SEC,
    sensors=None,
    *,
    agent_name=None,
    name=None,
    worlds=None,
):
    """A single-agent scenario for a supported agent type (control scheme 0, thrusters)."""
    if agent_type not in BUILD_AGENTS:
        raise ScenarioError(
            f"Agent type {agent_type!r} is not supported for energy-coupled runs; supported: "
            f"{sorted(BUILD_AGENTS)} (TorpedoAUV fins have no wrench allocation or electrical "
            "model in HoloEnergy)"
        )
    if not isinstance(world, str) or not world:
        raise ScenarioError("world must be a nonempty string")
    if worlds is not None and world not in worlds:
        raise ScenarioError(f"World {world!r} is not installed (installed: {sorted(worlds)})")
    agent = {
        "agent_name": agent_name or BUILD_AGENTS[agent_type],
        "agent_type": agent_type,
        "control_scheme": 0,
        "location": _vector3(location, "location"),
        "rotation": _vector3(rotation, "rotation"),
        "sensors": [copy.deepcopy(s) for s in CONTROL_SENSORS] + _extra_sensors(sensors),
    }
    return load_scenario(
        {
            "name": name or f"HoloEnergy-{world}-{agent_type}",
            "package_name": "Ocean",
            "world": world,
            "main_agent": agent["agent_name"],
            "ticks_per_sec": _ticks(ticks_per_sec),
            "frames_per_sec": False,
            "agents": [agent],
        }
    )


def apply_overrides(scenario, agent_name, overrides):
    """New scenario with start pose / tick rate overridden; all other fields untouched."""
    data = load_scenario(scenario)
    overrides = dict(overrides or {})
    unknown = set(overrides) - OVERRIDE_KEYS
    if unknown:
        raise ScenarioError(f"Unknown overrides {sorted(unknown)}; allowed {sorted(OVERRIDE_KEYS)}")
    agent = _agent(data, agent_name)
    for key in ("location", "rotation"):
        if overrides.get(key) is not None:
            agent[key] = _vector3(overrides[key], key)
    if overrides.get("ticks_per_sec") is not None:
        data["ticks_per_sec"] = _ticks(overrides["ticks_per_sec"])
    return data


def _strip(sensors, allow_cameras):
    kept, removed = [], []
    for sensor in sensors:
        kind = sensor.get("sensor_type")
        if kind in SONAR_TYPES or (kind in CAMERA_TYPES and not allow_cameras):
            removed.append(kind)
        else:
            kept.append(sensor)
    return kept, removed


def _ensure_control_sensors(agent, notes):
    sensors = agent.setdefault("sensors", [])
    for required in CONTROL_SENSORS:
        kind = required["sensor_type"]
        found = [s for s in sensors if s.get("sensor_type") == kind]
        if not found:
            sensors.append(copy.deepcopy(required))
            notes.append(f"added {kind} to {agent['agent_name']} (needed by the controller)")
            continue
        if "Hz" in found[0]:
            # A control sensor must update every tick; a lower rate leaves it out of the state.
            notes.append(f"removed {kind}.Hz={found[0].pop('Hz')!r} (controller needs every tick)")
        for key, value in required.get("configuration", {}).items():
            config = found[0].setdefault("configuration", {})
            if config.get(key) is not value:
                config[key] = value
                notes.append(f"set {kind}.{key}={value} (controller reads the COM/RPY layout)")


def prepare_for_energy(scenario, agent_name=None, *, allow_cameras=False):
    """Scenario as the runner launches it, the notes on every change, and sensor state keys.

    Returns ``(scenario, notes, sensor_keys)``; ``sensor_keys`` maps the control sensor types
    to their state keys on the controlled agent.
    """
    if not isinstance(allow_cameras, bool):
        raise ScenarioError("allow_cameras must be true or false")
    data = load_scenario(scenario)
    agent_name = agent_name or data.get("main_agent") or data["agents"][0]["agent_name"]
    agent = _agent(data, agent_name)
    if len(data["agents"]) != 1:
        raise ScenarioError(
            f"HoloEnergy couples energy to one controlled agent; this scenario has "
            f"{len(data['agents'])} agents. Remove the others or use a single-agent scenario."
        )
    notes = []
    kept, removed = _strip(agent.get("sensors", []), allow_cameras)
    for kind in removed:
        why = (
            "no sonar while the GPU is shared" if kind in SONAR_TYPES else "cameras off by default"
        )
        notes.append(f"removed {kind} from {agent_name} ({why})")
    agent["sensors"] = kept
    _ensure_control_sensors(agent, notes)
    data["main_agent"] = agent_name
    if "ticks_per_sec" not in data:
        data["ticks_per_sec"] = DEFAULT_TICKS_PER_SEC
        notes.append(f"ticks_per_sec set to {DEFAULT_TICKS_PER_SEC} (verified physics rate)")
    elif data["ticks_per_sec"] != DEFAULT_TICKS_PER_SEC:
        notes.append(
            f"ticks_per_sec={data['ticks_per_sec']}: only 100 Hz is verified for quantitative runs"
        )
    keys = {}
    for kind in ("PoseSensor", "VelocitySensor", "DynamicsSensor"):
        sensor = next(s for s in agent["sensors"] if s.get("sensor_type") == kind)
        keys[kind] = sensor_key(sensor)
    return data, notes, keys


def has_sonar(scenario):
    return any(
        s.get("sensor_type") in SONAR_TYPES
        for a in load_scenario(scenario)["agents"]
        for s in a.get("sensors", [])
    )


def installed_worlds(binary=None):
    """Worlds of the HoloOcean package (default: the HoloEnergy patched package)."""
    from .backend import package_worlds

    return [
        {
            "name": w["name"],
            "underwater": "env_min" in w,
            "env_min": w.get("env_min"),
            "env_max": w.get("env_max"),
            "pre_start_steps": w.get("pre_start_steps"),
        }
        for w in package_worlds(binary)
    ]


def check_compatibility(scenario, agent_name, robot_config):
    """Robot energy configuration against the scenario agent (see ``coupling.compatibility``)."""
    from .coupling import compatibility

    data = load_scenario(scenario)
    return compatibility(_agent(data, agent_name), robot_config)
