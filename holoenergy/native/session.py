"""Tick loop of a native run: plan -> controller/manual/drift wrench -> EnergyAwareEnv.step.

The energy chain is the native campaign's: the body wrench is allocated over the configured
layout, converted to electrical power, limited by the battery/power manager, and the applied
(derated) forces are sent to HoloOcean. Currents are applied by HoloOcean itself
(``current_mode='native'``, ``set_ocean_currents``); they never enter the electrical model
except through the thrust the controller needs. On every phase entry the current is set to
the phase's ``current_m_s`` or else the plan's (default zero), and logged with the phase.

Session outcomes: ``completed``, ``stopped_by_user``, ``stopped_at_limit`` (``max_duration_s``
of simulated time or ``max_wall_time_s`` reached) and ``stopped_launcher_lost`` (no
launcher heartbeat for ``heartbeat_timeout_s``).
"""

from __future__ import annotations

import time

import numpy as np

from ..telemetry import TelemetryPublisher
from .controllers import Observation, WrenchController
from .manual import ManualMapper, axis_limits
from .outputs import actuator_summary, component_summary, plain
from .plan import MissionExecutor

STATUS_INTERVAL_S = 0.5
LIMIT_REFRESH_S = 1.0
MAX_EVENTS = 200
SATURATION_TOL_N = 0.05
MAX_ERROR_TEXT = 200


class NativeTelemetry:
    """Dashboard telemetry (same message format) plus a ``native`` block per sample.

    The energy wrapper calls :meth:`publish` inside ``env.step``; the sample is held and sent
    by :meth:`flush` after the step, with the ``native`` block built from the same tick.
    """

    def __init__(self, port, publish_hz=10):
        self.inner = TelemetryPublisher(port, publish_hz)
        self._pending = None

    def publish(self, row, extra=None):
        self._pending = (row, extra)

    def flush(self, fields):
        if self._pending is None:
            return
        row, extra = self._pending
        self._pending = None

        def merged():
            values = dict(extra()) if extra is not None else {}
            values["native"] = plain(fields)
            return values

        self.inner.publish(row, extra=merged)

    def event(self, name, **values):
        self.inner.event(name, **values)

    def counters(self):
        return {"sent": self.inner.sent, "dropped": self.inner.dropped}

    def close(self):
        self.inner.close()


