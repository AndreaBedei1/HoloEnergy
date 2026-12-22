"""Offline tests of holoenergy.native.scenario and .coupling (no HoloOcean)."""

import json
import random

import pytest

from holoenergy.native.coupling import (
    compatibility,
    component_states,
    control_contract,
    match_direct,
    native_energy_config,
)
from holoenergy.native.scenario import (
    ScenarioError,
    apply_overrides,
    build_scenario,
    check_compatibility,
    list_agents,
    load_scenario,
    prepare_for_energy,
    scenario_summary,
)

HEAVY = {"profile": "package:vehicles/bluerov2_heavy_holoocean.yaml"}
STANDARD = {"profile": "package:vehicles/bluerov2_standard_6t.yaml"}
pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")


def imported():
    return {
        "name": "HoveringCamera",
        "world": "Dam",
        "main_agent": "auv0",
        "ticks_per_sec": 30,
        "octree_min": 0.02,
        "custom_block": {"keep": [1, 2, {"deep": True}]},
        "agents": [
            {
                "agent_name": "auv0",
                "agent_type": "HoveringAUV",
                "control_scheme": 0,
                "location": [31.5, 91.5, -37],
                "rotation": [0.0, 0.0, 130.0],
                "vendor_field": "x",
                "sensors": [
                    {"sensor_type": "PoseSensor", "socket": "IMUSocket"},
                    {"sensor_type": "DVLSensor", "socket": "DVLSocket", "Hz": 20},
                    {"sensor_type": "RGBCamera", "sensor_name": "LeftCamera"},
                    {"sensor_type": "ImagingSonar", "socket": "SonarSocket"},
                ],
            }
        ],
        "window_width": 1280,
    }


def test_overrides_preserve_every_unknown_field_verbatim():
    source = imported()
    out = apply_overrides(
        json.dumps(source), "auv0", {"location": [1, 2, -3], "ticks_per_sec": 100}
    )
    assert out["agents"][0]["location"] == [1.0, 2.0, -3.0]
    assert out["ticks_per_sec"] == 100
    expected = json.loads(json.dumps(source))
    expected["agents"][0]["location"] = [1.0, 2.0, -3.0]
    expected["ticks_per_sec"] = 100
    assert out == expected
    assert source["agents"][0]["location"] == [31.5, 91.5, -37]  # input not mutated


def test_override_rejects_unknown_keys_and_agents():
    with pytest.raises(ScenarioError, match="Unknown overrides"):
        apply_overrides(imported(), "auv0", {"mass": 3})
    with pytest.raises(ScenarioError, match="not in scenario"):
        apply_overrides(imported(), "rov9", {"location": [0, 0, 0]})


def test_prepare_strips_sonar_and_cameras_and_adds_control_sensors():
    out, notes, keys = prepare_for_energy(imported())
    types = [s["sensor_type"] for s in out["agents"][0]["sensors"]]
    assert "ImagingSonar" not in types and "RGBCamera" not in types
    assert {"PoseSensor", "VelocitySensor", "DynamicsSensor", "DVLSensor"} <= set(types)
    dynamics = next(s for s in out["agents"][0]["sensors"] if s["sensor_type"] == "DynamicsSensor")
    assert dynamics["configuration"] == {"UseCOM": True, "UseRPY": True}
    assert any("ImagingSonar" in n and "sonar" in n for n in notes)
    assert any("only 100 Hz is verified" in n for n in notes)
    assert keys == {
        "PoseSensor": "PoseSensor",
        "VelocitySensor": "VelocitySensor",
        "DynamicsSensor": "DynamicsSensor",
    }
    assert out["custom_block"] == imported()["custom_block"]
    kept, _, _ = prepare_for_energy(imported(), allow_cameras=True)
    assert "RGBCamera" in [s["sensor_type"] for s in kept["agents"][0]["sensors"]]
    assert "ImagingSonar" not in [s["sensor_type"] for s in kept["agents"][0]["sensors"]]


@pytest.mark.parametrize(
    "sonar", ["ImagingSonar", "ProfilingSonar", "SidescanSonar", "SinglebeamSonar"]
)
def test_build_refuses_every_sonar(sonar):
    with pytest.raises(ScenarioError, match="no sonar"):
        build_scenario("SimpleUnderwater", sensors=[{"sensor_type": sonar}])


