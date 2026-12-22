"""DESERT communications of native runs: settings, job preparation, energy from PHY events.

The runner tests use a network double that reports PHY events as holo_desert's
``NetworkSession.step`` does (numeric ``node`` plus ``time``, ``duration_s``, ``phy_bits``,
``outcome`` for receptions); the real engine is exercised against a DESERT container by
``tools/desert_check.py``. Energies are checked independently: state durations x the powers read
from the evidence records of the modem profile, never from the code under test.
"""

from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from native_fakes import FakeOcean
from test_native_runjob import HEAVY, drift_plan, read

from holoenergy.config import load_config
from holoenergy.dashboard.api.equipment import modem_entry
from holoenergy.dashboard.api.missions import clean_communications
from holoenergy.evidence import default_registry
from holoenergy.native import comms, runner
from holoenergy.native.control import new_token
from holoenergy.native.jobs import JobError, prepare_job
from holoenergy.native.launcher import LauncherSettings

ACOUSTIC = ("evologics-s2cm-18-34-1000m", "communications/evologics_s2cm_18_34_1000m.yaml")
OPTICAL = ("hydromea-luma250lp-max", "communications/hydromea_luma250lp_max.yaml")
BITRATE = 4800.0  # holo_desert acoustic default PHY
ENVELOPE_B = 100  # bytes the double adds to every message (as the wire carries an envelope)
ACK_S = 0.05


def robot_with(modem=ACOUSTIC, name="modem"):
    base = load_config(data=copy.deepcopy(HEAVY))
    return {**HEAVY, "components": [*base["components"], modem_entry(*modem, name)]}


def robot_without_modem():
    base = load_config(data=copy.deepcopy(HEAVY))
    return {**HEAVY, "components": list(base["components"])}


def two_phases(quiet_states=None):
    return drift_plan(("quiet", 4.0, {"component_states": quiet_states or {}}), ("talk", 6.0, {}))


class FakeNetwork:
    """holo_desert.NetworkSession stand-in: one TX per message at the next step and, with
    ``ack``, an ACK reception right after it; events carry the numeric DESERT node."""

    def __init__(self, scenario, fail_at=None, skew=0.0, ack=False):
        ids = [n["id"] for n in scenario["nodes"]]
        self.scenario = SimpleNamespace(node_map={n: i + 1 for i, n in enumerate(ids)})
        self.spec = scenario
        self.time = 0.0
        self.dt = 1.0 / scenario["physics_hz"]
        self.queue, self.poses, self.sent = [], [], []
        self.fail_at, self.skew, self.ack = fail_at, skew, ack
        self.closed = False
        self.engine_info = {"backend": "fake"}

    def node(self, node_id):
        net = self

        class Node:
            def send(self, destination, payload, ttl=None):
                net.queue.append((node_id, destination, len(payload)))
                net.sent.append(net.time)
                return "m"

        return Node()

    def step(self, ticks=1):
        if self.fail_at is not None and self.time >= self.fail_at:
            raise ConnectionError("DESERT went away")
        events = []
        for source, _, size in self.queue:
            bits = 8 * (size + ENVELOPE_B)
            node = self.scenario.node_map[source]
            tx = bits / BITRATE
            events.append({"event": "phy_tx_start", "time": self.time, "node": node,
                           "duration_s": tx, "phy_bits": bits, "interface_index": 0})  # fmt: skip
            if self.ack:
                events.append({"event": "phy_control_rx_start", "time": self.time + tx,
                               "node": node, "duration_s": ACK_S, "phy_bits": 64,
                               "outcome": "synchronized", "interface_index": 0})  # fmt: skip
        self.queue = []
        self.time = round(self.time + self.dt + self.skew, 9)
        return events

    def update_pose(self, node_id, pose):
        self.poses.append((self.time, node_id, tuple(pose)))

    def summary(self):
        return {"generated": len(self.sent), "received": len(self.sent), "pdr_generated": 1.0}

    def export(self, path):
        Path(path).write_bytes(b"zip")
        return path

    def close(self):
        self.closed = True


class Backend:
    def __init__(self):
        self.env = None

    def preflight(self, binary):
        return {"identity": {"binary_sha256": "fake"}, "other_holodeck_processes": []}

    def make_env(self, scenario, binary, show_viewport):
        self.env = FakeOcean(start=tuple(scenario["agents"][0]["location"]))
        return self.env, "fake"


