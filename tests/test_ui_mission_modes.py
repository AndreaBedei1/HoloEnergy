"""Mission modes (pilot / plan / ready scenario), the ready scenarios, the live HoloOcean view for
application runs, HoloOcean's own environment values, and the Simulation stage without the
offline analysis.

API tests run everywhere; browser tests drive the real server with the enforced CSP (skipped
when Playwright or Chromium is missing). HoloOcean is never started: the launcher is a fake
that records the jobs; the ready scenarios are checked by the real native launcher's offline
validation (no process).
"""

import json
import math
import os
import re
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from holoenergy.dashboard.api import missions, presets, projects, simulation
from holoenergy.dashboard.server import DashboardServer
from holoenergy.native import backend
from holoenergy.native.launcher import LauncherSettings, NativeLauncher


def _configured_package():
    try:
        return backend.resolve_binary()[1]
    except backend.BackendError:
        return Path("holoocean-package-not-configured")


PACKAGE = _configured_package()
SCENARIO_FILE = {
    "Dam": "Dam-Hovering.json",
    "OpenWater": "OpenWater-Hovering.json",
    "PierHarbor": "PierHarbor-Hovering.json",
    "SimpleUnderwater": "SimpleUnderwater-Hovering.json",
}


class FakeHandle:
    def __init__(self):
        # One folder per run, as the real launcher gives (a live-view frame left by one test
        # must not show up in the next run).
        FakeHandle.count = getattr(FakeHandle, "count", 0) + 1
        self.run_id, self.sent, self.state = f"fake-run-{FakeHandle.count}", [], "running"

    def status(self):
        return {"state": self.state, "phase": "approach", "sim_time_s": 1.0}

    def send(self, command):
        self.sent.append(command)

    def stop(self, timeout=60):
        self.state = "stopped"


