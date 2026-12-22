# Configuration reference

A HoloEnergy configuration describes one robot's electrical system: battery, actuators,
electrical loads and their power states, supply rails, thermal model and environment. It is a
YAML or JSON mapping (`schema_version: 1`) read by `holoenergy.config.load_config`, or a
`RobotEnergyProfile` built in Python whose `to_config()` produces the same mapping (section 12).
Both paths go through the same validation; unknown keys are rejected at every level, and a
missing physical value is an error, never a default.

`EnergyAwareEnv` accepts exactly one configuration source:

```python
from holoenergy import EnergyAwareEnv
env = EnergyAwareEnv(backend, "configs/custom_rov.yaml", control_contract=contract)   # file
env = EnergyAwareEnv(backend, config=mapping, control_contract=contract)              # mapping
env = EnergyAwareEnv(backend, vehicle_profile="bluerov2-heavy", control_contract=contract)
env = EnergyAwareEnv(holoocean_env=backend, energy_profile=robot, control_contract=contract)
```

`holoenergy profiles` lists the packaged vehicle profiles and `holoenergy validate <file|profile>`
checks a configuration. Complete examples: [`configs/custom_rov.yaml`](../configs/custom_rov.yaml),
[`configs/generic_auv.yaml`](../configs/generic_auv.yaml),
[`examples/custom_robot_from_components.py`](../examples/custom_robot_from_components.py).

## 1. Top-level keys

| Key | Content | Section |
| --- | --- | --- |
| `schema_version` | `1` (default) | |
| `simulation` | `dt_s` (required), `agent_name`, `expected_agent_type`, `control_scheme` | 2 |
| `battery` | L0 `energy_bucket`, L1 `rint` or L2 `thevenin` pack | 7 |
| `fidelity_level` | `L0`, `L1` or `L2`; derived from `battery.model`, a conflicting value is rejected | 7 |
| `thermal` | lumped battery thermal model or `model: isothermal` | 8 |
| `actuators` | list of actuators with their electrical tables and geometry | 3 |
| `actuation` | action mode, allocation and backend mapping | 4 |
| `components` | electrical loads with power states | 5 |
| `rails`, `converters`, `hotel_load` | supply rails, rail efficiencies, aggregate hotel load | 6 |
| `vehicle`, `payload` | descriptive vehicle and physical payload | 9 |
| `environment` | water temperature, current, density | 10 |
| `power_manager` | `apply_derating_to_actions` (default `false`) | 2 |
| `evidence` | links to evidence records, user sources and records | [evidence.md](evidence.md) |
| `telemetry` | `enabled`, `port`, `publish_hz` | [dashboard.md](dashboard.md) |
| `logging` | `enabled`, `format` (`jsonl` or `csv`), `path` | 11 |
| `allow_placeholders` | must be `true` when any profile lists `metadata.placeholders` | |
| `provenance`, `metadata` | free descriptive mappings recorded with the run | |

`propulsion` and `sensors` are older forms of `actuators` and `components`; they are still
accepted (not together with their replacement).

**Profiles.** Any mapping may include a profile file: `profile: package:<path>` reads a packaged
profile under `holoenergy/profiles/`, `profile: <relative path>` reads a file next to the
configuration, and `model: <name>` resolves a packaged model through
`holoenergy/profiles/registry.json`. Keys written next to `profile` override the included
values. A profile that lists `metadata.placeholders` (values kept for demonstration, not
characterized) is loaded only with `allow_placeholders: true`, and a warning names every
placeholder.

## 2. Simulation step and control contract

`simulation.dt_s` is the energy step in seconds; with a HoloOcean backend it must equal the
simulator tick (100 Hz is used and verified, see [holoocean_backend.md](holoocean_backend.md)).
`env.step(action, ticks=N)` advances N ticks, each integrated separately.

The `control_contract` passed to `EnergyAwareEnv` declares what the backend expects:
`action_units` (`force_N`: signed force per actuator in newtons, or `normalized_command`: the
command axis of the tables), `thruster_count` (length of the action vector), `dt_s` and, when
the configuration's `simulation` section requests them, `agent_name`, `agent_type` and
`control_scheme`. The wrapper compares the contract with the configuration and with the public
`action_space` bounds of the backend when present. A controller that commands velocities or
accelerations (for example a Fossen-model controller) cannot be passed directly: an adapter
must expose physical efforts.

