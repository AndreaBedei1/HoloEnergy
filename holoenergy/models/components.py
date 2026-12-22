"""First-class user loads: named states and explicitly supplied operating curves."""

from .._validation import ConfigurationError, curve, interpolate, keys, number, required, timestep
from .payload import PayloadComponent, PayloadModel


class ComponentState(str):
    @property
    def value(self):
        return str(self)


class ElectricalComponent(PayloadComponent):
    """Reuse established rail/brownout policy; arbitrary states need no core changes."""

    def __init__(self, name, config, *, registry=None):
        keys(
            config,
            {
                "name",
                "model",
                "type",
                "category",
                "states",
                "initial_state",
                "active_W",
                "power_model",
                "startup_duration_s",
                "brownout",
                "load_kind",
                "active_is_upper_bound",
                "simulation_sensor",
                "hardware_model",
                "relation",
                "status",
                "device",
                "includes",
                "notes",
                "supply_V",
                "serves",
                "rail",
            },
            f"component {name}",
        )
        # Supply-voltage domain of the device (V) and, for a converter component, the
        # components it powers. Used only to check the bus against the device's domain.
        self.supply_V = None
        if config.get("supply_V") is not None:
            supply = config["supply_V"]
            if not isinstance(supply, (list, tuple)) or len(supply) != 2:
                raise ConfigurationError(f"{name}.supply_V must be [min, max] in volts")
            low = number(supply[0], f"{name}.supply_V min", positive=True)
            high = number(supply[1], f"{name}.supply_V max", positive=True)
            if low > high:
                raise ConfigurationError(f"{name}.supply_V min exceeds max")
            self.supply_V = (low, high)
        serves = config.get("serves", [])
        if not isinstance(serves, list) or not all(isinstance(x, str) and x for x in serves):
            raise ConfigurationError(f"{name}.serves must be a list of component names")
        self.serves = list(serves)
        # Supply rail (holoenergy.models.rails); None keeps the legacy payload rail.
        self.rail = config.get("rail")
        if self.rail is not None and (not isinstance(self.rail, str) or not self.rail):
            raise ConfigurationError(f"{name}.rail must be a rail name")
        from ..evidence import RELATION_MAX_GRADE, cap_grade, default_registry

        self.relation = config.get("relation", "exact")
        if self.relation not in RELATION_MAX_GRADE:
            raise ConfigurationError(f"{name}: unknown relation {self.relation}")
        self.status = config.get("status", "configured")
        if self.status not in ("configured", "unconfigured"):
            raise ConfigurationError(f"{name}: status must be configured or unconfigured")
        self.device = config.get("device")
        self.includes = list(config.get("includes", []))
        self.state_evidence, self.state_grades, self.state_bounds = {}, {}, {}
        kind = config.get("model", config.get("type", "generic_load"))
        if kind != "generic_load":
            raise ConfigurationError(f"{name}: supported component model is generic_load")
        self.category = config.get("category", "sensors")
        if self.category not in ("sensors", "compute", "auxiliaries", "communications"):
            raise ConfigurationError(
                "component.category must be sensors, compute, communications or auxiliaries"
            )
        states = config.get("states", {})
        if not isinstance(states, dict):
            raise ConfigurationError("component.states must be a mapping")
        self.state_powers = {}
        for state, value in states.items():
            if not isinstance(state, str) or not state or state != state.upper():
                raise ConfigurationError("Component states must be nonempty uppercase strings")
            if isinstance(value, dict) and "evidence" in value:
                keys(value, {"evidence", "use"}, f"{name}.{state}")
                record = (registry or default_registry()).get(value["evidence"])
                use = value.get("use", "value")
                if use not in ("value", "value_min", "value_max"):
                    raise ConfigurationError(
                        f"{name}.{state}: use must be value/value_min/value_max"
                    )
                if not record.configured or getattr(record, use) is None:
                    if self.status != "unconfigured":
                        raise ConfigurationError(
                            f"{name}.{state}: evidence {record.id} has no {use}; declare the "
                            "component status: unconfigured or supply a measured value"
                        )
                    continue
                if record.quantity != "electrical_power":
                    raise ConfigurationError(f"{record.id} is not an electrical power record")
                self.state_evidence[state] = record.id
                self.state_grades[state] = cap_grade(record.grade, self.relation)
                self.state_bounds[state] = (
                    record.bound
                    if use == "value"
                    else ("upper_bound" if use == "value_max" else "lower_bound")
                )
                value = record.si(use)
            elif isinstance(value, dict):
                keys(value, {"power_W"}, f"{name}.{state}")
                value = required(value, "power_W")
                self.state_grades[state] = "D"
            elif value is not None:
                self.state_grades[state] = "D"
            if value is None:
                if self.status != "unconfigured":
                    raise ConfigurationError(
                        f"{name}.{state}: null power requires status unconfigured"
                    )
                continue
            self.state_powers[state] = number(value, f"{name}.{state}.power_W", minimum=0)
        if "active_W" in config:
            if "ACTIVE" in self.state_powers:
                raise ConfigurationError("Supply active_W or states.ACTIVE, not both")
            self.state_powers["ACTIVE"] = number(config["active_W"], "active_W", minimum=0)
        from ..sensor_policy import check_component_mapping

        check_component_mapping(
            name,
            config.get("simulation_sensor"),
            any(v > 0 for v in self.state_powers.values()) or "power_model" in config,
        )
        # Derived OFF is physical rail gating, explicitly documented, not standby.
        self.state_powers.setdefault("OFF", 0.0)
        self.state_grades.setdefault("OFF", "A")
        if self.status == "unconfigured":
            # Excluded from the electrical bus and reported as an incomplete configuration.
            self.state_powers = {"OFF": 0.0}
            config = {**config, "initial_state": "OFF"}
        self.variable = None
        model = config.get("power_model")
        if model is not None:
            keys(model, {"type", "input", "points", "initial_value", "states"}, "power_model")
            if model.get("type") != "lookup":
                raise ConfigurationError(
                    "power_model.type must be lookup with user-supplied points"
                )
            self.input_name = required(model, "input")
            if not isinstance(self.input_name, str) or not self.input_name:
                raise ConfigurationError(
                    "power_model.input must be a nonempty string with documented units"
                )
            self.input_curve = curve(
                required(model, "points"), "component operating curve", y_min=0
            )
            self.variable_states = model.get("states", ["ACTIVE"])
            if not isinstance(self.variable_states, list) or not self.variable_states:
                raise ConfigurationError("power_model.states must be a nonempty list")
            if any(
                not isinstance(s, str) or s != s.upper() or s == "OFF" for s in self.variable_states
            ):
                raise ConfigurationError(
                    "Variable-power states must be uppercase and cannot be OFF"
                )
            for state in self.variable_states:
                self.state_powers.setdefault(state, self.input_curve[0][1])
            self.initial_input = required(model, "initial_value")
            self.set_input(self.input_name, self.initial_input)
        self.start_duration = config.get("startup_duration_s")
        if self.start_duration is not None:
            self.start_duration = number(self.start_duration, "startup_duration_s", minimum=0)
            if not {"STARTING", "ACTIVE"} <= self.state_powers.keys():
                raise ConfigurationError("Timed startup requires STARTING and ACTIVE powers")
        self.generic_initial = ComponentState(
            config.get("initial_state", "ACTIVE" if "ACTIVE" in self.state_powers else "OFF")
        )
        legacy = {
            k: v
            for k, v in config.items()
            if k
            in {
                "brownout",
                "load_kind",
                "active_is_upper_bound",
                "simulation_sensor",
                "hardware_model",
            }
        }
        legacy.update(initial_state="OFF", states={"off_W": self.state_powers["OFF"]})
        super().__init__(name, legacy)

    def reset(self):
        self.state = self.generic_initial
        self.elapsed_s = 0.0
        self.brownout_latched = False
        self.brownout_elapsed_s = 0.0
        if self.variable is not None:
            self.set_input(self.input_name, self.initial_input)
        self._validate_state(self.state)

    def _validate_state(self, state):
        if state not in self.state_powers:
            raise ConfigurationError(f"{self.name}: unconfigured component state {state}")

    def set_state(self, state):
        self._validate_state(state)
        self.state = ComponentState(state)
        self.elapsed_s = self.brownout_elapsed_s = 0.0
        self.brownout_latched = False

    def set_input(self, name, value):
        if name != self.input_name:
            raise ConfigurationError(f"Unknown operating input {name}; expected {self.input_name}")
        value = number(value, name, minimum=self.input_curve[0][0], maximum=self.input_curve[-1][0])
        self.variable = value

    def _power(self, state):
        if self.variable is not None and state in self.variable_states:
            return interpolate(self.input_curve, self.variable)
        return self.state_powers[state]

    def preview(self, dt_s):
        dt = timestep(dt_s)
        if self.state == "STARTING" and self.start_duration is not None:
            startup = min(dt, max(0, self.start_duration - self.elapsed_s))
            return (startup * self._power("STARTING") + (dt - startup) * self._power("ACTIVE")) / dt
        return self._power(self.state)

    def step(self, dt_s):
        power = self.preview(dt_s)
        self.elapsed_s += dt_s
        if (
            self.state == "STARTING"
            and self.start_duration is not None
            and self.elapsed_s >= self.start_duration
        ):
            self.elapsed_s -= self.start_duration
            self.state = ComponentState("ACTIVE")
        return power