def test_build_scenario_shape_and_validation():
    s = build_scenario(
        "SimpleUnderwater", "BlueROV2", [1, 2, -4], [0, 0, 90], worlds={"SimpleUnderwater"}
    )
    assert list_agents(s) == ["rov0"]
    assert s["ticks_per_sec"] == 100 and s["agents"][0]["control_scheme"] == 0
    assert [x["sensor_type"] for x in s["agents"][0]["sensors"]] == [
        "PoseSensor",
        "VelocitySensor",
        "DynamicsSensor",
    ]
    with pytest.raises(ScenarioError, match="TorpedoAUV fins"):
        build_scenario("OpenWater", "TorpedoAUV")
    with pytest.raises(ScenarioError, match="not installed"):
        build_scenario("Atlantis", worlds={"SimpleUnderwater"})
    with pytest.raises(ScenarioError, match="finite"):
        build_scenario("SimpleUnderwater", location=[0, float("nan"), 0])


def test_load_and_summary_validation():
    with pytest.raises(ScenarioError, match="JSON"):
        load_scenario("{not json")
    with pytest.raises(ScenarioError, match="unique"):
        load_scenario({"world": "Dam", "agents": [{"agent_name": "a", "agent_type": "X"}] * 2})
    summary = scenario_summary(imported())
    assert summary["agents"][0]["type"] == "HoveringAUV"
    assert summary["ticks_per_sec"] == 30
    assert any("sonar" in w for w in summary["warnings"])


def test_multi_agent_scenarios_are_refused_for_energy_coupling():
    data = imported()
    data["agents"].append({**data["agents"][0], "agent_name": "auv1"})
    with pytest.raises(ScenarioError, match="one controlled agent"):
        prepare_for_energy(data, "auv0")


def test_compatibility_heavy_is_direct():
    result = check_compatibility(build_scenario("SimpleUnderwater"), "rov0", HEAVY)
    assert result["ok"] and result["mapping"] == "direct"
    assert result["configured_actuators"] == result["native_actuators"] == 8
    assert result["backend_index"] == list(range(8))


def test_compatibility_standard_6t_is_wrench_equivalent_not_a_modified_vehicle():
    result = check_compatibility(build_scenario("SimpleUnderwater"), "rov0", STANDARD)
    assert result["ok"] and result["mapping"] == "wrench_equivalent"
    assert (result["configured_actuators"], result["native_actuators"]) == (6, 8)
    note = " ".join(result["notes"])
    assert "wrench_equivalent" in note and "not a modified physical vehicle" in note
    assert result["vehicle_relation"] == "proxy"


def test_compatibility_rejects_wrong_agent_type_and_scheme():
    hovering = build_scenario("SimpleUnderwater", "HoveringAUV")
    wrong = check_compatibility(hovering, "auv0", HEAVY)
    assert not wrong["ok"] and "declared for HoloOcean agent BlueROV2" in wrong["errors"][0]
    torpedo = compatibility({"agent_name": "t", "agent_type": "TorpedoAUV"}, HEAVY)
    assert not torpedo["ok"] and "fins" in torpedo["errors"][0]
    scheme = compatibility(
        {"agent_name": "r", "agent_type": "BlueROV2", "control_scheme": 1}, HEAVY
    )
    assert not scheme["ok"] and "Control scheme 0" in scheme["errors"][0]


def test_direct_match_finds_permutation_of_native_thrusters():
    from holoenergy.native.coupling import agent_profile

    native = agent_profile("BlueROV2")["geometry"]
    order = list(range(8))
    random.Random(3).shuffle(order)
    geometry = [native[i] for i in order]
    assert match_direct(geometry, native) == order
    moved = [dict(g) for g in geometry]
    moved[0] = {**moved[0], "position_m": [0.2, 0.0, 0.0]}
    assert match_direct(moved, native) is None


def test_native_energy_config_is_the_campaign_chain():
    agent = build_scenario("SimpleUnderwater")["agents"][0]
    config, compat = native_energy_config(STANDARD, agent, 100)
    assert config["actuation"]["action_mode"] == "wrench"
    assert config["actuation"]["backend"]["mapping"] == "wrench_equivalent"
    assert config["power_manager"] == {"apply_derating_to_actions": True}
    assert config["simulation"]["dt_s"] == pytest.approx(0.01)
    contract = control_contract(config)
    assert contract == {
        "agent_type": "BlueROV2",
        "agent_name": "rov0",
        "control_scheme": 0,
        "action_units": "force_N",
        "thruster_count": 8,
        "dt_s": 0.01,
    }
    states = component_states(config)
    assert states["light_1"] == ["ACTIVE", "OFF"]