With `power_manager.apply_derating_to_actions: true` (requires a contract) the actions sent to
the backend are scaled when battery or power limits cannot supply them, so the dynamics see the
force that was actually supplied. With the default `false` HoloEnergy only accounts: the
original actions reach the backend and `dynamics_energy_consistent` in each row says whether
they were within the supplied limits.

## 3. Actuators

`actuators` is a list. Each entry is one actuator (with `id`) or a group (`count: n`, ids
`<id>_1` … `<id>_n`). All actuators share one `action_units`.

```yaml
actuators:
  - {id: thruster_fl, model: custom_lookup, profile: my_thruster.yaml,
     position_m: [0.15, 0.10, 0.0], direction: [0.707, -0.707, 0.0], backend_index: 0}
  - id: vertical
    count: 2
    model: custom_lookup
    voltage_tables:
      - voltage_V: 24
        forward:
          - {command: 0, force_N: 0, power_W: 0}
          - {command: 1, force_N: 30, power_W: 150}
        reverse:
          - {command: 0, force_N: 0, power_W: 0}
          - {command: 1, force_N: 20, power_W: 120}
```

* **Geometry** (per actuator, `count: 1` and an `id` required): `position_m` in the body frame
  of the backend, `direction` (unit vector) or `direction_deg: {azimuth, elevation}`, and
  `backend_index` (the backend's actuator slot). Either every actuator declares geometry or none
  does.
* **Electrical tables.** `voltage_tables`: per supply voltage, `forward` and `reverse` lists of
  `{command, force_N, power_W}`. `force_power_tables`: per voltage, `forward` and `reverse` as
  `[[force_N, power_W], ...]`; `reverse: null` declares forward-only evidence. Curves must start
  at zero, be monotonic, finite and non-negative. Power is interpolated linearly within a table
  and between adjacent voltages; nothing is extrapolated beyond the largest tabulated force.
* **Voltage domain.** `voltage_policy: measured` (default) defines power only inside the
  tabulated voltage range; a bus voltage outside it is an error, never an extrapolation.
  `table_voltage` uses the nearest table outside the range and is reported as a
  `voltage_independent_table` warning. The pack's nominal voltage must lie inside the common
  domain of all actuators.
* **Packaged models.** `model: BlueRobotics_T200` (manufacturer tables at 10–20 V) and the
  profiles in `holoenergy/profiles/actuators/`. Python models with their own domain can be
  registered with `holoenergy.register_actuator_model`; YAML never imports code.

## 4. Actuation: allocation and backend mapping

```yaml
actuation:
  action_mode: wrench          # or thrusters (one effort per actuator, the default)
  allocation: {method: redistributed}
  backend:
    mapping: direct            # or wrench_equivalent
    native_clamp_N: 28.75
    agent_type: BlueROV2
    native_geometry: [...]     # wrench_equivalent only: the backend agent's actuators
```

In `wrench` mode the action is a body wrench `[Fx Fy Fz Mx My Mz]`, allocated by
`holoenergy.allocation.ThrustAllocator` over the configuration matrix `B = [d; r × d]`.
Methods: `redistributed` (bounded, iterative redistribution), `pseudoinverse`, `power_irls`
(power-weighted iteratively reweighted least squares); optional `weights` (per actuator) and
`dof_weights`. Bounds are each actuator's maximum force at the present pack voltage (and the
native clamp for direct mapping). Every result reports the achieved wrench, the residual and
the saturated actuators; the request is never changed silently.

`mapping: direct` sends the actuator forces to the backend slots. `wrench_equivalent` emulates
a different actuator layout on the backend agent: the wrench the virtual layout achieves is
re-allocated on the agent's own actuators within their clamp, and `backend_residual_norm`
flags ticks where the agent cannot reproduce it. Rigid body, mass and drag remain those of the
simulated agent.

## 5. Components and power states

```yaml
components:
  - name: camera
    category: sensors              # sensors | compute | communications | auxiliaries
    states: {OFF: 0, IDLE: 1, ACTIVE: 4}
    initial_state: IDLE
    supply_V: [7, 26]
    rail: aux_5v
  - name: sonar
    profile: package:components/bluerobotics_ping360.yaml
```