def job(tmp_path, robot, plan, block, run_id="c1", **extra):
    base = {"mode": "automatic", "scenario_build": {"world": "SimpleUnderwater"}, "robot": robot,
            "mission": plan, "row_every_ticks": 5, **extra}  # fmt: skip
    if block is not None:
        base["communications"] = block
    return prepare_job(base, LauncherSettings(runs_dir=str(tmp_path)), run_id)


BLOCK = {"enabled": True, "modem": "modem", "port": 5581, "destination_m": [30.0, 0.0, -5.0],
         "message_bytes": 32, "interval_s": 2.0, "active_phases": ["talk"]}  # fmt: skip


def powers():
    registry = default_registry()
    pairs = (("TX", "evologics_s2cm_18_34.tx_1000m"), ("RX", "evologics_s2cm_18_34.rx"),
             ("LISTEN", "evologics_s2cm_18_34.rx"), ("SLEEP", "evologics_s2cm_18_34.standby"))  # fmt: skip
    return {s: registry.get(r).si("value") for s, r in pairs}


def capture(nets, **kw):
    def factory(scenario):
        nets.append(FakeNetwork(scenario, **kw))
        return nets[-1]

    return factory


# ------------------------------------------------------------------ settings


def test_settings_need_a_modem_and_refuse_unknown_or_unsafe_values():
    phases = ["a"]
    assert comms.validate_comms({"enabled": False}, robot_with(), phases) is None
    with pytest.raises(comms.CommsError, match="installed modem"):
        comms.validate_comms(BLOCK | {"active_phases": []}, robot_without_modem(), phases)
    robot = robot_with()
    for bad, text in (({"port": 5555}, "default engine"), ({"host": "10.0.0.2"}, "this computer"),
                      ({"message_bytes": 0}, "Message size"), ({"interval_s": 0.1}, "Interval"),
                      ({"mac": "tdma"}, "MAC"), ({"active_phases": ["x"]}, "active_phases"),
                      ({"destination_m": [0, 0, 1]}, "under water"),
                      ({"extra": 1}, "unknown keys")):  # fmt: skip
        with pytest.raises(comms.CommsError, match=text):
            comms.validate_comms({**BLOCK, "active_phases": [], **bad}, robot, phases)
    out = comms.validate_comms({**BLOCK, "active_phases": ["a"]}, robot, phases, [0, 0, -5])
    assert out["medium"] == "acoustic" and out["profile"]["states"]["TX"]


def test_a_modem_without_a_listening_power_is_refused_before_holoocean_starts():
    robot = robot_with()
    modem = robot["components"][-1]
    modem["states"] = {k: v for k, v in modem["states"].items() if k != "LISTEN"}
    with pytest.raises(comms.CommsError, match="LISTEN"):
        comms.validate_comms({**BLOCK, "active_phases": ["a"]}, robot, ["a"])


def test_optical_links_are_refused_outside_the_optical_depth_range(tmp_path):
    robot = robot_with(OPTICAL)
    block = {**BLOCK, "active_phases": ["talk"], "destination_m": [5.0, 0.0, -5.0]}
    assert comms.validate_comms(block, robot, ["talk"], [0, 0, -5])["medium"] == "optical"
    with pytest.raises(comms.CommsError, match="20 m deep"):
        comms.validate_comms(block, robot, ["talk"], [0, 0, -37])
    deep = {"phases": [
        {"name": "talk", "objective": {"type": "depth", "depth_m": 35.0, "speed_m_s": 0.2},
         "transition": {"type": "arrival", "timeout_s": 30}}]}  # fmt: skip
    with pytest.raises(JobError, match="20 m deep"):
        job(tmp_path, robot, deep, block)


def test_a_tick_rate_desert_cannot_follow_is_refused(tmp_path):
    with pytest.raises(JobError, match="240"):
        job(tmp_path, robot_with(), two_phases(), BLOCK, overrides={"ticks_per_sec": 300})


