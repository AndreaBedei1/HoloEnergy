"""HoloOcean scenario: create one for the robot or import a scenario JSON.

The scenario logic belongs to ``holoenergy.native.scenario`` (native workstream). This module
is the seam: it calls that module when it is installed and otherwise uses a minimal local
reader (JSON only: list agents, summarise, apply start-pose/frequency overrides while keeping
every other field). It never adds a sensor, and sonar sensors are reported as "not used in
this phase".
"""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path

from .errors import error, require_number, require_text
from .profiles_io import holoocean_agents

DEFAULT_TICKS = 100
SONAR_WORDS = ("Sonar",)
CAMERA_TYPES = ("RGBCamera", "DepthCamera", "ViewportCapture")
PACKAGE_ENV = "HOLOENERGY_HOLOOCEAN_PACKAGE"


def native_scenario():
    """The native scenario module, or ``None`` while it is not installed."""
    try:
        from ...native import scenario  # type: ignore[attr-defined]
    except ImportError:
        return None
    return scenario


def installed_worlds(package_dir=None):
    """World names of the HoloOcean package (native module, else the package's config.json)."""
    module = native_scenario()
    if module is not None and hasattr(module, "installed_worlds"):
        try:
            found = list(module.installed_worlds(None))
            names = [
                w["name"] if isinstance(w, dict) else str(w)
                for w in found
                if not isinstance(w, dict) or w.get("underwater", True)
            ]
            return {"worlds": _ordered(names), "source": "native"}
        except Exception:  # noqa: BLE001 - fall back to the package config below
            pass
    path = package_dir or os.environ.get(PACKAGE_ENV)
    if not path:
        return {"worlds": [], "source": None, "error": "HoloOcean package not configured"}
    config = Path(path)
    config = (
        config / "config.json" if config.is_dir() and (config / "config.json").is_file() else config
    )
    if config.is_dir():
        found = sorted(config.glob("*/config.json"))
        config = found[0] if found else config / "config.json"
    try:
        data = json.loads(config.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"worlds": [], "source": None, "error": "HoloOcean package config not readable"}
    worlds = [
        w.get("name")
        for w in data.get("worlds", [])
        if isinstance(w, dict) and w.get("name") and "env_min" in w  # underwater worlds
    ]
    return {"worlds": _ordered(worlds), "source": "package config"}


def _ordered(names):
    """SimpleUnderwater (light) first: the default; then the others."""
    return sorted(names, key=lambda n: (n != "SimpleUnderwater", n))


def agent_types():
    return sorted(holoocean_agents())


def _vector(value, label, length=3, limit=1e5):
    if not isinstance(value, (list, tuple)) or len(value) != length:
        raise error(422, f"{label} needs {length} numbers.", None, repr(value)[:80])
    return [require_number(v, label, minimum=-limit, maximum=limit) for v in value]


def created_scenario(fields):
    world = require_text(fields.get("world"), "World", max_length=80)
    agent_type = require_text(fields.get("agent_type"), "Vehicle agent type", max_length=60)
    if agent_types() and agent_type not in agent_types():
        raise error(
            422, f"Unknown HoloOcean agent type {agent_type!r}.", "Choose one from the list."
        )
    module = native_scenario()
    agent_name = getattr(module, "BUILD_AGENTS", {}).get(agent_type, "auv0")
    if module is not None and hasattr(module, "build_scenario"):
        try:
            module.build_scenario(world, agent_type)
        except ValueError as exc:
            raise error(
                422, str(exc)[:300], "Choose a supported agent type.", "build_scenario"
            ) from exc
    return {
        "mode": "create",
        "world": world,
        "agent_type": agent_type,
        "agent_name": agent_name,
        "location": _vector(fields.get("location", [0, 0, -2]), "Start position (m)"),
        "rotation": _vector(
            fields.get("rotation", [0, 0, 0]), "Start orientation (deg)", limit=360
        ),
        "ticks_per_sec": DEFAULT_TICKS,
        "document": None,
    }


