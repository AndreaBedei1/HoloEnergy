"""Discharge-only L0 / Rint L1 / Thevenin L2 models. Equations: scientific_sources.md S1–S5."""

from dataclasses import dataclass
from math import exp, expm1, sqrt

from .._validation import ConfigurationError, curve, interpolate, keys, number, required, timestep


def battery_metadata(config):
    chemistry = config.get("chemistry", "custom")
    if not isinstance(chemistry, str) or not chemistry.strip():
        raise ConfigurationError("battery.chemistry must be a nonempty descriptive string")
    cells = config.get("cells", {})
    keys(cells, {"series", "parallel", "cell_model"}, "battery.cells metadata")
    for field in ("series", "parallel"):
        if field in cells and (
            isinstance(cells[field], bool) or not isinstance(cells[field], int) or cells[field] <= 0
        ):
            raise ConfigurationError(f"cells.{field} must be a positive integer")
    return chemistry


@dataclass(frozen=True)
class BatteryPoint:
    voltage_V: float
    current_A: float
    power_W: float
    heat_W: float
    resistive_loss_W: float
    chemical_power_W: float
    requested_power_W: float


class RintBattery:
    """Reference coulomb-counted SOC; temperature affects accessible charge.

    Q_available = Q_ref * max(0, SOC_ref - (1-f_capacity(T))).
    This reversible unavailable-charge convention avoids creating/deleting
    charge when temperature changes. Its accessible tail requires calibration.
    """

    MODEL = "rint"
    EXTRA_KEYS = frozenset()

    def __init__(self, config):
        keys(
            config,
            {
                *self.EXTRA_KEYS,
                "model",
                "capacity_Ah",
                "nominal_voltage_V",
                "initial_soc",
                "internal_resistance_ohm",
                "cutoff_voltage_V",
                "max_current_A",
                "max_power_W",
                "ocv_curve",
                "ocv_temperature_curves",
                "capacity_temperature_curve",
                "resistance_temperature_curve",
                "resistance_soc_temperature_curves",
                "max_current_temperature_curve",
                "entropy_curve_V_per_K",
                "low_soc_threshold",
                "chemistry",
                "cells",
            },
            "Rint battery",
        )
        if config.get("model") != self.MODEL:
            raise ConfigurationError(f"{type(self).__name__} requires model: {self.MODEL}")
        self.chemistry = battery_metadata(config)
        self.capacity_Ah = number(required(config, "capacity_Ah"), "capacity_Ah", positive=True)
        self.nominal_V = number(
            required(config, "nominal_voltage_V"), "nominal_voltage_V", positive=True
        )
        self.initial_soc = number(
            required(config, "initial_soc"), "initial_soc", minimum=0, maximum=1
        )
        self.resistance_tables = []
        for table in config.get("resistance_soc_temperature_curves", []):
            keys(table, {"temperature_C", "curve"}, "resistance temperature table")
            t = number(required(table, "temperature_C"), "temperature_C", minimum=-273.14)
            points = curve(required(table, "curve"), "resistance SOC curve", y_min=0)
            if len(points) < 2 or points[0][0] != 0 or points[-1][0] != 1:
                raise ConfigurationError("Resistance SOC curves must span SOC [0,1]")
            if self.resistance_tables:
                if t <= self.resistance_tables[-1][0]:
                    raise ConfigurationError("Resistance temperatures must be strictly increasing")
                if [p[0] for p in points] != [p[0] for p in self.resistance_tables[0][1]]:
                    raise ConfigurationError("Resistance tables require a common SOC grid")
            self.resistance_tables.append((t, points))
        self.resistance_ref = (
            0.0
            if self.resistance_tables
            else number(
                required(config, "internal_resistance_ohm"), "internal_resistance_ohm", minimum=0
            )
        )
        self.cutoff_V = number(
            required(config, "cutoff_voltage_V"), "cutoff_voltage_V", positive=True
        )
        self.max_current_A = number(
            required(config, "max_current_A"), "max_current_A", positive=True
        )
        limit = config.get("max_power_W")
        self.max_power_W = (
            float("inf") if limit is None else number(limit, "max_power_W", positive=True)
        )
        self.low_soc_threshold = number(
            config.get("low_soc_threshold", 0.2), "low_soc_threshold", minimum=0, maximum=1
        )
        self.ocv_curve = self._ocv(required(config, "ocv_curve"))
        self.ocv_tables = []
        for table in config.get("ocv_temperature_curves", []):
            keys(table, {"temperature_C", "curve"}, "OCV temperature table")
            t = number(required(table, "temperature_C"), "temperature_C", minimum=-273.14)
            if self.ocv_tables and t <= self.ocv_tables[-1][0]:
                raise ConfigurationError("OCV temperatures must be strictly increasing")
            self.ocv_tables.append((t, self._ocv(required(table, "curve"))))
        self.capacity_curve = curve(
            config.get("capacity_temperature_curve", [[25, 1]]),
            "capacity_temperature_curve",
            positive=True,
            y_max=1,
        )
        self.resistance_curve = curve(
            config.get("resistance_temperature_curve", [[25, 1]]),
            "resistance_temperature_curve",
            positive=True,
        )
        self.current_curve = curve(
            config.get("max_current_temperature_curve", [[25, 1]]),
            "max_current_temperature_curve",
            y_min=0,
            y_max=1,
        )
        entropy = config.get("entropy_curve_V_per_K")
        self.entropy_curve = None if entropy is None else curve(entropy, "entropy_curve_V_per_K")
        if self.entropy_curve and (self.entropy_curve[0][0] != 0 or self.entropy_curve[-1][0] != 1):
            raise ConfigurationError("Entropy curve must span SOC [0,1]")
        self.reset()

    @staticmethod
    def _ocv(data):
        points = curve(data, "ocv_curve", positive=True)
        if len(points) < 2 or points[0][0] != 0 or points[-1][0] != 1:
            raise ConfigurationError("OCV curve must span SOC [0,1]")
        if any(b[1] < a[1] for a, b in zip(points, points[1:], strict=False)):
            raise ConfigurationError("Discharge OCV must be nondecreasing with SOC")
        return points

    def reset(self):
        self.soc = self.initial_soc
        self.energy_used_Wh = 0.0
        self.internal_loss_Wh = 0.0
        self.chemical_energy_Wh = 0.0
        self.cutoff = False
        self.cutoff_reason = None

    def mark_cutoff(self, reason):
        self.cutoff = True
        self.cutoff_reason = reason

    def ocv(self, temperature_C):
        if not self.ocv_tables:
            return interpolate(self.ocv_curve, self.soc)
        return interpolate(
            tuple((t, interpolate(points, self.soc)) for t, points in self.ocv_tables),
            temperature_C,
        )

    def source_voltage(self, temperature_C):
        """Voltage behind the series resistance at the start of the interval (OCV for L1)."""
        return self.ocv(temperature_C)

    def interval_model(self, temperature_C, dt_s=None):
        """``(U, R)`` with the interval-average terminal voltage ``V = U - I R`` for a current
        ``I`` held over ``dt_s`` (zero-order hold). For L1 it is ``(OCV, R)``."""
        return self.ocv(temperature_C), self.resistance(temperature_C)

    def voltage_constraints(self, temperature_C, dt_s):
        """Lines ``(U, R)`` whose terminal voltage ``U - I R`` must stay at or above the cutoff
        over the interval (its start and end; for L1 the voltage is constant)."""
        return [self.interval_model(temperature_C, dt_s)]

    def thermal_terms(self, temperature_C, dt_s):
        """``(R, dU/dT)`` such that the booked heat is ``I^2 R - I (T + 273.15) dU/dT``."""
        return self.resistance(temperature_C), self.entropy()

    def resistance(self, temperature_C):
        if self.resistance_tables:
            return interpolate(
                tuple((t, interpolate(points, self.soc)) for t, points in self.resistance_tables),
                temperature_C,
            )
        return self.resistance_ref * interpolate(self.resistance_curve, temperature_C)

    def entropy(self):
        return 0.0 if self.entropy_curve is None else interpolate(self.entropy_curve, self.soc)

    def available_charge_Ah(self, temperature_C):
        factor = interpolate(self.capacity_curve, temperature_C)
        return self.capacity_Ah * max(0, self.soc - (1 - factor))

    def available_soc(self, temperature_C):
        return self.available_charge_Ah(temperature_C) / (
            self.capacity_Ah * interpolate(self.capacity_curve, temperature_C)
        )

    def remaining_energy_Wh(self, temperature_C):
        """OCV electrical-work upper bound; no promise of load-dependent usable Wh."""
        if self.cutoff:
            return 0.0
        lower = max(0, 1 - interpolate(self.capacity_curve, temperature_C))
        upper = self.soc
        if upper <= lower:
            return 0.0
        grids = [self.ocv_curve] if not self.ocv_tables else [p for _, p in self.ocv_tables]
        knots = sorted({lower, upper, *(s for grid in grids for s, _ in grid if lower < s < upper)})

        def voltage(soc):
            if not self.ocv_tables:
                return interpolate(self.ocv_curve, soc)
            return interpolate(
                tuple((t, interpolate(p, soc)) for t, p in self.ocv_tables), temperature_C
            )

        return self.capacity_Ah * sum(
            (b - a) * (voltage(a) + voltage(b)) / 2 for a, b in zip(knots, knots[1:], strict=False)
        )

    def current_limit(
        self, temperature_C, dt_s, *, thermal_factor=1.0, thermal_current_limit=float("inf")
    ):
        dt = timestep(dt_s)
        number(temperature_C, "temperature_C", minimum=-273.14)
        number(thermal_factor, "thermal_factor", minimum=0, maximum=1)
        if self.cutoff:
            return 0.0
        u, r = self.interval_model(temperature_C, dt)
        constraints = self.voltage_constraints(temperature_C, dt)
        if any(uc <= self.cutoff_V for uc, _ in constraints):
            return 0.0
        charge = self.available_charge_Ah(temperature_C)
        if charge <= 1e-12:
            return 0.0
        limit = min(
            self.max_current_A * interpolate(self.current_curve, temperature_C) * thermal_factor,
            charge * 3600 / dt,
            thermal_current_limit,
        )
        # Only the stable, high-voltage branch of P = I(U-IR) is permitted, and the terminal
        # voltage stays at or above the cutoff over the whole interval.
        if r > 0:
            limit = min(limit, u / (2 * r))
        for uc, rc in constraints:
            if rc > 0:
                limit = min(limit, (uc - self.cutoff_V) / rc)
        if limit < 0:
            raise ValueError("thermal_current_limit must be nonnegative")
        if limit * (u - limit * r) > self.max_power_W:
            limit = self.current_for_power(self.max_power_W, temperature_C, dt)
        return limit

    def current_for_power(self, power_W, temperature_C, dt_s=None):
        power = number(power_W, "power_W", minimum=0)
        u, r = self.interval_model(temperature_C, dt_s)
        if power == 0:
            return 0.0
        if r == 0:
            return power / u
        discriminant = u * u - 4 * r * power
        if discriminant < -1e-10 * u * u:
            raise ValueError("Requested power has no real high-voltage Rint solution")
        discriminant = max(0.0, discriminant)
        # Algebraically stable root for small powers.
        return 2 * power / (u + sqrt(discriminant))

    def available_power(self, temperature_C, dt_s, **limits):
        i = self.current_limit(temperature_C, dt_s, **limits)
        u, r = self.interval_model(temperature_C, dt_s)
        return i * (u - i * r)

    def step(self, power_W, dt_s, temperature_C=25.0, **limits):
        dt = timestep(dt_s)
        requested = number(power_W, "power_W", minimum=0)
        power = min(requested, self.available_power(temperature_C, dt, **limits))
        u = self.ocv(temperature_C)
        u_avg, r_avg = self.interval_model(temperature_C, dt)
        i = self.current_for_power(power, temperature_C, dt)
        # Interval-average terminal voltage: P = I V holds exactly over the interval.
        v = u_avg - i * r_avg
        # Loss = chemical power minus terminal power, so the balance closes every step.
        loss = i * (u - v)
        heat = loss - i * (temperature_C + 273.15) * self.entropy()
        self.advance_polarisation(i, dt)
        self.soc = max(0.0, self.soc - i * dt / (3600 * self.capacity_Ah))
        self.energy_used_Wh += power * dt / 3600
        self.internal_loss_Wh += loss * dt / 3600
        self.chemical_energy_Wh += u * i * dt / 3600
        # current_limit() keeps the terminal voltage at or above V_cut over the interval
        # (voltage-limited operation); the pack is latched off only when it can no longer
        # hold the cutoff voltage even at zero current.
        if self.available_charge_Ah(temperature_C) <= 1e-12:
            self.mark_cutoff("available_charge")
        elif self.ocv(temperature_C) <= self.cutoff_V + 1e-10:
            self.mark_cutoff("voltage")
        return BatteryPoint(v, i, power, heat, loss, u * i, requested)

    def advance_polarisation(self, current_A, dt_s):
        """No polarisation state in L1."""

    def temperature_outside_calibration(self, temperature_C):
        tables = [self.capacity_curve, self.resistance_curve, self.current_curve]
        if self.ocv_tables:
            tables.append(self.ocv_tables)
        if self.resistance_tables:
            if not self.resistance_tables[0][0] <= temperature_C <= self.resistance_tables[-1][0]:
                return True
            tables.remove(self.resistance_curve)
        return any(not p[0][0] <= temperature_C <= p[-1][0] for p in tables)


