"""Offline stand-in for a HoloOcean BlueROV2 (rigid body, no rendering) used by native tests.

Point mass 11.5 kg with linear drag on velocity relative to the current, and yaw with
inertia and damping; consumes the 8 native thruster forces through the native geometry.
It is a test double for the runner's loop, not a model of HoloOcean dynamics.
"""

import numpy as np

from holoenergy.allocation import ActuatorGeometry, ThrustAllocator
from holoenergy.native.controllers import rotation_z
from holoenergy.native.coupling import agent_profile


class FakeOcean:
    def __init__(self, dt=0.01, mass=11.5, drag=20.0, start=(0.0, 0.0, -5.0)):
        native = agent_profile("BlueROV2")["geometry"]
        self.B = ThrustAllocator([ActuatorGeometry.from_mapping(g) for g in native]).B
        self.dt, self.mass, self.drag = dt, mass, drag
        self.start = np.array(start, float)
        self.current = np.zeros(3)
        self.actions = []
        self.reset()

    def reset(self):
        self.p, self.v = self.start.copy(), np.zeros(3)
        self.yaw, self.r = 0.0, 0.0
        return self._state()

    def set_ocean_currents(self, name, velocity):
        self.current = np.asarray(velocity, float)

    def _state(self):
        pose = np.eye(4)
        pose[:3, :3] = rotation_z(self.yaw)
        pose[:3, 3] = self.p
        dyn = np.zeros(18)
        dyn[3:6] = self.v
        dyn[6:9] = self.p
        dyn[12:15] = [0.0, 0.0, self.r]
        dyn[15:18] = [0.0, 0.0, np.degrees(self.yaw)]
        return {"PoseSensor": pose, "VelocitySensor": self.v.copy(), "DynamicsSensor": dyn}

    def step(self, action):
        forces = np.asarray(action, float)
        self.actions.append(forces.copy())
        wrench = self.B @ forces
        world = rotation_z(self.yaw) @ wrench[:3]
        accel = (world - self.drag * (self.v - self.current)) / self.mass
        self.v = self.v + accel * self.dt
        self.p = self.p + self.v * self.dt
        self.r += (wrench[5] - 2.0 * self.r) / 0.3 * self.dt
        self.yaw += self.r * self.dt
        return self._state()

    def close(self):
        pass
