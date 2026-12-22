"""Manual piloting: normalised stick axes -> body wrench within the allocatable wrench.

Axes (each in [-1, 1]) and their body-frame meaning (HoloOcean body: x forward, y left,
z up): ``surge`` +Fx forward, ``sway`` +Fy to the left, ``heave`` +Fz up, ``yaw`` +Mz
counter-clockwise seen from above (turn left). A UI that wants "stick right = move right"
sends ``sway = -stick_x``.

The full-scale value of each axis and sign is the largest pure wrench along that axis the
configured layout can allocate within the actuator force bounds at the current allocation
voltage (and, for a wrench-equivalent layout, within the native clamp). It is never a
command percentage times a maximum electrical power. Inputs pass a dead zone (rescaled so
the output is continuous), an absolute limit (fraction of full scale) and a rate limit.
If no command arrives for ``watchdog_s`` (default 0.5 s) the wrench is zero and the status
is ``input_lost``; ``stop()`` latches zero.
"""

from __future__ import annotations

import math

import numpy as np

AXES = {"surge": 0, "sway": 1, "heave": 2, "yaw": 5}
DEFAULTS = {
    "dead_zone": 0.05,
    "max_fraction": 1.0,
    "rate_per_s": 2.0,
    "watchdog_s": 0.5,
    "origin": "user-selected piloting policy (not a vehicle parameter)",
}


class ManualInputError(ValueError):
    """A manual command is malformed."""


def validate_axes(axes):
    """Validated ``{axis: value}`` with values in [-1, 1]; missing axes are 0."""
    if not isinstance(axes, dict):
        raise ManualInputError("axes must be a mapping of surge/sway/heave/yaw to numbers")
    unknown = set(axes) - set(AXES)
    if unknown:
        raise ManualInputError(f"unknown axes {sorted(unknown)}; allowed {sorted(AXES)}")
    out = {}
    for name in AXES:
        value = axes.get(name, 0.0)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ManualInputError(f"axis {name} must be a finite number")
        try:
            value = float(value)  # huge JSON integers overflow here
        except OverflowError as exc:
            raise ManualInputError(f"axis {name} is out of range") from exc
        if not math.isfinite(value):
            raise ManualInputError(f"axis {name} must be a finite number")
        if abs(value) > 1.0:
            raise ManualInputError(f"axis {name}={value:g} is outside [-1, 1]")
        out[name] = value
    return out


def axis_limits(actuation, voltage):
    """``{axis: (negative_limit, positive_limit)}`` (N or N*m, both >= 0) at ``voltage``."""
    lo, hi = actuation.bounds(voltage)
    native = getattr(actuation, "native", None)
    clamp = actuation.native_clamp
    limits = {}
    for name, index in AXES.items():
        pair = []
        for sign in (-1.0, 1.0):
            direction = np.zeros(6)
            direction[index] = sign
            value = actuation.allocator.max_wrench_along(direction, lo, hi)
            if native is not None and clamp is not None:
                bound = np.full(native.n, clamp)
                value = min(value, native.max_wrench_along(direction, -bound, bound))
            pair.append(float(value))
        limits[name] = (pair[0], pair[1])
    return limits


def dead_zone(value, width):
    if abs(value) <= width:
        return 0.0
    return math.copysign((abs(value) - width) / (1.0 - width), value)


class ManualMapper:
    """Stateful axis-to-wrench mapping with watchdog, dead zone, absolute and rate limits."""

    def __init__(
        self, limits, *, dead_zone=None, max_fraction=None, rate_per_s=None, watchdog_s=None
    ):
        options = {
            "dead_zone": DEFAULTS["dead_zone"] if dead_zone is None else dead_zone,
            "max_fraction": DEFAULTS["max_fraction"] if max_fraction is None else max_fraction,
            "rate_per_s": DEFAULTS["rate_per_s"] if rate_per_s is None else rate_per_s,
            "watchdog_s": DEFAULTS["watchdog_s"] if watchdog_s is None else watchdog_s,
        }
        if not 0 <= options["dead_zone"] < 1:
            raise ValueError("dead_zone must be in [0, 1)")
        if not 0 < options["max_fraction"] <= 1:
            raise ValueError("max_fraction must be in (0, 1]")
        if not options["rate_per_s"] > 0 or not options["watchdog_s"] > 0:
            raise ValueError("rate_per_s and watchdog_s must be positive")
        self.options = options
        self.limits = dict(limits)
        self.target = dict.fromkeys(AXES, 0.0)
        self.output = dict.fromkeys(AXES, 0.0)
        self.last_command = None
        self.last_update = None
        self.stopped = False
        self.received = 0

    def set_limits(self, limits):
        self.limits = dict(limits)

    def command(self, axes, now):
        """Register a stick command received at wall time ``now`` (seconds)."""
        values = validate_axes(axes)
        if self.stopped:
            return
        width = self.options["dead_zone"]
        self.target = {
            k: dead_zone(v, width) * self.options["max_fraction"] for k, v in values.items()
        }
        self.last_command = now
        self.received += 1

    def stop(self):
        self.stopped = True
        self.target = dict.fromkeys(AXES, 0.0)
        self.output = dict.fromkeys(AXES, 0.0)

    def status(self, now):
        if self.stopped:
            return "stopped"
        if self.last_command is None:
            return "waiting_for_input"
        if now - self.last_command > self.options["watchdog_s"]:
            return "input_lost"
        return "active"

    def _slew(self, now, dt=None):
        if dt is None:
            dt = 0.0 if self.last_update is None else max(0.0, now - self.last_update)
        self.last_update = now
        step = self.options["rate_per_s"] * dt
        for name, goal in self.target.items():
            current = self.output[name]
            self.output[name] = current + max(-step, min(step, goal - current))

    def wrench(self, now, dt=None):
        """``(wrench6, status, normalised_output)`` at wall time ``now``.

        The watchdog uses wall time (the operator's clock); the rate limit uses ``dt`` (the
        simulation step) when given, so the slew rate is per simulated second.
        """
        status = self.status(now)
        if status != "active":
            self.output = dict.fromkeys(AXES, 0.0)
            self.last_update = now
            return [0.0] * 6, status, dict(self.output)
        self._slew(now, dt)
        wrench = [0.0] * 6
        for name, index in AXES.items():
            value = self.output[name]
            negative, positive = self.limits.get(name, (0.0, 0.0))
            wrench[index] = value * (positive if value >= 0 else negative)
        return wrench, status, dict(self.output)