def test_mission_settings_follow_the_installed_modems():
    kept = clean_communications(
        {**BLOCK, "enabled": False}, {"modem": "acoustic"}, [0, 0, -5], ["talk"]
    )
    assert kept["enabled"] is False and kept["interval_s"] == 2.0  # restored when turned on again
    assert clean_communications({**BLOCK}, {}, [0, 0, -5], ["talk"]) == {"enabled": False}
    fresh = clean_communications({"enabled": True}, {"m": "optical"}, [1, 2, -3], ["a", "b"])
    assert fresh["destination_m"] == [6.0, 2.0, -3.0]  # default range of an optical link
    assert fresh["active_phases"] == ["a", "b"] and fresh["mac"] == "csma_aloha"
    # The chosen acoustic modem is removed, an optical one remains: activity stops instead of
    # moving to another medium with the acoustic destination 30 m away.
    swapped = clean_communications({**BLOCK}, {"lamp_modem": "optical"}, [0, 0, -5], ["talk"])
    assert swapped["enabled"] is False and swapped["destination_m"] == [5.0, 0.0, -5.0]


def test_job_without_activity_keeps_the_modem_scheduled(tmp_path):
    doc, prepared = job(tmp_path, robot_with(), two_phases({"modem": "SLEEP"}), None)
    assert doc["communications"] is None
    assert prepared["plan"]["phases"][0]["component_states"] == {"modem": "SLEEP"}


def test_no_sending_phase_means_no_desert(tmp_path):
    doc, _ = job(tmp_path, robot_with(), two_phases(), {**BLOCK, "active_phases": []})
    assert doc["communications"] is None


def test_job_with_activity_keeps_every_device_and_schedules_the_modem_per_phase(tmp_path):
    robot = robot_with()
    doc, prepared = job(tmp_path, robot, two_phases({"modem": "SLEEP"}), BLOCK)
    assert doc["robot"] == robot  # the robot document is never rewritten
    names = {c["name"] for c in robot["components"]}
    assert names <= set(prepared["allowed_states"])  # nothing dropped from the energy model
    quiet, talk = prepared["plan"]["phases"]
    assert quiet["component_states"]["modem"] == "SLEEP"  # the user's state where silent
    assert talk["component_states"]["modem"] == "OFF"  # DESERT charges it here
    assert any("DESERT PHY events" in n for n in prepared["scenario_notes"])
    with pytest.raises(JobError, match="installed modem"):
        job(tmp_path, robot_without_modem(), two_phases(), BLOCK, "c2")


def test_a_silent_phase_after_a_sending_one_returns_to_the_scheduled_state():
    plan = drift_plan(
        ("a", 1, {"component_states": {"modem": "SLEEP"}}), ("b", 1, {}), ("c", 1, {})
    )
    block = {"modem": "modem", "active_phases": ["b"]}
    states = [
        p["component_states"].get("modem")
        for p in comms.scheduled_plan(plan, block, "LISTEN")["phases"]
    ]
    assert states == ["SLEEP", "OFF", "SLEEP"]


# ------------------------------------------------------------------ runner


def test_modem_energy_is_desert_while_sending_and_its_own_state_while_silent(tmp_path):
    nets = []
    doc, _ = job(tmp_path, robot_with(), two_phases({"modem": "SLEEP"}), BLOCK)
    native = runner.run_job(doc, new_token(), backend=Backend(), comms_factory=capture(nets))
    assert native["outcome"] == "completed", native.get("error")
    net = nets[0]
    assert net.closed and net.spec["physics_hz"] == doc["scenario"]["ticks_per_sec"]
    assert [round(t, 2) for t in net.sent] == [4.0, 6.0, 8.0]  # only in "talk", every 2 s
    saved, report = read(doc)
    c = saved["communications"]
    assert c["messages_sent"] == 3 and c["max_clock_drift_s"] < 1e-9
    assert c["network"]["delivered"] == 3  # holo_desert's own delivery count
    exported = [v for k, v in c.items() if "export" in k and v]
    assert exported and all(v == "desert_events.zip" for v in exported)  # no local path
    p = powers()
    tx = 3 * 8 * (32 + ENVELOPE_B) / BITRATE
    desert_Wh = (tx * p["TX"] + (6.0 - tx) * p["LISTEN"]) / 3600
    sleep_Wh = 4.0 * p["SLEEP"] / 3600
    assert report["device_energy_Wh"]["comms.acoustic"] == pytest.approx(desert_Wh, rel=1e-6)
    assert report["device_energy_Wh"]["modem"] == pytest.approx(sleep_Wh, rel=1e-6)
    assert report["category_energy_Wh"]["communications"] == pytest.approx(
        desert_Wh + sleep_Wh, rel=1e-6
    )