class NativeSession:
    """One mission or manual session on an already wrapped and reset environment."""

    def __init__(self, env, plan, *, job, sensor_keys, allowed_states, control=None,
                 status=None, writer=None, telemetry=None, hooks=()):  # fmt: skip
        self.env, self.plan, self.job = env, plan, job
        self.keys, self.allowed = sensor_keys, allowed_states
        self.control, self.status, self.writer = control, status, writer
        self.telemetry, self.hooks = telemetry, list(hooks)
        self.dt = env.dt_s
        self.executor = MissionExecutor(plan, self.dt)
        self.controller = WrenchController(self.dt)
        self.mapper = None
        self.events, self.last_error = [], None
        self.manual_status = None
        self.stop_requested = False
        self.ticks = 0
        self.step_wall_s = 0.0
        self.row = None
        self.obs = None
        self.current = [0.0, 0.0, 0.0]
        self.wall0 = None

    # -- commands -------------------------------------------------------------------
    def _event(self, kind, **values):
        self.events.append({"t_s": self.env.time_s, "type": kind, **values})
        del self.events[:-MAX_EVENTS]

    def set_state(self, name, state, source):
        if name not in self.allowed or state not in self.allowed[name]:
            known = self.allowed.get(name)
            reason = (
                f"{name} has no state {state} (profile states: {known})"
                if known
                else f"unknown component {name}"
            )
            self.last_error = f"state change rejected: {reason}"[:MAX_ERROR_TEXT]
            self._event("state_rejected", component=name, state=state, source=source, reason=reason)
            return False
        self.env.energy.set_component_state(name, state)
        self._event("state", component=name, state=state, source=source)
        return True

    def _handle(self, command):
        if command["type"] == "stop":
            self.stop_requested = True
        elif command["type"] == "state":
            self.set_state(command["component"], command["state"], "user")
        elif command["type"] != "manual":
            return
        elif self.mapper is not None:
            self.mapper.command(command["axes"], command.get("received_s", time.monotonic()))
        else:
            self.last_error = "manual command ignored: the mission has no manual phase"

    def _drain(self):
        if self.control is not None:
            for command in self.control.drain():
                self._handle(command)

    # -- setup ----------------------------------------------------------------------
    def _set_current(self, velocity):
        velocity = [float(v) for v in velocity]
        self.env.energy.set_environment(current_velocity_m_s=velocity, current_mode="native")
        self.current = velocity
        self._event("current", current_m_s=velocity)

    def _limits(self):
        voltage = self.env._allocation_voltage(self.env.thermal.temperature_C)
        return axis_limits(self.env.actuation, voltage)

    def _setup(self):
        spec = self.plan["environment"]
        if "water_temperature_C" in spec:
            self.env.energy.set_environment(water_temperature_C=spec["water_temperature_C"])
        self._set_current(spec.get("current_m_s", [0.0, 0.0, 0.0]))
        for name, state in (self.job.get("initial_component_states") or {}).items():
            self.set_state(name, state, "initial")
        if any(p["objective"]["type"] == "manual" for p in self.plan["phases"]):
            self.mapper = ManualMapper(self._limits(), **(self.job.get("manual_options") or {}))
        for hook in self.hooks:
            if callable(getattr(hook, "on_start", None)):
                hook.on_start(self.env, self.job)

    # -- tick -----------------------------------------------------------------------
    def _wrench(self, tick):
        if tick.objective == "manual":
            wrench, self.manual_status, _ = self.mapper.wrench(time.monotonic(), self.dt)
            return wrench
        self.manual_status = None
        if tick.reference is None:
            return [0.0] * 6
        return self.controller(self.obs, tick.reference)

    def _enter(self, tick, previous):
        self.env.energy.mark_phase(tick.phase)
        self._event("phase", phase=tick.phase, objective=tick.objective)
        for name, state in tick.component_states.items():
            self.set_state(name, state, f"phase {tick.phase}")
        plan_current = self.plan["environment"].get("current_m_s", [0.0, 0.0, 0.0])
        current = tick.current_m_s if tick.current_m_s is not None else plan_current
        if list(current) != self.current:
            self._set_current(current)
        self.executor.log[-1]["current_m_s"] = list(self.current)
        if previous in (None, "drift", "manual"):
            self.controller.reset()

    def _saturation(self, wrench):
        """Applied body wrench differs from the requested one (allocation, clamp, derating)."""
        applied = (self.row.get("actuation") or {}).get("applied_wrench")
        if applied is None:
            return False
        gap = np.abs(np.asarray(applied, float) - np.asarray(wrench, float))
        return bool(np.any(gap > SATURATION_TOL_N + 0.01 * np.abs(np.asarray(wrench, float))))

    def native_fields(self, tick, wrench):
        row = self.row or {}
        return {
            "run_id": self.job["run_id"],
            "mode": self.job["mode"],
            "phase": tick.phase,
            "phase_index": tick.index,
            "phases_total": len(self.plan["phases"]),
            "objective": tick.objective,
            "sim_time_s": self.env.time_s,
            "position_m": self.obs.position,
            "rpy_deg": list(self.obs.rpy_deg),
            "velocity_m_s": self.obs.velocity,
            "current_m_s": self.current,
            "requested_wrench": wrench,
            "manual_status": self.manual_status,
            "actuators": actuator_summary(row),
            "components": component_summary(row),
            "last_error": self.last_error,
        }

    def status_message(self, state):
        row = self.row or {}
        return plain(
            {
                "type": "status",
                "state": state,
                "run_id": self.job["run_id"],
                "mode": self.job["mode"],
                "sim_time_s": self.env.time_s,
                "phase": self.executor.current_phase,
                "manual_status": self.manual_status,
                "soc": row.get("soc"),
                "power_total_W": row.get("power_total_W"),
                "last_error": self.last_error,
                "control": None if self.control is None else self.control.counters(),
                "status_channel": None if self.status is None else self.status.counters(),
            }
        )

    def _step(self, tick, wrench):
        for hook in self.hooks:
            # Before the energy step: e.g. DESERT advanced over this tick so that the PHY
            # events of the tick are known when the step charges them.
            if callable(getattr(hook, "before_step", None)):
                hook.before_step(tick.phase, self.env.time_s)
        started = time.perf_counter()
        state = self.env.step(wrench)
        self.step_wall_s += time.perf_counter() - started
        self.row, self.ticks = state["Energy"], self.ticks + 1
        self.obs = Observation.from_state(state, self.keys)
        self.controller.saturated = tick.reference is not None and self._saturation(wrench)
        if self.telemetry is not None:
            self.telemetry.flush(self.native_fields(tick, wrench))
        if self.writer is not None:
            self.writer.row(self.row, self.obs, tick.phase, wrench, self.manual_status)
        for hook in self.hooks:
            if callable(getattr(hook, "on_tick", None)):
                hook.on_tick(state, self.env.time_s)
        return state

    def _tick(self, previous):
        tick = self.executor.step(self.obs)
        if tick.done:
            return None
        if tick.entered:
            self._enter(tick, previous)
        self._step(tick, self._wrench(tick))
        return tick.objective

    # -- limits and pacing ----------------------------------------------------------
    def _pace(self):
        if not self.job.get("realtime"):
            return
        ahead = self.wall0 + self.env.time_s - time.perf_counter()
        if ahead > 0.002:
            time.sleep(ahead)

    def _periodic(self, now, marks):
        if self.status is not None and now - marks["status"] >= STATUS_INTERVAL_S:
            from .control import fit_status

            self.status.send(fit_status(self.status_message("running")))
            marks["status"] = now
        if self.mapper is not None and now - marks["limits"] >= LIMIT_REFRESH_S:
            self.mapper.set_limits(self._limits())
            marks["limits"] = now

    def _limit_reached(self):
        cap = self.job.get("max_duration_s")
        if cap is not None and self.env.time_s >= cap + 0.5 * self.dt:  # a tick past the cap
            return "sim time limit"
        wall = self.job.get("max_wall_time_s")
        if wall is not None and time.perf_counter() - self.wall0 >= wall:
            return "wall time limit"
        return None

    def _launcher_lost(self):
        timeout = self.job.get("heartbeat_timeout_s")
        if self.control is None or not timeout:
            return False
        last = self.control.last_heartbeat
        reference = last if last is not None else self._start_monotonic
        return time.monotonic() - reference > timeout

    def _interrupt(self):
        """Outcome if the session must end before the plan does, else None."""
        stop_event = getattr(self.control, "stop_requested", None)
        if self.stop_requested or (stop_event is not None and stop_event.is_set()):
            return "stopped_by_user"
        if self._launcher_lost():
            self.last_error = "launcher heartbeat lost"
            return "stopped_launcher_lost"
        reason = self._limit_reached()
        if reason is not None:
            self.last_error = f"stopped: {reason}"
            return "stopped_at_limit"
        return None

    def run(self, state):
        """Run until the plan completes, a stop/limit/heartbeat loss ends it; returns outcome."""
        self.obs = Observation.from_state(state, self.keys)
        self._setup()
        self.wall0, self._start_monotonic = time.perf_counter(), time.monotonic()
        marks = {"status": float("-inf"), "limits": time.perf_counter()}
        previous = None
        while True:
            self._drain()
            outcome = self._interrupt()
            if outcome is not None:
                if self.mapper is not None:
                    self.mapper.stop()
                self.executor.stop(outcome, self.obs)
                return outcome
            previous = self._tick(previous)
            if previous is None:
                return "completed"
            self._periodic(time.perf_counter(), marks)
            self._pace()
