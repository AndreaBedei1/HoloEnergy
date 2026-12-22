"""Backend functions exposed in the web application (round 5).

3-D and per-phase water currents (Mission), the energy assessment with the user's requirement,
reserve and evidence policy (API only: its Results panel was removed), supply rails (Equipment), the thrust allocation method
and the battery's thermal model (Robot), and the currents a run applied next to its propulsion
power (Results). Every number shown comes from the Python API; these tests check that the
values the user enters reach the API, are validated there and come back in the views.

HoloOcean and DESERT are never started: runs come from the offline endpoint and the simulation
seam has a fake launcher. The browser tests run with the Content-Security-Policy enforced.
"""

import json
import math
import shutil
from pathlib import Path

import pytest
from test_ui_playwright import FakeLauncher, api, apply, open_page, playwright, project, until
from test_ui_simplified_app import jargon_on, post_status, short_run

from holoenergy.config import load_config
from holoenergy.dashboard.api import currents_view, missions, rails
from holoenergy.dashboard.api.robots import resolve
from holoenergy.dashboard.server import DashboardServer
from holoenergy.native.plan_schema import validate_plan


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    with DashboardServer(
        0, 0, workspace=tmp_path_factory.mktemp("ws5"), native_launcher=FakeLauncher
    ) as srv:
        yield srv


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def mission_of(server, pid):
    return api(server, f"/api/projects/{pid}")["project"]["mission"]


def update_mission(server, pid, **changes):
    return post_status(
        server,
        f"/api/projects/{pid}/op",
        {"op": "mission.update", "args": {"mission": {**mission_of(server, pid), **changes}}},
    )


def eventually(check, timeout=15.0):
    """Poll ``check()`` (an API read) until it is true: the page saves asynchronously."""
    import time

    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() > deadline:
            raise AssertionError("the change did not reach the API")
        time.sleep(0.05)


def revision(server, pid):
    return api(server, f"/api/projects/{pid}")["project"]["revision"]


# ---------------------------------------------------------------- currents (API)


def test_mission_and_phase_currents_reach_the_native_plan(server):
    pid = project(server)
    mission = mission_of(server, pid)
    phases = [dict(p) for p in mission["phases"]]
    assert len(phases) >= 2
    phases[1] = {**phases[1], "current": {"current_speed_m_s": 0.5, "current_direction_deg": 0}}
    env = {"current_speed_m_s": 0.3, "current_direction_deg": 90, "current_vertical_m_s": -0.1}
    status, view = update_mission(server, pid, environment=env, phases=phases)
    assert status == 200, view
    stored = mission_of(server, pid)
    assert stored["environment"]["current_vertical_m_s"] == -0.1
    assert "current" not in stored["phases"][0]  # inherits the mission's current
    assert stored["phases"][1]["current"] == {
        "current_speed_m_s": 0.5,
        "current_direction_deg": 0.0,
        "current_vertical_m_s": 0.0,
    }
    plan = missions.native_plan(stored)
    validate_plan(plan)  # the runner accepts it as it is
    assert plan["environment"]["current_m_s"] == pytest.approx([0.0, 0.3, -0.1], abs=1e-9)
    assert "current_m_s" not in plan["phases"][0]
    assert plan["phases"][1]["current_m_s"] == pytest.approx([0.5, 0.0, 0.0])


@pytest.mark.parametrize(
    "env, phase",
    [
        ({"current_speed_m_s": 3.5}, None),
        ({"current_speed_m_s": 2.5, "current_vertical_m_s": 2.0}, None),
        ({}, {"current_speed_m_s": 2.9, "current_vertical_m_s": 1.0}),
        ({}, {"current_speed_m_s": 1, "current_direction_deg": 400}),
        ({}, {"current_direction_deg": 90}),  # a direction without a speed
        ({}, {"current_speed_m_s": 1, "speed": 2}),
        ({"current_speed_m_s": 3, "current_vertical_m_s": 1e-5}, None),
    ],
)
def test_currents_above_the_runner_limit_are_refused(server, env, phase):
    pid = project(server)
    phases = [dict(p) for p in mission_of(server, pid)["phases"]]
    phases[0] = {**phases[0], "current": phase}
    status, out = update_mission(server, pid, environment=env, phases=phases)
    assert status == 422, out
    assert mission_of(server, pid)["environment"].get("current_speed_m_s") is None