def test_transmissions_are_charged_in_the_tick_they_happen(tmp_path):
    nets, seen = [], []

    class Watch:
        def on_tick(self, state, t):
            seen.append((round(t, 2), state["Energy"]["power_communications_W"]))

    doc, _ = job(tmp_path, robot_with(), two_phases(), BLOCK)
    runner.run_job(
        doc, new_token(), hooks=[Watch()], backend=Backend(), comms_factory=capture(nets)
    )
    p = powers()
    first_tx = next(w for t, w in seen if t == 4.01)  # the tick of the first message
    assert first_tx == pytest.approx(p["TX"], rel=1e-6)  # not LISTEN: no one-tick lag


def test_acknowledgements_received_are_charged_as_receive_time(tmp_path):
    nets = []
    doc, _ = job(tmp_path, robot_with(), two_phases(), {**BLOCK, "ack": True})
    runner.run_job(doc, new_token(), backend=Backend(), comms_factory=capture(nets, ack=True))
    saved, report = read(doc)
    states = report["device_state_energy_Wh"]["comms.acoustic"]
    assert states["RX"] == pytest.approx(3 * ACK_S * powers()["RX"] / 3600, rel=1e-6)


def test_the_pose_sent_to_desert_is_the_one_holoocean_measured(tmp_path):
    nets, poses = [], []

    class Watch:
        def on_tick(self, state, t):
            poses.append(tuple(np.asarray(state["PoseSensor"])[:3, 3]))

    plan = drift_plan(("talk", 1.0, {}))
    plan["phases"][0]["objective"] = {
        "type": "transit",
        "heading_deg": 0,
        "distance_m": 2.0,
        "speed_m_s": 0.5,
    }
    plan["phases"][0]["transition"] = {"type": "time", "duration_s": 1.0}
    doc, _ = job(tmp_path, robot_with(), plan, BLOCK)
    runner.run_job(
        doc, new_token(), hooks=[Watch()], backend=Backend(), comms_factory=capture(nets)
    )
    sent = [p[2][:3] for p in nets[0].poses]
    assert len(sent) == len(poses) and sent[-1] == pytest.approx(poses[-1])
    assert sent[-1][0] > sent[0][0]  # the vehicle moved and DESERT was told


def test_a_clock_divergence_fails_the_run(tmp_path):
    doc, _ = job(tmp_path, robot_with(), two_phases(), BLOCK)
    native = runner.run_job(
        doc, new_token(), backend=Backend(), comms_factory=capture([], skew=0.01)
    )
    assert native["outcome"] == "failed" and "diverged" in native["error"]


def test_desert_unavailable_fails_the_run_with_the_reason_and_no_substitute(tmp_path):
    def unavailable(scenario):
        raise comms.CommsError("DESERT engine on 127.0.0.1:5581 is not available (refused)")

    doc, _ = job(tmp_path, robot_with(), two_phases(), BLOCK)
    native = runner.run_job(doc, new_token(), backend=Backend(), comms_factory=unavailable)
    assert native["outcome"] == "failed" and "5581 is not available" in native["error"]


def test_the_real_session_wrapper_reports_an_unreachable_engine(tmp_path):
    pytest.importorskip("holo_desert")
    hook = comms.DesertHook({**comms.validate_comms({**BLOCK, "port": 5599}, robot_with(), ["talk"]),
                             "port": 5599}, run_dir=tmp_path, start_m=[0, 0, -5], ticks_per_sec=100)  # fmt: skip
    with pytest.raises(comms.CommsError, match="5599 is not available"):
        hook._open(comms.network_scenario(hook.comms, [0, 0, -5], 100))


def test_desert_lost_during_the_run_fails_it_and_keeps_partial_results(tmp_path):
    nets = []
    doc, _ = job(tmp_path, robot_with(), two_phases(), BLOCK)
    native = runner.run_job(
        doc, new_token(), backend=Backend(), comms_factory=capture(nets, fail_at=5.0)
    )
    saved, report = read(doc)
    assert native["outcome"] == "failed" and "DESERT went away" in native["error"]
    assert "DESERT went away" in saved["communications"]["error"]
    assert saved["partial"] is True and 4.9 < saved["sim_time_s"] < 5.2
    assert nets[0].closed and report is not None and report["partial"] is True


