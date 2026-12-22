"""Projects, robots, equipment, missions, scenarios, simulation seam, results (web API).

Every test drives the real local server over HTTP, as the browser does.
"""

import copy
import json
import sys
import time

import pytest
from test_dashboard_api_hardening import request

from holoenergy.config import load_config
from holoenergy.dashboard.api import missions, robots
from holoenergy.dashboard.server import DashboardServer
from holoenergy.mission import Mission, run_scenario
from holoenergy.preflight import preflight


class FakeHandle:
    def __init__(self, run_id):
        self.run_id, self.sent, self.state = run_id, [], "running"

    def status(self):
        return {"state": self.state, "phase": "manual", "sim_time_s": 1.0}

    def send(self, command):
        self.sent.append(command)

    def stop(self, timeout=60):
        self.state = "stopped"


class FakeLauncher:
    jobs, handles = [], []

    def __init__(self, settings):
        self.settings = settings

    def validate(self, job):
        return {}

    def start(self, job):
        FakeLauncher.jobs.append(job)
        handle = FakeHandle(f"fake-{len(FakeLauncher.jobs)}")
        FakeLauncher.handles.append(handle)
        return handle


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    workspace = tmp_path_factory.mktemp("workspace")
    with DashboardServer(0, 0, workspace=workspace, native_launcher=FakeLauncher) as srv:
        yield srv


def post(server, path, body):
    return request(server, "POST", path, body)


def get(server, path):
    return request(server, "GET", path)


def new_project(server, robot="bluerov2-heavy", name="Test project"):
    status, view = post(server, "/api/projects", {"name": name, "robot": robot})
    assert status == 200, view
    return view


def op(server, view, opname, /, **args):
    status, out = post(
        server, f"/api/projects/{view['project']['id']}/op", {"op": opname, "args": args}
    )
    return status, out


def ok(server, view, opname, /, **args):
    status, out = op(server, view, opname, **args)
    assert status == 200, out
    return out


def scenario(server, view):
    fields = {"world": "SimpleUnderwater", "agent_type": "BlueROV2", "location": [0, 0, -5]}
    return ok(server, view, "mission.scenario", action="create", fields=fields)


# ---------------------------------------------------------------- projects


def test_project_crud_duplicate_export_import(server):
    view = new_project(server, name="Alpha")
    pid = view["project"]["id"]
    assert (server.workspace / "projects" / f"{pid}.json").is_file()  # autosaved
    renamed = ok(server, view, "project.rename", name="Alpha survey")
    assert (
        get(server, f"/api/projects/{pid}")[1]["project"]["name"]
        == "Alpha survey"
        == renamed["project"]["name"]
    )
    status, variant = post(server, f"/api/projects/{pid}/duplicate", {})
    assert status == 200 and variant["project"]["variant_of"] == pid
    assert (
        variant["project"]["id"] != pid and variant["project"]["robot"] == view["project"]["robot"]
    )
    listed = {p["id"] for p in get(server, "/api/projects")[1]["projects"]}
    assert {pid, variant["project"]["id"]} <= listed
    status, exported = post(server, f"/api/projects/{pid}/export", {"kind": "project"})
    status, imported = post(server, "/api/projects/import", {"text": json.dumps(exported["json"])})
    assert status == 200 and imported["project"]["id"] != pid
    assert imported["project"]["robot"]["document"] == view["project"]["robot"]["document"]
    status, robot_yaml = post(server, f"/api/projects/{pid}/export", {"kind": "robot"})
    load_config(data=__import__("yaml").safe_load(robot_yaml["text"]))  # Python API reads it
    status, mission_yaml = post(server, f"/api/projects/{pid}/export", {"kind": "mission"})
    Mission.from_mapping(__import__("yaml").safe_load(mission_yaml["text"]))
    assert post(server, f"/api/projects/{pid}/delete", {})[0] == 200
    assert get(server, f"/api/projects/{pid}")[0] == 404
    assert get(server, "/api/projects/p-../../etc")[0] == 404


def test_robot_yaml_import_creates_a_custom_project(server):
    text = __import__("yaml").safe_dump(robots.custom_document())
    status, view = post(server, "/api/projects/import", {"text": text, "name": "imported"})
    assert status == 200 and view["robot"]["kind"] == "custom" and not view["robot"]["errors"]


# ---------------------------------------------------------------- robots


@pytest.mark.parametrize("key", robots.vehicle_keys() + ["custom"])
def test_every_template_passes_the_backend_validation(key):
    predefined = robots.new_robot(
        "custom" if key == "custom" else "predefined", None if key == "custom" else key
    )
    customized = robots.new_robot("custom", None if key == "custom" else key)
    for robot in (predefined, customized):
        assert preflight(robot["document"])["ok"], (key, preflight(robot["document"])["errors"])
        assert robots.robot_view(robot)["errors"] == []