@pytest.mark.parametrize("direction", [0, 45, 77, 135, 225, 315])
def test_the_strongest_accepted_current_is_accepted_by_the_runner(server, direction):
    pid = project(server)
    status, out = update_mission(
        server, pid, environment={"current_speed_m_s": 3, "current_direction_deg": direction}
    )
    assert status == 200, out
    validate_plan(missions.native_plan(mission_of(server, pid)))


def test_currents_view_puts_each_phase_current_next_to_its_power():
    report = {
        "mission": {
            "phases": [
                {"name": "a", "duration_s": 10, "current_m_s": [0.3, 0.4, 0.0]},
                {"name": "b", "duration_s": 5, "current_m_s": [0.0, 0.0, -0.2]},
                {"name": "c", "duration_s": 5},
            ]
        },
        "phases": {"a": {"terminal_energy_Wh": 1.5}, "b": {"terminal_energy_Wh": 0.5}},
    }
    rows = [
        {"phase": "a", "power_propulsion_W": 100.0},
        {"phase": "a", "power_propulsion_W": 140.0},
        {"phase": "b", "power_propulsion_W": 60.0},
    ]
    view = currents_view.currents_view(report, rows)
    a, b, c = view["phases"]
    assert view["any"] is True
    assert a["current"]["horizontal_m_s"] == pytest.approx(0.5)
    assert a["current"]["direction_deg"] == pytest.approx(math.degrees(math.atan2(0.4, 0.3)))
    assert (a["mean_propulsion_W"], a["peak_propulsion_W"], a["energy_Wh"]) == (120, 140, 1.5)
    assert b["current"]["direction_deg"] is None and b["current"]["vertical_m_s"] == -0.2
    assert c["current"] is None and c["mean_propulsion_W"] is None
    filled = currents_view.with_currents(rows, report)
    assert filled[0]["current_m_s"] == [0.3, 0.4, 0.0] and rows[0].get("current_m_s") is None
    assert currents_view.currents_view({"mission": {"phases": [{"name": "x"}]}}, []) is None


# ---------------------------------------------------------------- assessment (API)


def test_assessment_settings_change_the_verdict_without_staling_the_runs(server):
    pid = project(server)
    run = short_run(server, pid, "assess")
    before = revision(server, pid)
    base = api(server, f"/api/projects/{pid}/assess", {"file": run})
    rated = base["requirement"]["rated_Wh"]
    assert rated > 0 and base["requirement"]["requirement_Wh"] == pytest.approx(rated)
    assert {g["grade"] for g in base["grades"]} == {"A", "B", "C", "D"}
    assert base["supported_low_Wh"] <= base["nominal_Wh"]

    apply(server, pid, "assessment.update", settings={"reserve_percent": 25, "min_grade": "B"})
    view = api(server, f"/api/projects/{pid}")
    assert view["project"]["revision"] == before  # settings do not make the run a previous one
    assert run in view["current_runs"]
    reserved = api(server, f"/api/projects/{pid}/assess", {"file": run})
    assert reserved["requirement"]["requirement_Wh"] == pytest.approx(rated * 0.75)
    assert reserved["settings"]["min_grade"] == "B"

    apply(
        server,
        pid,
        "assessment.update",
        settings={"requirement": "budget", "requirement_Wh": 1e-6, "min_grade": None},
    )
    tight = api(server, f"/api/projects/{pid}/assess", {"file": run})
    assert tight["verdict"] == "SUPPORTED_FAIL"
    assert tight["requirement"]["requirement_Wh"] == 1e-6

    two = short_run(server, pid, "assess-2")
    compared = api(server, "/api/compare/runs", {"a": run, "b": two, "project": pid})
    assert compared["feasibility"]["a"]["requirement_Wh"] == 1e-6


