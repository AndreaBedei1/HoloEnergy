"""Native mission plans: phases with an objective, a transition rule and component states.

A plan is a mapping (JSON/YAML/web UI)::

    {"name": "inspection", "environment": {"current_m_s": [0.2, 0, 0]},
     "phases": [{"name": "descend",
                 "objective": {"type": "depth", "depth_change_m": 2, "speed_m_s": 0.2},
                 "transition": {"type": "arrival", "tolerance_m": 0.3, "timeout_s": 60},
                 "component_states": {"light_1": "ACTIVE"}}, ...]}

Transitions are *time-based* (``{"type": "time", "duration_s": d}``: the phase lasts exactly
``max(1, round(d / dt))`` ticks), *event-based* (``{"type": "arrival", "tolerance_m",
"speed_tolerance_m_s", "timeout_s"}``: the phase ends on the first tick where the reference
has reached its target and the vehicle is within the position tolerance and slower than the
speed tolerance (default 0.1 m/s), or at the timeout, which is recorded as such) or *manual*
(``{"type": "manual", "max_duration_s"}``: until the user stops or the required limit).
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field

import numpy as np

from .controllers import objective_reference
from .plan_schema import DEFAULT_TOLERANCE_M, PlanError, validate_plan

__all__ = [
    "MissionExecutor",
    "PlanError",
    "TickCommand",
    "default_inspection_mission",
    "manual_plan",
    "validate_plan",
]


def manual_plan(max_duration_s=1800.0, component_states=None, environment=None):
    """Single manual phase (manual piloting) until stopped or ``max_duration_s`` (required)."""
    return validate_plan(
        {
            "name": "manual piloting",
            "environment": environment or {},
            "phases": [
                {
                    "name": "manual",
                    "objective": {"type": "manual"},
                    "transition": {"type": "manual", "max_duration_s": max_duration_s},
                    "component_states": component_states or {},
                }
            ],
        }
    )


def _pick(states, prefix, state="ACTIVE"):
    return {n: state for n, s in (states or {}).items() if n.startswith(prefix) and state in s}


def default_inspection_mission(
    component_states=None,
    *,
    depth_change_m=2.0,
    transit_m=4.0,
    speed_m_s=0.25,
    inspect_s=10.0,
    final_hold_s=5.0,
):
    """Descend, transit, hold station inspecting (camera + lights on), return, hold."""
    states = component_states or {}
    cameras = {n: "ACTIVE" for n, s in states.items() if "camera" in n and "ACTIVE" in s}
    lights_on, lights_off = _pick(states, "light"), _pick(states, "light", "OFF")
    arrival = {"type": "arrival", "tolerance_m": DEFAULT_TOLERANCE_M, "timeout_s": 90.0}
    phases = [
        {
            "name": "descend",
            "objective": {
                "type": "depth",
                "depth_change_m": depth_change_m,
                "speed_m_s": min(speed_m_s, 0.2),
            },
            "transition": arrival,
        },
        {
            "name": "transit",
            "objective": {
                "type": "transit",
                "heading_deg": 0.0,
                "distance_m": transit_m,
                "speed_m_s": speed_m_s,
            },
            "transition": arrival,
        },
        {
            "name": "inspect",
            "objective": {"type": "hold"},
            "transition": {"type": "time", "duration_s": inspect_s},
            "component_states": {**cameras, **lights_on},
        },
        {
            "name": "return",
            "objective": {"type": "return", "speed_m_s": speed_m_s},
            "transition": arrival,
            "component_states": lights_off,
        },
        {
            "name": "final_hold",
            "objective": {"type": "hold"},
            "transition": {"type": "time", "duration_s": final_hold_s},
        },
    ]
    return validate_plan(
        {
            "name": "default inspection",
            "description": default_inspection_mission.__doc__,
            "phases": phases,
        },
        states,
    )


@dataclass
class TickCommand:
    phase: str
    index: int
    objective: str
    reference: object = None
    entered: bool = False
    component_states: dict = field(default_factory=dict)
    current_m_s: list | None = None
    done: bool = False


class MissionExecutor:
    """Per-tick references and transitions of a validated plan."""

    def __init__(self, plan, dt, shaping=None):
        self.plan = copy.deepcopy(plan)
        self.dt = float(dt)
        self.shaping = shaping
        self.index = -1
        self.ticks = 0
        self.time_s = 0.0
        self.generator = None
        self.start = None
        self.log = []

    def _enter(self, index, obs):
        self.index, self.ticks = index, 0
        phase = self.plan["phases"][index]
        objective = dict(phase["objective"])
        previous = self.generator
        # A leg continues from the planned end of the previous one (its target and final
        # heading), not from where the vehicle was when that phase was declared reached.
        origin = (
            None
            if previous is None
            else (previous.target.copy(), previous.yaw_start + previous.yaw_delta)
        )
        if objective["type"] == "depth" and "depth_change_m" in objective:
            change = objective.pop("depth_change_m")
            z = origin[0][2] if origin is not None else obs.position[2]
            objective["depth_m"] = max(0.0, -float(z) + change)  # never above 0 m
        if objective["type"] == "hold" and previous is not None:
            # Hold where the previous objective put the reference, not where the vehicle is.
            objective.setdefault("position", previous.target.tolist())
            if objective.get("yaw_deg") is None:
                objective["yaw_deg"] = math.degrees(previous.yaw_start + previous.yaw_delta)
        self.generator = objective_reference(objective, obs, self.start, self.shaping, origin)
        target = getattr(self.generator, "target", None)
        self.log.append(
            {
                "name": phase["name"],
                "objective": phase["objective"]["type"],
                "start_s": self.time_s,
                "end_s": None,
                "outcome": None,
                # Resolved world-frame target of the phase (relative moves resolved from the
                # pose at entry) and the measured positions at entry and at the end.
                "target_m": None if target is None else [float(v) for v in target],
                "entry_position_m": [float(v) for v in obs.position],
                "end_position_m": None,
                "end_error_m": None,
            }
        )
        return TickCommand(
            phase["name"],
            index,
            objective["type"],
            entered=True,
            component_states=dict(phase["component_states"]),
            current_m_s=phase.get("current_m_s"),
        )

    def _finished(self, obs):
        rule = self.plan["phases"][self.index]["transition"]
        elapsed = self.ticks * self.dt
        if rule["type"] == "time":
            return "time" if self.ticks >= max(1, round(rule["duration_s"] / self.dt)) else None
        if rule["type"] == "manual":
            limit = rule["max_duration_s"]
            return "max_duration" if limit is not None and elapsed >= limit - 1e-9 else None
        gen = self.generator
        close = np.linalg.norm(obs.position - gen.target) <= rule["tolerance_m"]
        slow = np.linalg.norm(obs.velocity) <= rule["speed_tolerance_m_s"]
        if gen.reached(elapsed) and close and slow:
            return "arrived"
        return "timeout" if elapsed >= rule["timeout_s"] - 1e-9 else None

    def _close(self, outcome, obs=None):
        entry = self.log[-1]
        entry.update(end_s=self.time_s, outcome=outcome)
        if obs is None:
            return
        entry["end_position_m"] = [float(v) for v in obs.position]
        if entry["target_m"] is not None:
            entry["end_error_m"] = float(
                np.linalg.norm(obs.position - np.asarray(entry["target_m"]))
            )

    def step(self, obs):
        """Command for the next tick given the latest observation (advances time by dt)."""
        if self.start is None:
            self.start = (obs.position.copy(), obs.yaw)
            command = self._enter(0, obs)
        else:
            outcome = self._finished(obs)
            command = None
            if outcome is not None:
                self._close(outcome, obs)
                if self.index + 1 >= len(self.plan["phases"]):
                    phase = self.plan["phases"][self.index]
                    return TickCommand(
                        phase["name"], self.index, phase["objective"]["type"], done=True
                    )
                command = self._enter(self.index + 1, obs)
        if command is None:
            phase = self.plan["phases"][self.index]
            command = TickCommand(phase["name"], self.index, phase["objective"]["type"])
        if self.generator is not None:
            command.reference = self.generator(self.ticks * self.dt)
        self.ticks += 1
        self.time_s += self.dt
        return command

    def stop(self, outcome="stopped_by_user", obs=None):
        if self.log and self.log[-1]["outcome"] is None:
            self._close(outcome, obs)

    @property
    def current_phase(self):
        return None if self.index < 0 else self.plan["phases"][self.index]["name"]