def test_predefined_is_read_only_and_customize_keeps_provenance(server):
    view = new_project(server, robot="bluerov2-heavy")
    assert view["robot"]["editable"] is False
    status, out = op(server, view, "robot.actuator.add", preset="forward")
    assert status == 409 and "Customize" in out["error"]["fix"]
    custom = ok(server, view, "robot.customize")
    assert custom["robot"]["editable"] and custom["robot"]["derived_label"] == "BlueROV2 Heavy"
    assert custom["robot"]["dynamics"]["text"] == "HoloOcean BlueROV2: native 8-thruster geometry"
    # Equipment carried over, and the standard 6T becomes wrench-equivalent.
    assert len(custom["equipment"]["installed"]) == len(view["equipment"]["installed"])
    std = ok(server, view, "robot.select", key="bluerov2-standard")
    assert "wrench-equivalent" in std["robot"]["dynamics"]["text"]


@pytest.mark.parametrize("count", [1, 4, 5, 6, 7, 8, 12])
def test_actuator_layouts_from_1_to_12_are_valid(server, count):
    view = new_project(server, robot="custom")
    for _ in range(max(0, count - 4)):
        view = ok(server, view, "robot.actuator.add", preset="up")
    while len(view["robot"]["actuators"]) > count:
        view = ok(server, view, "robot.actuator.remove", index=0)
    n = len(view["robot"]["actuators"])
    assert n == count
    view = ok(
        server,
        view,
        "robot.actuator.update",
        index=n - 1,
        fields={"position_m": [0.1, -0.2, 0.05], "yaw_deg": 45, "pitch_deg": 0},
    )
    row = view["robot"]["actuators"][-1]
    assert row["position_m"] == [0.1, -0.2, 0.05] and row["preset"] == "vec45"
    assert row["direction"] == pytest.approx([2**-0.5, 2**-0.5, 0.0])
    document = view["project"]["robot"]["document"]
    assert preflight(document)["ok"]
    emulated = ok(server, view, "robot.dynamics", mode="wrench_equivalent", agent="BlueROV2")
    assert emulated["robot"]["dynamics"]["mode"] == "wrench_equivalent"
    assert preflight(emulated["project"]["robot"]["document"])["ok"]


def test_custom_thruster_and_battery_are_user_supplied(server):
    view = new_project(server, robot="custom")
    thruster = {
        "max_forward_N": 30,
        "max_reverse_N": 20,
        "power_forward_W": 300,
        "power_reverse_W": 250,
        "supply_min_V": 12,
        "supply_max_V": 18,
    }
    view = ok(
        server,
        view,
        "robot.actuator.update",
        index=0,
        fields={"model": "custom", "thruster": thruster},
    )
    assert (
        view["robot"]["actuators"][0]["custom"]
        and view["robot"]["actuators"][0]["user_thruster"]["max_forward_N"] == 30
    )
    status, out = op(
        server,
        view,
        "robot.battery",
        fields={
            "capacity_Ah": 10,
            "nominal_voltage_V": 14.8,
            "max_current_A": 30,
            "cutoff_voltage_V": 20,
        },
    )
    assert status == 422 and "below the nominal" in out["error"]["summary"]
    view = ok(
        server,
        view,
        "robot.battery",
        fields={"capacity_Ah": 10, "nominal_voltage_V": 14.8, "max_current_A": 30},
    )
    assert (
        view["robot"]["battery"]["custom"] and view["robot"]["battery"]["nominal_voltage_V"] == 14.8
    )
    assert preflight(view["project"]["robot"]["document"])["ok"]
    view = ok(server, view, "robot.battery", key="bluerobotics-4s-18ah-30q-proxy")
    assert view["robot"]["battery"]["proxy"]


# ---------------------------------------------------------------- equipment


def test_catalogue_add_multiple_instances_with_independent_states(server):
    view = new_project(server)
    keys = {i["id"] for i in get(server, "/api/reference")[1]["catalogue"]["items"]}
    assert "waterlinked-dvl-a50" in keys and not any(
        i.startswith("bluerobotics-t200") for i in keys
    )
    view = ok(server, view, "equipment.add", kind="component", key="bluerobotics-lumen")
    view = ok(server, view, "equipment.add", kind="component", key="bluerobotics-lumen")
    names = [r["name"] for r in view["equipment"]["installed"]]
    assert "light" in names and "light_2" in names
    view = ok(server, view, "equipment.state", name="light", state="ACTIVE")
    rows = {r["name"]: r for r in view["equipment"]["installed"]}
    assert rows["light"]["initial_state"] == "ACTIVE" and rows["light_2"]["initial_state"] == "OFF"
    assert rows["light"]["supported_states"] == ["ACTIVE", "OFF"]  # only the profile's states
    status, out = op(server, view, "equipment.state", name="light", state="DIM")
    assert status == 422 and "no state" in out["error"]["summary"]
    view = ok(server, view, "equipment.add", kind="modem", key="evologics-s2cm-18-34-max")
    modem = next(r for r in view["equipment"]["installed"] if r["modem"])
    assert set(modem["supported_states"]) == {"TX", "RX", "LISTEN", "SLEEP", "OFF"}
    assert view["mission"]["modems"] == [
        {"name": modem["name"], "medium": "acoustic", "macs": ["csma_aloha", "aloha"]}
    ]
    assert preflight(view["project"]["robot"]["document"])["ok"]