| Key | Meaning |
| --- | --- |
| `name` | unique; may not collide with actuator ids |
| `model`/`type` | `generic_load` (optional) |
| `category` | `sensors` (default), `compute`, `communications`, `auxiliaries` |
| `states` | uppercase state names; each value is a power in W or `{evidence: <record>, use: value\|value_min\|value_max}` |
| `active_W` | shorthand for `states.ACTIVE` (not both) |
| `initial_state` | default `ACTIVE` if defined, else `OFF` |
| `startup_duration_s` | timed `STARTING` state before `ACTIVE` (both must be defined) |
| `power_model` | `{type: lookup, input, points, initial_value, states}`: power interpolated from a declared input inside the given domain |
| `supply_V` | `[min, max]` supply domain; a bus outside it is a `supply_domain_mismatch` warning |
| `rail` | named supply rail (section 6); default: the `payload` rail |
| `serves` | for a converter component: the components it powers |
| `includes` | functions already inside the device's electrical figure (double-counting check, [double_counting_policy.md](double_counting_policy.md)) |
| `relation`, `status`, `device`, `notes` | evidence relation (`exact`, `representative`, `proxy`, `user`, `unsupported`), `configured`/`unconfigured`, descriptive fields |
| `brownout` | optional supply policy: `minimum_bus_voltage_V`, `minimum_supplied_fraction`, `behavior` (`latch_off` or `auto_restart`), `restart_delay_s` |

An undeclared `OFF` state is 0 W (physical rail gating); any other state must be declared. A
component cannot be switched to a state it does not define. States change at run time with
`env.energy.set_component_state(name, state)` and inputs with
`env.energy.set_component_input(name, input_name, value)`. A state whose value is unknown
(`null`) makes the component `unconfigured`: it is excluded from the bus and reported as an
incomplete load. HoloOcean state sensors (pose, velocity, dynamics) are 0 W and are refused as
electrical loads (`holoenergy.sensor_policy`, `holoenergy audit-sensors <SensorType>`).

The packaged library (`holoenergy/profiles/components`, `communications`, `sensors`) is listed
with its evidence in [app/HARDWARE_CATALOGUE.md](app/HARDWARE_CATALOGUE.md).

**Communication energy.** A modem is a component with `category: communications` and states
such as `TX`, `RX`, `LISTEN`, `SLEEP`, `OFF`; the plan or the user sets its state like any other
device. When the modem's activity comes from a network simulator instead,
`holoenergy.integrations.communications.ModemPowerProfile` holds the power per state (linked to
evidence; `includes` defaults to `modem_signal_processing`) and `CommunicationEnergyAdapter`
charges the energy between calls of `consume(t_end)`.
`holoenergy.integrations.desert.DesertEnergyAdapter` reads the PHY events that `holo_desert`
(DESERT Underwater) already produces (`phy_[control_]{tx,rx}_{start,end}` with durations and
outcomes), applies half-duplex accounting (TX over RX over idle) and never sends anything to
the network (`adapter.observed(session)` or `adapter.observe(events)`). It is attached to the
battery bus with `env.attach(adapter)` (category `communications`). Acoustic source levels and
optical or radio transmit powers are network parameters, not electrical power. The native
HoloOcean–DESERT coupling of the web application is described in
[app/native_missions.md](app/native_missions.md).

## 6. Supply rails, converters and hotel load

```yaml
rails:
  - {name: main_bus, kind: direct}
  - {name: aux_5v, kind: converter, output_V: 5.0, efficiency: 0.9, efficiency_evidence: <record id>}
converters: {propulsion_efficiency: 1.0, payload_efficiency: 0.9, hotel_efficiency: 0.9}
hotel_load: {constant_W: 0}
```

* A `direct` rail is the pack bus: no converter, no conversion loss, no `output_V` or
  `efficiency`.
* A `converter` rail has an `output_V` and, only when evidence exists, an `efficiency`
  (`eta = P_out / P_in`, in (0, 1]). Without an efficiency the rail is charged at `eta = 1`,
  which is the lower bound of its bus-side energy, and the evidence layer reports the rail as
  unverified (`conversion_unverified`, open upper side of the energy interval).
* Components without `rail` are on the reserved `payload` rail, whose efficiency is
  `converters.payload_efficiency`. The names `payload`, `hotel` and `propulsion` are reserved.
* `hotel_load.constant_W` is an aggregate load on the hotel rail (`hotel_efficiency`);
  `components_W` names its parts. With `actuators` or `components` present it defaults to 0:
  every consumer is then expected to be a component.

## 7. Battery

