"""Browser tests of the web application (Playwright, headless Chromium).

They drive the real server and the real Python API with the Content-Security-Policy enforced
(no bypass): any CSP violation or script error fails a test. The GUI-API consistency test
checks that a run made through the offline endpoint (no longer offered by the application)
saves exactly the report the Python API produces for the same robot and mission. HoloOcean is never started: the simulation seam is
given an in-process fake launcher. Skipped only when Playwright or Chromium is missing
(``pip install playwright && python -m playwright install chromium``).
"""

import json
import os
import socket
import time
import urllib.request

import pytest

# HOLOENERGY_REQUIRE_BROWSER=1 (CI, release checks): a missing browser is a failure, not a skip.
REQUIRE_BROWSER = os.environ.get("HOLOENERGY_REQUIRE_BROWSER") == "1"
if REQUIRE_BROWSER:
    import importlib

    playwright = importlib.import_module("playwright.sync_api")  # ImportError fails collection
else:
    playwright = pytest.importorskip("playwright.sync_api")

from holoenergy.config import load_config  # noqa: E402
from holoenergy.dashboard.api import missions  # noqa: E402
from holoenergy.dashboard.server import DashboardServer  # noqa: E402
from holoenergy.mission import run_scenario  # noqa: E402

STAGES = ("robot", "equipment", "mission", "simulation", "results")
OVERFLOW_JS = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
GAMEPAD_JS = """
window.__pad = {axes: [0, 0, 0, 0], buttons: [], connected: true, id: 'Synthetic pad (STANDARD GAMEPAD)', mapping: 'standard', index: 0};
navigator.getGamepads = () => [window.__pad];
"""


class FakeHandle:
    def __init__(self):
        self.run_id, self.sent, self.state = "fake-run", [], "running"

    def status(self):
        return {"state": self.state, "phase": "manual", "sim_time_s": 2.0}

    def send(self, command):
        self.sent.append(command)

    def stop(self, timeout=60):
        self.state = "stopped"