def test_custom_hardware_without_citation_is_user_supplied_grade_d(server):
    view = new_project(server)
    body = {
        "name": "lab_winch",
        "category": "auxiliary",
        "states": [{"state": "ACTIVE", "power_W": "12.5"}, {"state": "IDLE", "current_A": "0.5"}],
        "supply_V": [12, 12],
        "initial_state": "IDLE",
    }
    view = ok(server, view, "equipment.custom", **body)
    row = next(r for r in view["equipment"]["installed"] if r["name"] == "lab_winch")
    assert row["grade"] == "D" and row["provenance"] == "User supplied"
    powers = {s["state"]: s["power_W"] for s in row["states"]}
    assert powers == {"ACTIVE": 12.5, "IDLE": 6.0}  # 0.5 A x 12 V computed by the API
    records = view["project"]["robot"]["document"]["evidence"]["records"]
    assert all(r["grade"] == "D" and r["relation"] == "user" for r in records)
    assert row["supported_states"] == ["ACTIVE", "IDLE", "OFF"]
    documented = {
        **body,
        "name": "pinger",
        "source": {"type": "datasheet", "citation": "Pinger rev B"},
    }
    status, out = op(server, view, "equipment.custom", **documented)
    assert status == 422 and "DOI or URL" in out["error"]["summary"]
    documented["source"]["url"] = "https://example.org/pinger.pdf"
    view = ok(server, view, "equipment.custom", **documented)
    assert next(r for r in view["equipment"]["installed"] if r["name"] == "pinger")["grade"] == "A"
    status, out = op(
        server,
        view,
        "equipment.custom",
        **{
            **body,
            "name": "x",
            "supply_V": [10, 14],
            "states": [{"state": "ACTIVE", "current_A": 1}],
        },
    )
    assert status == 422 and "one supply voltage" in out["error"]["summary"]


def test_rail_compatibility_and_nonexistent_rail_refusal(server):
    view = new_project(server)
    body = {
        "name": "sensor5v",
        "category": "auxiliary",
        "states": [{"state": "ACTIVE", "power_W": 1}],
        "supply_V": [5, 5],
    }
    # Round 4: the app shows no rails, so a part the battery cannot feed directly is put
    # behind a converter at once (a voltage inside its range; efficiency left unknown).
    view = ok(server, view, "equipment.custom", **body)
    row = next(r for r in view["equipment"]["installed"] if r["name"] == "sensor5v")
    assert row["compatibility"]["status"] == "ok" and row["rail"].startswith("rail_5V")
    status, out = op(server, view, "equipment.rail", name="sensor5v", rail="ghost")
    assert status == 422 and "no rail" in out["error"]["summary"]
    view = ok(server, view, "equipment.rail_compatible", name="sensor5v")
    row = next(r for r in view["equipment"]["installed"] if r["name"] == "sensor5v")
    assert row["compatibility"]["status"] == "ok" and row["rail"].startswith("rail_5V")
    assert len([r for r in view["equipment"]["rails"] if r["name"].startswith("rail_5V")]) == 1
    rail = next(r for r in view["equipment"]["rails"] if r["name"] == row["rail"])
    assert rail["efficiency"] is None and "lower bound" in rail["efficiency_note"]
    status, out = op(server, view, "rails.remove", name=row["rail"])
    assert status == 409


# ---------------------------------------------------------------- mission, scenario


SCENARIO = {
    "name": "Imported",
    "world": "PierHarbor",
    "main_agent": "auv0",
    "ticks_per_sec": 30,
    "custom_field": {"keep": True},
    "agents": [
        {
            "agent_name": "auv0",
            "agent_type": "BlueROV2",
            "control_scheme": 0,
            "location": [1.0, 2.0, -3.0],
            "rotation": [0.0, 0.0, 90.0],
            "sensors": [
                {"sensor_type": "PoseSensor"},
                {"sensor_type": "ImagingSonar", "socket": "SonarSocket"},
            ],
            "vendor_extension": 7,
        }
    ],
}


def test_scenario_import_export_round_trip_and_sonar(server):
    view = new_project(server)
    view = ok(server, view, "mission.scenario", action="import", text=json.dumps(SCENARIO))
    sc = view["project"]["mission"]["scenario"]
    assert (sc["world"], sc["agent_name"], sc["ticks_per_sec"]) == ("PierHarbor", "auv0", 30)
    assert any(s["note"] == "not used in this phase" for s in sc["sensors"] if "Sonar" in s["type"])
    view = ok(
        server,
        view,
        "mission.scenario",
        action="update",
        fields={"location": [4, 5, -6], "ticks_per_sec": 100},
    )
    status, out = post(
        server, f"/api/projects/{view['project']['id']}/export", {"kind": "scenario"}
    )
    exported = out["json"]
    assert (
        exported["custom_field"] == {"keep": True}
        and exported["agents"][0]["vendor_extension"] == 7
    )
    assert exported["agents"][0]["location"] == [4, 5, -6] and exported["ticks_per_sec"] == 100
    status, out = op(server, view, "mission.scenario", action="import", text="[1, 2]")
    assert status == 422


def test_scenario_for_unsupported_agent_is_refused_in_plain_words(server):
    view = new_project(server)
    status, out = op(
        server,
        view,
        "mission.scenario",
        action="create",
        fields={"world": "OpenWater", "agent_type": "TorpedoAUV"},
    )
    assert status == 422 and "TorpedoAUV" in out["error"]["summary"]