### L0: energy bucket

```yaml
battery: {model: energy_bucket, capacity_Wh: 266.4, nominal_voltage_V: 14.8,
          initial_soc: 1.0, max_current_A: 60}
```

Ideal constant-voltage source: `SOC = SOC_0 - E_used / capacity_Wh`, `I = P / V_nominal`, no
internal loss and a fixed reference temperature. At least one of `max_current_A` and
`max_power_W` limits the delivered power. Optional `low_soc_threshold`, `chemistry`, `cells`.

### L1: Rint pack with temperature maps

```yaml
battery:
  model: rint
  capacity_Ah: 18
  nominal_voltage_V: 14.8
  initial_soc: 1.0
  cutoff_voltage_V: 12.0
  max_current_A: 60
  internal_resistance_ohm: 0.04
  ocv_curve: [[0, 12.0], [0.5, 14.8], [1, 16.8]]     # [SOC, open-circuit voltage]
```

Terminal voltage `V = U_oc(SOC, T) - I R`; for a constant power demand the current is the
stable root `I = 2P / (U + sqrt(U² - 4RP))`. SOC is Coulomb-counted on the reference capacity.
The deliverable current is the smallest of the rated current (times its temperature factor),
`U / 2R`, `(U - V_cutoff) / R`, the accessible charge in one step and the thermal limit;
`max_power_W` adds a power limit. Cutoff latches until reset. Each row reports the battery
state: `NORMAL`, `LOW_SOC`, `POWER_LIMITED`, `THERMAL_DERATING` or `CUTOFF`.

| Optional key | Meaning |
| --- | --- |
| `ocv_temperature_curves` | `[{temperature_C, curve}]`: open-circuit voltage per temperature (strictly increasing temperatures) |
| `resistance_temperature_curve` | `[[T, factor]]` multiplying `internal_resistance_ohm` |
| `resistance_soc_temperature_curves` | `[{temperature_C, curve: [[SOC, ohm], ...]}]` on a common SOC grid spanning 0–1; replaces `internal_resistance_ohm` and its temperature factor |
| `capacity_temperature_curve` | `[[T, factor]]`, factor in (0, 1]: accessible fraction of the reference capacity |
| `max_current_temperature_curve` | `[[T, factor]]`, factor in [0, 1] |
| `entropy_curve_V_per_K` | `[[SOC, dU/dT]]` spanning 0–1; adds reversible heat |
| `low_soc_threshold` | SOC below which the state is `LOW_SOC` (default 0.2, a user policy) |
| `chemistry`, `cells` | descriptive (`cells: {series, parallel, cell_model}`); no parameter is derived from them |

Temperature tables default to the identity at 25 °C; outside a table's domain the end value is
used and the row is flagged as out of calibration. The open-circuit curve must be
non-decreasing in SOC.

`remaining_energy_Wh` is, for L0, `SOC × capacity_Wh`; for L1 the exact integral of the
open-circuit voltage over the accessible charge at the present temperature, an upper bound on
the work still available (future sag and cutoff are not included). `env.energy.endurance(window_s)`
divides it by the present or rolling-mean terminal power (window up to 60 s); zero power gives
`null`.

### L2: Thevenin pack (L1 plus RC branches)

```yaml
battery:
  model: thevenin
  # ... every L1 key, with internal_resistance_ohm as the series resistance R0
  rc_branches:                      # 1 to 3 first-order branches
    - {resistance_ohm: 0.022, time_constant_s: 27}
```

Terminal voltage `V = U_oc(SOC, T) - I R0 - sum_k v_k`, with each branch voltage advanced
exactly over the step: `v_k <- v_k e^(-dt/tau_k) + R_k I (1 - e^(-dt/tau_k))`. The reported
voltage is the exact interval average for the current held over the step, so `P = I V` holds.
Polarisation builds up under sustained current, lowers the deliverable current (the terminal
voltage stays at or above the cutoff over the whole step), and relaxes at rest. The pack latches
off only when the open-circuit voltage reaches the cutoff. `env.battery.polarisation_V()`
returns the present branch sum. The web application creates L0 and L1 packs; L2 packs come
from configuration files or the Python API (`BatteryProfile(model="thevenin",
rc_branches=((R_ohm, tau_s),))`). An L2 pack without an evidence record for its branches
(`metadata.evidence.rc_branches`) is reported as a model warning. Branch parameters come from pulse-and-relaxation tests;
[experiments/battery_validation](../experiments/battery_validation/README.md) shows a fit and
its validation on public cell data.