def _agents(document):
    agents = document.get("agents")
    if not isinstance(agents, list) or not agents:
        raise error(
            422,
            "The scenario has no agents.",
            "Choose a HoloOcean scenario JSON with an 'agents' list.",
        )
    return [a for a in agents if isinstance(a, dict)]


def _sensor_rows(agent):
    rows = []
    for sensor in agent.get("sensors") or []:
        kind = str((sensor or {}).get("sensor_type", "?"))
        sonar = any(word in kind for word in SONAR_WORDS)
        camera = kind in CAMERA_TYPES
        note = (
            "not used in this phase"
            if sonar
            else "removed for this run (shared GPU)"
            if camera
            else None
        )
        rows.append({"type": kind, "used": note is None, "note": note})
    return rows


def import_scenario(text, agent_name=None):
    """Parse a HoloOcean scenario JSON and select one agent (the main agent by default)."""
    from .yaml_io import load_text

    if not isinstance(text, str) or not text.strip().startswith("{"):
        raise error(
            422, "A HoloOcean scenario is a JSON object.", "Choose the scenario's .json file."
        )
    module = native_scenario()
    try:
        document = (
            module.load_scenario(text)
            if module is not None and hasattr(module, "load_scenario")
            else load_text(text)
        )
    except ValueError as exc:
        raise error(
            422,
            "The scenario file is not a valid HoloOcean scenario.",
            str(exc)[:300],
            "load_scenario",
        ) from exc
    agents = _agents(document)
    names = [a.get("agent_name") for a in agents]
    chosen = agent_name or document.get("main_agent") or names[0]
    if chosen not in names:
        raise error(
            422, f"The scenario has no agent called {chosen!r}.", "Choose one of its agents."
        )
    agent = agents[names.index(chosen)]
    return {
        "mode": "import",
        "world": document.get("world"),
        "agent_type": agent.get("agent_type"),
        "agent_name": chosen,
        "agents": [{"name": a.get("agent_name"), "type": a.get("agent_type")} for a in agents],
        "location": list(agent.get("location") or [0, 0, 0]),
        "rotation": list(agent.get("rotation") or [0, 0, 0]),
        "ticks_per_sec": document.get("ticks_per_sec"),
        "sensors": _sensor_rows(agent),
        "document": document,
    }


def clean_scenario(value):
    if not value:
        return None
    if not isinstance(value, dict):
        raise error(422, "The scenario must be a group of settings.")
    if value.get("mode") == "import":
        document = value.get("document")
        if not isinstance(document, dict):
            raise error(422, "The imported scenario is missing.", "Import the scenario JSON again.")
        out = import_scenario(json.dumps(document), value.get("agent_name"))
        out["location"] = _vector(value.get("location", out["location"]), "Start position (m)")
        out["rotation"] = _vector(
            value.get("rotation", out["rotation"]), "Start orientation (deg)", limit=360
        )
        if value.get("ticks_per_sec") is not None:
            out["ticks_per_sec"] = int(
                require_number(value["ticks_per_sec"], "Frequency (Hz)", minimum=1, maximum=1000)
            )
        return out
    return created_scenario(value)


def export_scenario(scenario):
    """Scenario JSON for HoloOcean: an import keeps every unknown field; never adds sensors."""
    if not scenario:
        raise error(409, "The mission has no scenario yet.", "Create or import one first.")
    overrides = {
        k: scenario[k]
        for k in ("location", "rotation", "ticks_per_sec")
        if scenario.get(k) is not None
    }
    module = native_scenario()
    if scenario["mode"] == "import":
        if module is not None and hasattr(module, "apply_overrides"):
            return module.apply_overrides(scenario["document"], scenario["agent_name"], overrides)
        document = copy.deepcopy(scenario["document"])
        if "ticks_per_sec" in overrides:
            document["ticks_per_sec"] = overrides["ticks_per_sec"]
        for agent in document.get("agents", []):
            if isinstance(agent, dict) and agent.get("agent_name") == scenario["agent_name"]:
                agent.update({k: overrides[k] for k in ("location", "rotation") if k in overrides})
        return document
    if module is not None and hasattr(module, "build_scenario"):
        return module.build_scenario(
            scenario["world"],
            scenario["agent_type"],
            scenario["location"],
            scenario["rotation"],
            scenario["ticks_per_sec"],
            [],
        )
    return {
        "name": "HoloEnergy",
        "world": scenario["world"],
        "main_agent": scenario["agent_name"],
        "ticks_per_sec": scenario["ticks_per_sec"],
        "agents": [
            {
                "agent_name": scenario["agent_name"],
                "agent_type": scenario["agent_type"],
                "sensors": [],
                "control_scheme": 0,
                "location": scenario["location"],
                "rotation": scenario["rotation"],
            }
        ],
    }


