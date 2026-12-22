"""Live HoloOcean view on the Simulation page: capture sensor, frame file, endpoint and page.

The runner tests use the rigid-body double of ``native_fakes`` (HoloOcean is never started);
the double returns a BGRA image under the capture sensor's name every tenth tick, as HoloOcean
does for a ``ViewportCapture`` at 10 Hz on a 100 Hz scenario. The browser test drives the real
server with the enforced CSP (skipped without Playwright/Chromium).
"""

import base64
import io
import json
import os
import socket
import time
import urllib.error
import urllib.request

import numpy as np
import pytest
from native_fakes import FakeOcean
from test_native_runjob import HEAVY, drift_plan, read
from test_ui_mission_modes import (
    FakeLauncher,
    browser,  # noqa: F401 - pytest fixture
    call,
    new_project,
    open_page,
    stop_session,
    until,
)

from holoenergy import sensor_policy
from holoenergy.dashboard.server import DashboardServer
from holoenergy.native import live_view, runner
from holoenergy.native.control import new_token
from holoenergy.native.jobs import JobError, prepare_job
from holoenergy.native.launcher import LauncherSettings

pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")


def bgra(width=96, height=54, colour=(10, 20, 200)):
    """A HoloOcean-like BGRA frame: ``colour`` is (B, G, R)."""
    image = np.zeros((height, width, 4), dtype=np.uint8)
    image[:, :, :3] = colour
    image[:, :, 3] = 255
    return image


# 32 x 18 JPEG images (red, green) made once with Pillow: no Pillow needed to run these tests.
_JPEG_HEAD = (
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABALDA4MChAODQ4SERATGCgaGBYWGDEjJR0oOjM9PDkzODdASFxOQERX"
    "RTc4UG1RV19iZ2hnPk1xeXBkeFxlZ2P/2wBDARESEhgVGC8aGi9jQjhCY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2Nj"
    "Y2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2P/wAARCAASACADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAA"
    "AAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAk"
    "M2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKT"
    "lJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QA"
    "HwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdh"
    "cRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hp"
    "anN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk"
    "5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD"
)
RED_JPEG = base64.b64decode(_JPEG_HEAD + "Dooorzz6sKKKKACiiigAooooA/9k=")
GREEN_JPEG = base64.b64decode(_JPEG_HEAD.removesuffix("D") + "BlFFFeCfMhRRRQAUUUUAFFFFAH/9k=")


def jpeg(colour="red"):
    return RED_JPEG if colour == "red" else GREEN_JPEG


def marker(image):
    """Stand-in encoder: JPEG start marker plus the first pixel's channels as written."""
    return b"\xff\xd8" + bytes(np.asarray(image)[0, 0, :3].tolist())


# ---------------------------------------------------------------- capture sensor and writer


def test_live_view_adds_one_host_capture_sensor_and_matches_the_viewport():
    scenario = {
        "world": "SimpleUnderwater",
        "agents": [{"agent_name": "rov0", "agent_type": "BlueROV2", "sensors": [
            {"sensor_type": "PoseSensor"}, {"sensor_type": "ViewportCapture"}]}],
    }  # fmt: skip
    out = live_view.with_live_view(scenario)
    sensors = out["agents"][0]["sensors"]
    assert [s["sensor_type"] for s in sensors] == ["PoseSensor", "ViewportCapture"]
    capture = sensors[-1]
    assert capture["sensor_name"] == live_view.SENSOR_NAME
    size = capture["configuration"]
    assert (out["window_width"], out["window_height"]) == (
        size["CaptureWidth"],
        size["CaptureHeight"],
    )
    assert sensor_policy.classify("ViewportCapture")["kind"] == "host"  # no vehicle load
    assert "window_width" not in scenario and len(scenario["agents"][0]["sensors"]) == 2


