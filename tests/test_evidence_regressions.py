"""Regression tests for the evidence and decision layers.

Each test reproduces a configuration in which the decision layer used to certify a verdict
that the evidence does not support, or attributed energy to the wrong rail or grade.
"""

from __future__ import annotations

import copy

import pytest

from holoenergy import (
    BatteryProfile,
    EnergyAwareEnv,
    EvidenceRecordSpec,
    EvidenceSourceSpec,
    RailProfile,
    Ref,
    RobotEnergyProfile,
    SensorProfile,
    State,
    ThrusterProfile,
)
from holoenergy._validation import ConfigurationError
from holoenergy.config import load_config
from holoenergy.decision import assess_energy_requirement, compare_energy
from holoenergy.report import EnergyReport
from holoenergy.robot import ConverterProfile, user_component

DT = 0.1
STEPS = 360  # 36 s
LAB = EvidenceSourceSpec("LAB", "measurement", "bench")


class _Null:
    def step(self, action):
        return {}

    def close(self):
        pass


def _thrusters():
    layout = [
        ((0.2, 0, 0), (1, 0, 0)),
        ((-0.2, 0, 0), (1, 0, 0)),
        ((0, 0.2, 0), (0, 1, 0)),
        ((0, 0, 0.1), (0, 0, 1)),
    ]
    return tuple(
        ThrusterProfile(f"T{i}", position_m=p, direction=d, catalog="bluerobotics-t200")
        for i, (p, d) in enumerate(layout)
    )


def _robot(components=(), rails=(), records=(), hotel_W=0.0, battery=None, **kw):
    battery = battery or BatteryProfile(
        nominal_voltage_V=14.8,
        capacity_Ah=18,
        max_current_A=60,
        internal_resistance_ohm=0.02,
        cutoff_voltage_V=12.0,
        ocv_curve=((0, 12.0), (0.5, 14.8), (1, 16.8)),
    )
    return RobotEnergyProfile(
        name="r",
        dt_s=DT,
        water_temperature_C=15.0,
        battery=battery,
        thrusters=_thrusters(),
        components=tuple(components),
        rails=tuple(rails),
        records=tuple(records),
        sources=(LAB,),
        action_mode="thrusters",
        allow_placeholders=True,
        hotel_W=hotel_W,
        **kw,
    )


def _run(cfg, action=None):
    if hasattr(cfg, "to_config"):
        cfg = cfg.to_config()
    cfg = load_config(data=copy.deepcopy(cfg))
    n = len(cfg.get("actuators") or []) or cfg["propulsion"]["thruster_count"]
    contract = {
        "agent_type": "x",
        "control_scheme": 0,
        "action_units": "force_N",
        "thruster_count": n,
        "dt_s": DT,
    }
    with EnergyAwareEnv(_Null(), config=cfg, control_contract=contract) as env:
        for _ in range(STEPS):
            env.step(action or [0.0] * n)
        return env, env.energy.summary(), EnergyReport.from_runtime(env.energy)


def _eff(rid, **values):
    return EvidenceRecordSpec(
        rid,
        "reg",
        "conversion_efficiency",
        "1",
        relation="exact",
        grade="A",
        sources=("LAB",),
        **values,
    )


CAM = EvidenceRecordSpec(
    "lab.cam",
    "cam",
    "electrical_power",
    "W",
    value=10.0,
    bound="measured_mean",
    relation="exact",
    grade="A",
    sources=("LAB",),
)


def test_b1_a_ranged_efficiency_record_does_not_verify_the_rail():
    rec = _eff("lab.eff", value_min=0.5, value_max=0.95, bound="typical")
    cam = SensorProfile(
        name="cam",
        states=(State("ACTIVE", evidence=Ref("lab.cam")),),
        initial_state="ACTIVE",
        rail="5V",
    )
    rail = RailProfile("5V", output_V=5.0, efficiency=0.95, efficiency_evidence="lab.eff")
    _, _, rep = _run(_robot([cam], [rail], [rec, CAM]))
    assert rep.intervals["rail_verified"]["5V"] is False
    a = assess_energy_requirement(rep.to_dict(), rep.terminal_energy_Wh * 1.001, min_grade="A")
    assert a.verdict == "INDETERMINATE"  # was SUPPORTED_PASS