_MAPPING_WORDS = {
    "wrench_equivalent": "emulated layout (net force and moment)",
    "direct": "the vehicle's own thrusters",
}


def _plain_native(message):
    """Native runner notes without internal mapping identifiers."""
    text = str(message)
    for word, plain_word in _MAPPING_WORDS.items():
        text = re.sub(rf"\b{word}\b", plain_word, text)
    return text.replace("declares mapping", "names the coupling")


def compatibility(scenario, robot_view, document=None):
    """Plain statements on scenario/robot fit; the native checks decide when installed."""
    if not scenario:
        return [
            {
                "severity": "error",
                "message": "No HoloOcean scenario yet: create one or import a scenario JSON.",
            }
        ]
    notes = []
    agent = (robot_view.get("dynamics") or {}).get("agent")
    if not agent:
        notes.append(
            {
                "severity": "error",
                "stage": "robot",
                "message": "The robot has no HoloOcean vehicle, so nothing can move in "
                "HoloOcean. On the Robot page choose 'Emulate on HoloOcean BlueROV2' or a "
                "predefined BlueROV2.",
            }
        )
    elif scenario.get("agent_type") and scenario["agent_type"] != agent:
        notes.append(
            {
                "severity": "error",
                "message": f"The scenario's agent is {scenario['agent_type']}; the robot is "
                f"simulated on {agent}.",
            }
        )
    module = native_scenario()
    if module is not None and hasattr(module, "check_compatibility") and document is not None:
        try:
            exported = export_scenario(scenario)
            if len(exported.get("agents") or []) != 1:
                notes.append(
                    {
                        "severity": "error",
                        "message": "Multi-agent scenarios are refused for now: HoloEnergy couples "
                        "energy to exactly one agent.",
                    }
                )
            result = module.check_compatibility(exported, scenario.get("agent_name"), document)
        except Exception as exc:  # noqa: BLE001 - shown as a refusal, not hidden
            result = {"errors": [str(exc) or type(exc).__name__], "warnings": [], "notes": []}
        if not agent:
            # Energy-only robot: the native coupling notes would contradict the error above.
            result = {**result, "warnings": [], "mapping": None}
        else:
            notes += [{"severity": "error", "message": m} for m in result.get("errors", [])]
        if result.get("mapping") == "direct":
            notes.append(
                {
                    "severity": "info",
                    "message": "The robot's thrusters are the HoloOcean "
                    f"{scenario.get('agent_type')}'s own thrusters.",
                }
            )
        notes += [
            {"severity": "info", "message": _plain_native(m)}
            for m in result.get("warnings", [])
            if not str(m).startswith("Uncalibrated demo parameters")  # listed under limits
        ]
        if result.get("mapping") == "wrench_equivalent":
            notes.append(
                {
                    "severity": "info",
                    "message": "Emulated layout: HoloOcean moves its "
                    f"{scenario.get('agent_type')} with the net force and moment of your "
                    "thrusters; it is not a modified physical vehicle.",
                }
            )
    for sensor in scenario.get("sensors") or []:
        if sensor.get("note"):
            notes.append({"severity": "info", "message": f"{sensor['type']}: {sensor['note']}."})
    return notes