def test_mission_serialisation_matches_native_plan_and_offline_mission(server):
    from holoenergy.native.plan import validate_plan

    view = new_project(server)
    view = scenario(server, view)
    mission = copy.deepcopy(view["project"]["mission"])
    mission["environment"] = {
        "current_speed_m_s": 0.2,
        "current_direction_deg": 90,
        "water_temperature_C": 12,
        "water_density_kg_m3": 1025,
    }
    mission["phases"].append(
        {
            "name": "goto",
            "objective": {
                "type": "waypoint",
                "x_m": 3,
                "y_m": 1,
                "z_m": -6,
                "speed_m_s": 0.3,
                "heading_deg": 10,
            },
            "transition": {"type": "arrival", "timeout_s": 50, "tolerance_m": 0.2},
            "equipment": {"light_1": "ACTIVE"},
        }
    )
    view = ok(server, view, "mission.update", mission=mission)
    project = view["project"]
    plan = missions.native_plan(project["mission"])
    states = view["mission"]["states"]
    checked = validate_plan(plan, states)
    goto = checked["phases"][-1]
    assert goto["objective"] == {
        "type": "goto",
        "target": [3.0, 1.0, -6.0],
        "speed_m_s": 0.3,
        "yaw_deg": 10.0,
    }
    assert goto["transition"]["tolerance_m"] == 0.2 and goto["component_states"] == {
        "light_1": "ACTIVE"
    }
    assert checked["environment"]["current_m_s"] == pytest.approx([0.0, 0.2, 0.0])
    assert "water_density_kg_m3" not in checked["environment"]  # recorded only
    offline = missions.offline_mission(project["mission"], "thrusters", 8)
    assert offline.phases[-1].duration_s == 50 and offline.phases[0].water_density_kg_m3 == 1025
    bad = copy.deepcopy(mission)
    bad["phases"][0]["equipment"] = {"light_1": "DIM"}
    assert op(server, view, "mission.update", mission=bad)[0] == 422
    bad["phases"][0] = {
        **mission["phases"][0],
        "objective": {"type": "depth", "depth_m": 3, "depth_change_m": 1, "speed_m_s": 0.2},
        "equipment": {},
    }
    assert op(server, view, "mission.update", mission=bad)[0] == 422


def test_renaming_a_device_updates_the_mission(server):
    view = new_project(server)
    mission = copy.deepcopy(view["project"]["mission"])
    mission["phases"][0]["equipment"] = {"light_1": "ACTIVE"}
    view = ok(server, view, "mission.update", mission=mission)
    view = ok(server, view, "equipment.rename", name="light_1", new_name="front_light")
    assert view["project"]["mission"]["phases"][0]["equipment"] == {"front_light": "ACTIVE"}


# ---------------------------------------------------------------- simulation seam


def test_manual_commands_are_forwarded_to_the_native_handle(server):
    view = new_project(server)
    view = scenario(server, view)
    pid = view["project"]["id"]
    status, ready = post(server, f"/api/projects/{pid}/readiness", {})
    assert status == 200 and ready["ready"], ready["blocking"]
    status, session = post(server, f"/api/projects/{pid}/simulate", {"mode": "manual"})
    assert status == 200 and session["state"] == "running"
    job = FakeLauncher.jobs[-1]
    assert job["mode"] == "manual" and job["project_id"] == pid and "mission" not in job
    assert not any("Sonar" in s["sensor_type"] for s in job["scenario"]["agents"][0]["sensors"])
    status, out = post(
        server, "/api/sim/command", {"type": "manual", "axes": {"surge": 2, "yaw": -0.25}}
    )
    assert status == 200 and FakeLauncher.handles[-1].sent[-1] == {
        "type": "manual",
        "axes": {"surge": 1.0, "sway": 0.0, "heave": 0.0, "yaw": -0.25},
    }
    assert post(server, "/api/sim/command", {"type": "manual", "axes": {"surge": "nan"}})[0] == 422
    assert (
        post(server, "/api/sim/command", {"type": "manual", "axes": {"surge": 10**400}})[0] == 422
    )
    long_name = {"type": "state", "component": "x" * 500, "state": "ACTIVE"}
    assert post(server, "/api/sim/command", long_name)[0] == 422
    assert (
        post(
            server, "/api/sim/command", {"type": "state", "component": "light_1", "state": "ACTIVE"}
        )[0]
        == 200
    )
    assert (
        post(server, "/api/sim/command", {"type": "state", "component": "light_1", "state": "DIM"})[
            0
        ]
        == 422
    )
    assert (
        post(server, f"/api/projects/{pid}/simulate", {"mode": "auto"})[0] == 409
    )  # one at a time
    status, stopped = post(server, "/api/sim/stop", {})
    assert FakeLauncher.handles[-1].sent[-1] == {"type": "stop"}
    time.sleep(0.2)
    assert get(server, "/api/sim/status")[1]["state"] == "stopped"
    status, session = post(server, f"/api/projects/{pid}/simulate", {"mode": "auto"})
    assert (
        status == 200
        and FakeLauncher.jobs[-1]["mission"]["phases"][0]["objective"]["type"] == "depth"
    )
    post(server, "/api/sim/stop", {})


