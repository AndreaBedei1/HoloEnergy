"""Route and track of saved native runs (Results): planned points, recorded track, breaks.

The track keeps every genuine movement and is broken (never joined) where the recorded position
jumps farther than the vehicle could have moved: a respawn, a reset or a teleport.
"""

from __future__ import annotations

import math

import pytest
from native_fakes import FakeOcean
from test_native_runjob import HEAVY, read
from test_ui_mission_modes import (
    browser,  # noqa: F401 - pytest fixture
    call,
    open_page,
)

from holoenergy.dashboard.api.results import result_view, route_view, track_points
from holoenergy.native import runner
from holoenergy.native.control import new_token
from holoenergy.native.jobs import prepare_job
from holoenergy.native.launcher import LauncherSettings


def test_the_vehicle_turns_on_the_spot_then_follows_the_planned_legs(tmp_path):
    """Run with the simulator double: the first leg needs a 90 degree turn, the second a turn
    at the corner. While turning the vehicle stays put; along each leg it stays on the planned
    line (the second leg starts from the planned corner, not from where the first one ended)."""
    plan = {"phases": [
        {"name": "a", "objective": {"type": "goto", "target": [0, 6, -5], "speed_m_s": 0.5,
                                    "yaw_deg": 90},
         "transition": {"type": "arrival", "tolerance_m": 0.5, "timeout_s": 120}},
        {"name": "b", "objective": {"type": "goto", "target": [6, 6, -5], "speed_m_s": 0.5,
                                    "yaw_deg": 0},
         "transition": {"type": "arrival", "tolerance_m": 0.5, "timeout_s": 120}},
    ]}  # fmt: skip
    job = {"mode": "automatic", "scenario_build": {"world": "SimpleUnderwater"}, "robot": HEAVY,
           "mission": plan, "row_every_ticks": 1}  # fmt: skip
    doc, _ = prepare_job(job, LauncherSettings(runs_dir=str(tmp_path)), "turn")

    class Backend:
        def preflight(self, binary):
            return {"identity": {"binary_sha256": "fake"}, "other_holodeck_processes": []}

        def make_env(self, scenario, binary, show_viewport):
            return FakeOcean(start=tuple(scenario["agents"][0]["location"])), "fake"

    native = runner.run_job(doc, new_token(), backend=Backend())
    assert native["outcome"] == "completed"
    data = [__import__("json").loads(x) for x in
            (tmp_path / "turn" / "energy.jsonl").read_text().splitlines() if x.strip()]  # fmt: skip
    start = data[0]["position_m"]
    turn_s = (math.pi / 2) / 0.3
    turning = [r for r in data if r["time_s"] < turn_s - 0.2]
    moved = max(math.dist(r["position_m"][:2], start[:2]) for r in turning)
    assert moved < 0.05, moved  # turned on the spot, no arc
    leg_a = [r for r in data if r["phase"] == "a"]
    assert max(abs(r["position_m"][0] - start[0]) for r in leg_a) < 0.2  # straight up the y axis
    leg_b = [r for r in data if r["phase"] == "b"]
    late_b = leg_b[len(leg_b) // 4 :]  # after the corner
    assert max(abs(r["position_m"][1] - 6.0) for r in late_b) < 0.1  # on the planned line y = 6


def rows(points, dt=0.1, t0=0.0):
    return [{"time_s": t0 + i * dt, "position_m": list(p)} for i, p in enumerate(points)]


def test_route_view_reports_the_last_recorded_yaw_for_the_vehicle_symbol():
    """The Results map draws the vehicle where the run ended, turned to the last recorded yaw;
    rows without an attitude leave the yaw unknown instead of inventing one."""
    data = rows([(0, 0, -5), (1, 0, -5), (2, 0, -5)])
    data[1]["rpy_deg"] = [0.0, 0.0, 90.0]
    data[2]["rpy_deg"] = [0.0, 0.0, 178.5]
    assert route_view({}, data)["end_yaw_deg"] == pytest.approx(178.5)
    data[2]["rpy_deg"] = None  # the last row lost its attitude: the one before it counts
    assert route_view({}, data)["end_yaw_deg"] == pytest.approx(90.0)
    assert route_view({}, rows([(0, 0, -5), (1, 0, -5)]))["end_yaw_deg"] is None


def test_track_keeps_genuine_motion_including_a_quick_start():
    track = track_points(rows([(0, 0, -5), (0.2, 0, -5), (0.5, 0, -5), (0.9, 0.1, -5)]))
    assert None not in track and track[0] == [0, 0, -5] and track[-1] == [0.9, 0.1, -5]


def test_a_teleport_breaks_the_track_instead_of_drawing_a_line():
    data = rows([(0, 0, -5), (0.1, 0, -5)]) + rows([(100, 50, -5), (100.1, 50, -5)], t0=0.2)
    track = track_points(data)
    assert track == [[0, 0, -5], [0.1, 0, -5], None, [100, 50, -5], [100.1, 50, -5]]


def test_time_going_back_is_a_reset_and_breaks_the_track():
    data = rows([(0, 0, -5), (0.1, 0, -5)], t0=5.0) + rows([(0.2, 0, -5), (0.3, 0, -5)])
    assert track_points(data).count(None) == 1
    # A reset that stays in place: only the clock goes back (0.1 s), never a speed jump.
    data = rows([(0, 0, -5), (0.1, 0, -5)], t0=1.0) + rows([(0.1, 0, -5), (0.2, 0, -5)], t0=1.0)
    assert track_points(data).count(None) == 1


def test_route_view_reports_the_break_and_keeps_the_recorded_start():
    report = {"route": {"start_m": [0, 0, -5], "phases": [
        {"name": "a", "outcome": "arrived", "target_m": [10, 0, -5]}]}}  # fmt: skip
    data = rows([(0, 0, -5), (0.1, 0, -5)]) + rows([(100, 50, -5), (100.1, 50, -5)], t0=0.2)
    view = route_view(report, data)
    assert view["breaks"] == 1 and view["track"].count(None) == 1
    assert view["planned"] == [[0, 0, -5], [10, 0, -5]]


def test_fast_genuine_motion_is_one_piece_and_bad_times_are_left_out():
    from holoenergy.dashboard.api.results import TRACK_MAX_SPEED_M_S

    speed = 0.9 * TRACK_MAX_SPEED_M_S  # faster than any mission but physically possible
    data = rows([(speed * 0.1 * i, 0, -5) for i in range(20)])
    assert None not in track_points(data)
    data.insert(5, {"time_s": "later", "position_m": [50, 50, -5]})
    data.insert(9, {"position_m": [60, 60, -5]})
    assert None not in track_points(data) and [50, 50, -5] not in track_points(data)


@pytest.mark.parametrize("bad", [None, [1, 2], ["x", 0, 0], [float("nan"), 0, 0]])
def test_invalid_position_samples_are_left_out(bad):
    data = rows([(0, 0, -5), (0.1, 0, -5)])
    data.insert(1, {"time_s": 0.05, "position_m": bad})
    assert track_points(data) == [[0, 0, -5], [0.1, 0, -5]]


def test_old_runs_without_recorded_targets_resolve_the_plan_from_the_spawn():
    report = {"native_plan": {"phases": [
        {"objective": {"type": "depth", "depth_change_m": 2.0}},
        {"objective": {"type": "transit", "heading_deg": 90, "distance_m": 10.0}},
        {"objective": {"type": "hold"}},
        {"objective": {"type": "return"}},
    ]}}  # fmt: skip
    view = route_view(report, rows([(3, 4, -5), (3, 4, -5.1)]))
    planned = [[round(v, 6) for v in p] for p in view["planned"]]
    assert planned == [[3, 4, -5], [3, 4, -7], [3, 14, -7], [3, 4, -5]]
    assert view["basis"].startswith("plan resolved")


def test_old_runs_keep_their_waypoints_saved_as_goto_targets():
    report = {"native_plan": {"phases": [
        {"objective": {"type": "goto", "target": [500, -600, -290]}},
        {"objective": {"type": "return"}},
    ]}}  # fmt: skip
    view = route_view(report, rows([(486, -632, -292), (486, -632, -291.9)]))
    assert view["planned"] == [[486, -632, -292], [500, -600, -290], [486, -632, -292]]


def test_a_stopped_run_still_shows_the_rest_of_the_plan():
    report = {
        "native_plan": {"phases": [
            {"objective": {"type": "goto", "target": [10, 0, -5]}},
            {"objective": {"type": "goto", "target": [10, 10, -5]}},
            {"objective": {"type": "return"}},
        ]},
        "route": {"start_m": [0, 0, -5], "phases": [
            {"name": "a", "outcome": "arrived", "target_m": [10, 0, -5]},
            {"name": "b", "outcome": "stopped_by_user", "target_m": [10, 10, -5]},
        ]},
    }  # fmt: skip
    view = route_view(report, rows([(0, 0, -5), (5, 0, -5)], dt=5))
    assert view["planned"] == [[0, 0, -5], [10, 0, -5], [10, 10, -5], [0, 0, -5]]


def test_the_piece_before_a_break_ends_at_the_last_recorded_position():
    before = rows([(0.01 * i, 0, -5) for i in range(3002)])
    after = rows([(100, 0, -5), (100.01, 0, -5)], t0=300.2)  # 70 m in 0.1 s: a respawn
    track = track_points(before + after)
    cut = track.index(None)
    assert track[cut - 1] == [pytest.approx(30.01), 0, -5]


def test_runner_records_phase_targets_and_results_draw_them(tmp_path):
    plan = {"phases": [
        {"name": "down", "objective": {"type": "depth", "depth_change_m": 1.0, "speed_m_s": 0.2},
         "transition": {"type": "arrival", "timeout_s": 20, "tolerance_m": 0.5}},
        {"name": "wait", "objective": {"type": "hold"},
         "transition": {"type": "time", "duration_s": 1.0}},
    ]}  # fmt: skip
    job = {"mode": "automatic", "scenario_build": {"world": "SimpleUnderwater"}, "robot": HEAVY,
           "mission": plan, "row_every_ticks": 5}  # fmt: skip
    doc, _ = prepare_job(job, LauncherSettings(runs_dir=str(tmp_path)), "rv")

    class Backend:
        def preflight(self, binary):
            return {"identity": {"binary_sha256": "fake"}, "other_holodeck_processes": []}

        def make_env(self, scenario, binary, show_viewport):
            return FakeOcean(), "fake"

    native = runner.run_job(doc, new_token(), backend=Backend())
    saved, report = read(doc)
    route = report["route"]
    start = doc["scenario"]["agents"][0]["location"]
    assert route["start_m"] == start
    down = route["phases"][0]
    assert down["target_m"] == pytest.approx([start[0], start[1], start[2] - 1.0])
    end, target = down["end_position_m"], down["target_m"]
    assert down["end_error_m"] == pytest.approx(
        sum((a - b) ** 2 for a, b in zip(end, target, strict=True)) ** 0.5
    )
    assert down["end_error_m"] <= 0.5 and down["outcome"] == "arrived"  # within its tolerance
    assert down["entry_position_m"] == pytest.approx(start, abs=1e-6)
    assert route["phases"][1]["target_m"] == pytest.approx(down["target_m"])  # hold in place
    energy_rows = [__import__("json").loads(x) for x in
                   (tmp_path / "rv" / "energy.jsonl").read_text().splitlines() if x.strip()]  # fmt: skip
    view = result_view(report, energy_rows)
    assert view["route"]["planned"][0] == start and len(view["route"]["planned"]) == 2
    assert view["route"]["track"] and view["route"]["breaks"] == 0
    assert view["series"]["depth_m"] and native["outcome"] == "completed"


def test_communication_energy_is_never_hidden_from_the_breakdown():
    report = {"category_energy_Wh": {"propulsion": 8.0, "communications": 2.0},
              "terminal_energy_Wh": 10.0, "duration_s": 100.0,
              "device_energy_Wh": {"communications.acoustic": 2.0}}  # fmt: skip
    view = result_view(report, [])
    rows = {r["label"]: r for r in view["breakdowns"]["subsystem"]["rows"]}
    assert "Communications" in rows and view["communications"] is not None


def test_a_run_without_a_modem_shows_no_communication_panel():
    report = {"device_energy_Wh": {"light_1": 1.0}, "category_energy_Wh": {"communications": 0.0},
              "robot": {"components": [{"name": "light_1", "category": "lighting"}]}}  # fmt: skip
    view = result_view(report, [])
    assert view["communications"] is None
    labels = [r["label"] for r in view["breakdowns"]["subsystem"]["rows"]]
    assert "Communications" not in labels


# ------------------------------------------------------------------ saved run in the browser


@pytest.fixture(scope="module")
def dashboard(tmp_path_factory):
    from holoenergy.dashboard.server import DashboardServer

    with DashboardServer(0, 0, workspace=tmp_path_factory.mktemp("ws")) as srv:
        yield srv


def test_saved_run_route_is_readable_true_to_scale_and_depth_points_down(
    browser,  # noqa: F811 - pytest fixture
    dashboard,
):
    """A finished native run opened from Results: an L-shaped route far from the world origin
    (negative coordinates) fills the map, keeps one scale on both axes, starts where the vehicle
    started (no line from an earlier position) and the depth profile has the surface on top."""
    import json

    status, view = call(dashboard, "/api/projects", {"name": "route", "robot": "bluerov2-heavy"})
    pid = view["project"]["id"]
    start = [486.0, -632.0, -8.0]
    plan = {"phases": [
        {"name": "lane", "objective": {"type": "goto", "target": [501.0, -632.0, -10.0],
                                       "speed_m_s": 0.5},
         "transition": {"type": "arrival", "timeout_s": 120, "tolerance_m": 0.5}},
        {"name": "shift", "objective": {"type": "goto", "target": [501.0, -638.0, -10.0],
                                        "speed_m_s": 0.3},
         "transition": {"type": "arrival", "timeout_s": 120, "tolerance_m": 0.5}},
    ]}  # fmt: skip
    job = {"mode": "automatic", "robot": HEAVY, "mission": plan, "row_every_ticks": 5,
           "project_id": pid, "label": "route-check",
           "scenario_build": {"world": "PierHarbor", "location": start}}  # fmt: skip
    doc, _ = prepare_job(job, LauncherSettings(runs_dir=str(dashboard.runs_dir)), "rv-saved")

    class Backend:
        def preflight(self, binary):
            return {"identity": {"binary_sha256": "fake"}, "other_holodeck_processes": []}

        def make_env(self, scenario, binary, show_viewport):
            return FakeOcean(start=tuple(scenario["agents"][0]["location"])), "fake"

    assert runner.run_job(doc, new_token(), backend=Backend())["outcome"] == "completed"
    path = dashboard.runs_dir / "rv-saved.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**report, "source": "native", "completed": True}), encoding="utf-8")

    page, errors = open_page(browser, dashboard, pid, "results/rv-saved.json", width=1280)
    page.wait_for_selector("svg.route-map path.rt-track")
    geo = page.evaluate(
        r"""() => {
          const svg = document.querySelector('svg.route-map');
          const box = (el) => { const b = el.getBBox(); return { width: b.width, height: b.height }; };
          const start = svg.querySelector('.rt-pt.start circle');
          const d = svg.querySelector('path.rt-track').getAttribute('d');
          const first = d.match(/^M([\d.]+) ([\d.]+)/);
          const ticks = [...document.querySelectorAll('[data-chart=ch-depth] text.tick')]
            .filter((t) => t.getAttribute('text-anchor') === 'end')
            .map((t) => [parseFloat(t.textContent), parseFloat(t.getAttribute('y'))]);
          return { W: svg.width.baseVal.value, H: svg.height.baseVal.value,
                   plan: box(svg.querySelector('path.rt-plan')), track: box(svg.querySelector('path.rt-track')),
                   start: [parseFloat(start.getAttribute('cx')), parseFloat(start.getAttribute('cy'))],
                   first: [parseFloat(first[1]), parseFloat(first[2])], ticks };
        }"""
    )
    # The run's end is the vehicle symbol (FakeOcean reports an attitude) and each of the two
    # legs gets one direction arrow.
    assert page.locator("#res-route .rt-end .rv").count() == 1
    assert page.locator("#res-route .rt-flow .tip").count() == 2
    plan_box = geo["plan"]
    # Readable: the 15 m x 6 m route spans most of the drawing area, not a corner of it.
    assert plan_box["width"] > 0.6 * (geo["W"] - 44)
    # True to scale: 15 m across and 6 m down in pixels keep the 2.5 ratio.
    assert plan_box["width"] / plan_box["height"] == pytest.approx(15 / 6, rel=0.03)
    # The track starts at the start marker (point A), not at an earlier position.
    assert geo["first"] == pytest.approx(geo["start"], abs=2.0)
    # Depth: smaller depths are drawn higher (the surface on top).
    ticks = sorted(geo["ticks"])
    assert len(ticks) >= 2 and ticks[0][1] < ticks[-1][1]
    assert errors == []
    page.close()


def test_native_rows_give_equipment_and_communication_power_to_the_charts():
    """Native rows carry each device's power in component_power_W (no per-category fields):
    the Results charts and the communication peak are computed from it."""
    report = {"category_energy_Wh": {"propulsion": 1.0, "compute": 0.1, "communications": 0.01},
              "terminal_energy_Wh": 1.11, "duration_s": 2.0,
              "device_energy_Wh": {"computer": 0.1, "modem": 0.005, "comms.acoustic": 0.005},
              "robot": {"components": [{"name": "modem", "category": "communications"}]}}  # fmt: skip
    rows = [
        {"time_s": 0.0, "power_total_W": 10.8, "power_propulsion_W": 6.0, "power_payload_W": 4.8,
         "component_power_W": {"computer": 4.0, "modem": 0.8, "comms.acoustic": 0.0}},
        {"time_s": 1.0, "power_total_W": 39.0, "power_propulsion_W": 6.0, "power_payload_W": 4.0,
         "component_power_W": {"computer": 4.0, "modem": 0.0, "comms.acoustic": 29.0}},
    ]  # fmt: skip
    view = result_view(report, rows)
    assert view["series"]["power_equipment_W"] == [4.0, 4.0]
    assert view["series"]["power_communications_W"] == [0.8, 29.0]
    peak = next(t for t in view["communications"]["tiles"] if t["key"] == "comm_peak")
    assert peak["value"] == pytest.approx(29.0)


def test_the_desert_share_of_the_modem_is_named_after_the_modem():
    from holoenergy.dashboard.api.results import device_names

    report = {"communications": {"modem": "modem", "medium": "acoustic"},
              "device_energy_Wh": {"modem": 0.005, "comms.acoustic": 0.04},
              "robot": {"profile": "package:vehicles/bluerov2_heavy_holoocean.yaml", "components": [
                  {"name": "modem", "category": "communications", "device": "x",
                   "profile": "package:communications/evologics_s2cm_18_34_1000m.yaml"}]}}  # fmt: skip
    names = device_names(report)
    assert names["comms.acoustic"] == f"{names['modem']}, DESERT"