`holoenergy.config.with_fidelity(config, "L0", capacity_Wh=...)` turns an L1 or L2
configuration into its L0 baseline with the same loads and commands, and
`with_fidelity(config, "L1")` drops the RC branches of an L2 configuration. A higher level is
never derived from a lower one.

## 8. Thermal model

```yaml
thermal:
  initial_temperature_C: 20
  thermal_capacity_J_per_C: 2000
  cooling_coeff_W_per_C: 3
  derating_temperature_C: 45
  cutoff_temperature_C: 55
  minimum_temperature_C: -10      # optional
```

One lumped node: `C_th dT/dt = I² R - I T dU_oc/dT - k (T - T_water)`, solved exactly over each
step with the heat held constant (the entropy term only with `entropy_curve_V_per_K`). Between
the derating and cutoff temperatures the current limit ramps down linearly (a configurable
policy); at cutoff, or below `minimum_temperature_C`, the pack stops delivering power.
`thermal: {model: isothermal, initial_temperature_C: ...}` declares that the battery temperature
is not modelled (no thermal limits). With L0 the temperature is always a fixed reference.
`water_temperature_C` may be given in `thermal` or `environment`; conflicting values are
rejected.

## 9. Vehicle and physical payload

```yaml
vehicle:
  name: CustomROV
  dynamics_mode: descriptive      # or adapter
  mass_kg: 20
  volume_m3: 0.020
  center_of_mass_m: [0, 0, 0]
  center_of_buoyancy_m: [0, 0, 0.02]
  drag: {coefficient: 0.8, reference_area_m2: 0.15}
  payload:
    - {name: sampler, mass_kg: 5, displaced_volume_m3: 0.005, position_m: [0.1, 0, 0]}
```

The vehicle's dynamics belong to the backend. In `descriptive` mode these values are recorded
and reported as not applied. In `adapter` mode a `dynamics_adapter` with
`configure_vehicle(profile)` (and `set_environment(values)` for environment changes) must be
passed to `EnergyAwareEnv`; it is called at construction and at every reset. HoloEnergy ships
no adapter for HoloOcean, whose public API does not change the mass or volume of a running
asset. A physical payload never creates an electrical load: electrical consumers are
components.

## 10. Environment

```yaml
environment:
  water_temperature_C: 12
  current_velocity_m_s: [0.2, 0, 0]
  current_mode: descriptive       # descriptive | native | adapter
```

Water temperature is the thermal ambient of the battery. `current_mode: descriptive` records
the current only; `native` applies it through HoloOcean's public `set_ocean_currents(agent_name,
vector)` (requires `agent_name`; refused for a Fossen contract); `adapter` passes it to the
dynamics adapter. `water_density_kg_m3` is descriptive for HoloOcean (no public setter). At run
time `env.set_environment(...)` and `env.energy.set_environment(...)` accept the same keys; an
applied environment cannot be relabelled as descriptive, and reset restores the initial
environment. Currents never enter the electrical model directly: they change the thrust the
controller needs.

## 11. Missions, accounting and outputs

**Energy-only missions** (`holoenergy.mission.Mission`, YAML or JSON, run with
`holoenergy.mission.run_scenario(config, mission, output_dir)`) are lists of phases:

```yaml
name: survey
phases:
  - {name: transit, duration_s: 120, propulsion: {wrench_N: [20, 0, 0, 0, 0, 0]},
     component_states: {sonar: ACTIVE}, water_temperature_C: 10}
  - {name: hold, duration_s: 60, propulsion: {thrust_N: [0, 0, 0, 0, 0, 0]}}
