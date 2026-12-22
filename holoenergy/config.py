"""YAML/JSON configuration and reusable packaged/local profiles."""

import copy
import json
import re
import warnings
from functools import lru_cache
from importlib.resources import files
from pathlib import Path

import yaml

from ._validation import ConfigurationError, keys, number


class _ConfigLoader(yaml.SafeLoader):
    """YAML 1.2 boolean spelling: OFF/ON are component labels, not booleans."""


_ConfigLoader.yaml_implicit_resolvers = {
    k: [(tag, pattern) for tag, pattern in values if tag != "tag:yaml.org,2002:bool"]
    for k, values in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_ConfigLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|false|True|False|TRUE|FALSE)$"), list("tTfF")
)


def _merge(base, overlay):
    """``overlay`` merged into an independent copy of ``base`` (neither is modified)."""
    return _overlay(copy.deepcopy(base), overlay)


def _overlay(result, overlay, copy_values=True):
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _overlay(result[key], value, copy_values)
        else:
            result[key] = copy.deepcopy(value) if copy_values else value
    return result


def _read(path):
    try:
        text = path.read_text(encoding="utf-8")
        value = (
            json.loads(text)
            if str(path).endswith(".json")
            else yaml.load(text, Loader=_ConfigLoader)
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise ConfigurationError(f"Cannot load configuration {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ConfigurationError(f"{path} must contain a mapping")
    return value


@lru_cache(maxsize=1)
def _builtin_models():
    return _read(files("holoenergy").joinpath("profiles", "registry.json"))


@lru_cache(maxsize=256)
def _read_packaged(identity):
    """Packaged profiles are read-only package data: parsed once per process."""
    return _read(files("holoenergy").joinpath("profiles", *identity.split("/")))


def _resolve(data, base_dir, stack=()):
    # Every level returns new containers (dicts and lists rebuilt below, scalars immutable),
    # so the input and the cached packaged profiles are never mutated.
    if isinstance(data, list):
        if not any(isinstance(item, (dict, list)) for item in data):
            return list(data)
        return [_resolve(item, base_dir, stack) for item in data]
    if not isinstance(data, dict):
        return data
    data = dict(data)
    if isinstance(data.get("model"), str) and not (
        {"voltage_tables", "force_power_tables", "profile"} & data.keys()
    ):
        profile = _builtin_models().get(data["model"])
        if profile is not None:
            data["profile"] = "package:" + profile
    if "profile" in data:
        name = data.pop("profile")
        if not isinstance(name, str):
            raise ConfigurationError("profile must be a path string")
        if name.startswith("package:"):
            relative = name.removeprefix("package:")
            if Path(relative).is_absolute() or ".." in Path(relative).parts or "\\" in relative:
                raise ConfigurationError("Invalid packaged profile path")
            path = files("holoenergy").joinpath("profiles", *relative.split("/"))
            next_base = base_dir
        else:
            path = (base_dir / name).resolve()
            next_base = path.parent
        identity = str(path)
        if identity in stack:
            raise ConfigurationError(f"Cyclic profile inclusion: {identity}")
        source = _read_packaged(relative) if name.startswith("package:") else _read(path)
        inherited = _resolve(source, next_base, (*stack, identity))
        # ``inherited`` is new; the merged values are rebuilt by the comprehension below.
        data = _overlay(inherited, data, copy_values=False)
    return {k: _resolve(v, base_dir, stack) for k, v in data.items()}


def _placeholders(data, prefix=""):
    result = []
    if isinstance(data, dict):
        metadata = data.get("metadata", {})
        if isinstance(metadata, dict):
            result.extend(f"{prefix}{p}" for p in metadata.get("placeholders", []))
        for key, value in data.items():
            if key != "metadata":
                result.extend(_placeholders(value, f"{prefix}{key}."))
    elif isinstance(data, list):
        for index, item in enumerate(data):
            result.extend(_placeholders(item, f"{prefix}{index}."))
    return result


def _normalize_generic(config):
    """Resolve the public vehicle schema to the existing numerical model inputs."""
    telemetry = config.get("telemetry", {})
    keys(telemetry, {"enabled", "port", "publish_hz"}, "telemetry")
    if "enabled" in telemetry and not isinstance(telemetry["enabled"], bool):
        raise ConfigurationError("telemetry.enabled must be a boolean")
    if "actuators" in config:
        if "propulsion" in config:
            raise ConfigurationError("Supply actuators or legacy propulsion, not both")
        raw = config.pop("actuators")
        if not isinstance(raw, list) or not raw:
            raise ConfigurationError("actuators must be a nonempty list")
        models, identities, units, geometry, backend_index = [], [], set(), [], []
        for item in raw:
            if not isinstance(item, dict):
                raise ConfigurationError("Each actuator must be a model/profile mapping")
            count = item.pop("count", 1)
            if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
                raise ConfigurationError("actuator.count must be a positive integer")
            identity = item.pop("id", None)
            unit = item.pop("action_units", "force_N")
            units.add(unit)
            # Mounting geometry is per physical actuator: one id, one position, one direction.
            mount = {
                k: item.pop(k) for k in ("position_m", "direction", "direction_deg") if k in item
            }
            index = item.pop("backend_index", None)
            item.pop("role", None)
            if (mount or index is not None) and (count != 1 or not identity):
                raise ConfigurationError(
                    "Actuator geometry/backend_index require count 1 and an id"
                )
            for i in range(count):
                identities.append(
                    f"{identity}_{i + 1}"
                    if identity and count > 1
                    else identity or f"T{len(identities) + 1}"
                )
                models.append(copy.deepcopy(item))
                geometry.append({"id": identities[-1], **mount} if mount else None)
                backend_index.append(index)
        if any(g is not None for g in geometry):
            if any(g is None for g in geometry):
                raise ConfigurationError("Either every actuator declares geometry or none does")
            actuation = config.setdefault("actuation", {})
            if "geometry" in actuation:
                raise ConfigurationError("Declare geometry on actuators or in actuation, not both")
            actuation["geometry"] = geometry
        if any(i is not None for i in backend_index):
            if any(i is None for i in backend_index):
                raise ConfigurationError(
                    "Either every actuator declares backend_index or none does"
                )
            backend = config.setdefault("actuation", {}).setdefault("backend", {})
            backend["backend_index"] = backend_index
        if len(units) != 1:
            raise ConfigurationError("Direct action vectors require common actuator action_units")
        config["propulsion"] = {
            "thruster_count": len(models),
            "action_units": units.pop(),
            "actuator_ids": identities,
        }
        if all(model == models[0] for model in models):
            config["propulsion"]["thruster"] = models[0]
        else:
            config["propulsion"]["thrusters"] = models
        config.setdefault("hotel_load", {"constant_W": 0})
    if "payload" in config:
        vehicle = config.setdefault("vehicle", {})
        if "payload" in vehicle:
            raise ConfigurationError("Specify physical payload in one location")
        vehicle["payload"] = config.pop("payload")
    environment = config.setdefault("environment", {})
    keys(
        environment,
        {"water_temperature_C", "water_density_kg_m3", "current_velocity_m_s", "current_mode"},
        "environment",
    )
    thermal = config.setdefault("thermal", {})
    if "water_temperature_C" in environment:
        water = number(environment["water_temperature_C"], "water_temperature_C", minimum=-273.14)
        if "water_temperature_C" in thermal and thermal["water_temperature_C"] != water:
            raise ConfigurationError("Conflicting thermal/environment water_temperature_C")
        thermal["water_temperature_C"] = water
    elif "water_temperature_C" in thermal:
        environment["water_temperature_C"] = thermal["water_temperature_C"]
    if "components" in config:
        config.setdefault("hotel_load", {"constant_W": 0})
    if config.get("battery", {}).get("model") == "energy_bucket":
        thermal.setdefault("initial_temperature_C", thermal.get("water_temperature_C"))


EVIDENCE_KEYS = {
    "propulsion",
    "actuators",
    "battery_losses",
    "converters",
    "hotel_constant",
    "geometry",
    "vehicle_relation",
    "double_counting",
    "sources",
    "records",
    "dynamics",
}


def load_config(path=None, *, data=None):
    """Return a resolved independent mapping, validating top-level fields.

    Physical model constructors validate their own sections. Packaged profiles
    work after wheel installation; relative profiles resolve against the file.
    """
    if (path is None) == (data is None):
        raise ConfigurationError("Supply exactly one of config_path or config")
    base = Path(path).resolve().parent if path is not None else Path.cwd()
    raw = _read(Path(path)) if path is not None else data
    config = _resolve(raw, base)
    keys(
        config,
        {
            "schema_version",
            "battery",
            "thermal",
            "propulsion",
            "sensors",
            "hotel_load",
            "converters",
            "rails",
            "logging",
            "simulation",
            "power_manager",
            "allow_placeholders",
            "fidelity_level",
            "provenance",
            "vehicle",
            "actuators",
            "components",
            "environment",
            "payload",
            "telemetry",
            "actuation",
            "communications",
            "evidence",
        },
        "configuration",
    )
    config.setdefault("schema_version", 1)
    if config.get("schema_version") != 1:
        raise ConfigurationError("schema_version must be 1")
    evidence = config.get("evidence")
    if evidence is not None:
        if not isinstance(evidence, dict):
            raise ConfigurationError("evidence must be a mapping")
        # A mistyped link would otherwise be silently graded D.
        keys(evidence, EVIDENCE_KEYS, "evidence")
    _normalize_generic(config)
    for section in ("battery", "thermal", "propulsion"):
        if section not in config:
            raise ConfigurationError(f"Missing {section} section")
    level = FIDELITY_BY_MODEL.get(config["battery"].get("model"))
    if level is None:
        raise ConfigurationError(
            "Supported fidelity levels are L0 (energy_bucket), L1 (rint) and L2 (thevenin)"
        )
    if config.get("fidelity_level", level) != level:
        raise ConfigurationError("fidelity_level must match battery.model")
    config["fidelity_level"] = level
    simulation = config.setdefault("simulation", {})
    keys(simulation, {"dt_s", "agent_name", "expected_agent_type", "control_scheme"}, "simulation")
    simulation["dt_s"] = number(simulation.get("dt_s"), "simulation.dt_s", positive=True)
    for flag in ("allow_placeholders",):
        if flag in config and not isinstance(config[flag], bool):
            raise ConfigurationError(f"{flag} must be a boolean")
    uncalibrated = sorted(set(_placeholders(config)))
    if uncalibrated and not config.get("allow_placeholders", False):
        raise ConfigurationError(
            "Uncalibrated placeholders require allow_placeholders: true: " + ", ".join(uncalibrated)
        )
    if uncalibrated:
        warnings.warn(
            "Uncalibrated demo parameters: " + ", ".join(uncalibrated), UserWarning, stacklevel=2
        )
    return config


def model_warnings(config):
    result = ["placeholder: " + key for key in sorted(set(_placeholders(config)))]
    metadata = config.get("battery", {}).get("metadata", {})
    if (config.get("thermal") or {}).get("model") == "isothermal":
        result.append(
            "thermal.model isothermal: battery temperature and thermal limits not modelled"
        )
    if config.get("fidelity_level") == "L0":
        result.append("L0 temperature is a fixed reference, not a thermal prediction")
        battery = config.get("battery", {})
        if (
            "max_power_W" in battery
            and battery["max_power_W"] is None
            and "max_current_A" not in battery
        ):
            result.append(
                "incomplete configuration: battery power/current limit is unpublished "
                "(max_power_W: null); no battery limit is enforced"
            )
    elif not metadata.get("temperature_characterized", False):
        result.append("Battery temperature tables are not characterized for this pack")
    if config.get("fidelity_level") == "L2" and not (metadata.get("evidence") or {}).get(
        "rc_branches"
    ):
        result.append(
            "L2 RC branches have no evidence record: the polarisation share of the battery "
            "loss is not covered by the battery-loss grade"
        )
    return result


FIDELITY_BY_MODEL = {"energy_bucket": "L0", "rint": "L1", "thevenin": "L2"}


def with_fidelity(config, level, *, capacity_Wh=None):
    """Select a lower-fidelity baseline without inventing parameters; retain all other inputs.

    L0 replaces an L1/L2 pack by an ideal bucket; L1 drops the RC branches of an L2 pack and
    keeps its OCV table and series resistance R0. A higher level is never synthesised.
    """
    result = copy.deepcopy(config)
    battery = result["battery"]
    if level == "L1" and battery["model"] == "thevenin":
        metadata = copy.deepcopy(battery.get("metadata") or {})
        metadata["fidelity_baseline"] = (
            "L2 pack without its RC branches; internal_resistance_ohm is the L2 series "
            "resistance R0, not an L1 (effective DC) calibration"
        )
        result["battery"] = {
            **{k: v for k, v in battery.items() if k not in ("rc_branches", "metadata")},
            "model": "rint",
            "metadata": metadata,
        }
    elif level == "L0" and battery["model"] in ("rint", "thevenin"):
        capacity = (
            number(capacity_Wh, "capacity_Wh", positive=True)
            if capacity_Wh is not None
            else battery["capacity_Ah"] * battery["nominal_voltage_V"]
        )
        result["battery"] = {
            "model": "energy_bucket",
            "capacity_Wh": capacity,
            **{
                k: battery[k]
                for k in (
                    "nominal_voltage_V",
                    "initial_soc",
                    "max_current_A",
                    "max_power_W",
                    "low_soc_threshold",
                )
                if k in battery
            },
            "metadata": {
                "value_kind": "ideal_baseline",
                "capacity_derivation": "user supplied Wh"
                if capacity_Wh is not None
                else "nominal capacity_Ah * nominal_voltage_V; not measured usable energy",
                "source_battery_profile": battery,
                "calibration_status": "uncalibrated",
                "placeholders": ["capacity_Wh"],
            },
        }
        result["allow_placeholders"] = True
    elif level not in ("L0", "L1", "L2") or FIDELITY_BY_MODEL.get(battery["model"]) != level:
        raise ConfigurationError(
            f"{level} requires an explicit {level} battery profile; "
            "higher levels are never synthesised"
        )
    result["fidelity_level"] = level
    return result
