"""Second dynamic class: the TorpedoAUV adapter and the REMUS-derived proxy profile.

The adapter is the smallest piece needed to drive HoloOcean's TorpedoAUV (fins + propeller) from
the one-actuator energy profile. The test uses a fake backend with the native action layout.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

from holoenergy import EnergyAwareEnv
from holoenergy.catalog import vehicle_config
from holoenergy.config import load_config

ROOT = Path(__file__).resolve().parents[1]


def _adapter_module():
    spec = importlib.util.spec_from_file_location(
        "native_torpedo_cruise", ROOT / "examples" / "native_torpedo_cruise.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _Space:
    shape = (5,)

    def get_low(self):
        return [-1.0, -1.0, -1.0, -1.0, -100.0]

    def get_high(self):
        return [1.0, 1.0, 1.0, 1.0, 100.0]


class _FakeTorpedo:
    action_space = _Space()

    def __init__(self):
        self.actions = []

    def step(self, action, **kwargs):
        self.actions.append(list(action))
        return {}

    def reset(self):
        return {}

    def close(self):
        pass


def test_adapter_commands_the_propeller_only_and_clips_to_native_bounds():
    module = _adapter_module()
    fake = _FakeTorpedo()
    adapter = module.TorpedoThrustAdapter(fake)
    adapter.step([15.0])
    assert fake.actions == [[0.0, 0.0, 0.0, 0.0, 15.0]]
    assert adapter.action_space.get_high() == [100.0] and adapter.action_space.shape == (1,)
    with pytest.raises(ValueError, match="propeller thrust only"):
        adapter.step([1.0, 2.0])


def test_remus_proxy_energy_follows_the_one_propeller_and_is_all_grade_c():
    module = _adapter_module()
    config = load_config(data=vehicle_config("torpedo-remus-like"))
    config["simulation"]["dt_s"] = module.DT
    fake = _FakeTorpedo()
    with EnergyAwareEnv(module.TorpedoThrustAdapter(fake), config=config) as env:
        for _ in range(100):
            env.step([15.0])
        report = env.energy.report()
    assert len(fake.actions) == 100 and fake.actions[0][-1] == 15.0
    assert report.category_energy_Wh["propulsion"] > 0
    assert report.evidence["share_percent"]["C"] == pytest.approx(100.0)
    assert report.evidence["share_percent"]["A"] == 0
    assert ("proxy", "P1") in [
        (w["kind"], w["subject"]) for w in report.evidence["scientific_warnings"]
    ]