def test_manual_piloting_sends_while_piloting_and_not_when_turned_off(tmp_path):
    def manual(block, run_id):
        base = {"mode": "manual", "scenario_build": {"world": "SimpleUnderwater"},
                "robot": robot_with(), "max_duration_s": 3.0, "realtime": True,
                "communications": block}  # fmt: skip
        return prepare_job(base, LauncherSettings(runs_dir=str(tmp_path)), run_id)[0]

    doc = manual({**BLOCK, "active_phases": ["manual"], "interval_s": 1.0}, "m1")
    doc["realtime"] = False  # deterministic test: the manual path without wall-clock pacing
    nets = []
    runner.run_job(doc, new_token(), backend=Backend(), comms_factory=capture(nets))
    saved, _ = read(doc)
    assert saved["communications"]["messages_sent"] == 3
    assert manual({**BLOCK, "active_phases": []}, "m2")["communications"] is None


# ------------------------------------------------------------------ additional coverage


def test_the_network_scenario_places_both_nodes_and_keeps_medium_mac_and_ack(tmp_path):
    nets = []
    block = {**BLOCK, "ack": True, "destination_m": [12.0, -3.0, -6.0]}
    doc, _ = job(tmp_path, robot_with(), two_phases(), block)
    runner.run_job(doc, new_token(), backend=Backend(), comms_factory=capture(nets, ack=True))
    spec = nets[0].spec
    start = doc["scenario"]["agents"][0]["location"]
    assert [n["position"] for n in spec["nodes"]] == [start, [12.0, -3.0, -6.0]]
    assert spec["network"]["medium"] == "acoustic"
    assert spec["network"]["mac"] == {"protocol": "csma_aloha", "ack": True}
    assert "acoustic" not in spec["network"]  # the acoustic PHY keeps holo_desert's defaults


def test_an_optical_link_gets_the_modems_published_bitrate():
    out = comms.validate_comms({"enabled": True, "modem": "modem", "port": 5581,
                                "destination_m": [5.0, 0.0, -5.0], "active_phases": ["a"]},
                               robot_with(OPTICAL), ["a"], [0.0, 0.0, -5.0])  # fmt: skip
    bitrate = comms.network_bitrate(out["profile"], default_registry())
    assert bitrate == 250000.0  # Hydromea LUMA 250LP evidence record
    spec = comms.network_scenario(out, [0.0, 0.0, -5.0], 30, bitrate)
    assert spec["network"]["medium"] == "optical"
    assert spec["network"]["optical"] == {"bitrate_bps": 250000.0}


def test_messages_resume_at_once_when_a_later_phase_sends_again(tmp_path):
    nets = []
    # A short silence (0.5 s) ends before the next message would have been due (4 s): the
    # second sending phase starts with a message, not at the old schedule.
    plan = drift_plan(("talk", 3.0, {}), ("quiet", 0.5, {}), ("again", 3.0, {}))
    doc, _ = job(tmp_path, robot_with(), plan, {**BLOCK, "active_phases": ["talk", "again"]})
    runner.run_job(doc, new_token(), backend=Backend(), comms_factory=capture(nets))
    assert [round(t, 2) for t in nets[0].sent] == [0.0, 2.0, 3.5, 5.5]


def test_an_empty_battery_sends_no_message(tmp_path):
    block = comms.validate_comms(BLOCK, robot_with(), ["talk"], [0.0, 0.0, -5.0])
    hook = comms.DesertHook(block, run_dir=tmp_path, start_m=[0, 0, -5], ticks_per_sec=10)
    hook.session = FakeNetwork(comms.network_scenario(block, [0, 0, -5], 10))
    hook.adapter = SimpleNamespace(observe=lambda events: None)
    hook.env = SimpleNamespace(battery=SimpleNamespace(cutoff=True))
    for _ in range(25):  # 2.5 s at 10 Hz: two messages would be due
        hook.before_step("talk", 0.0)
    assert hook.sent == 0 and hook.skipped_cutoff == 2 and nets_sent(hook) == []
    hook.env.battery.cutoff = False
    for _ in range(16):  # ticks 25..40: the next message is due one interval after the skip
        hook.before_step("talk", 0.0)
    assert hook.sent == 1 and hook.skipped_cutoff == 2