def test_writer_keeps_the_latest_frame_throttles_and_removes_the_file(tmp_path):
    now = [0.0]
    writer = live_view.LiveViewWriter(tmp_path, max_fps=10, clock=lambda: now[0], encode=marker)
    writer.on_tick({"PoseSensor": None}, 0.0)  # a tick without an image writes nothing
    path = tmp_path / live_view.FRAME_FILE
    assert not path.exists()
    writer.on_tick({live_view.SENSOR_NAME: bgra(colour=(1, 2, 3))}, 0.1)
    assert path.read_bytes() == b"\xff\xd8\x01\x02\x03"
    now[0] = 0.05  # faster than 10 files per second: skipped
    writer.on_tick({live_view.SENSOR_NAME: bgra(colour=(4, 5, 6))}, 0.2)
    assert path.read_bytes() == b"\xff\xd8\x01\x02\x03"
    assert writer.counters()["frames_throttled"] == 1
    now[0] = 0.2
    writer.on_tick({live_view.SENSOR_NAME: bgra(colour=(7, 8, 9))}, 0.3)
    assert path.read_bytes() == b"\xff\xd8\x07\x08\x09"  # the newer frame replaced the file
    assert writer.counters()["frames_written"] == 2
    assert not path.with_name(live_view.FRAME_FILE + ".tmp").exists()
    writer.on_close()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "failure", [ImportError("No module named 'PIL'"), OSError("encoder error"), ValueError("dtype")]
)
def test_an_encoder_failure_turns_the_live_view_off_and_the_run_goes_on(tmp_path, failure):
    def broken(image):
        raise failure

    writer = live_view.LiveViewWriter(tmp_path, encode=broken)
    for t in range(3):
        writer.on_tick({live_view.SENSOR_NAME: bgra()}, float(t))  # never raises
    counters = writer.counters()
    assert counters["disabled"] is True and str(failure) in counters["last_error"]
    assert counters["frames_written"] == 0 and list(tmp_path.iterdir()) == []


def test_a_frame_the_server_is_reading_is_skipped_and_counted_apart(tmp_path, monkeypatch):
    writer = live_view.LiveViewWriter(tmp_path, max_fps=1000, encode=marker)
    writer.on_tick({live_view.SENSOR_NAME: bgra(colour=(1, 2, 3))}, 0.0)

    def busy(src, dst):
        raise PermissionError(5, "Access is denied", str(dst))

    monkeypatch.setattr(live_view.os, "replace", busy)
    writer.last = None
    writer.on_tick({live_view.SENSOR_NAME: bgra(colour=(4, 5, 6))}, 0.1)
    counters = writer.counters()
    assert counters["replace_failures"] == 1 and counters["frames_throttled"] == 0
    assert str(tmp_path) not in counters["last_error"]  # no local path in native.json
    assert (tmp_path / live_view.FRAME_FILE).read_bytes() == b"\xff\xd8\x01\x02\x03"


def test_close_retries_while_the_server_holds_the_file(tmp_path, monkeypatch):
    writer = live_view.LiveViewWriter(tmp_path, encode=marker)
    writer.on_tick({live_view.SENSOR_NAME: bgra()}, 0.0)
    real, calls = live_view.Path.unlink, []

    def unlink(self, missing_ok=False):
        calls.append(self.name)
        if self.name == live_view.FRAME_FILE and calls.count(self.name) < 3:
            raise PermissionError(32, "in use")
        return real(self, missing_ok=missing_ok)

    monkeypatch.setattr(live_view.Path, "unlink", unlink)
    writer.on_close(sleep=lambda s: None)
    assert calls.count(live_view.FRAME_FILE) == 3 and writer.counters()["left_behind"] == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("ticks,hz", [(100, 20), (10, 10), (30, 15), (7, 7), (1, 1), (1000, 20)])
def test_capture_rate_never_exceeds_the_tick_rate(ticks, hz):
    scenario = {"world": "W", "ticks_per_sec": ticks,
                "agents": [{"agent_name": "a", "agent_type": "BlueROV2", "sensors": []}]}  # fmt: skip
    sensor = live_view.with_live_view(scenario)["agents"][0]["sensors"][-1]
    assert sensor["Hz"] == hz and ticks % hz == 0


def test_jpeg_encoding_swaps_holoocean_bgra_to_rgb():
    image_module = pytest.importorskip("PIL.Image")  # in HoloOcean's interpreter (matplotlib)
    data = live_view.encode_jpeg(bgra(colour=(10, 20, 200)))  # B, G, R: a red image
    pixel = image_module.open(io.BytesIO(data)).convert("RGB").getpixel((5, 5))
    assert data[:2] == b"\xff\xd8" and pixel[0] > 150 and pixel[2] < 60


