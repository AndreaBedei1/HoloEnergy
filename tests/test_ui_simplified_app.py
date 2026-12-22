"""Round 4 of the interface: the application hides the scientific machinery.

The Python library keeps every profile, grade and evidence record; the web application offers
the BlueROV2 Heavy base only (HoloOcean has no native BlueROV2 Standard), shows no evidence
grades, rails, dynamics relation or provenance commentary, writes that commentary into a
per-run technical notes document, lets the user enter a custom battery and a custom part with
only the values the energy model needs, and deletes saved runs from the workspace's runs
folder only. The dialogs of the Project menu are checked against the late "close" event of
the menu (``static/js/core.js``).

The browser tests drive the real server with the Content-Security-Policy enforced and a fake
HoloOcean launcher (HoloOcean is never started).
"""

import json
import time
from pathlib import Path

import pytest
from test_ui_playwright import (  # skips this module too when Playwright is missing
    FakeLauncher,
    api,
    apply,
    open_page,
    playwright,
    project,
    until,
    wait_saved,
)

from holoenergy.dashboard.api import runs as runs_api
from holoenergy.dashboard.api.errors import ApiError
from holoenergy.dashboard.server import DashboardServer
from holoenergy.preflight import preflight

SHORT_MISSION = [
    {
        "name": "hold",
        "objective": {"type": "hold"},
        "transition": {"type": "time", "duration_s": 6},
        "equipment": {},
        "offline": {"thrust_N": [4, 4, 4, 4, 2, 2, 2, 2]},
    }
]
JARGON = (
    "HoloOcean 2",
    "2.3.0",
    "Other profiles",
    "literature",
    "Literature",
    "proxy",
    "grade",
    "Grade",
    "Evidence",
    "Interpretation limits",
    "Scientific warnings",
    "Placeholder value",
    "has no evidence",
    "datasheet maximum",
    "Rails",
    "converter",
    "Relation to HoloOcean",
    "Dynamics policy",
    "Numbers match the actuator list",
    "no power value",
    "[object Object]",
)


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    with DashboardServer(
        0, 0, workspace=tmp_path_factory.mktemp("ws4"), native_launcher=FakeLauncher
    ) as srv:
        yield srv


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def post_status(server, path, body):
    """``(status, payload)`` of a POST that may fail."""
    import urllib.error
    import urllib.request

    req = urllib.request.Request(
        server.url + path.lstrip("/"),
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


def jargon_on(page):
    """Jargon on the page (the Results energy-assessment panel, which showed evidence grades on
    purpose, is no longer part of the application)."""
    text = page.evaluate(
        """() => {
          const main = document.querySelector('main').cloneNode(true);
          document.body.append(main);
          main.hidden = false;
          const text = main.innerText;
          main.remove();
          return text;
        }"""
    )
    return [w for w in JARGON if w in text]


def short_run(server, pid, label):
    """An offline run of a 6 s mission, saved like any run of the project."""
    mission = api(server, f"/api/projects/{pid}")["project"]["mission"]
    apply(server, pid, "mission.update", mission={**mission, "phases": SHORT_MISSION})
    job = api(server, f"/api/projects/{pid}/offline", {"label": label})
    deadline = time.monotonic() + 120
    while job["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.2)
        job = api(server, f"/api/job/{job['job_id']}")
    assert job["status"] == "done", job
    return f"{job['run_id']}.json"


# ---------------------------------------------------------------- task 1: robot stage


def test_robot_stage_offers_the_heavy_base_without_simulator_jargon(browser, server):
    assert [r["key"] for r in api(server, "/api/reference")["robots"]] == ["bluerov2-heavy"]
    pid = project(server)
    page, errors = open_page(browser, server, pid, "robot", width=1440)
    assert page.inner_text("#pick-h") == "Choose a base robot"
    assert page.locator(".robot-card").count() == 1
    assert page.locator("details.others, [data-key=bluerov2-standard], #dynamics").count() == 0
    assert page.inner_text("#cfg-h") == "BlueROV2 Heavy"
    assert "8 x T200" not in page.inner_text(".page-head")
    assert jargon_on(page) == []
    # Customising keeps the run in HoloOcean: no dynamics choice, the copy runs natively.
    page.click("[data-action=customize]")
    page.wait_for_selector("#robot-name")
    assert page.locator("#dynamics, #dyn-choice").count() == 0
    view = api(server, f"/api/projects/{pid}")
    assert view["robot"]["dynamics"]["mode"] == "native"
    assert page.locator(".robot-card").count() == 2  # the base and the project's own robot
    assert jargon_on(page) == []
    assert errors == []
    page.close()


def test_a_robot_without_a_holoocean_vehicle_is_explained_without_the_old_panel(server):
    pid = project(server, robot="custom")  # the library's blank template (no vehicle)
    fields = {"world": "SimpleUnderwater", "agent_type": "BlueROV2", "location": [0, 0, -5]}
    view = apply(server, pid, "mission.scenario", action="create", fields=fields)
    notes = view["mission"]["compatibility"]
    assert any(n.get("message") == "This robot cannot move in HoloOcean." for n in notes)
    status, ready = post_status(server, f"/api/projects/{pid}/readiness", {})
    robot_side = [b for b in ready["blocking"] if b["target"]["stage"] == "robot"]
    assert robot_side and "Relation" not in json.dumps(ready)
    assert robot_side[0]["summary"] == "This robot cannot move in HoloOcean."
    assert ready["limits"] == [] and ready["technical"] == [] and ready["scope"] is None


# ---------------------------------------------------------------- tasks 2, 3: no provenance


def test_equipment_shows_no_grades_rails_or_unpowered_devices(browser, server):
    reference = api(server, "/api/reference")
    assert all(i["states"] for i in reference["catalogue"]["items"])
    assert "edgetech-2205" not in {i["id"] for i in reference["catalogue"]["items"]}
    pid = project(server)
    view = api(server, f"/api/projects/{pid}")
    names = {r["name"] for r in view["equipment"]["installed"]}
    assert not names & {"tether_interface", "esc_standby"}
    assert "camera" in names
    page, errors = open_page(browser, server, pid, "equipment", width=1440)
    assert page.locator("#rails, .grade, .grade-legend, [data-action=source]").count() == 0
    text = page.inner_text("main")
    assert "tether_interface" not in text and "esc_standby" not in text
    assert page.inner_text("[data-action=custom]").strip() == "Add custom part"
    assert jargon_on(page) == []
    assert errors == []
    page.close()


def test_custom_part_needs_a_value_per_state_and_no_citation(browser, server):
    pid = project(server)
    status, out = post_status(
        server,
        f"/api/projects/{pid}/op",
        {
            "op": "equipment.custom",
            "args": {
                "name": "winch",
                "category": "auxiliary",
                "states": [{"state": "ACTIVE", "power_W": 20}, {"state": "IDLE"}],
            },
        },
    )
    assert status == 422 and "IDLE" in out["error"]["summary"]
    page, errors = open_page(browser, server, pid, "equipment")
    page.click("[data-action=custom]")
    assert page.locator("dialog[open] input[name=citation], dialog[open] [name=prov]").count() == 0
    page.fill("#cu-name", "winch")
    page.fill("#cs-p-0", "20")
    page.click("dialog[open] [data-add-state]")
    page.select_option("#cs-s-1", "IDLE")
    page.fill("#cs-p-1", "1.5")
    page.click("#custom-form button[type=submit]")
    page.wait_for_selector("#equipment-winch")
    row = api(server, f"/api/projects/{pid}")["equipment"]["installed"]
    winch = next(r for r in row if r["name"] == "winch")
    assert {s["state"]: s["power_W"] for s in winch["states"]} == {"ACTIVE": 20.0, "IDLE": 1.5}
    assert errors == []
    page.close()


# ---------------------------------------------------------------- task 4: custom battery


def test_custom_battery_asks_only_what_the_model_needs(browser, server):
    pid = project(server)
    apply(server, pid, "robot.customize")
    page, errors = open_page(browser, server, pid, "robot")
    page.select_option("#bat-choice", "custom")
    page.wait_for_selector("#bat-form")
    page.fill("#bat-ah", "25")
    page.fill("#bat-v", "16")
    page.fill("#bat-i", "")
    page.click("#bat-form button[type=submit]")
    wait_saved(page)
    until(page, "document.querySelector('#bat-choice').value === 'custom'")
    document = api(server, f"/api/projects/{pid}")["project"]["robot"]["document"]
    battery = document["battery"]
    assert battery["model"] == "energy_bucket" and battery["capacity_Wh"] == 400.0
    assert battery["max_power_W"] is None  # no limit given: none enforced, none invented
    assert "cutoff_voltage_V" not in battery and "max_current_A" not in battery
    assert battery["metadata"]["status"] == "USER-SUPPLIED"
    assert preflight(document)["ok"]
    # Voltage sag needs its three values together; one alone is refused in plain words.
    page.click("#bat-form details summary")
    page.fill("#bat-cut", "12")
    page.click("#bat-form button[type=submit]")
    page.wait_for_selector("#bat-err .issue")
    assert "together" in page.inner_text("#bat-err")
    assert jargon_on(page) == []
    assert errors == []
    page.close()


# ---------------------------------------------------------------- tasks 2, 5: results


def test_results_link_technical_notes_and_delete_runs(browser, server):
    pid = project(server)
    first = short_run(server, pid, "dive-a")
    second = short_run(server, pid, "dive-b")
    runs_dir = Path(server.runs_dir)
    page, errors = open_page(browser, server, pid, "results", width=1440)
    page.wait_for_selector("#results-page")
    assert page.locator("main details.panel, .disclosures, #cmp-grade, #cmp-dyn").count() == 0
    assert jargon_on(page) == []
    links = page.locator("text=Download technical notes")
    assert links.count() == 1
    with page.expect_download() as info:
        links.click()
    notes = Path(info.value.path()).read_text(encoding="utf-8")
    assert info.value.suggested_filename.endswith(".technical_notes.md")
    assert "## Evidence intervals and grades" in notes and "| C | proxy |" in notes
    assert "[object Object]" not in notes
    assert "- tether_interface (device:" in notes  # the incomplete list, written out
    assert "Placeholder value, not calibrated" in notes
    # Cancel keeps the run; confirm removes its report and its log folder.
    page.click("[data-action=delete-run]")
    page.click("dialog[open] [data-close]")
    assert (runs_dir / second).is_file()
    page.click("[data-action=delete-run]")
    page.click("dialog[open] button[type=submit]")
    # The shown run was deleted: Results falls back to the latest run of the current
    # configuration, or to its empty state; the remaining run is opened explicitly.
    until(
        page,
        "!document.querySelector('#run-pick') || document.querySelectorAll('#run-pick option').length === 1",
    )
    page.goto(f"{server.url}#/p/{pid}/results/{first}")
    until(page, "document.querySelectorAll('#run-pick option').length === 1")
    assert not (runs_dir / second).exists()
    assert not (runs_dir / second.removesuffix(".json")).exists()
    assert (runs_dir / first).is_file()
    assert [r["file"] for r in api(server, f"/api/projects/{pid}")["runs"]] == [first]
    assert "No other run" in page.inner_text("#compare")
    assert errors == []
    page.close()


@pytest.mark.parametrize("name", ["../x.json", "..", "x.txt", "a/b.json", "missing.json"])
def test_run_delete_refuses_names_that_are_not_a_saved_run(server, name):
    from urllib.parse import quote

    status, out = post_status(server, f"/api/runs/{quote(name, safe='')}/delete", {})
    assert status in (404, 400), out


def test_run_delete_stays_in_the_workspace_runs_folder(tmp_path):
    workspace, elsewhere = tmp_path / "ws", tmp_path / "elsewhere"
    (workspace / "runs").mkdir(parents=True)
    elsewhere.mkdir()
    (elsewhere / "r.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ApiError) as outside:
        runs_api.delete_run(elsewhere, workspace, "r.json")
    assert outside.value.status == 409 and (elsewhere / "r.json").is_file()
    (workspace / "runs" / "r.json").write_text("{}", encoding="utf-8")
    (workspace / "runs" / "r").mkdir()
    (workspace / "runs" / "r" / "energy.jsonl").write_text("", encoding="utf-8")
    with pytest.raises(ApiError) as busy:
        runs_api.delete_run(workspace / "runs", workspace, "r.json", active_run_id="r")
    assert busy.value.status == 409
    assert runs_api.delete_run(workspace / "runs", workspace, "r.json") == {"deleted": "r.json"}
    assert list((workspace / "runs").iterdir()) == [] and workspace.is_dir()


# ---------------------------------------------------------------- task 6: project menu


def test_project_menu_rename_and_delete_open_their_dialogs(browser, server):
    """A dialog opened right after the Project menu closes is not emptied by the menu's late
    close event (core.js): Rename shows its name field and renames, Delete asks first."""
    pid = project(server, name="Menu test")
    page, errors = open_page(browser, server, pid, "robot")
    page.click("#project-btn")
    page.wait_for_selector("dialog[open] [data-m=rename]")
    page.click("dialog[open] [data-m=rename]")
    page.wait_for_timeout(200)  # the menu's close event is delivered after a task
    assert page.locator("dialog[open] #rn-name").is_visible()
    page.fill("#rn-name", "Renamed from the menu")
    page.click("dialog[open] button[type=submit]")
    until(page, "document.querySelector('#project-name').textContent === 'Renamed from the menu'")
    assert api(server, f"/api/projects/{pid}")["project"]["name"] == "Renamed from the menu"
    page.click("#project-btn")
    page.wait_for_selector("dialog[open] [data-m=delete]")
    page.click("dialog[open] [data-m=delete]")
    page.wait_for_timeout(200)
    assert page.locator("dialog[open] h2").inner_text() == "Delete project"
    assert "Renamed from the menu" in page.inner_text("dialog[open]")
    page.click("dialog[open] [data-close]")
    assert api(server, f"/api/projects/{pid}")["project"]["name"] == "Renamed from the menu"
    assert errors == []
    page.close()