class FakeLauncher:
    jobs, handles = [], []

    def __init__(self, settings):
        pass

    def validate(self, job):
        return {}

    def start(self, job):
        FakeLauncher.jobs.append(job)
        FakeLauncher.handles.append(FakeHandle())
        return FakeLauncher.handles[-1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    with DashboardServer(
        0, 0, workspace=tmp_path_factory.mktemp("ws"), native_launcher=FakeLauncher
    ) as srv:
        yield srv


def call(server, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        server.url + path.lstrip("/"), data=data, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


def new_project(server, robot="bluerov2-heavy"):
    status, view = call(server, "/api/projects", {"name": "modes", "robot": robot})
    assert status == 200
    return view["project"]["id"]


def stop_session(server):
    if call(server, "/api/sim/status")[1].get("state") in ("starting", "running"):
        call(server, "/api/sim/stop", {})
        time.sleep(0.2)


# ---------------------------------------------------------------- ready scenarios (data)


def test_four_ready_scenarios_in_the_requested_worlds_with_sources():
    rows = {p["id"]: p for p in presets.presets()}
    assert {k: v["world"] for k, v in rows.items()} == {
        "dam-inspection": "Dam",
        "seabed-survey": "OpenWater",
        "pier-inspection": "PierHarbor",
        "out-and-back": "SimpleUnderwater",
    }
    for item in rows.values():
        assert set(item["sources"]) == {"start", "world_bounds", "waypoints"}
        assert SCENARIO_FILE[item["world"]] in item["sources"]["start"]
        # Each scenario was flown natively: the verification names the run and its outcome.
        assert item["verified"] is True
        assert re.search(r"native runs? .*2026\d{4}-\d{6}", item["verification"])  # run ids
        assert "no contact" in item["verification"] and "clearance" in item["verification"]
        assert "all phases ended on arrival" in item["verification"]
        text = json.dumps(item)
        assert "2.3" not in text  # no simulator version in what the Mission stage shows


@pytest.mark.parametrize("preset_id", presets.preset_ids())
def test_ready_scenario_route_stays_inside_its_world(preset_id):
    item = presets.preset(preset_id)
    low, high = item["world_bounds"]["env_min"], item["world_bounds"]["env_max"]
    points = presets.route(item)
    assert len(points) >= 3
    for point in points:
        assert all(lo < v < hi for v, lo, hi in zip(point, low, high, strict=True)), point
        assert point[2] < 0  # under water
    start = item["start"]["location"]
    # Modest paths around the start: every point within 60 m of it, total under 150 m.
    assert max(math.dist(start, p) for p in points) < 60
    assert presets.catalogue()[presets.preset_ids().index(preset_id)]["route_m"] < 150


@pytest.mark.skipif(not PACKAGE.is_dir(), reason="HoloOcean package not on this machine")
@pytest.mark.parametrize("preset_id", presets.preset_ids())
def test_ready_scenario_start_and_bounds_match_the_holoocean_package(preset_id):
    item = presets.preset(preset_id)
    config = json.loads((PACKAGE / "config.json").read_text(encoding="utf-8"))
    world = next(w for w in config["worlds"] if w["name"] == item["world"])
    assert item["world_bounds"] == {"env_min": world["env_min"], "env_max": world["env_max"]}
    scenario = json.loads((PACKAGE / SCENARIO_FILE[item["world"]]).read_text(encoding="utf-8"))
    agent = scenario["agents"][0]
    assert item["start"]["location"] == [float(v) for v in agent["location"]]
    assert item["start"]["rotation"] == [float(v) for v in agent["rotation"]]


@pytest.mark.parametrize("preset_id", presets.preset_ids())
def test_ready_scenario_passes_the_native_launcher_with_sensors_off(preset_id, tmp_path):
    project = projects.new_project("x", "bluerov2-heavy")
    mission = projects.refit_mission(project, presets.preset_mission(project, preset_id))
    project = {**project, "mission": mission}
    assert mission["mode"] == "preset" and mission["preset"] == preset_id
    assert mission["communications"] == {"enabled": False}
    first = mission["phases"][0]["equipment"]
    assert first == {"camera": "OFF", "light_1": "OFF", "light_2": "OFF"}  # capture only
    assert all(not p["equipment"] for p in mission["phases"][1:])
    manager = simulation.SimulationManager(tmp_path, 9999, launcher_factory=None)
    job = manager.build_job(project, "auto")
    assert job["show_viewport"] is False and job["realtime"] is True and job["live_view"] is True
    checked = NativeLauncher(LauncherSettings(runs_dir=str(tmp_path))).validate(job)
    sensors = {s["sensor_type"] for s in checked["scenario"]["agents"][0]["sensors"]}
    # No camera, no sonar; the runner adds only the host-side capture of the live view.
    assert sensors == {"PoseSensor", "VelocitySensor", "DynamicsSensor"}
    assert any("ViewportCapture 'LiveView'" in note for note in checked["scenario_notes"])
    assert checked["scenario"]["ticks_per_sec"] == 100
    assert checked["scenario"]["world"] == presets.preset(preset_id)["world"]


# ---------------------------------------------------------------- API


def test_preset_endpoint_replaces_world_and_phases_and_mode_is_validated(server):
    pid = new_project(server)
    status, view = call(server, f"/api/projects/{pid}/preset", {"preset": "pier-inspection"})
    assert status == 200
    mission = view["project"]["mission"]
    assert mission["scenario"]["world"] == "PierHarbor"
    assert mission["scenario"]["location"] == [486.0, -632.0, -12.0]
    assert [p["name"] for p in mission["phases"]][0] == "to_the_pier"
    assert call(server, f"/api/projects/{pid}/preset", {"preset": "nope"})[0] == 404
    bad = call(
        server,
        f"/api/projects/{pid}/op",
        {"op": "mission.update", "args": {"mission": {"mode": "x"}}},
    )
    assert bad[0] == 422
    status, view = call(
        server,
        f"/api/projects/{pid}/op",
        {"op": "mission.update", "args": {"mission": {"mode": "pilot"}}},
    )
    assert status == 200 and view["project"]["mission"]["mode"] == "pilot"
    assert view["project"]["mission"]["preset"] is None
    ref = call(server, "/api/reference")[1]
    assert [p["id"] for p in ref["scenario_presets"]] == presets.preset_ids()


def test_application_runs_keep_holoocean_hidden_and_show_it_live_unless_turned_off(server):
    pid = new_project(server)
    call(server, f"/api/projects/{pid}/preset", {"preset": "out-and-back"})
    stop_session(server)
    assert call(server, f"/api/projects/{pid}/simulate", {"mode": "auto"})[0] == 200
    job = FakeLauncher.jobs[-1]
    assert job["show_viewport"] is False and job["mode"] == "automatic"
    assert job["realtime"] is True and job["live_view"] is True
    stop_session(server)
    assert (
        call(server, f"/api/projects/{pid}/simulate", {"mode": "auto", "viewport": False})[0] == 200
    )
    job = FakeLauncher.jobs[-1]
    assert job["show_viewport"] is False and job["realtime"] is False and job["live_view"] is False
    stop_session(server)
    assert (
        call(server, f"/api/projects/{pid}/simulate", {"mode": "manual", "viewport": False})[0]
        == 200
    )
    job = FakeLauncher.jobs[-1]
    assert job["show_viewport"] is False and job["live_view"] is True  # piloting: always live
    stop_session(server)
    assert (
        call(server, f"/api/projects/{pid}/simulate", {"mode": "auto", "viewport": "yes"})[0] == 422
    )


def test_environment_fields_carry_holoocean_defaults_and_plain_hints():
    fields = missions.environment_labels()
    assert fields["current_speed_m_s"]["default"] == 0.0
    assert fields["current_direction_deg"]["default"] == 0.0
    # Fixed at 997 kg/m^3 in HoloOcean (HolodeckBuoyantAgent.h) and used by no energy model.
    assert "water_density_kg_m3" not in fields
    assert fields["water_temperature_C"]["default"] is None  # not simulated by HoloOcean
    assert "does not simulate" in fields["water_temperature_C"]["hint"]
    for spec in fields.values():
        assert "offline" not in spec["hint"].lower() and len(spec["hint"]) < 140


# ---------------------------------------------------------------- browser

if os.environ.get("HOLOENERGY_REQUIRE_BROWSER") == "1":
    import importlib

    playwright = importlib.import_module("playwright.sync_api")
else:
    playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            if os.environ.get("HOLOENERGY_REQUIRE_BROWSER") == "1":
                pytest.fail(f"Chromium for Playwright is required but not installed: {exc}")
            pytest.skip(f"Chromium for Playwright is not installed: {exc}")
        yield b
        b.close()


def open_page(browser, server, pid, stage, width=1280):
    page = browser.new_page(viewport={"width": width, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on(  # script errors and CSP violations, as in test_ui_playwright.py
        "console",
        lambda m: (
            errors.append(m.text)
            if m.type == "error" and "Content Security Policy" in m.text
            else None
        ),
    )
    page.goto(f"{server.url}#/p/{pid}/{stage}")
    page.wait_for_selector("#page-h")
    return page, errors


def until(page, expression, timeout=15_000):
    deadline = time.monotonic() + timeout / 1000
    while not page.evaluate(expression):
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {expression}")
        page.wait_for_timeout(50)


def saved(page):
    until(page, "document.querySelector('#save-state').textContent === 'Saved'")
    page.wait_for_timeout(150)


def mission_of(server, pid):
    return call(server, f"/api/projects/{pid}")[1]["project"]["mission"]


def test_three_ways_to_run_switch_the_mission_page_and_persist(browser, server):
    pid = new_project(server)
    page, errors = open_page(browser, server, pid, "mission")
    cards = page.locator("#mission-mode .mode-card")
    assert cards.count() == 3
    assert page.locator("[data-mode=plan][aria-pressed=true]").count() == 1
    assert page.locator("#phases").count() == 1 and page.locator("#presets").count() == 0
    page.click("[data-action=set-mode][data-mode=pilot]")
    page.wait_for_selector("#pilot-next")
    assert page.locator("#phases").count() == 0 and page.locator("#scenario").count() == 1
    assert mission_of(server, pid)["mode"] == "pilot"
    page.click("[data-action=set-mode][data-mode=preset]")
    page.wait_for_selector("#presets")
    assert page.locator(".preset-card").count() == 4
    assert page.locator(".preset-card svg.route-map").count() == 4
    page.click("[data-action=set-mode][data-mode=plan]")
    page.wait_for_selector("#phases")
    assert mission_of(server, pid)["mode"] == "plan"
    assert errors == []
    page.close()


def test_planned_route_letters_points_a_b_c(browser, server):
    pid = new_project(server)
    fields = {"world": "SimpleUnderwater", "agent_type": "BlueROV2", "location": [0, 0, -5]}
    call(
        server,
        f"/api/projects/{pid}/op",
        {"op": "mission.scenario", "args": {"action": "create", "fields": fields}},
    )
    page, errors = open_page(browser, server, pid, "mission")
    page.wait_for_selector("#plan-route svg.route-map")
    letters = page.locator(".route-list .rt-letter").all_inner_texts()
    assert letters == ["A", "B", "C", "D"]  # start, descend, transit, return
    assert page.locator("#phase-1 .rt-reach").inner_text().strip().endswith("C")
    assert errors == []
    page.close()


def test_communications_appear_only_with_a_modem_persist_and_go_with_it(browser, server):
    pid = new_project(server)
    page, errors = open_page(browser, server, pid, "mission")
    page.wait_for_selector("#phases")
    assert page.locator("#communications").count() == 0  # no modem: no section, no DESERT
    op = {"op": "equipment.add", "args": {"kind": "modem", "key": "evologics-s2cm-18-34-1000m"}}
    assert call(server, f"/api/projects/{pid}/op", op)[0] == 200
    page.reload()
    page.wait_for_selector("#communications")
    assert page.locator("#com-form").count() == 0  # optional: off until the user turns it on
    page.check("#com-on")
    saved(page)
    page.wait_for_selector("#com-form")
    page.fill("#com-size", "64")
    page.fill("#com-interval", "5")
    page.fill("#com-dx", "12")
    page.uncheck("#com-form input[name=phase][value=inspection]")
    page.click("#com-form button[type=submit]")
    saved(page)
    page.reload()
    page.wait_for_selector("#com-form")
    assert page.input_value("#com-size") == "64" and page.input_value("#com-dx") == "12"
    comms = mission_of(server, pid)["communications"]
    assert comms["enabled"] and comms["message_bytes"] == 64 and comms["interval_s"] == 5
    assert comms["destination_m"][0] == 12 and "inspection" not in comms["active_phases"]
    project = call(server, f"/api/projects/{pid}")[1]["project"]
    job = simulation.communications_job(project, "auto")
    assert job["modem"] == comms["modem"] and job["destination_m"] == comms["destination_m"]
    assert job["active_phases"] == ["descend", "transit", "return"]
    # Removing the last modem hides the section and leaves nothing for the runner.
    op = {"op": "equipment.remove", "args": {"name": comms["modem"]}}
    assert call(server, f"/api/projects/{pid}/op", op)[0] == 200
    page.reload()
    page.wait_for_selector("#phases")
    assert page.locator("#communications").count() == 0
    assert mission_of(server, pid)["communications"] == {"enabled": False}
    project = call(server, f"/api/projects/{pid}")[1]["project"]
    assert simulation.communications_job(project, "auto") is None
    assert errors == []
    page.close()


def test_ready_scenario_is_applied_and_run_it_starts_with_the_live_view(browser, server):
    stop_session(server)
    pid = new_project(server)
    fields = {"world": "SimpleUnderwater", "agent_type": "BlueROV2", "location": [0, 0, -5]}
    call(
        server,
        f"/api/projects/{pid}/op",
        {"op": "mission.scenario", "args": {"action": "create", "fields": fields}},
    )
    page, errors = open_page(browser, server, pid, "mission")
    page.click("[data-action=set-mode][data-mode=preset]")
    page.click("[data-action=use-preset][data-preset=dam-inspection]")
    page.wait_for_selector("#dialog[open]")  # replaces the user's own world and phases: asked
    page.click("#dialog [type=submit]")
    page.wait_for_selector("#preset-chosen")
    mission = mission_of(server, pid)
    assert mission["scenario"]["world"] == "Dam" and mission["preset"] == "dam-inspection"
    # A verified scenario carries no badge; only an unverified one is flagged.
    assert "to be verified" not in page.inner_text("#preset-chosen")
    # One fact per line (world, vehicle and start, phases, devices), no separator dots.
    facts = page.locator("#preset-chosen .pch-facts li").all_inner_texts()
    assert len(facts) == 4 and facts[0] == "Dam world" and facts[2].startswith("5 phases")
    assert "·" not in page.inner_text("#preset-chosen")
    # The Mission page sets the mission only; the run starts on the Simulation page.
    assert page.locator("[data-action=preset-run]").count() == 0
    count = len(FakeLauncher.jobs)
    page.click("#preset-chosen a[href$='/simulation']")
    until(page, "document.title.startsWith('Simulation')")
    page.wait_for_selector("[data-action=run]:not([disabled])")
    assert page.inner_text("[data-action=run]").strip() == "Run the ready scenario in HoloOcean"
    page.click("[data-action=run]")
    page.wait_for_selector("#live [data-action=stop]", timeout=20_000)
    assert len(FakeLauncher.jobs) == count + 1
    job = FakeLauncher.jobs[-1]
    assert job["mode"] == "automatic" and job["show_viewport"] is False and job["live_view"]
    assert job["scenario"]["world"] == "Dam"
    assert page.locator("#sim-viewport").is_checked()
    stop_session(server)
    assert errors == []
    page.close()


def test_simulation_offers_holoocean_runs_only_and_no_version_text(browser, server):
    pid = new_project(server)
    for stage in ("mission", "simulation"):
        page, errors = open_page(browser, server, pid, stage)
        page.wait_for_timeout(300)
        text = page.inner_text("main")
        assert "offline" not in text.lower(), stage
        assert "2.3" not in text, stage
        assert page.locator("#offline").count() == 0
        if stage == "simulation":
            # One start button, following the mission chosen on the Mission page.
            assert page.locator("#sim-actions [data-action=run]").count() == 1
            assert page.locator("[data-action=run-auto], [data-action=run-manual]").count() == 0
        assert errors == []
        page.close()


def test_environment_is_prefilled_with_holoocean_values_and_editable(browser, server):
    pid = new_project(server)
    page, errors = open_page(browser, server, pid, "mission")
    value = lambda key: page.input_value(f"#env-{key}")  # noqa: E731
    assert value("current_speed_m_s") == "0" and value("current_direction_deg") == "0"
    assert value("water_temperature_C") == "" and value("current_vertical_m_s") == "0"
    assert page.query_selector("#env-water_density_kg_m3") is None
    assert "density" not in page.inner_text("#environment").lower()
    assert "does not simulate water temperature" in page.inner_text("#environment")
    page.fill("#env-current_speed_m_s", "0.3")
    page.press("#env-current_speed_m_s", "Tab")
    saved(page)
    assert mission_of(server, pid)["environment"]["current_speed_m_s"] == 0.3
    page.wait_for_selector("[data-action=env-reset]")
    page.fill("#env-current_vertical_m_s", "0")  # HoloOcean's own value: stored as not set
    page.press("#env-current_vertical_m_s", "Tab")
    saved(page)
    assert "current_vertical_m_s" not in mission_of(server, pid)["environment"]
    page.click("[data-action=env-reset]")
    saved(page)
    assert "current_speed_m_s" not in mission_of(server, pid)["environment"]
    assert errors == []
    page.close()


@pytest.mark.parametrize("width", [1440, 320])
def test_live_view_shows_battery_and_the_track_holoocean_reports(browser, server, width):
    stop_session(server)
    pid = new_project(server)
    call(server, f"/api/projects/{pid}/preset", {"preset": "out-and-back"})
    page, errors = open_page(browser, server, pid, "simulation", width=width)
    page.wait_for_selector("[data-action=run]:not([disabled])")
    page.click("[data-action=run]")
    page.wait_for_selector("#live [data-action=stop]")
    # The runner tags its native samples with the run id; the page draws only this run's.
    run_id = call(server, "/api/sim/status")[1]["run_id"]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for k in range(30):  # 3.6 s: several 0.5 s polls see distinct positions
            sample = {
                "schema_version": 1,
                "event": "sample",
                "energy": {
                    "time_s": 0.5 * k,
                    "soc": 0.9 - 0.0004 * k,
                    "power_total_W": 40.0,
                    "energy_used_Wh": 0.01 * k,
                    "run_id": "modes",
                    "episode": 0,
                },
                "native": {
                    "run_id": run_id,
                    "phase": "out",
                    "sim_time_s": 0.5 * k,
                    "position_m": [0.5 * k, 0.0, -7.0],
                },
            }
            sock.sendto(json.dumps(sample).encode(), ("127.0.0.1", server.telemetry_port))
            time.sleep(0.12)
    page.wait_for_selector("#live-route .rt-track", state="attached")
    until(page, "document.querySelector('.bat-body').getAttribute('aria-valuenow') === '88.84'")
    assert "since the start" in page.inner_text(".battery")
    assert page.locator("#live-route .rt-here").count() == 1
    assert (
        page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
        <= 0
    )
    stop_session(server)
    assert errors == []
    page.close()