MAX_RC_BRANCHES = 3


class TheveninBattery(RintBattery):
    """L1 plus first-order RC branches (Thevenin equivalent circuit, L2).

    Terminal voltage V = OCV(SOC) - I R0 - sum_k v_k, with dv_k/dt = (R_k I - v_k) / tau_k.
    For a current held over the interval (zero-order hold) every quantity is exact:

    * branch update: v_k <- v_k a_k + R_k I (1 - a_k), with a_k = exp(-dt/tau_k);
    * interval-average voltage (energy and reported voltage): U = OCV - sum_k v_k b_k,
      R = R0 + sum_k R_k (1 - b_k), with b_k = tau_k (1 - a_k) / dt;
    * end-of-interval voltage (cutoff): U = OCV - sum_k v_k a_k, R = R0 + sum_k R_k (1 - a_k).

    The current limit keeps the terminal voltage at or above the cutoff at both ends of the
    interval, hence over all of it (it is monotonic within an interval). As in L1 the model is
    discharge-only, and the pack latches off only when the OCV itself (the relaxed voltage)
    reaches the cutoff. The power flowing into a branch, I v_k, is booked as heat when it
    enters; its release over the branch time constant (seconds to minutes) is not resolved.
    """

    MODEL = "thevenin"
    EXTRA_KEYS = frozenset({"rc_branches"})

    def __init__(self, config):
        raw = required(config, "rc_branches")
        if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_RC_BRANCHES:
            raise ConfigurationError(
                f"rc_branches must be a list of 1 to {MAX_RC_BRANCHES} branches"
            )
        branches = []
        for branch in raw:
            if not isinstance(branch, dict):
                raise ConfigurationError("each rc_branches entry must be a mapping")
            keys(branch, {"resistance_ohm", "time_constant_s"}, "rc_branches entry")
            branches.append(
                (
                    number(required(branch, "resistance_ohm"), "resistance_ohm", minimum=0),
                    number(required(branch, "time_constant_s"), "time_constant_s", positive=True),
                )
            )
        self.rc_branches = tuple(branches)
        super().__init__(config)

    def reset(self):
        super().reset()
        self.branch_voltages_V = [0.0] * len(self.rc_branches)

    def polarisation_V(self):
        return sum(self.branch_voltages_V)

    def source_voltage(self, temperature_C):
        return self.ocv(temperature_C) - self.polarisation_V()

    def _weights(self, dt_s):
        """Per branch: (a_k, b_k) = (end-of-interval decay, interval-average decay)."""
        out = []
        for _, tau in self.rc_branches:
            a = exp(-dt_s / tau)
            out.append((a, -expm1(-dt_s / tau) * tau / dt_s))
        return out

    def _line(self, temperature_C, weights):
        u, r = self.ocv(temperature_C), self.resistance(temperature_C)
        for w, v, (rk, _) in zip(weights, self.branch_voltages_V, self.rc_branches, strict=True):
            u -= v * w
            r += rk * (1 - w)
        return u, r

    def interval_model(self, temperature_C, dt_s=None):
        if dt_s is None:  # start of the interval
            return self.source_voltage(temperature_C), self.resistance(temperature_C)
        return self._line(temperature_C, [b for _, b in self._weights(timestep(dt_s))])

    def voltage_constraints(self, temperature_C, dt_s):
        end = self._line(temperature_C, [a for a, _ in self._weights(timestep(dt_s))])
        return [(self.source_voltage(temperature_C), self.resistance(temperature_C)), end]

    def thermal_terms(self, temperature_C, dt_s):
        # Booked heat I (OCV - V) - I T dU/dT = I^2 R_avg + I sum_k v_k b_k - I T dU/dT: the
        # linear term enters the thermal limiter as an equivalent entropy coefficient.
        u_avg, r_avg = self.interval_model(temperature_C, dt_s)
        offset = self.ocv(temperature_C) - u_avg
        return r_avg, self.entropy() - offset / (temperature_C + 273.15)

    def advance_polarisation(self, current_A, dt_s):
        self.branch_voltages_V = [
            v * a + r * current_A * (1 - a)
            for v, (r, _), (a, _) in zip(
                self.branch_voltages_V, self.rc_branches, self._weights(dt_s), strict=True
            )
        ]