def test_evidence_policy_settings_change_what_the_verdict_rests_on(server):
    pid = project(server)
    run = short_run(server, pid, "policy")

    def assess(**settings):
        apply(server, pid, "assessment.update", settings=settings)
        return api(server, f"/api/projects/{pid}/assess", {"file": run})

    base = assess()
    keys = {b["key"] for b in base["blocking"]}
    assert "conversion:payload" in keys
    assert "conversion:payload" not in {
        b["key"] for b in assess(assume_verified=["payload"])["blocking"]
    }
    strict = assess(assume_verified=[], dynamics_policy="strict")
    assert "dynamics:propulsion" in {b["key"] for b in strict["blocking"]}
    assert strict["supported_high_Wh"] is None and "validated" in strict["dynamics"]
    only_a = assess(dynamics_policy="conditional", min_grade="A")
    assert only_a["supported_low_Wh"] < base["supported_low_Wh"]


@pytest.mark.parametrize(
    "settings",
    [
        ["not", "a", "mapping"],
        {"requirement": "budget", "requirement_Wh": None},
        {"reserve_percent": 95},
        {"min_grade": "E"},
        {"dynamics_policy": "loose"},
        {"assume_verified": ["propulsion"]},
        {"surprise": 1},
    ],
)
def test_invalid_assessment_settings_are_refused(server, settings):
    pid = project(server)
    status, out = post_status(
        server,
        f"/api/projects/{pid}/op",
        {"op": "assessment.update", "args": {"settings": settings}},
    )
    assert status == 422, out
    assert api(server, f"/api/projects/{pid}")["project"].get("assessment") is None


# ---------------------------------------------------------------- robot settings (API)


def test_allocation_method_reaches_the_resolved_robot(server):
    pid = project(server)
    status, out = post_status(
        server,
        f"/api/projects/{pid}/op",
        {"op": "robot.allocation", "args": {"method": "power_irls"}},
    )
    assert status == 409, out  # the base robot keeps its settings
    apply(server, pid, "robot.customize")
    view = apply(server, pid, "robot.allocation", method="power_irls")
    assert view["robot"]["allocation"]["method"] == "power_irls"
    assert view["robot"]["allocation"]["applies"] is True
    config = resolve(view["project"]["robot"]["document"])
    assert config["actuation"]["allocation"]["method"] == "power_irls"
    status, _ = post_status(
        server, f"/api/projects/{pid}/op", {"op": "robot.allocation", "args": {"method": "magic"}}
    )
    assert status == 422


def test_thermal_model_edits_are_checked_by_the_energy_model(server):
    pid = project(server)
    apply(server, pid, "robot.customize")
    thermal = api(server, f"/api/projects/{pid}")["robot"]["thermal"]
    fields = {f["key"]: f["value"] for f in thermal["fields"]}
    status, out = post_status(
        server,
        f"/api/projects/{pid}/op",
        {
            "op": "robot.thermal",
            "args": {"model": "lumped", "fields": {**fields, "cutoff_temperature_C": 10}},
        },
    )
    assert status == 422 and "thermal" in out["error"]["summary"]

    def placeholders():
        document = api(server, f"/api/projects/{pid}")["project"]["robot"]["document"]
        return set(document["thermal"].get("metadata", {}).get("placeholders", []))

    before = placeholders()
    assert before  # the packaged battery has example thermal values
    apply(server, pid, "robot.thermal", model="lumped", fields=fields)  # Apply, nothing changed
    assert placeholders() == before
    status, _ = post_status(
        server, f"/api/projects/{pid}/op", {"op": "robot.thermal", "args": {"fields": 5}}
    )
    assert status == 422
    view = apply(
        server,
        pid,
        "robot.thermal",
        model="lumped",
        fields={**fields, "cooling_coeff_W_per_C": 3.5},
    )
    document = view["project"]["robot"]["document"]
    assert document["thermal"]["cooling_coeff_W_per_C"] == 3.5
    assert "cooling_coeff_W_per_C" not in document["thermal"].get("metadata", {}).get(
        "placeholders", []
    )
    assert load_config(data=document)["thermal"]["cooling_coeff_W_per_C"] == 3.5
    iso = apply(server, pid, "robot.thermal", model="isothermal", fields={})
    assert iso["robot"]["thermal"]["model"] == "isothermal"