```

Phase keys: `name`, `duration_s`, `component_states`, `propulsion` (`wrench_N` or `thrust_N`,
a prescribed effort, not a dynamics result), `water_temperature_C`, `current_m_s` and
`water_density_kg_m3` (descriptive without a simulator), `action`, `notes`. HoloOcean missions
with closed-loop control are described in [app/native_missions.md](app/native_missions.md).
`holoenergy run <file>` replays a recorded action trace instead: the file names a packaged
`vehicle_profile`, optional `components` and `overrides`, and a CSV `trace` with `action`
(JSON list) and optional `phase` columns; it writes an `EnergyReport` JSON.

**Accounting.** Every tick integrates `P dt` per category and per device:

```text
terminal = propulsion + sensors + compute + communications + auxiliaries + converter losses
OCV work = terminal + battery losses
```

`env.energy.mark_phase(name)` labels the following ticks. `env.energy.summary()` returns
duration, energy and losses per category, device and phase, endurance estimates and the
evidence audit; `env.energy.report()` returns an `EnergyReport` (`to_dict`, `write_json`,
`load`, `text`). With `logging.enabled: true` every tick is written to JSONL or CSV next to a
provenance sidecar (versions, Git state, resolved configuration and hashes, placeholders), and
closing the environment writes `.summary.json` and `.summary.csv`; a failure closes the log as
partial. Telemetry packets are separate from accounting: a lost packet loses no energy.

## 12. Python builder

`holoenergy.robot` builds the same mapping in Python (`RobotEnergyProfile.to_config()`,
`to_yaml(path)`), validated by the same loader.

| Class | Main fields |
| --- | --- |
| `RobotEnergyProfile` | `name, battery, thrusters, dt_s, components, converters, rails, sources, records, water_temperature_C, thermal, action_mode, allocation, backend, propulsion_evidence, hotel_W, allow_placeholders`; `to_config()`, `to_yaml()`, `validate()` |
| `ThrusterProfile` | `id, position_m, direction`, `catalog=` or `model=` with `voltage_tables=`, `voltage_policy`, `evidence=Ref` |
| `BatteryProfile` | `nominal_voltage_V, capacity_Ah, model` (`rint`, `thevenin` or `energy_bucket`), `initial_soc, max_current_A, internal_resistance_ohm, cutoff_voltage_V, ocv_curve, rc_branches` (pairs `(R_ohm, tau_s)`, L2 only), `losses=Ref, evidence` |
| `SensorProfile`, `ComputeProfile`, `CommunicationProfile`, `AuxiliaryProfile` | `name, states, initial_state, catalog, supply_V, relation, device, includes, simulation_sensor, status, notes, rail` |
| `State` | `name` and one of `power_W`, `current_A` with `at_V` (constant power, grade D), `evidence=Ref` |
| `RailProfile` | `name, kind, output_V, efficiency, efficiency_evidence, relation, notes` |
| `ConverterProfile` | `name, serves, input_V, quiescent, efficiency, efficiency_evidence, output_V, relation`; with an efficiency it becomes a converter rail for the loads it serves |
| `EvidenceSourceSpec` | `id, kind, title, doi, url, authors, year, local_file, sha256, notes`; `kind` in `paper, conference, thesis, datasheet, manufacturer_dataset, dataset, measurement, assumption, user_supplied, simulator, standard` |
| `EvidenceRecordSpec` | `id, component, quantity, unit, value` or `value_min`/`value_max`, `bound, relation, grade, sources, location, conditions, derivation, dataset, notes` |
| `Ref` | `record, use` (`value`, `value_min`, `value_max`), `relation` |

`catalog=` selects a packaged component or thruster by name. `thermal` is `"isothermal"`
(default) or a mapping of measured values; `water_temperature_C` is required. `validate()` runs
one step on an energy-only backend, checks that every actuator can be evaluated at full thrust
over the bus voltage range and returns the scientific warnings.

```python
from holoenergy import EnergyAwareEnv, RobotEnergyProfile
robot = RobotEnergyProfile(name="my-rov", battery=..., thrusters=[...], dt_s=0.01,
                           water_temperature_C=10.0, sources=[...], records=[...])
warnings = robot.validate()
env = EnergyAwareEnv(holoocean_env=base_env, energy_profile=robot, control_contract=contract)
```

Adding new hardware: create the component or thruster profile, add an `EvidenceSourceSpec`
and an `EvidenceRecordSpec` (value or range, `bound`, `relation`, location in the source), link
the record with `Ref`, run `robot.validate()`, then read `env.energy.report()` and its evidence
audit ([evidence.md](evidence.md)).

## 13. Not modelled

* Vehicle dynamics: owned by the simulator; propulsion energy follows it and is not validated.
* Battery: RC polarization, diffusion, hysteresis, ageing, charging and individual cells.
* Thermal: one node; electronics and converter heat are not deposited in the battery.
* Actuators: static (bollard) tables; no inflow, spin-up or thruster interaction effects.
* One battery per configuration; no multi-pack networks.