def nets_sent(hook):
    return hook.session.sent


def test_the_pose_given_to_desert_has_holooceans_yaw_pitch_and_roll():
    yaw, pitch = np.radians(30.0), np.radians(10.0)
    rz = np.array([[np.cos(yaw), -np.sin(yaw), 0], [np.sin(yaw), np.cos(yaw), 0], [0, 0, 1]])
    ry = np.array(
        [[np.cos(pitch), 0, np.sin(pitch)], [0, 1, 0], [-np.sin(pitch), 0, np.cos(pitch)]]
    )
    pose = np.eye(4)
    pose[:3, :3] = rz @ ry
    pose[:3, 3] = [1.0, 2.0, -3.0]
    assert comms.pose_of(pose) == pytest.approx((1.0, 2.0, -3.0, 30.0, 10.0, 0.0))


def test_size_and_interval_have_upper_bounds():
    robot = robot_with()
    for bad, text in (({"message_bytes": comms.MAX_MESSAGE_BYTES + 1}, "Message size"),
                      ({"interval_s": comms.INTERVAL_RANGE_S[1] + 1}, "Interval")):  # fmt: skip
        with pytest.raises(comms.CommsError, match=text):
            comms.validate_comms({**BLOCK, "active_phases": [], **bad}, robot, ["a"])


def test_mission_settings_refuse_the_default_engine_and_a_destination_above_water():
    modems, start, phases = {"modem": "acoustic"}, [0, 0, -5], ["talk", "back"]
    with pytest.raises(Exception, match="5555"):
        clean_communications({**BLOCK, "port": 5555}, modems, start, phases)
    with pytest.raises(Exception, match="under water"):
        clean_communications({**BLOCK, "destination_m": [0, 0, 2]}, modems, start, phases)
    kept = clean_communications({**BLOCK, "active_phases": ["talk", "gone"], "mac": "tdma",
                                 "ack": "yes"}, modems, start, phases)  # fmt: skip
    assert kept["active_phases"] == ["talk"]  # a renamed or removed phase is dropped
    assert kept["mac"] == "csma_aloha" and kept["ack"] is False
    optical = clean_communications({**BLOCK, "modem": "lamp", "mac": "aloha"}, {"lamp": "optical"},
                                   start, phases)  # fmt: skip
    assert optical["mac"] == "csma_aloha"  # the only MAC holo_desert runs on optical links


def test_results_show_the_communication_energy_power_and_share():
    from holoenergy.dashboard.api.results import communications_view

    report = {"robot": {"components": [{"name": "modem", "category": "communications"}]},
              "category_energy_Wh": {"communications": 0.5}, "terminal_energy_Wh": 10.0,
              "duration_s": 100.0, "communications": {"modem": "modem", "medium": "acoustic"},
              "device_energy_Wh": {"comms.acoustic": 0.4, "modem": 0.1},
              "device_state_energy_Wh": {"comms.acoustic": {"TX": 0.1, "LISTEN": 0.3},
                                         "modem": {"SLEEP": 0.1}}}  # fmt: skip
    view = communications_view(report, [{"power_communications_W": w} for w in (2.0, 35.0, 2.0)])
    tiles = {t["key"]: (t["value"], t["unit"]) for t in view["tiles"]}  # in the shown unit
    assert view["source"] == "desert" and view["modem"] == "modem"
    assert tiles["comm_energy"] == (pytest.approx(500.0), "mWh")
    assert tiles["comm_average"] == (pytest.approx(0.5 * 3600 / 100.0), "W")
    assert tiles["comm_peak"] == (pytest.approx(35.0), "W")
    assert tiles["comm_share"] == (pytest.approx(5.0), "%")


def test_settings_saved_before_desert_keep_their_values_and_stay_off():
    old = {"enabled": True, "modem": "modem", "port": 5555, "period_s": 10, "payload_bytes": 64}
    kept = clean_communications(old, {"modem": "acoustic"}, [0, 0, -5], ["talk"])
    assert kept["enabled"] is False  # now needs an engine: turned on again by the user
    assert kept["interval_s"] == 10 and kept["message_bytes"] == 64
    assert kept["port"] == comms.DEFAULT_DESERT_PORT  # never holo_desert's default engine
    assert "period_s" not in kept and "payload_bytes" not in kept