def test_manual_commands_cross_the_real_udp_channel(tmp_path):
    from holoenergy.native.launcher import LauncherSettings, NativeLauncher

    def factory(settings):
        return NativeLauncher(
            LauncherSettings(
                holoocean_python=sys.executable,
                runs_dir=str(settings["runs_dir"]),
                runner_module="tests.native_fake_runner",
                check_instances=False,
            )
        )

    with DashboardServer(0, 0, workspace=tmp_path, native_launcher=factory) as srv:
        view = new_project(srv)
        view = scenario(srv, view)
        status, session = post(
            srv, f"/api/projects/{view['project']['id']}/simulate", {"mode": "manual"}
        )
        if status == 422 and "another HoloEnergy native run" in str(session):
            pytest.skip("a real native run holds the machine-wide launcher lock (never forced)")
        assert status == 200, session
        deadline = time.monotonic() + 30
        while get(srv, "/api/sim/status")[1]["state"] != "running" and time.monotonic() < deadline:
            time.sleep(0.1)
        for _ in range(50):
            if post(srv, "/api/sim/command", {"type": "manual", "axes": {"surge": 0.5}})[0] == 200:
                break
            time.sleep(0.1)
        post(srv, "/api/sim/stop", {})
        while (
            get(srv, "/api/sim/status")[1]["state"] not in ("stopped", "completed", "failed")
            and time.monotonic() < deadline
        ):
            time.sleep(0.2)
        run_id = get(srv, "/api/sim/status")[1]["run_id"]
        lines = (srv.runs_dir / run_id / "commands.jsonl").read_text(encoding="utf-8").splitlines()
        added = ("received_s", "seq")  # stamped by the fake runner / the native handle
        commands = [{k: v for k, v in json.loads(line).items() if k not in added} for line in lines]
        assert {
            "type": "manual",
            "axes": {"surge": 0.5, "sway": 0.0, "heave": 0.0, "yaw": 0.0},
        } in commands
        assert commands[-1] == {"type": "stop"}


def test_live_store_keeps_the_native_block():
    from holoenergy.dashboard.store import DashboardStore

    store = DashboardStore()
    native = {
        "phase": "transit",
        "phase_index": 1,
        "phases_total": 4,
        "actuators": {"V1": {"command_N": 2.0, "applied_N": 1.5, "power_W": 3.0}},
    }
    store.accept(
        {
            "schema_version": 1,
            "event": "sample",
            "energy": {
                "time_s": 1.0,
                "soc": 0.5,
                "power_sensors_W": 1,
                "power_compute_W": 2,
                "power_auxiliary_W": 3,
            },
            "native": native,
        }
    )
    snap = store.snapshot()
    assert snap["native"] == native and snap["derived"] == {
        "power_equipment_W": 6,
        "soc_percent": 50.0,
        "phase": None,
    }


# ---------------------------------------------------------------- offline runs, results, comparison


