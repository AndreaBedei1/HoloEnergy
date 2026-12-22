"""Couple nonlinear loads to the battery; shed propulsion before auxiliaries."""

from dataclasses import dataclass

from .._validation import number
from .converters import ConverterModel


@dataclass(frozen=True)
class PowerPlan:
    action: list[float]
    factor: float
    voltage_V: float
    current_A: float
    power_W: float
    requested_power_W: float
    available_power_W: float
    thruster_power_W: list[float]
    payload_power_W: float
    hotel_power_W: float
    conversion_loss_W: float
    auxiliary_service_factor: float


class PowerManager:
    def __init__(self, battery, thermal, propulsion, converters=None):
        self.battery = battery
        self.thermal = thermal
        self.propulsion = propulsion
        self.converters = converters or ConverterModel({})

    def plan(
        self, action, payload_W, hotel_W, dt_s, *, action_factor_limit=1.0, payload_efficiency=None
    ):
        action_factor_limit = number(
            action_factor_limit, "action_factor_limit", minimum=0, maximum=1
        )
        t = self.thermal.temperature_C
        # Interval-average terminal voltage V = u - I r (exact for L2 with the current held).
        u, r = self.battery.interval_model(t, dt_s)
        thermal_current = self.thermal.current_limit(*self.battery.thermal_terms(t, dt_s), dt_s)
        i_max = self.battery.current_limit(
            t,
            dt_s,
            thermal_factor=self.thermal.derating_factor,
            thermal_current_limit=thermal_current,
        )
        # For nonzero propulsion, keep all coupled evaluations inside the measured domain.
        if any(action):
            if u > self.propulsion.max_voltage + 1e-9:
                raise ValueError("Battery OCV exceeds the thruster profile voltage range")
            if u < self.propulsion.min_voltage:
                if self.battery.ocv(t) < self.propulsion.min_voltage:
                    raise ValueError(
                        "Battery OCV is below the thruster profile measured voltage range"
                    )
                # L2: the RC polarisation, not the open-circuit voltage, holds the bus below the
                # measured thruster range. Propulsion is unavailable (no extrapolation) until the
                # branches relax; payload and hotel loads are still planned.
                force_factor = 0.0
            else:
                if r > 0:
                    i_max = min(i_max, max(0, (u - self.propulsion.min_voltage) / r))
                force_factor = 1.0
        else:
            force_factor = 1.0
        v_min = u - i_max * r
        available = i_max * v_min
        c = self.converters
        if payload_efficiency is not None:
            c = c.with_payload_efficiency(payload_efficiency)
        fixed = c.input_power(0, payload_W, hotel_W)
        requested_prop = (
            sum(self.propulsion.powers(self.propulsion.bounded_request(action, u), u))
            if force_factor
            else 0.0
        )
        requested = c.input_power(requested_prop, payload_W, hotel_W)
        if available <= 0:
            return PowerPlan(
                [0.0] * len(action),
                0.0,
                u,
                0.0,
                0.0,
                requested,
                0.0,
                [0.0] * len(action),
                0.0,
                0.0,
                0.0,
                0.0,
            )
        if fixed > available:
            # Fractional service is an accounting approximation, not a brownout/reboot model.
            service = available / fixed
            requested = (
                c.input_power(
                    sum(
                        self.propulsion.powers(
                            self.propulsion.bounded_request(action, v_min), v_min
                        )
                    ),
                    payload_W,
                    hotel_W,
                )
                if force_factor
                else fixed
            )
            return PowerPlan(
                [0.0] * len(action),
                0.0,
                v_min,
                i_max,
                available,
                requested,
                available,
                [0.0] * len(action),
                payload_W * service,
                hotel_W * service,
                available - (payload_W + hotel_W) * service,
                service,
            )
        upper = min(
            action_factor_limit,
            self.propulsion.max_action_factor(action, v_min, u) if force_factor else 0.0,
        )

        def load_at(factor, voltage):
            powers = self.propulsion.powers([a * factor for a in action], voltage)
            return c.input_power(sum(powers), payload_W, hotel_W)

        factor = upper
        if load_at(upper, v_min) > available:
            low, high = 0.0, upper
            for _ in range(36):
                mid = (low + high) / 2
                if load_at(mid, v_min) <= available:
                    low = mid
                else:
                    high = mid
            factor = low
        scaled = [a * factor for a in action]
        # Solve P_load(V(I)) = I*(U-I*R) on the permitted high-voltage branch.
        low, high = 0.0, i_max
        for _ in range(40):
            mid = (low + high) / 2
            voltage = u - mid * r
            if load_at(factor, voltage) > mid * voltage:
                low = mid
            else:
                high = mid
        current = (low + high) / 2
        voltage = u - current * r
        powers = self.propulsion.powers(scaled, voltage)
        power = c.input_power(sum(powers), payload_W, hotel_W)
        requested = (
            c.input_power(
                sum(
                    self.propulsion.powers(
                        self.propulsion.bounded_request(action, voltage), voltage
                    )
                ),
                payload_W,
                hotel_W,
            )
            if force_factor
            else fixed
        )
        return PowerPlan(
            scaled,
            factor,
            voltage,
            current,
            power,
            requested,
            available,
            powers,
            payload_W,
            hotel_W,
            power - sum(powers) - payload_W - hotel_W,
            1.0,
        )