def test_b1_a_matching_point_record_still_verifies_the_rail():
    rec = _eff("lab.eff", value=0.95, bound="measured_mean")
    cam = SensorProfile(
        name="cam",
        states=(State("ACTIVE", evidence=Ref("lab.cam")),),
        initial_state="ACTIVE",
        rail="5V",
    )
    rail = RailProfile("5V", output_V=5.0, efficiency=0.95, efficiency_evidence="lab.eff")
    _, _, rep = _run(_robot([cam], [rail], [rec, CAM]))
    assert rep.intervals["rail_verified"]["5V"] is True


def _propulsion(eta):
    cfg = _robot().to_config()
    cfg["converters"] = {"propulsion_efficiency": eta}
    return _run(cfg, action=[10.0, 10.0, 0.0, 0.0])[2]


def test_b2_propulsion_efficiency_without_evidence_cannot_support_a_verdict():
    a, b = _propulsion(1.0), _propulsion(0.5)
    assert b.intervals["rail_verified"]["propulsion"] is False
    assert "conversion:propulsion" in b.intervals["terminal_energy_Wh"]["unknown_contributions"]
    assert compare_energy(a.to_dict(), b.to_dict()).verdict == "RANKING_NOT_SUPPORTED"
    assert assess_energy_requirement(b.to_dict(), a.terminal_energy_Wh * 1.5).verdict != (
        "SUPPORTED_FAIL"
    )


def test_b3_min_grade_refuses_grade_d_actuator_energy():
    _, _, rep = _run(_robot(), action=[10.0, 10.0, 0.0, 0.0])
    limit = rep.terminal_energy_Wh * 1.01
    assert assess_energy_requirement(rep.to_dict(), limit).verdict == "SUPPORTED_PASS"
    strict = assess_energy_requirement(rep.to_dict(), limit, min_grade="A")
    assert strict.verdict == "INDETERMINATE"  # was SUPPORTED_PASS with all energy grade D
    assert strict.supported_low_Wh == pytest.approx(0.0, abs=1e-12)


def _hotel_components(eta):
    cfg = _robot().to_config()
    cfg["hotel_load"] = {"constant_W": 0.0, "components_W": {"nav": 10.0}}
    cfg["converters"] = {"hotel_efficiency": eta}
    return _run(cfg)[2]


def test_b4_hotel_components_are_on_the_hotel_rail():
    a, b = _hotel_components(1.0), _hotel_components(0.5)
    rows = b.intervals["open_contributions"]
    assert [(r["device"], r["rail"], r["scale"]) for r in rows] == [("nav", "hotel", 2.0)]
    bus = sum(r["energy_Wh"] * r["scale"] for r in rows)
    assert bus == pytest.approx(b.terminal_energy_Wh, rel=1e-9)
    assert compare_energy(a.to_dict(), b.to_dict()).verdict != "NO_DIFFERENCE"
    assert assess_energy_requirement(b.to_dict(), 0.05).verdict == "INDETERMINATE"


def test_b5_legacy_converter_record_verifies_only_configured_matching_rails():
    rec = _eff("lab.eff", value=0.9, bound="measured_mean")
    cfg = _robot(records=[rec]).to_config()
    cfg["evidence"]["converters"] = {"record": "lab.eff", "relation": "exact"}
    cfg["converters"] = {"hotel_efficiency": 0.9}  # payload stays at its default 1.0
    _, _, rep = _run(cfg)
    assert rep.intervals["rail_verified"]["hotel"] is True
    assert rep.intervals["rail_verified"]["payload"] is False