def test_job_option_live_view_is_a_boolean(tmp_path):
    settings = LauncherSettings(runs_dir=str(tmp_path))
    base = {"mode": "automatic", "scenario_build": {"world": "SimpleUnderwater"}, "robot": HEAVY}
    doc, prepared = prepare_job({**base, "live_view": True}, settings, "r1")
    assert doc["live_view"] is True
    types = [s["sensor_type"] for s in prepared["scenario"]["agents"][0]["sensors"]]
    assert types.count("ViewportCapture") == 1
    doc, prepared = prepare_job(base, settings, "r2")
    assert doc["live_view"] is False
    assert "ViewportCapture" not in str(prepared["scenario"])
    with pytest.raises(JobError, match="live_view"):
        prepare_job({**base, "live_view": "yes"}, settings, "r3")


# ---------------------------------------------------------------- runner


class CapturingOcean(FakeOcean):
    """The double plus HoloOcean's capture: an image every tenth tick (10 Hz at 100 Hz)."""

    def __init__(self):
        super().__init__()
        self.ticks = 0
        self.quality = None

    def set_render_quality(self, quality):
        self.quality = quality

    def step(self, action):
        state = super().step(action)
        self.ticks += 1
        if self.ticks % 10 == 0:
            state[live_view.SENSOR_NAME] = bgra()
        return state


class CapturingBackend:
    def __init__(self):
        self.scenario = self.env = None

    def preflight(self, binary):
        return {"identity": {"binary_sha256": "fake"}, "other_holodeck_processes": []}

    def make_env(self, scenario, binary, show_viewport):
        self.scenario, self.env = scenario, CapturingOcean()
        return self.env, "fake-uuid"


