"""Read-only access to packaged profiles for the robot editor (no values are added here).

``raw_profile`` follows a vehicle's ``profile:`` chain and merges the top-level sections the way
:func:`holoenergy.config.load_config` does, but keeps nested references (battery, actuator and
component profiles) as references, so an edited robot stays a compact YAML document that
``load_config(data=...)`` reads.
"""

from __future__ import annotations

import copy
import json
from functools import lru_cache
from importlib.resources import files

from ...config import _merge, _read
from .errors import error


def _profiles():
    return files("holoenergy").joinpath("profiles")


def package_path(ref):
    if not isinstance(ref, str) or not ref.startswith("package:"):
        raise error(422, "Only packaged profiles can be opened here.", None, repr(ref))
    relative = ref.removeprefix("package:")
    if ".." in relative.split("/") or "\\" in relative or relative.startswith("/"):
        raise error(422, "Invalid packaged profile path.", None, repr(ref))
    return _profiles().joinpath(*relative.split("/"))


def raw_profile(ref, _stack=()):
    """Top-level merge of a vehicle profile chain with nested references kept."""
    if ref in _stack:
        raise error(422, "The vehicle profile includes itself.", None, ref)
    data = copy.deepcopy(_read(package_path(ref)))
    parent = data.pop("profile", None)
    if parent is None:
        return data
    return _merge(raw_profile(parent, (*_stack, ref)), data)


def key_of(ref, folder):
    """Catalogue key (``bluerobotics-t200``) of a ``package:<folder>/<file>.yaml`` reference."""
    prefix = f"package:{folder}/"
    if isinstance(ref, str) and ref.startswith(prefix) and ref.endswith(".yaml"):
        return ref.removeprefix(prefix).removesuffix(".yaml").replace("_", "-")
    return None


@lru_cache(maxsize=1)
def holoocean_agents():
    """Actuator layouts of HoloOcean 2.3.0 agents (simulator sources, packaged JSON)."""
    text = _profiles().joinpath("holoocean", "agents_2.3.0.json").read_text(encoding="utf-8")
    return json.loads(text).get("agents", {})


def native_layout(agent):
    """``(geometry, clamp_N)`` of a HoloOcean agent with a thruster layout, else ``None``."""
    info = holoocean_agents().get(agent)
    if not info or len(info.get("actuators") or []) < 6:
        return None
    items = sorted(info["actuators"], key=lambda a: a.get("backend_index", 0))
    ids = _native_ids(agent, items)
    geometry = [
        {"id": ids[i], "position_m": list(a["position_m"]), "direction": list(a["direction"])}
        for i, a in enumerate(items)
    ]
    return geometry, info.get("per_thruster_clamp_N")


def _native_ids(agent, items):
    roles = [a.get("role", "") for a in items]
    if agent == "BlueROV2" and roles.count("vertical") == 4:
        v = h = 0
        ids = []
        for role in roles:
            if role == "vertical":
                v += 1
                ids.append(f"V{v}")
            else:
                h += 1
                ids.append(f"H{h}")
        return ids
    return [f"T{i + 1}" for i in range(len(items))]


def thruster_agents():
    return sorted(a for a in holoocean_agents() if native_layout(a) is not None)


@lru_cache(maxsize=1)
def hardware_index():
    import yaml

    return yaml.safe_load(_profiles().joinpath("hardware_index.yaml").read_text(encoding="utf-8"))


_CARDS = {}


def library_cards():
    """The hardware library cards, read once per server process (restart to pick up new
    catalogue items)."""
    if "cards" not in _CARDS:
        from ...hardware import hardware_library

        _CARDS["cards"] = hardware_library()
    return copy.deepcopy(_CARDS["cards"])
