"""Live view of a native run: HoloOcean's own viewport, captured with the window hidden.

A job with ``live_view: true`` gets one ``ViewportCapture`` sensor on the controlled agent (the
host-side capture of :mod:`holoenergy.sensor_policy`: not vehicle hardware, 0 W, no effect on
the physics) and the scenario's viewport is set to the capture size. :class:`LiveViewWriter`
is a runner hook: on the ticks that carry an image it writes the latest frame as a JPEG file
in the run folder (atomic replace, at most ``max_fps`` files per wall-clock second), which the
dashboard serves to the Simulation page. The file is removed when the run closes.

Cost (measured 2026-12-02 on the development machine, SimpleUnderwater, 1000 ticks at 100 Hz,
window hidden): without a capture 0.56x real time; with the capture 0.24x at 2, 5 and 10 Hz
alike (HoloOcean renders every tick once a capture sensor exists, so the rate is nearly free);
0.35x with render quality 0, which the runner sets while the live view is on. The rendering
quality changes the image only, never the physics.
"""

from __future__ import annotations

import copy
import io
import os
import time
from pathlib import Path

SENSOR_NAME = "LiveView"
FRAME_FILE = "live_view.jpg"
WIDTH, HEIGHT = 640, 360  # measured: larger sizes cost speed and add little on the page
CAPTURE_HZ = 20  # frames per simulated second; the rate barely changes the cost (see below)
MAX_FPS = 12.0  # files written per wall-clock second (a fast run captures more often)
RENDER_QUALITY = 0  # HoloOcean render quality 0 (low) .. 3 (epic) while the live view is on
JPEG_QUALITY = 75
DEFAULT_TICKS = 100  # scenario.DEFAULT_TICKS_PER_SEC
CLOSE_RETRIES, CLOSE_WAIT_S = 10, 0.05  # the server may hold the file open for a moment


def live_view_sensor(hz=CAPTURE_HZ, width=WIDTH, height=HEIGHT):
    return {
        "sensor_type": "ViewportCapture",
        "sensor_name": SENSOR_NAME,
        "Hz": hz,
        "configuration": {"CaptureWidth": width, "CaptureHeight": height},
    }


def capture_hz(ticks_per_sec, wanted=CAPTURE_HZ):
    """Largest rate up to ``wanted`` that divides the tick rate: HoloOcean refuses a sensor
    sampled faster than ``ticks_per_sec``, and a divisor keeps the frames evenly spaced."""
    ticks = max(1, int(ticks_per_sec))
    return max(d for d in range(1, min(wanted, ticks) + 1) if ticks % d == 0)


def with_live_view(scenario, hz=CAPTURE_HZ, width=WIDTH, height=HEIGHT):
    """New scenario: the controlled agent carries the capture sensor, the viewport matches it.

    HoloOcean requires the capture size to equal the viewport size (``window_width`` and
    ``window_height`` of the scenario). The rate is limited by the scenario's tick rate.
    """
    hz = capture_hz(scenario.get("ticks_per_sec", DEFAULT_TICKS), hz)
    data = copy.deepcopy(scenario)
    agent = data["agents"][0]
    sensors = [s for s in agent.get("sensors", []) if s.get("sensor_type") != "ViewportCapture"]
    agent["sensors"] = sensors + [live_view_sensor(hz, width, height)]
    data["window_width"], data["window_height"] = width, height
    return data


def frame_path(run_dir):
    return Path(run_dir) / FRAME_FILE


def encode_jpeg(image, quality=JPEG_QUALITY):
    """JPEG bytes of a HoloOcean BGRA frame (height x width x 4, uint8).

    Pillow comes with HoloOcean's own dependencies (matplotlib) in the HoloOcean interpreter;
    it is not a HoloEnergy dependency, so it is imported here only.
    """
    import numpy as np
    from PIL import Image

    rgb = np.ascontiguousarray(np.asarray(image)[:, :, 2::-1])
    buffer = io.BytesIO()
    Image.fromarray(rgb).save(buffer, "JPEG", quality=quality)
    return buffer.getvalue()


class LiveViewWriter:
    """Runner hook writing the latest captured frame to ``<run_dir>/live_view.jpg``."""

    def __init__(self, run_dir, max_fps=MAX_FPS, clock=time.monotonic, encode=None):
        self.path = frame_path(run_dir)
        self.temporary = self.path.with_name(FRAME_FILE + ".tmp")
        self.interval = 1.0 / max_fps
        self.clock, self.encode = clock, encode or encode_jpeg
        self.last = None
        self.written = self.throttled = self.replace_failures = 0
        self.error = None
        self.disabled = False
        self.left_behind = []

    def on_tick(self, state, sim_time_s):
        """Never raises: the image is a preview and must not end the energy run."""
        image = state.get(SENSOR_NAME) if isinstance(state, dict) else None
        if image is None or self.disabled:
            return
        now = self.clock()
        if self.last is not None and now - self.last < self.interval:
            self.throttled += 1
            return
        self.last = now
        try:
            data = self.encode(image)
        except Exception as exc:  # noqa: BLE001 - no Pillow, bad frame, encoder error
            self.disabled = True
            self.error = f"live view off: {type(exc).__name__}: {exc}"[:200]
            return
        try:
            self.temporary.write_bytes(data)
            os.replace(self.temporary, self.path)
            self.written += 1
        except OSError as exc:  # Windows: the server is reading the previous frame; skip
            self.replace_failures += 1
            self.error = f"{type(exc).__name__} (errno {exc.errno}) replacing the frame"

    def on_close(self, sleep=time.sleep):
        """Remove the frame files; retried while the server still holds one open (Windows)."""
        for path in (self.path, self.temporary):
            for attempt in range(CLOSE_RETRIES):
                try:
                    path.unlink(missing_ok=True)
                    break
                except OSError:
                    if attempt == CLOSE_RETRIES - 1:
                        self.left_behind.append(path.name)
                    else:
                        sleep(CLOSE_WAIT_S)

    def counters(self):
        return {"frames_written": self.written, "frames_throttled": self.throttled,
                "replace_failures": self.replace_failures, "disabled": self.disabled,
                "last_error": self.error, "left_behind": self.left_behind}  # fmt: skip