def test_run_with_live_view_keeps_the_latest_frame_while_running_and_cleans_up(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(live_view, "encode_jpeg", marker)  # Pillow lives in HoloOcean's interpreter
    settings = LauncherSettings(runs_dir=str(tmp_path))
    base = {"mode": "automatic", "scenario_build": {"world": "SimpleUnderwater"}, "robot": HEAVY}
    doc, _ = prepare_job(
        {**base, "live_view": True, "mission": drift_plan(("drift", 2.0, {}))}, settings, "lv"
    )
    frame = tmp_path / "lv" / live_view.FRAME_FILE
    seen = []

    class Watch:
        def on_tick(self, state, sim_time_s):
            if frame.exists():
                seen.append(frame.read_bytes()[:2])

    backend = CapturingBackend()
    native = runner.run_job(doc, new_token(), hooks=[Watch()], backend=backend)
    assert native["outcome"] == "completed"
    assert seen and set(seen) == {b"\xff\xd8"}  # a JPEG was on disk during the run
    assert not frame.exists()  # and removed when the run closed
    capture = [s for s in backend.scenario["agents"][0]["sensors"]
               if s["sensor_type"] == "ViewportCapture"]  # fmt: skip
    assert len(capture) == 1 and capture[0]["sensor_name"] == live_view.SENSOR_NAME
    saved, report = read(doc)
    assert saved["live_view"] is True and saved["live_view_frames"]["frames_written"] >= 1
    assert backend.env.quality == 0 and saved["render_quality"] == 0
    assert report is not None and report["outcome"] == "completed"


def test_run_without_live_view_adds_no_capture_and_writes_no_frame(tmp_path):
    settings = LauncherSettings(runs_dir=str(tmp_path))
    base = {"mode": "automatic", "scenario_build": {"world": "SimpleUnderwater"}, "robot": HEAVY}
    doc, _ = prepare_job({**base, "mission": drift_plan(("drift", 1.0, {}))}, settings, "plain")
    backend = CapturingBackend()
    native = runner.run_job(doc, new_token(), backend=backend)
    assert native["outcome"] == "completed" and native["live_view"] is False
    assert "live_view_frames" not in native and "render_quality" not in native
    assert backend.env.quality is None  # the benchmark runs keep HoloOcean's own rendering
    assert "ViewportCapture" not in str(backend.scenario)
    assert not (tmp_path / "plain" / live_view.FRAME_FILE).exists()


# ---------------------------------------------------------------- endpoint


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    with DashboardServer(
        0, 0, workspace=tmp_path_factory.mktemp("ws"), native_launcher=FakeLauncher
    ) as srv:
        yield srv


def frame(server, after=None):
    url = server.url + "api/sim/frame" + (f"?after={after}" if after else "")
    with urllib.request.urlopen(url, timeout=30) as r:
        return r.status, r.headers.get("Content-Type"), r.headers.get("X-Frame-Id"), r.read()


def run_dir(server):
    run_id = call(server, "/api/sim/status")[1]["run_id"]
    return server.runs_dir / run_id


def test_frame_endpoint_serves_the_running_sessions_latest_image_only(server):
    stop_session(server)
    pid = new_project(server)
    call(server, f"/api/projects/{pid}/preset", {"preset": "out-and-back"})
    assert call(server, f"/api/projects/{pid}/simulate", {"mode": "auto"})[0] == 200
    job = FakeLauncher.jobs[-1]
    assert job["live_view"] is True and job["show_viewport"] is False and job["realtime"] is True
    assert call(server, "/api/sim/status")[1]["live_view"] is True
    assert frame(server)[0] == 204  # no image yet
    folder = run_dir(server)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / live_view.FRAME_FILE).write_bytes(jpeg())
    status, kind, frame_id, body = frame(server)
    assert (status, kind) == (200, "image/jpeg") and body == jpeg() and frame_id
    assert frame(server, after=frame_id)[0] == 204  # the page already has this image
    time.sleep(0.02)
    (folder / live_view.FRAME_FILE).write_bytes(jpeg("green"))
    os.utime(folder / live_view.FRAME_FILE, ns=(time.time_ns(), time.time_ns() + 10**9))
    assert frame(server, after=frame_id)[0] == 200
    (folder / live_view.FRAME_FILE).write_bytes(b"<html>not an image</html>")
    assert frame(server)[0] == 204  # only JPEG data is served
    (folder / live_view.FRAME_FILE).write_bytes(jpeg())
    assert frame(server)[0] == 200
    stop_session(server)
    assert frame(server)[0] == 204  # an ended run: the page keeps its last image
    assert (
        call(server, f"/api/projects/{pid}/simulate", {"mode": "auto", "viewport": False})[0] == 200
    )
    assert FakeLauncher.jobs[-1]["live_view"] is False
    folder = run_dir(server)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / live_view.FRAME_FILE).write_bytes(jpeg())
    assert frame(server)[0] == 204  # a run without live view never serves a file
    stop_session(server)


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "evil.example"},
        {"Origin": "http://evil.example"},
        {"Sec-Fetch-Site": "cross-site"},  # an <img> on another web page
        {"Sec-Fetch-Site": "same-site"},
    ],
)
def test_frame_endpoint_refuses_other_sites(server, headers):
    stop_session(server)
    pid = new_project(server)
    call(server, f"/api/projects/{pid}/preset", {"preset": "out-and-back"})
    assert call(server, f"/api/projects/{pid}/simulate", {"mode": "auto"})[0] == 200
    folder = run_dir(server)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / live_view.FRAME_FILE).write_bytes(jpeg())
    ok = urllib.request.Request(
        server.url + "api/sim/frame", headers={"Sec-Fetch-Site": "same-origin"}
    )
    with urllib.request.urlopen(ok, timeout=30) as r:
        assert r.status == 200 and r.headers["Cross-Origin-Resource-Policy"] == "same-origin"
    req = urllib.request.Request(server.url + "api/sim/frame", headers=headers)
    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(req, timeout=30)
    assert caught.value.code == 403
    stop_session(server)


# ---------------------------------------------------------------- page


