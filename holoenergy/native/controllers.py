"""Wrench controller and guidance objectives for native HoloOcean missions.

Controller policy and gains are those of the native campaign
(``experiments/run_native_campaign.WrenchController``, gains of
``examples/native_current_energy_study.GAINS``, unchanged from
``examples/native_station_keeping.py``): world-frame PID on position, attitude PD towards a
yaw reference, output a body wrench ``[Fx, Fy, Fz, Mx, My, Mz]`` (N, N*m). The gains are
user-selected demonstration policy, not calibrated parameters. Allocation is HoloEnergy's.

Frames: HoloOcean world and body frames are x forward, y left, z up (metres); depth is -z.
Yaw is about +z (counter-clockwise seen from above). The controller reads ground-truth pose,
velocity and angular rate from HoloOcean's Pose/Velocity/Dynamics sensors (no navigation
filter, no sensor noise).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

GAINS = {
    "position_P_N_per_m": 20.0,
    "velocity_D_Ns_per_m": 15.0,
    "position_I_N_per_m_s": 5.0,
    # bound of the position-error integral, units m*s (named integral_clip_m_s in the campaign)
    "integral_clip_m_times_s": 10.0,
    "attitude_P_Nm_per_rad": 5.0,
    "angular_D_Nms_per_rad": 2.0,
    "anti_windup": "conditional integration: the integral only unwinds while the applied "
    "wrench differs from the requested one (saturation, power limit), and it is held while "
    "the reference moves, so it cancels steady disturbances (buoyancy, current) and not the "
    "drag of the commanded motion, which otherwise carried the vehicle 1.4 m past the end "
    "of a 0.5 m/s lane in HoloOcean; HoloEnergy additions, not in the campaign controller",
    "origin": "examples/native_current_energy_study.GAINS (as used by "
    "experiments/run_native_campaign.WrenchController); user-selected demonstration gains, "
    "not calibrated",
}
GUIDANCE_DEFAULTS = {
    "acceleration_m_s2": 0.1,
    "yaw_rate_rad_s": 0.3,
    # A leg that changes heading first turns on the spot, then moves in a straight line: the
    # vehicle never translates while it turns (no arc at the start of a leg).
    "turn_in_place_min_rad": math.radians(1.0),
    "origin": "user-selected reference shaping for the guidance objectives (policy)",
}
OBJECTIVES = ("hold", "goto", "depth", "transit", "return", "drift", "manual")


def rotation_z(yaw):
    c, s = math.cos(yaw), math.sin(yaw)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def yaw_of(rotation):
    return math.atan2(rotation[1, 0], rotation[0, 0])


def wrap_angle(angle):
    return (angle + math.pi) % (2 * math.pi) - math.pi


@dataclass(frozen=True)
class Observation:
    """Vehicle state the controller uses (world frame)."""

    position: np.ndarray
    rotation: np.ndarray
    velocity: np.ndarray
    angular_velocity: np.ndarray
    rpy_deg: tuple = (0.0, 0.0, 0.0)

    @property
    def yaw(self):
        return yaw_of(self.rotation)

    @classmethod
    def from_state(cls, state, keys=None):
        keys = keys or {}
        pose = np.asarray(state[keys.get("PoseSensor", "PoseSensor")], dtype=float)
        velocity = np.asarray(state[keys.get("VelocitySensor", "VelocitySensor")], dtype=float)
        dynamics = np.asarray(state[keys.get("DynamicsSensor", "DynamicsSensor")], dtype=float)
        return cls(
            position=pose[:3, 3].copy(),
            rotation=pose[:3, :3].copy(),
            velocity=velocity[:3].copy(),
            angular_velocity=dynamics[12:15].copy(),
            rpy_deg=tuple(float(v) for v in dynamics[15:18]),
        )


@dataclass(frozen=True)
class Reference:
    position: np.ndarray
    velocity: np.ndarray
    yaw: float
    yaw_rate: float = 0.0


class WrenchController:
    """World-frame PID on position, attitude PD; output is the body wrench (N, N*m)."""

    def __init__(self, dt, gains=None):
        if not dt > 0:
            raise ValueError("dt must be positive")
        self.dt = float(dt)
        self.gains = dict(GAINS if gains is None else gains)
        self.integral = np.zeros(3)
        self.saturated = False  # set by the caller from the applied vs requested wrench

    def reset(self):
        self.integral = np.zeros(3)
        self.saturated = False

    def _integrate(self, error):
        clip = self.gains["integral_clip_m_times_s"]
        candidate = np.clip(self.integral + error * self.dt, -clip, clip)
        if self.saturated:  # conditional integration: never wind further into the limit
            unwinding = np.abs(candidate) < np.abs(self.integral)
            candidate = np.where(unwinding, candidate, self.integral)
        self.integral = candidate

    def attitude_torque(self, obs, yaw_ref, yaw_rate_ref=0.0):
        g = self.gains
        relative = rotation_z(yaw_ref).T @ obs.rotation
        error = (
            np.array(
                [
                    relative[2, 1] - relative[1, 2],
                    relative[0, 2] - relative[2, 0],
                    relative[1, 0] - relative[0, 1],
                ]
            )
            / 2
        )
        angular_body = obs.rotation.T @ obs.angular_velocity
        return -g["attitude_P_Nm_per_rad"] * error - g["angular_D_Nms_per_rad"] * (
            angular_body - np.array([0.0, 0.0, yaw_rate_ref])
        )

    def __call__(self, obs, ref):
        g = self.gains
        error = np.asarray(ref.position, float) - obs.position
        if not np.any(np.asarray(ref.velocity, float)):  # integrate only at rest (anti_windup)
            self._integrate(error)
        world_force = (
            g["position_P_N_per_m"] * error
            + g["velocity_D_Ns_per_m"] * (np.asarray(ref.velocity, float) - obs.velocity)
            + g["position_I_N_per_m_s"] * self.integral
        )
        torque = self.attitude_torque(obs, ref.yaw, ref.yaw_rate)
        return [float(v) for v in np.r_[obs.rotation.T @ world_force, torque]]


def trapezoid(distance, speed, acceleration, t):
    """Arc length and speed of a rest-to-rest trapezoidal profile at time ``t``."""
    if distance <= 0 or t <= 0:
        return (0.0 if t <= 0 else distance), 0.0
    ramp = speed / acceleration
    if acceleration * ramp * ramp >= distance:  # triangular profile
        ramp = math.sqrt(distance / acceleration)
        speed = acceleration * ramp
    cruise = (distance - acceleration * ramp * ramp) / speed
    total = 2 * ramp + cruise
    if t >= total:
        return distance, 0.0
    if t < ramp:
        return 0.5 * acceleration * t * t, acceleration * t
    if t < ramp + cruise:
        return 0.5 * acceleration * ramp * ramp + speed * (t - ramp), speed
    left = total - t
    return distance - 0.5 * acceleration * left * left, acceleration * left


class MovingReference:
    """Straight-line reference from ``start`` to ``target`` at ``speed``, rate-limited yaw.

    A heading change larger than ``turn_in_place_min_rad`` is made first, on the spot (the
    position reference waits at ``start``); the straight-line motion starts when the turn ends.
    """

    def __init__(self, start, target, speed, yaw_start, yaw_target, shaping=None):
        shaping = {**GUIDANCE_DEFAULTS, **(shaping or {})}
        self.start = np.asarray(start, float)
        self.target = np.asarray(target, float)
        self.speed = float(speed)
        self.acceleration = float(shaping["acceleration_m_s2"])
        self.yaw_rate = float(shaping["yaw_rate_rad_s"])
        self.yaw_start = float(yaw_start)
        self.yaw_delta = wrap_angle(float(yaw_target) - float(yaw_start))
        delta = self.target - self.start
        self.distance = float(np.linalg.norm(delta))
        self.direction = delta / self.distance if self.distance > 1e-9 else np.zeros(3)
        in_place = abs(self.yaw_delta) > float(shaping["turn_in_place_min_rad"])
        self.turn_s = abs(self.yaw_delta) / self.yaw_rate if in_place else 0.0

    def __call__(self, t):
        if self.distance > 1e-9 and self.speed > 0:
            s, v = trapezoid(self.distance, self.speed, self.acceleration, t - self.turn_s)
        else:
            s, v = self.distance, 0.0
        turned = min(abs(self.yaw_delta), self.yaw_rate * max(t, 0.0))
        sign = 1.0 if self.yaw_delta >= 0 else -1.0
        rate = sign * self.yaw_rate if turned < abs(self.yaw_delta) else 0.0
        return Reference(
            position=self.start + self.direction * s,
            velocity=self.direction * v,
            yaw=self.yaw_start + sign * turned,
            yaw_rate=rate,
        )

    @property
    def duration_s(self):
        """Time after which the reference rests at the target with the final yaw."""
        travel = 0.0
        if self.distance > 1e-9 and self.speed > 0:
            ramp = self.speed / self.acceleration
            if self.acceleration * ramp * ramp >= self.distance:
                travel = 2 * math.sqrt(self.distance / self.acceleration)
            else:
                travel = 2 * ramp + (self.distance - self.acceleration * ramp * ramp) / self.speed
        return max(self.turn_s + travel, abs(self.yaw_delta) / self.yaw_rate)

    def reached(self, t):
        return t >= self.duration_s


def _yaw_target(spec, start_yaw, start, target):
    yaw = spec.get("yaw_deg", "keep")
    if yaw == "keep" or yaw is None:
        return start_yaw
    if yaw == "path":
        dx, dy = target[0] - start[0], target[1] - start[1]
        return math.atan2(dy, dx) if math.hypot(dx, dy) > 0.1 else start_yaw
    return math.radians(float(yaw))


def objective_reference(objective, obs, mission_start, shaping=None, origin=None):
    """Build the reference generator of one phase objective at phase entry.

    ``objective`` is a validated mapping with ``type`` in :data:`OBJECTIVES`.
    ``mission_start`` is ``(position, yaw)`` at mission start. ``origin`` is ``(position,
    yaw)`` where the previous phase's reference ended (its planned point and final heading):
    the new leg starts there, so the vehicle is brought back onto the planned route instead of
    starting the leg from wherever it was when the previous phase was declared reached (up to
    the arrival tolerance away, possibly still moving). Without a previous reference (first
    phase, after drift or manual) the leg starts from the measured pose. Returns a
    :class:`MovingReference` (tracking objectives) or ``None`` (drift and manual).
    """
    kind = objective["type"]
    if kind in ("drift", "manual"):
        return None
    if origin is not None:
        p0, y0 = np.asarray(origin[0], float).copy(), float(origin[1])
    else:
        p0, y0 = obs.position.copy(), obs.yaw
    speed = float(objective.get("speed_m_s", 0.0))
    if kind == "hold":
        target = np.asarray(objective.get("position") or p0, float)
        yaw = _yaw_target(objective, y0, p0, target)
        return MovingReference(p0, target, speed or 0.2, y0, yaw, shaping)
    if kind == "goto":
        target = np.asarray(objective["target"], float)
    elif kind == "depth":
        target = np.array([p0[0], p0[1], -float(objective["depth_m"])])
    elif kind == "transit":
        heading = math.radians(float(objective["heading_deg"]))
        distance = float(objective["distance_m"])
        target = p0 + distance * np.array([math.cos(heading), math.sin(heading), 0.0])
        spec = {"yaw_deg": objective.get("yaw_deg", objective["heading_deg"])}
        return MovingReference(p0, target, speed, y0, _yaw_target(spec, y0, p0, target), shaping)
    else:  # return
        target, home_yaw = np.asarray(mission_start[0], float), mission_start[1]
        spec = {"yaw_deg": objective.get("yaw_deg", math.degrees(home_yaw))}
        return MovingReference(p0, target, speed, y0, _yaw_target(spec, y0, p0, target), shaping)
    return MovingReference(p0, target, speed, y0, _yaw_target(objective, y0, p0, target), shaping)