def test_b6_conversion_loss_is_graded_per_rail():
    rec = _eff("lab.eff", value=0.9, bound="measured_mean")
    cam = SensorProfile(
        name="cam", states=(State("ACTIVE", power_W=3.0),), initial_state="ACTIVE", rail="5V"
    )
    cpu = SensorProfile(
        name="cpu", states=(State("ACTIVE", power_W=6.0),), initial_state="ACTIVE", rail="12V"
    )
    rails = [
        RailProfile("5V", output_V=5.0, efficiency=0.9, efficiency_evidence="lab.eff"),
        RailProfile("12V", output_V=12.0, efficiency=0.5),
    ]
    _, summary, _ = _run(_robot([cam, cpu], rails, [rec]))
    loss_5v = 3.0 * (1 / 0.9 - 1) * STEPS * DT / 3600
    # Only the verified 5 V loss is grade A; the unverified 12 V loss (0.06 Wh) is not.
    assert summary["evidence"]["energy_Wh"]["A"] == pytest.approx(loss_5v, rel=1e-6)


def test_b7_user_component_rules():
    with pytest.raises(ConfigurationError, match="DOI or URL"):
        user_component("son", "sensors", {"ACTIVE": 5.0}, source_type="datasheet", citation="t")
    ok = user_component(
        "son",
        "sensors",
        {"ACTIVE": 5.0},
        source_type="datasheet",
        citation="t",
        url="https://example.org/ds.pdf",
    )
    assert ok["grade"] == "A"
    proxy = user_component(
        "son",
        "sensors",
        {"ACTIVE": 5.0},
        source_type="measurement",
        citation="n",
        relation="proxy",
    )
    assert proxy["grade"] == "C"  # capped by the relation instead of raising
    point = user_component(
        "cam", "sensors", {"ACTIVE": 10.0}, source_type="measurement", citation="x"
    )
    assert point["records"][0]["bound"] == "nominal"  # no range: not a zero-width interval
    ranged = user_component(
        "cam",
        "sensors",
        {"ACTIVE": 10.0},
        source_type="measurement",
        citation="x",
        ranges={"ACTIVE": (9.0, 11.0)},
    )
    assert ranged["records"][0]["bound"] == "measured_mean"
    for bad in ({"ACTIVE": -5.0}, {"ACTIVE": float("nan")}, {"": 5.0}):
        with pytest.raises(ConfigurationError):
            user_component("x", "sensors", bad, source_type="measurement", citation="n")


def test_user_supplied_hardware_needs_no_citation_and_is_grade_d_user():
    made = user_component("winch", "auxiliaries", {"ACTIVE": 12.5}, source_type="user_supplied")
    assert made["grade"] == "D"
    assert made["sources"] == []  # nothing is presented as a published or measured source
    record = made["records"][0]
    assert record["grade"] == "D" and record["relation"] == "user"
    assert record["bound"] == "nominal"
    assert made["component"]["relation"] == "user"
    # Even a stated stricter relation cannot lift a user-supplied value above D.
    forced = user_component(
        "winch", "auxiliaries", {"ACTIVE": 1.0}, source_type="user_supplied", relation="exact"
    )
    assert forced["grade"] == "D" and forced["component"]["relation"] == "user"
    config = {
        "profile": "package:vehicles/bluerov2_heavy_holoocean.yaml",
        "components": [made["component"]],
        "evidence": {"records": made["records"]},
    }
    load_config(data=config)  # a valid configuration without any citation


def test_b8_ocv_temperature_curves_make_the_ocv_link_stale():
    from holoenergy.analysis.replay import ReplayBackend
    from holoenergy.catalog import vehicle_config

    cfg = load_config(
        data=vehicle_config("bluerov2-heavy", battery_profile="bluerobotics-4s-18ah-30q-proxy")
    )
    cfg["battery"]["ocv_temperature_curves"] = [
        {"temperature_C": 0, "curve": [[0, 10.0], [1, 13.0]]},
        {"temperature_C": 40, "curve": [[0, 10.0], [1, 13.0]]},
    ]
    env = EnergyAwareEnv(ReplayBackend(cfg), config=cfg)
    try:
        assert env.evidence_map.ocv_grade == "D"
        assert any("ocv_temperature_curves" in w for w in env.evidence_map.stale_links)
    finally:
        env.close()