class EnergyBucketBattery:
    """Ideal constant-voltage bucket: no sag or resistive heating (L0)."""

    def __init__(self, config):
        keys(
            config,
            {
                "model",
                "capacity_Wh",
                "nominal_voltage_V",
                "initial_soc",
                "max_current_A",
                "max_power_W",
                "low_soc_threshold",
                "chemistry",
                "cells",
            },
            "L0 battery",
        )
        if config.get("model") != "energy_bucket":
            raise ConfigurationError("EnergyBucketBattery requires model: energy_bucket")
        self.chemistry = battery_metadata(config)
        self.capacity_Wh = number(required(config, "capacity_Wh"), "capacity_Wh", positive=True)
        self.nominal_V = number(
            required(config, "nominal_voltage_V"), "nominal_voltage_V", positive=True
        )
        self.initial_soc = number(
            required(config, "initial_soc"), "initial_soc", minimum=0, maximum=1
        )
        p = config.get("max_power_W")
        # An explicit ``max_power_W: null`` without max_current_A declares an unpublished
        # limit: none is enforced and the gap is reported (config.model_warnings).
        self.limit_unconfigured = "max_power_W" in config and p is None
        if "max_current_A" not in config and p is None and not self.limit_unconfigured:
            raise ConfigurationError("L0 requires max_current_A and/or max_power_W")
        if "max_current_A" in config:
            self.max_current_A = number(config["max_current_A"], "max_current_A", positive=True)
            self.limit_unconfigured = False
        elif p is not None:
            self.max_current_A = number(p, "max_power_W", positive=True) / self.nominal_V
        else:
            self.max_current_A = float("inf")
        self.max_power_W = float("inf") if p is None else number(p, "max_power_W", positive=True)
        self.low_soc_threshold = number(
            config.get("low_soc_threshold", 0.2), "low_soc_threshold", minimum=0, maximum=1
        )
        self.reset()

    reset = RintBattery.reset
    mark_cutoff = RintBattery.mark_cutoff

    def ocv(self, temperature_C):
        return self.nominal_V

    def resistance(self, temperature_C):
        return 0.0

    def source_voltage(self, temperature_C):
        return self.nominal_V

    def interval_model(self, temperature_C, dt_s=None):
        return self.nominal_V, 0.0

    def thermal_terms(self, temperature_C, dt_s):
        return 0.0, 0.0

    def entropy(self):
        return 0.0

    def available_soc(self, temperature_C):
        return self.soc

    def remaining_energy_Wh(self, temperature_C):
        return 0.0 if self.cutoff else self.soc * self.capacity_Wh

    def temperature_outside_calibration(self, temperature_C):
        return False

    def current_limit(
        self, temperature_C, dt_s, *, thermal_factor=1.0, thermal_current_limit=float("inf")
    ):
        dt = timestep(dt_s)
        number(thermal_factor, "thermal_factor", minimum=0, maximum=1)
        if self.cutoff or self.soc <= 0:
            return 0.0
        return min(
            self.max_current_A * thermal_factor,
            self.max_power_W / self.nominal_V,
            self.soc * self.capacity_Wh * 3600 / (dt * self.nominal_V),
            thermal_current_limit,
        )

    def available_power(self, temperature_C, dt_s, **limits):
        return self.nominal_V * self.current_limit(temperature_C, dt_s, **limits)

    def step(self, power_W, dt_s, temperature_C=25.0, **limits):
        dt = timestep(dt_s)
        requested = number(power_W, "power_W", minimum=0)
        power = min(requested, self.available_power(temperature_C, dt, **limits))
        energy = power * dt / 3600
        self.energy_used_Wh += energy
        self.chemical_energy_Wh += energy
        self.soc = max(0.0, self.soc - energy / self.capacity_Wh)
        if self.soc <= 1e-12:
            self.mark_cutoff("available_energy")
        return BatteryPoint(self.nominal_V, power / self.nominal_V, power, 0, 0, power, requested)


def make_battery(config):
    if config.get("model") == "rint":
        return RintBattery(config)
    if config.get("model") == "thevenin":
        return TheveninBattery(config)
    if config.get("model") == "energy_bucket":
        return EnergyBucketBattery(config)
    raise ConfigurationError("battery.model must be energy_bucket, rint or thevenin (L0/L1/L2)")