class FakeLauncher:
    handles = []

    def __init__(self, settings):
        pass

    def validate(self, job):
        return {}

    def start(self, job):
        FakeLauncher.handles.append(FakeHandle())
        return FakeLauncher.handles[-1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    with DashboardServer(
        0, 0, workspace=tmp_path_factory.mktemp("ws"), native_launcher=FakeLauncher
    ) as srv:
        yield srv


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            if REQUIRE_BROWSER:
                pytest.fail(f"Chromium for Playwright is required but not installed: {exc}")
            pytest.skip(f"Chromium for Playwright is not installed: {exc}")
        yield b
        b.close()


def api(server, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        server.url + path.lstrip("/"), data=data, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


def project(server, robot="bluerov2-heavy", name="UI test"):
    return api(server, "/api/projects", {"name": name, "robot": robot})["project"]["id"]


def apply(server, pid, op, **args):
    return api(server, f"/api/projects/{pid}/op", {"op": op, "args": args})


def open_page(browser, server, pid, stage, width=1280, init=None):
    page = browser.new_page(viewport={"width": width, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on(
        "console",
        lambda m: (
            errors.append(m.text)
            if m.type == "error" and "Content Security Policy" in m.text
            else None
        ),
    )
    if init:
        page.add_init_script(init)
    page.goto(f"{server.url}#/p/{pid}/{stage}")
    try:
        page.wait_for_selector("#page-h")
    except Exception:
        raise AssertionError(page.inner_text("main") + " | " + "; ".join(errors)) from None
    until(page, "document.title.includes('HoloEnergy')")
    return page, errors


def until(page, expression, timeout=None):
    """Poll a JavaScript expression (page.wait_for_function would need 'unsafe-eval', which
    the enforced CSP forbids)."""
    deadline = time.monotonic() + (timeout or 15_000) / 1000
    while not page.evaluate(expression):
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {expression}")
        page.wait_for_timeout(50)


def wait_saved(page):
    until(page, "document.querySelector('#save-state').textContent === 'Saved'")
    page.wait_for_timeout(150)


# ---------------------------------------------------------------- shell, routing


def test_every_stage_renders_without_errors_and_with_csp(browser, server):
    pid = project(server)
    page, errors = open_page(browser, server, pid, "robot")
    for stage in STAGES:
        page.click(f"#rail a[href='#/p/{pid}/{stage}']")
        until(page, f"document.title.toLowerCase().startsWith('{stage}')")
        assert page.locator(f"#rail a[href='#/p/{pid}/{stage}'][aria-current='step']").count() == 1
        assert page.locator("h1").first.is_visible()
    page.go_back()
    until(page, "document.title.toLowerCase().startsWith('simulation')")
    page.go_forward()
    until(page, "document.title.toLowerCase().startsWith('results')")
    assert errors == []
    page.close()


def test_project_name_is_rendered_as_text_not_html(browser, server):
    pid = project(server, name="<img src=x onerror=window.__xss=1>")
    page, errors = open_page(browser, server, pid, "robot")
    assert page.inner_text("#project-name") == "<img src=x onerror=window.__xss=1>"
    assert page.evaluate("window.__xss") is None
    assert errors == []
    page.close()


def test_a_click_outside_never_closes_a_dialog(browser, server):
    """Selecting text in a field and releasing the mouse on the backdrop used to close the
    dialog and lose the input: only ×, Cancel and Esc close it."""
    pid = project(server)
    page, _ = open_page(browser, server, pid, "robot")
    page.click("#project-btn")
    page.wait_for_selector("#dialog[open]")
    page.locator("#dialog button").filter(has_text="Rename").first.click()
    field = page.locator("#dialog input").first
    field.fill("Half typed name")
    box = field.bounding_box()
    page.mouse.move(box["x"] + 10, box["y"] + box["height"] / 2)
    page.mouse.down()  # a selection that starts in the field ...
    page.mouse.move(5, 5)
    page.mouse.up()  # ... and ends on the backdrop
    page.mouse.click(5, 5)  # and a plain click on the backdrop
    assert page.locator("#dialog[open]").count() == 1
    assert field.input_value() == "Half typed name"
    page.keyboard.press("Escape")
    page.wait_for_selector("#dialog[open]", state="detached")
    page.close()


def test_rail_shows_status_and_no_next_link(browser, server):
    pid = project(server)
    page, _ = open_page(browser, server, pid, "robot")
    assert "No HoloOcean scenario yet" in page.inner_text("#rail")
    # The stage bar alone guides: no "Next ..." link beside it on any stage (user's choice).
    for stage, title in (("robot", "Robot"), ("equipment", "Equipment"), ("mission", "Mission"),
                         ("simulation", "Simulation"), ("results", "Results")):  # fmt: skip
        page.goto(f"{server.url}#/p/{pid}/{stage}")
        until(page, f"document.title.startsWith('{title}')")
        assert page.locator(".next-action").count() == 0, stage
    # C14: no circular advice in the Mission panel either.
    page.goto(f"{server.url}#/p/{pid}/mission")
    until(page, "document.title.startsWith('Mission')")
    assert "create one or import" not in page.inner_text("#scenario")
    page.close()


def test_start_pose_autosaves_and_scenario_remove_asks_and_can_be_undone(browser, server):
    pid = _with_scenario(server)
    page, errors = open_page(browser, server, pid, "mission")
    page.fill("#sp-lz", "-7.5")
    page.press("#sp-lz", "Tab")
    wait_saved(page)
    assert (
        api(server, f"/api/projects/{pid}")["project"]["mission"]["scenario"]["location"][2] == -7.5
    )
    page.fill("#sp-lx", "")
    page.press("#sp-lx", "Tab")
    page.wait_for_selector("#scenario-err .issue")
    page.fill("#sp-lx", "1")
    page.press("#sp-lx", "Tab")
    wait_saved(page)
    page.click("[data-action=sc-clear]")
    page.click("#dialog [data-close]")  # Cancel keeps it
    assert api(server, f"/api/projects/{pid}")["project"]["mission"]["scenario"]
    page.click("[data-action=sc-clear]")
    page.click("#dialog [type=submit]")
    page.wait_for_selector("[data-action=sc-undo]")
    assert api(server, f"/api/projects/{pid}")["project"]["mission"]["scenario"] is None
    page.click("[data-action=sc-undo]")
    page.wait_for_selector("[data-action=sc-clear]")
    restored = api(server, f"/api/projects/{pid}")["project"]["mission"]["scenario"]
    assert restored["world"] == "SimpleUnderwater" and restored["location"] == [1, 0, -7.5]
    assert errors == []
    page.close()


# ---------------------------------------------------------------- robot


def test_predefined_robot_is_read_only_and_customize_creates_a_derived_copy(browser, server):
    pid = project(server)
    page, errors = open_page(browser, server, pid, "robot")
    assert page.locator(".robot-card").count() == 1  # round 4: the Heavy base only
    assert page.locator("#robot-config table tbody tr").count() == 8
    page.click("[data-action=customize]")
    page.wait_for_selector(".act-row")  # editable configuration
    assert page.locator(".act-row").count() == 8
    page.fill("#act-yaw-4", "90")
    page.press("#act-yaw-4", "Tab")
    until(page, "document.querySelector('#act-dir-4').textContent === '(0, 1, 0)'")
    assert page.locator("#schematic svg .act").count() == 16  # top + side views
    assert errors == []
    page.close()


@pytest.mark.parametrize("count", [5, 12])
def test_actuator_editor_handles_5_and_12_actuators(browser, server, count):
    pid = project(server, robot="custom")
    page, errors = open_page(browser, server, pid, "robot", width=1440)
    page.select_option("#add-preset", "up")
    for n in range(5, count + 1):
        page.click("[data-action=add-act]")
        until(page, f"document.querySelectorAll('.act-row').length === {n}")
    wait_saved(page)
    labels = page.evaluate(
        "[...document.querySelectorAll('#schematic .act-num')].map((t) => t.dataset.nums)"
    )
    numbers = sorted({int(x) for label in labels for x in label.split(",")})
    assert numbers == list(range(1, count + 1))
    document = api(server, f"/api/projects/{pid}")["project"]["robot"]["document"]
    load_config(data=document)
    assert page.evaluate(OVERFLOW_JS) <= 0 and errors == []
    page.close()


def test_selecting_another_robot_asks_first(browser, server):
    """Going back from the project's custom robot to the base asks first."""
    pid = project(server)
    apply(server, pid, "robot.customize")
    page, _ = open_page(browser, server, pid, "robot")
    page.click("[data-action=select][data-key=bluerov2-heavy]")
    page.click("dialog[open] button[type=submit]")
    page.wait_for_selector("[data-key=bluerov2-heavy][aria-pressed=true]")
    assert page.locator("#dynamics").count() == 0
    page.close()


# ---------------------------------------------------------------- equipment


def test_catalogue_search_add_and_instances(browser, server):
    pid = project(server)
    page, errors = open_page(browser, server, pid, "equipment")
    page.fill("#cat-q", "Lumen")
    until(page, "document.querySelectorAll('.cat-item').length === 1")
    page.click(".cat-item [data-action=add]")
    page.wait_for_selector("#equipment-light")
    page.click("[data-cat=dvl]")
    page.fill("#cat-q", "")
    page.dispatch_event("#cat-q", "input")
    assert all("DVL" in t for t in page.locator(".cat-meta").all_inner_texts())
    assert page.locator(".cat-item [data-action=source]").count() == 0  # no evidence drawer
    options = page.locator("#st-light option").all_inner_texts()
    assert options == ["ACTIVE", "OFF"]  # only the profile's states
    assert errors == []
    page.close()


def test_custom_part_without_citation_is_fed_by_the_battery(browser, server):
    """A custom 5 V part is added without any source; no grade, no rail on screen: the API
    puts it behind a 5 V converter from the battery."""
    pid = project(server)
    page, errors = open_page(browser, server, pid, "equipment")
    page.click("[data-action=custom]")
    page.fill("#cu-name", "lab_sensor")
    page.fill("#cu-v", "5")
    page.fill("#cs-p-0", "2.5")
    page.click("#custom-form button[type=submit]")
    page.wait_for_selector("#equipment-lab_sensor")
    row = page.inner_text("#equipment-lab_sensor")
    assert "Custom part" in row and "2.5 W" in row
    assert page.locator("#equipment-lab_sensor .grade, #rails, .compat").count() == 0
    document = api(server, f"/api/projects/{pid}")["project"]["robot"]["document"]
    sensor = next(c for c in document["components"] if c.get("name") == "lab_sensor")
    rail = next(r for r in document["rails"] if r["name"] == sensor["rail"])
    assert rail["output_V"] == 5.0 and "efficiency" not in rail
    assert errors == []
    page.close()


# ---------------------------------------------------------------- mission


def test_mission_scenario_phases_and_equipment_states(browser, server):
    pid = project(server)
    page, errors = open_page(browser, server, pid, "mission")
    page.fill("#sc-world", "SimpleUnderwater") if page.locator(
        "input#sc-world"
    ).count() else page.select_option("#sc-world", index=0)
    page.click("#scenario-create button[type=submit]")
    page.wait_for_selector("text=Export scenario JSON")
    n = page.locator(".phase").count()
    page.click("[data-action=add-phase]")
    until(page, f"document.querySelectorAll('.phase').length === {n + 1}")
    page.select_option(f"#ph-obj-{n}", "waypoint")
    page.wait_for_selector(f"#ph-{n}-x_m")
    page.locator(f"#phase-{n} details.phase-eq").evaluate("e => e.open = true")
    page.select_option(f"#ph-eq-{n}-light_1", "ACTIVE")
    wait_saved(page)
    mission = api(server, f"/api/projects/{pid}")["project"]["mission"]
    assert mission["phases"][-1]["objective"]["type"] == "waypoint"
    assert mission["phases"][-1]["equipment"] == {"light_1": "ACTIVE"}
    labels = page.inner_text("#environment")
    # HoloOcean's own values, one plain hint per field, no offline mode any more.
    assert "HoloOcean default: no current" in labels and "offline" not in labels.lower()
    assert errors == []
    page.close()


# ---------------------------------------------------------------- simulation


def _with_scenario(server, robot="bluerov2-heavy"):
    pid = project(server, robot=robot)
    fields = {"world": "SimpleUnderwater", "agent_type": "BlueROV2", "location": [0, 0, -5]}
    apply(server, pid, "mission.scenario", action="create", fields=fields)
    return pid


def test_manual_piloting_with_a_synthetic_gamepad_forwards_axes(browser, server):
    pid = _with_scenario(server)
    apply(server, pid, "mission.update", mission={"mode": "pilot", "preset": None})
    page, errors = open_page(browser, server, pid, "simulation", init=GAMEPAD_JS)
    page.wait_for_selector("text=Ready to run in HoloOcean")
    assert page.inner_text("[data-action=run]").strip() == "Start piloting in HoloOcean"
    page.click("[data-action=run]")
    page.wait_for_selector("#pilot")
    assert "only the simulated vehicle" in page.inner_text("#pilot")
    page.evaluate("window.__pad.axes = [0, -1, 0, 0]")  # left stick fully forward
    until(page, "document.querySelector('[data-axis=surge] output').textContent === '1.00'")
    page.wait_for_timeout(400)
    sent = [c for c in FakeLauncher.handles[-1].sent if c["type"] == "manual"]
    assert sent and sent[-1]["axes"]["surge"] == 1.0 and sent[-1]["axes"]["sway"] == 0.0
    page.evaluate("window.__pad.axes = [0, 0, 0, 0]")
    page.keyboard.down("a")  # keyboard fallback: sway left
    until(page, "document.querySelector('[data-axis=sway] output').textContent === '1.00'")
    page.keyboard.up("a")
    page.evaluate("window.__pad.connected = false; navigator.getGamepads = () => [];")
    page.evaluate("window.dispatchEvent(new Event('gamepaddisconnected'))")
    page.wait_for_timeout(300)
    last = [c for c in FakeLauncher.handles[-1].sent if c["type"] == "manual"][-1]
    assert last["axes"] == {"surge": 0.0, "sway": 0.0, "heave": 0.0, "yaw": 0.0}
    page.click("#pilot [data-action=stop]")
    until(page, "!document.querySelector('#pilot [data-action=stop]')")
    assert FakeLauncher.handles[-1].sent[-1] == {"type": "stop"} or any(
        c == {"type": "stop"} for c in FakeLauncher.handles[-1].sent
    )
    assert errors == []
    page.close()


@pytest.mark.parametrize("width", [1280, 320])
def test_live_view_renders_native_telemetry(browser, server, width):
    pid = _with_scenario(server)
    page, errors = open_page(browser, server, pid, "simulation", width=width)
    sample = {
        "schema_version": 1,
        "event": "sample",
        "energy": {
            "time_s": 12.5,
            "soc": 0.873,
            "voltage_V": 16.1,
            "current_A": 2.2,
            "power_total_W": 35.4,
            "power_propulsion_W": 20.0,
            "power_sensors_W": 5,
            "power_compute_W": 4,
            "power_auxiliary_W": 6.4,
            "power_communications_W": 0.0,
            "run_id": "ui",
            "episode": 0,
        },
        "native": {
            "phase": "transit",
            "phase_index": 1,
            "phases_total": 4,
            "sim_time_s": 12.5,
            "actuators": {"H1": {"command_N": 8.0, "applied_N": 7.5, "power_W": 10.0}},
            "components": {"light_1": {"state": "ACTIVE", "power_W": 15.0}},
        },
    }
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for t in (12.0, 12.5):
            sample["energy"]["time_s"] = t
            sock.sendto(json.dumps(sample).encode(), ("127.0.0.1", server.telemetry_port))
            time.sleep(0.05)
    page.wait_for_selector("text=transit (2 of 4)")
    live = page.inner_text("#live-body")
    assert "87.3 %" in live and "35.4 W" in live and "15.4 W" in live and "12.5 s" in live
    assert "light_1" in live and page.locator("#live-body svg.effort rect.eff-app").count() == 1
    effort_px = page.evaluate(
        "(() => { const s = document.querySelector('svg.effort');"
        " const k = s.getBoundingClientRect().width / s.viewBox.baseVal.width;"
        " return Math.min(...[...s.querySelectorAll('text')]"
        ".map((t) => parseFloat(getComputedStyle(t).fontSize) * k)); })()"
    )
    assert effort_px >= 12 - 1e-6, effort_px  # labels never shrink below 12 CSS px
    page.wait_for_selector("#live-power svg.chart")
    for chart in page.evaluate(CHART_JS):  # the live power chart too, and it fills its card
        assert chart["min"] >= 12 - 1e-6 and chart["fill"] >= 0.95, chart
    assert page.evaluate(OVERFLOW_JS) <= 0
    assert errors == []
    page.close()


def test_polling_never_overlaps_and_a_finished_run_reloads_the_project(browser, server):
    pid = _with_scenario(server)
    page, errors = open_page(browser, server, pid, "simulation")
    in_flight, peak, reloads = [0], [0], []

    def started(req):
        if req.url.endswith("/api/state"):
            in_flight[0] += 1
            peak[0] = max(peak[0], in_flight[0])
        if req.url.endswith(f"/api/projects/{pid}") and req.method == "GET":
            reloads.append(time.monotonic())

    def ended(req):
        if req.url.endswith("/api/state"):
            in_flight[0] -= 1

    page.on("request", started)
    page.on("requestfinished", ended)
    page.on("requestfailed", ended)
    page.wait_for_selector("[data-action=run]:not([disabled])")
    page.click("[data-action=run]")
    page.wait_for_selector("[data-action=stop]")
    page.wait_for_timeout(1500)
    ended_at = time.monotonic()
    FakeLauncher.handles[-1].state = "completed"
    until(page, "!document.querySelector('[data-action=stop]')", timeout=10_000)
    page.wait_for_timeout(300)
    assert peak[0] == 1
    assert any(t > ended_at for t in reloads), "the project was not reloaded after the run"
    assert errors == []
    page.close()


def test_ticks_follow_the_current_configuration_and_previous_results_open_old_runs(browser, server):
    pid = _with_scenario(server)
    first = api(server, f"/api/projects/{pid}/offline", {"label": "first config"})
    # The default mission's offline analysis takes 130-135 s on the development machine
    # (measured before and after the 2026-12 changes): 120 s was too tight.
    deadline = time.monotonic() + 300
    while api(server, f"/api/job/{first['job_id']}")["status"] == "running":
        assert time.monotonic() < deadline
        time.sleep(0.3)
    view = api(server, f"/api/projects/{pid}")
    assert view["stages"]["results"]["status"] == "done" and len(view["current_runs"]) == 1
    old = view["current_runs"][0]
    apply(server, pid, "mission.update", mission={"name": "changed"})  # new configuration
    view = api(server, f"/api/projects/{pid}")
    assert view["stages"]["simulation"]["status"] == "todo"
    assert view["stages"]["results"]["status"] == "todo" and view["current_runs"] == []
    page, errors = open_page(browser, server, pid, "results")
    assert "when the simulation of the current mission has finished" in page.inner_text("main")
    assert page.locator("#rail .st-done").count() == 3  # robot, equipment, mission only
    assert page.inner_text("#prev-count") == "1"
    page.click("#prev-btn")
    page.click(f".run-list a[href$='{old}']")
    page.wait_for_selector("#results-page")
    assert "earlier configuration" in page.inner_text("#results-page")
    assert errors == []
    page.close()


def test_blocking_error_links_to_the_control_that_fixes_it(browser, server):
    pid = project(server)  # no scenario
    page, _ = open_page(browser, server, pid, "simulation")
    page.wait_for_selector("#readiness .issue.error")
    assert page.locator("[data-action=run]").is_disabled()
    page.click("#readiness .fix-link >> nth=0")
    until(page, "document.title.startsWith('Mission')")
    page.close()


# ---------------------------------------------------------------- offline, results, comparison


def test_gui_offline_run_matches_python_and_results_render(browser, server, tmp_path):
    pid = project(server, robot="custom")
    view = api(server, f"/api/projects/{pid}")
    mission = view["project"]["mission"]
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
    project_doc = apply(server, pid, "mission.update", mission=mission)["project"]
    # The application no longer starts offline analyses; the endpoint still makes a run
    # without HoloOcean for the Results checks below.
    job = api(server, f"/api/projects/{pid}/offline", {"label": "gui-a"})
    while job["status"] == "running":
        time.sleep(0.2)
        job = api(server, f"/api/job/{job['job_id']}")
    page, errors = open_page(browser, server, pid, "results", width=1440)
    page.wait_for_selector(".tiles")
    expected = run_scenario(
        load_config(data=project_doc["robot"]["document"]),
        missions.offline_mission(project_doc["mission"], "thrusters", 4),
        tmp_path / "py",
    )
    saved = api(server, f"/api/projects/{pid}")["runs"][-1]
    assert saved["terminal_energy_Wh"] == pytest.approx(expected.terminal_energy_Wh, rel=1e-12)
    text = page.inner_text("main")
    assert "Offline analysis" in text and "e-1" not in text
    widths = [
        page.locator(f"#{c} svg.chart").bounding_box()
        for c in ("ch-power", "ch-energy", "ch-soc", "ch-volt")
    ]
    assert (
        len({round(w["width"]) for w in widths}) == 1 and len({round(w["x"]) for w in widths}) == 1
    )
    page.click("[data-table=ch-power]")
    assert page.locator("#ch-power-table tbody tr").count() > 10
    assert page.locator("#br-act .bar-row").count() == 4
    # Comparison with a variant (no DVL), both runs of the same project family.
    variant = api(server, f"/api/projects/{pid}/duplicate", {"name": "no dvl"})["project"]["id"]
    apply(server, variant, "equipment.remove", name="dvl")
    job = api(server, f"/api/projects/{variant}/offline", {"label": "gui-b"})
    while job["status"] == "running":
        time.sleep(0.2)
        job = api(server, f"/api/job/{job['job_id']}")
    page.reload()
    page.wait_for_selector("#cmp-form")
    page.click("#cmp-form button[type=submit]")
    page.wait_for_selector("#cmp-out .conclusion")
    out = page.inner_text("#cmp-out")
    assert "fit in the battery" in out
    assert any(w in out for w in ("Too close to call", "uses less energy", "No difference"))
    assert errors == []
    page.close()


def test_results_empty_state(browser, server):
    pid = project(server)
    page, _ = open_page(browser, server, pid, "results")
    assert "when the simulation of the current mission has finished" in page.inner_text("main")
    assert page.inner_text("#prev-count") == "0"
    page.close()


# ---------------------------------------------------------------- responsive, keyboard


@pytest.mark.parametrize("width", [320, 390, 768])
def test_no_horizontal_overflow_on_small_screens(browser, server, width):
    pid = _with_scenario(server)
    page, errors = open_page(browser, server, pid, "robot", width=width)
    for stage in STAGES:
        page.goto(f"{server.url}#/p/{pid}/{stage}")
        until(page, f"document.title.toLowerCase().startsWith('{stage}')")
        page.wait_for_timeout(300)
        assert page.evaluate(OVERFLOW_JS) <= 0, stage
    assert errors == []
    page.close()


def test_keyboard_skip_link_rail_and_visible_focus(browser, server):
    pid = project(server)
    page, _ = open_page(browser, server, pid, "robot")
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.className") == "skip"
    for _ in range(4):  # brand, project, previous results, first stage
        page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.getAttribute('href')").endswith("/robot")
    page.keyboard.press("Tab")
    outline = page.evaluate("getComputedStyle(document.activeElement).outlineStyle")
    assert outline == "solid"
    page.keyboard.press("Enter")
    until(page, "document.title.startsWith('Equipment')")
    page.close()


def test_project_menu_dialog_is_accessible_and_closes_with_escape(browser, server):
    pid = project(server)
    page, _ = open_page(browser, server, pid, "robot")
    page.click("#project-btn")
    page.wait_for_selector("#dialog[open]")
    assert page.evaluate("document.querySelector('#dialog').contains(document.activeElement)")
    page.keyboard.press("Escape")
    until(page, "!document.querySelector('#dialog').open")
    assert page.evaluate("document.activeElement.id") == "project-btn"
    page.close()


# ---------------------------------------------------------------- re-render regressions


def test_results_are_not_redrawn_without_a_change_and_readiness_is_fetched_once(browser, server):
    """C2 and C3: opening Results draws it once (open details and a comparison survive a
    project reload); Simulation asks for readiness once per project revision."""
    pid = _with_scenario(server, robot="custom")
    for label in ("r-a", "r-b"):
        job = api(server, f"/api/projects/{pid}/offline", {"label": label})
        while job["status"] == "running":
            time.sleep(0.2)
            job = api(server, f"/api/job/{job['job_id']}")
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    seen = []
    page.on(
        "request", lambda r: seen.append(r.url.split("/api/", 1)[-1]) if "/api/" in r.url else None
    )
    page.goto(f"{server.url}#/p/{pid}/results")
    page.wait_for_selector("main .tiles")
    page.wait_for_timeout(500)
    assert sum(u.startswith("result/") for u in seen) == 1, seen
    page.click("#cmp-form button[type=submit]")
    page.wait_for_selector("#cmp-out .conclusion")
    page.evaluate("document.querySelector('main section.page').dataset.mark = 'kept'")
    page.evaluate("window.dispatchEvent(new CustomEvent('he:render'))")  # a project reload
    page.wait_for_timeout(300)
    assert page.evaluate("document.querySelector('main section.page')?.dataset.mark") == "kept"
    assert page.locator("#cmp-out .conclusion").count() == 1
    seen.clear()
    page.click("#rail a[href$='/simulation']")
    page.wait_for_selector("#readiness .ready, #readiness .issue")
    page.click("#rail a[href$='/mission']")
    until(page, "document.title.startsWith('Mission')")
    page.click("#rail a[href$='/simulation']")
    page.wait_for_selector("#readiness .ready, #readiness .issue")
    page.wait_for_timeout(300)
    assert sum(u.endswith("/readiness") for u in seen) == 1, seen
    page.close()


# ---------------------------------------------------------------- further interface checks

# Per chart: smallest SVG text in CSS px (font size times the rendered scale) and the share of
# its panel's content width the chart uses.
CHART_JS = """[...document.querySelectorAll('svg.chart')].map((s) => {
  const k = s.getBoundingClientRect().width / s.viewBox.baseVal.width;
  const sizes = [...s.querySelectorAll('text')].map((t) => parseFloat(getComputedStyle(t).fontSize) * k);
  const card = s.closest('.panel'), cs = getComputedStyle(card);
  const inner = card.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
  return {min: Math.min(...sizes), fill: s.getBoundingClientRect().width / inner};
})"""


def _offline_run(server, pid, label):
    job = api(server, f"/api/projects/{pid}/offline", {"label": label})
    while job["status"] == "running":
        time.sleep(0.2)
        job = api(server, f"/api/job/{job['job_id']}")
    assert job["status"] == "done", job
    return job


@pytest.fixture(scope="module")
def run_project(server):
    pid = _with_scenario(server, robot="custom")
    mission = api(server, f"/api/projects/{pid}")["project"]["mission"]
    for phase, thrust in zip(mission["phases"], ([0, 0, 6, 6], [12, 12, 2, 2]), strict=False):
        phase["offline"] = {"thrust_N": thrust}
    apply(server, pid, "mission.update", mission=mission)
    _offline_run(server, pid, "charts")
    return pid


@pytest.mark.parametrize("width", [320, 390, 1440])
def test_power_chart_total_on_top_every_line_labelled_and_text_12px(
    browser, server, run_project, width
):
    """C7, C8: the total is painted last, every drawn line has a dot and an end label in its
    colour, the charts fill their card and their text is at least 12 CSS px at every width."""
    page, errors = open_page(browser, server, run_project, "results", width=width)
    page.wait_for_selector("#ch-power svg.chart")
    lines = page.eval_on_selector_all("#ch-power path.line", "ps => ps.map(p => p.classList[1])")
    assert lines[-1] == "s1", lines  # Total on top
    legend = page.locator("#ch-power .legend li").all_inner_texts()
    labels = page.eval_on_selector_all(
        "#ch-power text.end-label", "ts => ts.map(t => t.textContent)"
    )
    dots = page.eval_on_selector_all(
        "#ch-power circle.end-dot", "cs => cs.map(c => c.classList[1])"
    )
    assert len(lines) == len(legend) == len(labels) == len(dots) == 3
    assert sorted(dots) == sorted(lines)
    assert all(any(t.startswith(name.strip()) for t in labels) for name in legend)
    # No modem installed: no communication series, note or panel at all.
    assert not any(t.startswith("Communications") for t in labels)
    assert "Communications" not in page.inner_text("#ch-power")
    assert page.locator("#cm-h").count() == 0
    charts = page.evaluate(CHART_JS)
    assert len(charts) == 4
    for chart in charts:
        assert chart["min"] >= 12 - 1e-6 and chart["fill"] >= 0.95, chart
    # C13: devices by their catalogue names; C14: no "Next" advice on Results itself.
    devices = page.inner_text("#br-dev")
    assert "Raspberry Pi 4" in devices and "companion_computer" not in devices
    assert page.locator(".next-action").count() == 0
    assert page.evaluate(OVERFLOW_JS) <= 0 and errors == []
    page.close()


@pytest.mark.parametrize("width", [390, 1440])
def test_added_equipment_is_scrolled_to_highlighted_and_named(browser, server, width):
    """C10: a new device is brought into view, focused and highlighted; the toast uses its
    catalogue name, not the internal instance name."""
    pid = project(server)
    page, errors = open_page(browser, server, pid, "equipment", width=width)
    page.fill("#cat-q", "Lumen")
    until(page, "document.querySelectorAll('.cat-item').length === 1")
    page.click(".cat-item [data-action=add]")
    until(page, "document.querySelector('.inst.just-added') !== null")
    name = page.locator(".inst.just-added").get_attribute("id").removeprefix("equipment-")
    assert page.locator(".inst").last.get_attribute("id") == f"equipment-{name}"  # list end
    assert page.evaluate("document.activeElement.id") == f"equipment-{name}"
    until(
        page,
        "(() => { const r = document.querySelector('.inst.just-added').getBoundingClientRect();"
        " return r.top >= 0 && r.bottom <= innerHeight; })()",
    )
    toast = page.inner_text("#toast")
    assert toast.startswith("Added Blue Robotics Lumen") and name not in toast
    assert errors == []
    page.close()


def test_custom_thruster_choice_sticks_and_errors_are_inline(browser, server):
    """C11: choosing 'Custom thruster' keeps the choice while the values are typed; missing
    values are reported inline (no browser validation bubble) and the values then apply."""
    pid = project(server, robot="custom")
    page, errors = open_page(browser, server, pid, "robot")
    page.select_option("#act-model-0", "custom")
    page.wait_for_selector("form[data-thruster='0']")
    assert page.input_value("#act-model-0") == "custom"
    assert page.evaluate("document.querySelector(\"form[data-thruster='0']\").noValidate")
    page.fill("#th-ff-0", "30")
    page.click("form[data-thruster='0'] button[type=submit]")
    page.wait_for_selector("#th-err-0 .issue")
    assert "5 fields need a value" in page.inner_text("#th-err-0")
    assert page.get_attribute("#th-rf-0", "aria-invalid") == "true"
    assert page.input_value("#act-model-0") == "custom" and page.input_value("#th-ff-0") == "30"
    for field, value in (("rf", 20), ("pf", 300), ("pr", 250), ("vl", 12), ("vh", 18)):
        page.fill(f"#th-{field}-0", str(value))
    page.click("form[data-thruster='0'] button[type=submit]")
    wait_saved(page)
    actuator = api(server, f"/api/projects/{pid}")["robot"]["actuators"][0]
    assert actuator["custom"] and actuator["user_thruster"]["max_reverse_N"] == 20
    assert page.input_value("#act-model-0") == "custom"
    assert errors == []
    page.close()


def test_robot_cards_stack_the_schematic_on_narrow_phones(browser, server):
    """C12: below 400 px the schematic sits above the text, so names do not wrap mid-word."""
    pid = project(server)
    page, errors = open_page(browser, server, pid, "robot", width=320)
    for card in page.locator(".robot-grid > .robot-card").all()[:3]:
        pic = card.locator(".rc-schematic").bounding_box()
        body = card.locator(".rc-body").bounding_box()
        assert pic["y"] + pic["height"] <= body["y"] + 1
        assert body["width"] >= 200
    assert errors == []
    page.close()


def test_plain_language_help_on_robot_equipment_and_mission(browser, server):
    """C13 (round 4): no dynamics panel and no grade legend at all, battery choices read
    differently, and the depth fields name each other."""
    pid = project(server)
    apply(server, pid, "robot.customize")
    page, errors = open_page(browser, server, pid, "robot")
    assert page.locator("#dynamics, #dyn-choice").count() == 0
    options = page.locator("#bat-choice option").all_inner_texts()
    assert len(options) == len(set(options))
    page.click("#rail a[href$='/equipment']")
    page.wait_for_selector("#installed")
    assert page.locator(".grade-legend, .grade").count() == 0
    page.click("#rail a[href$='/mission']")
    page.wait_for_selector("#ph-0-depth_m")
    assert page.get_attribute("#ph-0-depth_m", "placeholder") == "or depth change"
    assert page.get_attribute("#ph-0-depth_change_m", "placeholder") == "or target depth"
    assert page.get_attribute("#ph-0-speed_m_s", "placeholder") == ""
    assert errors == []
    page.close()


def test_minor_fixes_not_found_blank_template_dates_and_default_name(browser, server):
    """Unknown addresses get a 'Page not found' page; after Customize the project's robot has
    its own card next to the base (no blank template: every robot starts from a base); dates
    read 2026-12-01 13:48; a new project's suggested name is not one already taken."""
    pid = project(server, name="Inspection mission")
    page, errors = open_page(browser, server, pid, "robot")
    page.click("[data-action=customize]")
    page.wait_for_selector(".act-row")  # editable configuration
    assert page.locator("[data-action=select][data-blank=true]").count() == 0
    assert page.locator(".robot-card.selected").count() == 1
    for address in ("#/nowhere", f"#/p/{pid}/bogus"):
        page.goto(server.url + address)
        until(page, "document.title.startsWith('Page not found')")
        assert page.inner_text("h1") == "Page not found"
    page.goto(server.url + "#/projects")
    page.wait_for_selector(".project-list li")
    dates = page.locator(".project-list .muted").all_inner_texts()
    assert dates and all("T" not in d.split(", ")[-1] for d in dates)
    page.click("#pp-new")
    until(page, r"/^Inspection mission \d+$/.test(document.querySelector('#np-name').value)")
    assert errors == []
    page.close()


def test_touch_screens_get_44px_targets(browser, server):
    pid = _with_scenario(server)
    context = browser.new_context(
        viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
    )
    page = context.new_page()
    page.goto(f"{server.url}#/p/{pid}/mission")
    page.wait_for_selector("#page-h")
    until(page, "document.title.startsWith('Mission')")
    small = page.evaluate(
        "[...document.querySelectorAll('main .btn, main select, main input:not([type=checkbox])"
        ":not([type=radio]):not([type=file])')].filter((e) => e.offsetParent)"
        ".map((e) => e.getBoundingClientRect().height).filter((h) => h < 44)"
    )
    assert small == []
    context.close()