def test_b9_l0_packs_at_different_voltages_cannot_support_a_ranking():
    def l0(v):
        battery = BatteryProfile(
            nominal_voltage_V=v, capacity_Ah=18, model="energy_bucket", max_current_A=60
        )
        robot = RobotEnergyProfile(
            name="r",
            dt_s=DT,
            water_temperature_C=15.0,
            battery=battery,
            thrusters=_thrusters(),
            action_mode="thrusters",
            allow_placeholders=True,
        )
        return _run(robot, action=[10.0, 10.0, 0.0, 0.0])[2]

    a, b = l0(14.0), l0(16.0)
    assert compare_energy(a.to_dict(), b.to_dict()).verdict == "RANKING_NOT_SUPPORTED"


def test_b10_converter_efficiency_applies_only_to_the_loads_it_serves():
    sonar = SensorProfile(
        name="sonar", states=(State("ACTIVE", power_W=10.0),), initial_state="ACTIVE"
    )
    light = SensorProfile(
        name="light", states=(State("ACTIVE", power_W=30.0),), initial_state="ACTIVE"
    )
    boost = ConverterProfile(
        "boost",
        serves=("sonar",),
        input_V=(10, 20),
        quiescent=State("ACTIVE", power_W=0.0),
        efficiency=0.5,
        output_V=12.0,
    )
    _, summary, _ = _run(_robot([sonar, light], converters=(boost,)))
    assert summary["category_energy_Wh"]["converters"] == pytest.approx(
        10.0 * (1 / 0.5 - 1) * STEPS * DT / 3600, rel=1e-9
    )
    with pytest.raises(ConfigurationError, match="output_V"):
        _robot(
            [sonar], converters=(ConverterProfile("b", ("sonar",), (10, 20), efficiency=0.5),)
        ).to_config()


def test_b11_preflight_reports_grade_d_actuators_and_hotel_loads():
    from holoenergy.preflight import preflight

    kinds = {(i["kind"], i["subject"]) for i in preflight(_robot(hotel_W=20.0))["issues"]}
    assert ("grade_D", "T0") in kinds
    assert ("grade_D", "hotel_constant") in kinds
    assert ("converter", "hotel rail") in kinds


def test_minor_hotel_record_bounds_the_hotel_load():
    hrec = EvidenceRecordSpec(
        "lab.hotel",
        "hotel",
        "electrical_power",
        "W",
        value=20.0,
        value_min=18.0,
        value_max=22.0,
        bound="measured_mean",
        relation="exact",
        grade="A",
        sources=("LAB",),
    )
    cfg = _robot(records=[hrec], hotel_W=20.0).to_config()
    cfg["evidence"]["hotel_constant"] = {"record": "lab.hotel", "relation": "exact"}
    _, _, rep = _run(cfg)
    rows = {r["device"]: r for r in rep.intervals["contributions"]}
    assert rows["hotel_constant"]["ratio"] == pytest.approx((0.9, 1.1))


def test_preflight_warns_when_prescribed_thrust_is_clipped():
    from holoenergy.preflight import preflight

    def mission(thrust):
        return {
            "name": "m",
            "phases": [{"name": "push", "duration_s": 1.0, "propulsion": {"thrust_N": thrust}}],
        }

    big = preflight(_robot(), mission=mission([1e6, 0, 0, 0]))
    assert big["ok"] and ("thrust_saturation", "push") in {
        (i["kind"], i["subject"]) for i in big["issues"]
    }
    small = preflight(_robot(), mission=mission([5.0, 0, 0, 0]))
    assert "thrust_saturation" not in {i["kind"] for i in small["issues"]}
    bad = preflight(_robot(), mission=mission([1.0, 2.0]))
    assert not bad["ok"] and bad["errors"][0]["fix"]