def test_simulation_page_shows_loading_then_the_live_image_and_keeps_everything_else(
    browser,  # noqa: F811 - pytest fixture
    server,
):
    stop_session(server)
    pid = new_project(server)
    call(server, f"/api/projects/{pid}/preset", {"preset": "out-and-back"})
    page, errors = open_page(browser, server, pid, "simulation")
    page.wait_for_selector("[data-action=run]:not([disabled])")
    page.click("[data-action=run]")
    page.wait_for_selector("#live .live-video", timeout=20_000)
    until(page, "document.querySelector('.lv-msg').textContent.length > 0")
    assert page.locator(".lv-img").is_hidden()
    # Everything the live view had is still there next to the image.
    for selector in (
        ".battery",
        "svg.route-map",
        ".live-tiles",
        ".live-eq-box",
        "[data-action=stop]",
    ):
        assert page.locator(f"#live {selector}").count() >= 1, selector
    folder = run_dir(server)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / live_view.FRAME_FILE).write_bytes(jpeg())
    until(
        page,
        "!document.querySelector('.lv-img').hidden && document.querySelector('.lv-img').naturalWidth === 32",
    )
    until(page, "document.querySelector('.live-video').classList.contains('is-live')")
    # The redraws of the live view (twice a second) never take the image out of the page, so
    # it neither reloads nor restarts its animations; the data around it is still redrawn.
    page.evaluate(
        """() => { window.__moved = 0; new MutationObserver((records) => records.forEach((r) =>
             r.removedNodes.forEach((n) => { if (n.classList?.contains('live-video')) window.__moved++; })))
           .observe(document.querySelector('#live-body'), { childList: true, subtree: true });
           window.__side = document.querySelector('#lv-side'); }"""
    )
    requests = []
    page.on("request", lambda r: requests.append(r.url) if "/api/sim/frame" in r.url else None)
    page.wait_for_timeout(1500)
    assert page.evaluate("window.__moved") == 0
    assert page.evaluate("window.__side !== document.querySelector('#lv-side')")  # redrawn
    assert page.evaluate("document.querySelectorAll('.live-video').length") == 1
    assert 5 <= len(requests) <= 25  # one chain, about ten requests per second
    assert page.locator(".lv-overlay").is_hidden()
    # When the run ends the figure keeps the last image, marked as such (recorded as it happens:
    # a fake run has no telemetry, so the page then reloads the project without a live view).
    page.evaluate(
        """() => { window.__ended = false; const fig = document.querySelector('.live-video');
           new MutationObserver(() => { if (fig.classList.contains('is-ended')
             && fig.querySelector('.lv-badge-text').textContent === 'Last image') window.__ended = true; })
           .observe(fig, { attributes: true, subtree: true, childList: true, characterData: true }); }"""
    )
    stop_session(server)
    until(page, "window.__ended === true")
    # A run without the live image: no frame requests, and the page says why.
    page.uncheck("#sim-viewport")
    requests.clear()
    page.wait_for_selector("[data-action=run]:not([disabled])")
    page.click("[data-action=run]")
    until(page, "document.querySelector('.lv-msg')?.textContent.startsWith('No live image')")
    page.wait_for_timeout(1200)
    assert requests == []
    assert errors == []
    stop_session(server)
    page.close()


def send_position(server, run_id, position, n=8):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for k in range(n):
            sample = {
                "schema_version": 1,
                "event": "sample",
                "energy": {"time_s": 0.5 * k, "soc": 0.9, "power_total_W": 40.0, "run_id": "lv"},
                "native": {"run_id": run_id, "phase": "out", "sim_time_s": 0.5 * k,
                           "position_m": [position[0] + 0.5 * k, position[1], -7.0]},
            }  # fmt: skip
            sock.sendto(json.dumps(sample).encode(), ("127.0.0.1", server.telemetry_port))
            time.sleep(0.12)


def track_moves(page):
    """Pieces of the drawn track: the number of 'M' commands of its path."""
    d = page.get_attribute("#live-route .rt-track", "d") or ""
    return d.count("M"), d


def send_samples(server, run_id, samples):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for t, (x, y) in samples:
            sample = {
                "schema_version": 1,
                "event": "sample",
                "energy": {"time_s": t, "soc": 0.9, "power_total_W": 40.0, "run_id": run_id},
                "native": {"run_id": run_id, "phase": "out", "sim_time_s": t,
                           "position_m": [x, y, -7.0]},
            }  # fmt: skip
            sock.sendto(json.dumps(sample).encode(), ("127.0.0.1", server.telemetry_port))
            time.sleep(0.12)