def test_rail_edits_keep_notes_and_drop_stale_evidence(server):
    pid = project(server)
    robot = api(server, f"/api/projects/{pid}")["project"]["robot"]
    robot = rails.add_rail(robot, {"name": "rail_5V", "kind": "converter", "output_V": 5})
    document = dict(robot["document"])
    document["rails"] = [
        {**r, "notes": "bench", "efficiency_evidence": "rec-1"} if r["name"] == "rail_5V" else r
        for r in document["rails"]
    ]
    robot = {**robot, "document": document}
    renamed_only = rails.update_rail(robot, "rail_5V", {"output_V": 5})
    kept = next(r for r in renamed_only["document"]["rails"] if r["name"] == "rail_5V")
    assert kept["notes"] == "bench" and kept["efficiency_evidence"] == "rec-1"
    changed = rails.update_rail(robot, "rail_5V", {"efficiency": 0.9})
    edited = next(r for r in changed["document"]["rails"] if r["name"] == "rail_5V")
    assert edited["notes"] == "bench" and "efficiency_evidence" not in edited


# ---------------------------------------------------------------- browser


def native_copy(server, pid, label):
    """A run of the project recorded as a HoloOcean run whose phases applied a current: an
    offline run's report and per-tick log, with the phase currents a native run records
    (``mission.phases[].current_m_s``). Nothing is simulated."""
    name = short_run(server, pid, label)
    runs_dir = Path(server.runs_dir)
    report = json.loads((runs_dir / name).read_text(encoding="utf-8"))
    report["source"] = "native"
    for phase in report["mission"]["phases"]:
        phase["current_m_s"] = [0.3, 0.4, -0.1]
    copy = name.replace(".json", "-native.json")
    report["run_id"] = copy.removesuffix(".json")
    (runs_dir / copy).write_text(json.dumps(report), encoding="utf-8")
    folder = runs_dir / name.removesuffix(".json")
    if folder.is_dir():
        shutil.copytree(folder, runs_dir / copy.removesuffix(".json"))
    return copy


def test_results_show_the_current_each_phase_applied(browser, server):
    pid = project(server)
    run = native_copy(server, pid, "currents")
    data = api(server, f"/api/result/{run}")
    rows = data["view"]["currents"]["phases"]
    assert data["view"]["currents"]["any"] is True
    assert rows[0]["current"]["horizontal_m_s"] == pytest.approx(0.5)
    assert rows[0]["mean_propulsion_W"] is not None
    speeds = [v for v in data["view"]["series"]["current_speed_m_s"] if v is not None]
    assert speeds and all(v == pytest.approx(0.5) for v in speeds)  # horizontal, not 3-D
    page, errors = open_page(browser, server, pid, f"results/{run}", width=1440)
    page.wait_for_selector("#currents .cur-table")
    assert page.locator("#currents tbody tr").count() == len(rows)
    assert "0.5 m/s towards 53°, down 0.1 m/s" in page.inner_text("#currents")
    assert page.locator("#ch-current").count() == 1
    assert errors == [], errors
    page.close()


def test_mission_page_edits_mission_and_phase_currents(browser, server):
    pid = project(server)
    page, errors = open_page(browser, server, pid, "mission", width=1280)
    assert page.locator("#phase-currents[open]").count() == 0  # collapsed by default
    page.fill("#env-current_speed_m_s", "0.4")
    page.dispatch_event("#env-current_speed_m_s", "change")
    until(page, "document.querySelector('#environment figcaption').textContent.includes('0.4')")
    page.fill("#env-current_vertical_m_s", "-0.2")
    page.dispatch_event("#env-current_vertical_m_s", "change")
    until(page, "document.querySelector('#environment figcaption').textContent.includes('down')")
    eventually(lambda: mission_of(server, pid)["environment"].get("current_vertical_m_s") == -0.2)
    assert mission_of(server, pid)["environment"]["current_speed_m_s"] == 0.4

    page.click("#phase-currents > summary")
    page.select_option("#pc-mode-0", "own")
    page.wait_for_selector("#pc-0-current_speed_m_s")
    assert page.input_value("#pc-0-current_speed_m_s") == "0.4"  # starts from the mission's
    page.fill("#pc-0-current_speed_m_s", "1.2")
    page.dispatch_event("#pc-0-current_speed_m_s", "change")
    until(page, "document.querySelector('.pcur-text')?.textContent.startsWith('1.2 m/s')")
    until(page, "document.querySelector('#phase-currents').open")  # stays open after saving
    eventually(lambda: mission_of(server, pid)["phases"][0]["current"]["current_speed_m_s"] == 1.2)

    page.fill("#pc-0-current_vertical_m_s", "2.9")
    page.dispatch_event("#pc-0-current_vertical_m_s", "change")
    page.wait_for_selector("#env-err .issue.error")
    assert "faster than 3 m/s" in page.inner_text("#env-err")
    assert mission_of(server, pid)["phases"][0]["current"]["current_vertical_m_s"] == -0.2
    assert errors == [], errors
    page.close()