def _wait_job(server, job):
    deadline = time.monotonic() + 120
    while job["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.1)
        job = get(server, f"/api/job/{job['job_id']}")[1]
    assert job["status"] == "done", job
    return job


def test_offline_analysis_equals_python_and_comparison_is_integrated(server, tmp_path):
    view = new_project(server, robot="custom")
    mission = copy.deepcopy(view["project"]["mission"])
    mission["phases"] = [
        {
            "name": "hold",
            "objective": {"type": "hold"},
            "transition": {"type": "time", "duration_s": 20},
            "equipment": {},
            "offline": {"thrust_N": [10, 10, 2, 2]},
        },
        {
            "name": "drift",
            "objective": {"type": "drift"},
            "transition": {"type": "time", "duration_s": 10},
            "equipment": {"dvl": "OFF"},
        },
    ]
    view = ok(server, view, "mission.update", mission=mission)
    pid = view["project"]["id"]
    job = _wait_job(server, post(server, f"/api/projects/{pid}/offline", {"label": "a"})[1])
    project = view["project"]
    expected = run_scenario(
        load_config(data=project["robot"]["document"]),
        missions.offline_mission(project["mission"], "thrusters", 4),
        tmp_path / "py",
    )
    report = job["result"]["report"]
    assert report["terminal_energy_Wh"] == pytest.approx(expected.terminal_energy_Wh, rel=1e-12)
    assert report["project_id"] == pid and report["source"] == "offline"
    status, result = get(server, f"/api/result/{job['run_id']}.json")
    tiles = {t["key"]: t for t in result["view"]["tiles"]}
    scale = {"Wh": 1.0, "mWh": 1e-3, "kWh": 1e3}[tiles["energy"]["unit"]]
    assert tiles["energy"]["value"] * scale == pytest.approx(expected.terminal_energy_Wh)
    assert result["view"]["provenance"]["label"] == "offline (no HoloOcean dynamics)"
    assert result["view"]["provenance"]["prescribed"] == [
        {"phase": "hold", "kind": "thrust", "values": [10, 10, 2, 2]},
        {"phase": "drift", "kind": "thrust", "values": []},
    ]
    assert [r["label"] for r in result["view"]["breakdowns"]["actuator"]["rows"]] == [
        "H1",
        "H2",
        "V1",
        "V2",
    ]
    # A variant without the DVL, run and compared from the first project's Results.
    status, variant = post(server, f"/api/projects/{pid}/duplicate", {"name": "no dvl"})
    variant = ok(server, variant, "equipment.remove", name="dvl")
    other = _wait_job(
        server, post(server, f"/api/projects/{variant['project']['id']}/offline", {"label": "b"})[1]
    )
    family = get(server, f"/api/projects/{pid}/runs")[1]["runs"]
    assert {r["file"] for r in family} >= {f"{job['run_id']}.json", f"{other['run_id']}.json"}
    status, cmp = post(
        server,
        "/api/compare/runs",
        {
            "a": f"{job['run_id']}.json",
            "b": f"{other['run_id']}.json",
            "min_grade": "B",
            "dynamics_policy": "strict",
        },
    )
    assert status == 200 and cmp["verdict"] in (
        "A_LOWER_SUPPORTED",
        "B_LOWER_SUPPORTED",
        "RANKING_NOT_SUPPORTED",
    )
    assert cmp["conclusion"] and cmp["feasibility"]["a"]["verdict"] in (
        "SUPPORTED_PASS",
        "SUPPORTED_FAIL",
        "INDETERMINATE",
    )
    # Removing a device is a configuration change, not a different mission.
    assert cmp["same_mission"] and cmp["caveats"] == []
    assert "like-for-like" not in cmp["conclusion"]
    assert all(r["percent"] is None for r in cmp["rows"] if not r["b"])
    energy = next(r for r in cmp["rows"] if r["label"] == "Total energy")
    assert energy["difference"] == pytest.approx(
        report["terminal_energy_Wh"] - other["result"]["report"]["terminal_energy_Wh"]
    )
    assert (
        post(
            server,
            "/api/compare/runs",
            {
                "a": f"{job['run_id']}.json",
                "b": f"{other['run_id']}.json",
                "dynamics_policy": "loose",
            },
        )[0]
        == 422
    )


def test_results_show_missing_values_as_unavailable_and_break_gaps():
    from holoenergy.dashboard.api.results import breakdowns, chart_series, evidence_view, tiles

    report = {
        "terminal_energy_Wh": 2.0,
        "duration_s": 10.0,
        "soc_final": None,
        "category_energy_Wh": {"propulsion": 1.5, "converters": -1.2e-16},
        "device_energy_Wh": {},
        "evidence": {"share_percent": {"A": 100.0, "D": -2.0e-15}},
    }
    shown = {t["key"]: t for t in tiles(report, [])}
    assert shown["soc"]["text"] == "unavailable" and shown["peak"]["text"] == "unavailable"
    rows = {r["label"]: r for r in breakdowns(report)["subsystem"]["rows"]}
    assert rows["Sensors"]["text"] == "unavailable" and rows["Sensors"]["value"] is None
    assert rows["Converter losses"]["value"] == 0.0  # residue shown as 0, never -1e-16
    assert evidence_view(report)["shares"][3]["percent"] == 0.0
    samples = [{"time_s": t, "power_total_W": 5.0} for t in (0.0, 0.1, 0.2, 5.0, 5.1)]
    series = chart_series(samples)
    assert (
        series["gaps"] == 1 and None in series["time_s"] and series["power_equipment_W"][0] is None
    )


def test_default_mission_turns_lights_and_camera_on_for_inspection_and_lights_off_after(server):
    status, view = post(server, "/api/projects", {"name": "states", "robot": "bluerov2-heavy"})
    assert status == 200
    phases = {p["name"]: p for p in view["project"]["mission"]["phases"]}
    on = phases["inspection"]["equipment"]
    assert any(n.startswith("light") for n in on) and any("camera" in n for n in on)
    assert set(on.values()) == {"ACTIVE"}
    off = phases["return"]["equipment"]
    assert off and all(n.startswith("light") and v == "OFF" for n, v in off.items())


def test_offline_job_can_be_cancelled_and_saves_nothing(server):
    view = new_project(server, robot="custom", name="cancel me")
    mission = copy.deepcopy(view["project"]["mission"])
    mission["phases"] = [
        {
            "name": "long hold",
            "objective": {"type": "hold"},
            "transition": {"type": "time", "duration_s": 1500},
            "equipment": {},
            "offline": {"thrust_N": [5, 5, 0, 0]},
        }
    ]
    view = ok(server, view, "mission.update", mission=mission)
    pid = view["project"]["id"]
    status, job = post(server, f"/api/projects/{pid}/offline", {"label": "to-cancel"})
    assert status == 200 and job["status"] == "running"
    status, out = post(server, f"/api/job/{job['job_id']}/cancel", {})
    assert status == 200 and out["status"] in ("running", "cancelled")
    deadline = time.monotonic() + 30
    while out["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.1)
        out = get(server, f"/api/job/{job['job_id']}")[1]
    assert out["status"] == "cancelled" and "nothing was saved" in out["message"]
    assert get(server, f"/api/projects/{pid}")[1]["runs"] == []
    status, unknown = post(server, "/api/job/0000000000000000/cancel", {})
    assert status == 404


def test_readiness_is_computed_once_per_project_content(server, monkeypatch):
    from holoenergy.dashboard import routes

    calls = []
    real = routes.readiness.readiness
    monkeypatch.setattr(routes.readiness, "readiness", lambda *a: calls.append(1) or real(*a))
    view = scenario(server, new_project(server, name="readiness cache"))
    unique = {**view["project"]["mission"], "name": f"cache-{time.monotonic_ns()}"}
    view = ok(server, view, "mission.update", mission=unique)  # content no other test has
    pid = view["project"]["id"]
    first = post(server, f"/api/projects/{pid}/readiness", {})[1]
    again = post(server, f"/api/projects/{pid}/readiness", {})[1]
    assert len(calls) == 1 and again["ready"] == first["ready"]
    assert again["session"]["state"] in ("idle", "completed", "stopped", "failed")
    mission = {**view["project"]["mission"], "name": f"renamed-{time.monotonic_ns()}"}
    ok(server, view, "mission.update", mission=mission)
    changed = post(server, f"/api/projects/{pid}/readiness", {})[1]
    assert len(calls) == 2 and changed["cached"] != first["cached"]


def _free_port():
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _FakeEngine:
    """A TCP server that answers holo_desert's HEALTH command like an engine. ``close`` stops
    it on every platform (on Linux closing a listening socket does not wake ``accept``)."""

    def __init__(self, port):
        import socket
        import threading

        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", port))
        self.srv.listen()
        self.srv.settimeout(0.1)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        import socket

        while not self.stop.is_set():
            try:
                conn, _ = self.srv.accept()
            except (TimeoutError, socket.timeout):
                continue
            except OSError:
                return
            with conn:
                conn.recv(64)
                conn.sendall(b'{"event": "health", "release": "test"}' + b"\n")

    def close(self):
        self.stop.set()
        self.thread.join(timeout=5)
        self.srv.close()


def test_desert_readiness_follows_the_engine_and_the_piloting_choice(server, monkeypatch):
    """The engine check is live (an engine started after the first check unblocks the run
    without any project change), and piloting without messages needs no engine."""
    from holoenergy.dashboard import routes

    monkeypatch.setattr(routes, "ENGINE_PROBE_TTL_S", 0.0)
    port = _free_port()
    view = scenario(server, new_project(server, name=f"desert-{port}"))
    view = ok(server, view, "equipment.add", kind="modem", key="evologics-s2cm-18-34-1000m")
    comms = {"enabled": True, "modem": "modem", "port": port, "destination_m": [30, 0, -5]}
    view = ok(server, view, "mission.update", mission={**view["project"]["mission"],
                                                       "communications": comms})  # fmt: skip
    pid = view["project"]["id"]

    def desert_blocked():
        out = post(server, f"/api/projects/{pid}/readiness", {})[1]
        return any("DESERT engine" in b["summary"] for b in out["blocking"])

    assert desert_blocked()
    engine = _FakeEngine(port)
    try:
        assert not desert_blocked()  # same project, engine now answering
    finally:
        engine.close()
    assert desert_blocked()  # and the other way round
    pilot = {**view["project"]["mission"], "mode": "pilot",
             "communications": {**comms, "during_piloting": False}}  # fmt: skip
    ok(server, view, "mission.update", mission=pilot)
    assert not desert_blocked()  # piloting without messages: DESERT is not contacted


def test_parallel_ops_on_one_project_all_persist_and_delete_is_final(server):
    """B1: six simultaneous equipment.add each persist (per-project lock around the
    read-modify-write); an op racing a delete never resurrects the project."""
    from concurrent.futures import ThreadPoolExecutor

    view = new_project(server, name="concurrency")
    pid = view["project"]["id"]
    before = len(view["equipment"]["installed"])
    item = next(i for i in get(server, "/api/reference")[1]["catalogue"]["items"])

    def add(_):
        return op(server, view, "equipment.add", kind=item["kind"], key=item["id"])[0]

    with ThreadPoolExecutor(max_workers=6) as pool:
        assert list(pool.map(add, range(6))) == [200] * 6
    assert len(get(server, f"/api/projects/{pid}")[1]["equipment"]["installed"]) == before + 6

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(add, 0) for _ in range(3)]
        deleted = pool.submit(post, server, f"/api/projects/{pid}/delete", {})
        [f.result() for f in futures]
        assert deleted.result()[0] == 200
    assert get(server, f"/api/projects/{pid}")[0] == 404
    assert pid not in {p["id"] for p in get(server, "/api/projects")[1]["projects"]}


def test_malformed_import_is_refused_and_a_bad_file_never_breaks_the_listing(server):
    """B2: an export with robot.derived_from = ["x"] is refused before saving; a corrupt
    project file on disk is flagged in the listing instead of making it fail for everyone."""
    view = new_project(server, name="to export")
    exported = post(server, f"/api/projects/{view['project']['id']}/export", {"kind": "project"})
    data = copy.deepcopy(exported[1]["json"])
    data["robot"]["derived_from"] = ["x"]
    status, out = post(server, "/api/projects/import", {"text": json.dumps(data)})
    assert status == 422 and "derived_from" in json.dumps(out)
    folder = server.workspace / "projects"
    (folder / "p-0123456789ab.json").write_text("{not json", encoding="utf-8")
    broken = {**exported[1]["json"], "id": "p-ba9876543210"}
    broken["robot"] = {**broken["robot"], "derived_from": ["x"]}
    (folder / "p-ba9876543210.json").write_text(json.dumps(broken), encoding="utf-8")
    try:
        status, listing = get(server, "/api/projects")
        assert status == 200
        flags = {p["id"]: p["invalid"] for p in listing["projects"]}
        assert flags["p-0123456789ab"] is True and flags["p-ba9876543210"] is True
        assert flags[view["project"]["id"]] is False
    finally:
        (folder / "p-0123456789ab.json").unlink()
        (folder / "p-ba9876543210.json").unlink()


def test_runs_differing_only_in_forces_compare_like_for_like(server):
    """C9: two runs of one mission whose prescribed thrust differs are the same mission (the
    forces are what is compared, said in plain words); residues of a few 1e-12 Wh are 0 with
    no percentage; an open evidence interval is explained, not printed as 'open to open'."""
    from holoenergy.dashboard.api.comparison import compare_runs, interval_text

    view = new_project(server, robot="custom")
    mission = copy.deepcopy(view["project"]["mission"])
    mission["phases"] = [
        {
            "name": "hold",
            "objective": {"type": "hold"},
            "transition": {"type": "time", "duration_s": 20},
            "equipment": {},
            "offline": {"thrust_N": [10, 10, 2, 2]},
        }
    ]
    view = ok(server, view, "mission.update", mission=mission)
    pid = view["project"]["id"]
    first = _wait_job(server, post(server, f"/api/projects/{pid}/offline", {"label": "f10"})[1])
    mission["phases"][0]["offline"] = {"thrust_N": [20, 20, 2, 2]}
    ok(server, view, "mission.update", mission=mission)
    second = _wait_job(server, post(server, f"/api/projects/{pid}/offline", {"label": "f20"})[1])
    status, cmp = post(
        server,
        "/api/compare/runs",
        {"a": f"{first['run_id']}.json", "b": f"{second['run_id']}.json"},
    )
    assert status == 200, cmp
    assert cmp["same_mission"] and cmp["same_propulsion"] is False
    assert cmp["caveats"] == [] and "like-for-like" not in cmp["conclusion"]
    assert "differ" not in cmp["conclusion"]
    # Regression: the strict dynamics policy reaches the ranking, not only the label.
    body = {"a": f"{first['run_id']}.json", "b": f"{second['run_id']}.json"}
    status, strict = post(server, "/api/compare/runs", {**body, "dynamics_policy": "strict"})
    assert status == 200, strict
    assert strict["policy"]["dynamics_policy"] == "strict"
    assert strict["verdict"] in ("RANKING_NOT_SUPPORTED", "NO_DIFFERENCE")
    assert cmp["verdict"] != strict["verdict"]
    # Converter-loss residues (2e-9 vs 2.8e-8 Wh in a run of a few Wh) once read "-92.9 %".
    a, b = first["result"]["report"], second["result"]["report"]
    a["category_energy_Wh"] = {**a["category_energy_Wh"], "converters": 2.0e-9}
    b["category_energy_Wh"] = {**b["category_energy_Wh"], "converters": 2.8e-8}
    row = next(r for r in compare_runs(a, b)["rows"] if r["label"] == "Converter losses")
    assert row["a"] == 0 and row["b"] == 0 and row["percent"] is None
    assert "no published bound" in interval_text(None, None)
    assert "open" not in interval_text(1.0, 2.0)
    assert interval_text(-0.5, None).startswith("at least -0.5 Wh, with no upper bound")


def test_readiness_and_warnings_are_worded_without_internal_identifiers(server):
    """C13: no 'pack bus', no '5-5 V', no evidence identifiers such as 'simulator_literal'
    and no raw configuration keys in what the application prints; the engine's own text is
    kept as technical detail."""
    from holoenergy.dashboard.api.wording import plain

    view = new_project(server)
    scenario(server, view)
    view = ok(
        server,
        view,
        "equipment.custom",
        name="sensor_5v",
        category="auxiliary",
        states=[{"state": "ACTIVE", "power_W": 1.5}],
        supply_V=[5, 5],
    )
    status, ready = post(server, f"/api/projects/{view['project']['id']}/readiness", {})
    assert status == 200, ready
    # Round 4: the 5 V part is fed through a converter at once, so no supply mismatch is
    # left to report; limits and background go to the run's technical notes.
    issues = ready["attention"] + ready["limits"] + ready["technical"]
    text = json.dumps(ready)
    assert not any("sensor_5v requires" in i["message"] for i in issues)
    assert "pack bus" not in text and "5-5 V" not in text and "simulator_literal" not in text
    assert plain("sensor_5v requires 5-5 V; the pack bus spans 12-16.8 V") == (
        "sensor_5v requires 5 V; the battery pack spans 12-16.8 V"
    )
    assert plain("placeholder: battery.capacity_temperature_curve") == (
        "Placeholder value, not calibrated: battery: capacity temperature curve"
    )