def test_new_run_track_never_starts_at_the_previous_runs_last_position(
    browser,  # noqa: F811 - pytest fixture
    server,
):
    """Regression: the long initial line. While a new run loads, the telemetry store still
    holds the previous run's last sample; it must not become the first point of the track."""
    stop_session(server)
    pid = new_project(server)
    call(server, f"/api/projects/{pid}/preset", {"preset": "out-and-back"})
    page, errors = open_page(browser, server, pid, "simulation")
    page.wait_for_selector("[data-action=run]:not([disabled])")
    page.click("[data-action=run]")
    page.wait_for_selector("#live [data-action=stop]")
    first = call(server, "/api/sim/status")[1]["run_id"]
    send_samples(server, first, [(0.25 * k, (20.0 + 0.2 * k, 0.0)) for k in range(16)])
    page.wait_for_selector("#live-route .rt-track", state="attached")
    stop_session(server)
    page.wait_for_selector("[data-action=run]:not([disabled])")
    page.click("[data-action=run]")  # same project, same route: a second run
    page.wait_for_selector("#live [data-action=stop]")
    page.wait_for_timeout(1500)  # several polls with only the first run's sample in the store
    native = page.evaluate("fetch('/api/state').then(r => r.json()).then(s => s.native)")
    assert native["run_id"] == first  # the store still holds the first run's last sample
    assert page.locator("#live-route .rt-track").count() == 0
    second = call(server, "/api/sim/status")[1]["run_id"]
    send_samples(server, second, [(0.25 * k, (0.1 * k, 0.0)) for k in range(16)])
    page.wait_for_selector("#live-route .rt-track", state="attached")
    pieces, d = track_moves(page)
    assert pieces == 1, d
    xs = [float(p.split()[0]) for p in d.replace("M", "L").split("L") if p.strip()]
    start_px = float(page.get_attribute("#live-route .rt-pt.start circle", "cx"))
    assert max(abs(x - start_px) for x in xs) < 40, (d, start_px)  # 1 m of track, no 20 m line
    # A jump no vehicle can make (60 m in 0.5 s: a respawn) starts a new piece of track.
    send_samples(server, second, [(4.0 + 0.25 * k, (60.0 + 0.1 * k, 0.0)) for k in range(8)])
    for _ in range(150):  # the page polls twice a second; under load it may take longer
        if track_moves(page)[0] == 2:
            break
        page.wait_for_timeout(100)
    assert track_moves(page)[0] == 2
    assert errors == []
    stop_session(server)
    page.close()


def test_route_map_drops_the_vehicle_of_another_run_or_an_older_mission(
    browser,  # noqa: F811 - pytest fixture
    server,
):
    stop_session(server)
    pid = new_project(server)
    call(server, f"/api/projects/{pid}/preset", {"preset": "out-and-back"})
    page, errors = open_page(browser, server, pid, "simulation")
    page.wait_for_selector("[data-action=run]:not([disabled])")
    page.click("[data-action=run]")
    page.wait_for_selector("#live [data-action=stop]")
    first = call(server, "/api/sim/status")[1]["run_id"]
    send_position(server, first, (200.0, 300.0))  # far from the out-and-back route
    page.wait_for_selector("#live-route .rt-here", state="attached")
    stop_session(server)
    # A new mission far from where the last run ended: its route is drawn alone, full size.
    call(server, f"/api/projects/{pid}/preset", {"preset": "dam-inspection"})
    page.reload()
    page.wait_for_selector("#live-route svg.route-map")
    assert page.locator("#live-route .rt-here").count() == 0
    assert page.locator("#live-route .rt-track").count() == 0
    scale = page.text_content("#live-route .rt-scale text")
    assert float(scale.split()[0]) <= 20, scale  # dam legs span 20 m, not 300 m
    # A new run loading: the previous run's telemetry is not shown as its own.
    page.wait_for_selector("[data-action=run]:not([disabled])")
    page.click("[data-action=run]")
    page.wait_for_selector("#live [data-action=stop]")
    page.wait_for_timeout(1200)
    assert page.locator("#live-route .rt-here").count() == 0
    assert page.inner_text(".bat-soc") == "unavailable"
    second = call(server, "/api/sim/status")[1]["run_id"]
    assert second != first
    send_position(server, second, (45.0, 91.5))
    page.wait_for_selector("#live-route .rt-here", state="attached")
    assert errors == []
    stop_session(server)
    page.close()