def test_results_page_has_no_mission_fit_panel(browser, server):
    """The "Does the mission fit?" panel is not part of Results; the assessment stays available through the Python API and POST /assess."""
    pid = project(server)
    run = short_run(server, pid, "fit")
    page, errors = open_page(browser, server, pid, "results", width=1440)
    page.wait_for_selector("#ts-h")
    assert page.locator("#assessment").count() == 0
    assert "mission fit" not in page.inner_text("main").lower()
    assert api(server, f"/api/projects/{pid}/assess", {"file": run})["verdict"]
    assert errors == [], errors
    page.close()


def test_equipment_power_distribution_adds_a_rail_and_wires_a_device(browser, server):
    pid = project(server)
    page, errors = open_page(browser, server, pid, "equipment", width=1440)
    assert page.locator("#power[open]").count() == 0
    assert jargon_on(page) == []  # closed: only "Power distribution" and its summary
    page.click("#power > summary")
    page.fill("#ra-name", "rail_5V")
    page.fill("#ra-v", "5")
    page.fill("#ra-e", "0.9")
    page.click("#rail-add button[type=submit]")
    page.wait_for_selector("[data-rail=rail_5V]")
    page.select_option("[data-dev-rail=camera]", "rail_5V")

    def camera_rail():
        rows = api(server, f"/api/projects/{pid}")["equipment"]["installed"]
        return next(r for r in rows if r["name"] == "camera")["rail"]

    eventually(lambda: camera_rail() == "rail_5V")
    view = api(server, f"/api/projects/{pid}")
    camera = next(r for r in view["equipment"]["installed"] if r["name"] == "camera")
    assert camera["rail"] == "rail_5V"
    rail = next(r for r in view["equipment"]["rails"] if r["name"] == "rail_5V")
    assert (rail["kind"], rail["efficiency"]) == ("converter", 0.9)
    # A rail still in use cannot be removed: the reason is shown in the panel.
    page.click("[data-action=rail-remove][data-rail=rail_5V]")
    page.click("dialog[open] button[type=submit]")
    page.wait_for_selector("#pw-err .issue.error")
    assert errors == [], errors
    page.close()


def test_robot_page_offers_allocation_and_thermal_settings(browser, server):
    pid = project(server)
    apply(server, pid, "robot.customize")
    page, errors = open_page(browser, server, pid, "robot", width=1440)
    assert page.locator("#allocation[open], #thermal[open]").count() == 0
    page.click("#allocation > summary")
    assert page.input_value("#alloc") == "redistributed"
    page.select_option("#alloc", "pseudoinverse")
    until(
        page, "document.querySelector('#allocation summary').textContent.includes('Pseudo-inverse')"
    )
    eventually(
        lambda: (
            api(server, f"/api/projects/{pid}")["robot"]["allocation"]["method"] == "pseudoinverse"
        )
    )
    page.click("#thermal > summary")
    page.fill("#th-cooling_coeff_W_per_C", "4")
    page.click("#thermal-form button[type=submit]")

    def cooling():
        document = api(server, f"/api/projects/{pid}")["project"]["robot"]["document"]
        return document["thermal"].get("cooling_coeff_W_per_C")

    eventually(lambda: cooling() == 4)
    assert errors == [], errors
    page.close()