class ComponentModel(PayloadModel):
    def __init__(self, legacy=None, components=None, *, registry=None):
        super().__init__(legacy or {})
        from ..sensor_policy import REGISTRY, check_component_mapping

        for name, item in self.components.items():
            item.category = "sensors"
            # Legacy `sensors:` entries obey the same policy as components: no
            # power on ground-truth sensors or derived outputs, by simulation_sensor or name.
            sensor = getattr(item, "simulation_sensor", None) or (
                name if name in REGISTRY else None
            )
            if sensor is not None:
                powers = getattr(item, "state_powers", None) or getattr(item, "states", None) or {}
                values = [v for v in powers.values() if isinstance(v, (int, float))]
                check_component_mapping(name, sensor, any(v > 0 for v in values))
        if components is not None and not isinstance(components, list):
            raise ConfigurationError("components must be a list of named loads")
        for config in components or []:
            name = required(config, "name")
            if not isinstance(name, str) or not name or name in self.components:
                raise ConfigurationError(
                    "Component names must be unique nonempty strings, including legacy sensors"
                )
            self.components[name] = ElectricalComponent(name, config, registry=registry)
        for name, item in self.components.items():
            serves = set(getattr(item, "serves", []))
            unknown = sorted(serves - set(self.components))
            if unknown:
                raise ConfigurationError(f"{name}.serves names unknown components {unknown}")
            if name in serves:
                raise ConfigurationError(f"{name} cannot serve itself")

    def set_input(self, name, input_name=None, value=None, **inputs):
        item = self.components[name]
        if not isinstance(item, ElectricalComponent) or item.variable is None:
            raise ConfigurationError(f"{name} has no configured variable power model")
        if input_name is not None:
            if inputs:
                raise ConfigurationError("Use one operating input syntax")
            inputs = {input_name: value}
        if len(inputs) != 1:
            raise ConfigurationError("Supply exactly one configured operating input")
        item.set_input(*next(iter(inputs.items())))
