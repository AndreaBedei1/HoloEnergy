# Parameter sources and model decisions

This document lists the primary sources behind HoloEnergy's electrical and thermal models and
records, for each model, its equations, the values taken from sources, what remains to be
calibrated and the simplifications. Parameter-level provenance (value, bound, grade, location in
the source) is kept in the evidence registry ([evidence.md](evidence.md)).  No numerical
parameter is transferred between different cell chemistries, vehicles or devices.

## 1. Sources

| ID | Reference | Used for |
| --- | --- | --- |
| S1 | Bernardi, D., Pawlikowski, E., Newman, J. (1985). A General Energy Balance for Battery Systems. *J. Electrochem. Soc.* 132(1), 5–12. [doi:10.1149/1.2113792](https://doi.org/10.1149/1.2113792) | Heat-balance framework (simplified form corroborated by S2) |
| S2 | Alhanouti, M., Gießler, M., Blank, T., Gauterin, F. (2016). New Electro-Thermal Battery Pack Model of an Electric Vehicle. *Energies* 9, 563. [doi:10.3390/en9070563](https://doi.org/10.3390/en9070563) | Equivalent-circuit trade-offs, thermal balance (§4, Eq. 7a–b), resistance dependence on SOC and temperature (§3.2–3.3, Table 2) |
| S3 | Zhang, R. et al. (2018). A Study on the Open Circuit Voltage and State of Charge Characterization of High Capacity Lithium-Ion Battery Under Different Temperature. *Energies* 11, 2408. [doi:10.3390/en11092408](https://doi.org/10.3390/en11092408) | Temperature-specific OCV characterization and SOC definitions |
| S4 | Pózna, A. I., Hangos, K. M., Magyar, A. (2019). Temperature Dependent Parameter Estimation of Electrical Vehicle Batteries. *Energies* 12, 3755. [doi:10.3390/en12193755](https://doi.org/10.3390/en12193755) | Temperature-dependent capacity and electrical parameters (§3.4) |
| S5 | Blue Robotics: [18 Ah 4S battery](https://bluerobotics.com/store/comm-control-power/powersupplies-batteries/battery-li-4s-18ah-r3/), [battery guide](https://bluerobotics.com/learn/battery-info/), [Samsung INR18650-30Q datasheet](https://bluerobotics.com/wp-content/uploads/2018/10/INR18650-30Q-Data-Sheet.pdf) | Pack ratings and operational bounds; cell ratings do not replace pack ratings |
| S6 | Blue Robotics [T200 thruster](https://bluerobotics.com/store/thrusters/t100-t200-thrusters/t200-thruster-r2-rp/) and the [September 2019 performance workbook](https://cad.bluerobotics.com/T200-Public-Performance-Data-10-20V-September-2019.xlsx) | Measured electrical input power and thrust against PWM at 10–20 V |
| S6a | Blue Robotics forum, technical reply of 10 March 2020, [T200 performance data](https://discuss.bluerobotics.com/t/t200-perfomance-data/7022) | The workbook is an underwater static (bollard) characterization |
| S7 | Blue Robotics [Low-Light HD USB Camera](https://bluerobotics.com/store/sensors-cameras/cameras/cam-usb-low-light-r1/) | 5 V, at most 220 mA: upper bound 1.1 W |
| S8 | Blue Robotics [Ping360](https://bluerobotics.com/store/sonars/imaging-sonars/ping360-sonar-r1-rp/) | Maximum input power 5 W, supply 11–25 V |
| S9 | Raj, A., Texas Instruments (2010, rev. 2020). [Calculating Efficiency, SLVA390A](https://www.ti.com/lit/an/slva390/slva390.pdf), Eq. 13 | Converter efficiency and loss definition |
| S10 | HoloOcean documentation: [BlueROV2 agent 2.2](https://byu-holoocean.github.io/holoocean-docs/v2.2.0/agents/agents/blue-rov-agent.html), [agent API 2.2](https://byu-holoocean.github.io/holoocean-docs/v2.2.0/holoocean/agents.html), [environment API 2.3](https://byu-holoocean.github.io/holoocean-docs/v2.3.0/holoocean/environments.html) | Eight thruster forces, control scheme 0, tick timing |
| S11 | MathWorks, [Estimate Battery Model Parameters from HPPC Data](https://www.mathworks.com/help/simscape-battery/ug/estimate-battery-model-parameters-from-hppc-data.html) | HPPC identification and SOC/temperature lookup tables (the importer rejects missing cells instead of completing them) |
| S12 | JCGM 101:2008, *Evaluation of measurement data — Supplement 1 to the GUM — Propagation of distributions using a Monte Carlo method*. [BIPM](https://www.bipm.org/documents/20126/2071204/JCGM_101_2008_E.pdf) | Propagation of explicitly assigned input distributions (a limited implementation, not a claim of compliance) |
| S13 | DeSando, M., Texas Instruments (2016), technical article SSZTAQ7, [programmable delay and power-fail](https://www.ti.com/document-viewer/lit/html/SSZTAQ7/GUID-CD23080D-D75F-43C5-A90C-6B45DF979F50) | Distinction between supply supervision/reset and fractional accounting; no thresholds taken |
| S14 | Fossen, T. I., [Marine Craft Model](https://fossen.biz/html/marineCraftModel.html) (author reference page) | Relative water velocity, restoring forces, separation of rigid-body and hydrodynamic terms |
| S15 | Yang, N., Shen, C., Johnson-Roberson, M., Sun, J. (2022). Energy-optimal Three-dimensional Path-following Control of Autonomous Underwater Vehicles under Ocean Currents. [arXiv:2203.12055](https://arxiv.org/abs/2203.12055v1); [doi:10.1109/CCTA49430.2022.9966180](https://doi.org/10.1109/CCTA49430.2022.9966180) | Currents change dynamics, guidance and effort |
| S16 | Yang, N., Amini, M. R., Johnson-Roberson, M., Sun, J. (2018). Real-Time Model Predictive Control for Energy Management in Autonomous Underwater Vehicle. [arXiv:1809.05192](https://arxiv.org/abs/1809.05192) | Buoyancy and drag in the control/energy trade-off |
| S17 | Chang, J. et al. (2022). Power Efficiency Autonomy for Long Duration AUV Operation. IEEE/OES AUV. [doi:10.1109/AUV53081.2022.9965807](https://doi.org/10.1109/AUV53081.2022.9965807) (abstract) | Distinct hotel and propulsion loads; current-aware control |
| S18 | Kim, J., Chung, W. K. (2006). Accurate and practical thruster modeling for underwater vehicles. *Ocean Engineering* 33(5–6), 566–586. [doi:10.1016/j.oceaneng.2005.07.008](https://doi.org/10.1016/j.oceaneng.2005.07.008) (abstract) | Inflow velocity and angle affect thrust: a static table is not valid for all flows |
| S19 | Yoerger, D. R., Cooke, J. G., Slotine, J.-J. E. (1990). The influence of thruster dynamics on underwater vehicle behavior and their incorporation into control system design. *IEEE J. Oceanic Eng.* 15(3), 167–178. [doi:10.1109/48.107145](https://doi.org/10.1109/48.107145) (abstract) | Thruster dynamics as a limit of quasi-static actuator models |
| S20 | HoloOcean 2.3.0 [agent API](https://byu-holoocean.github.io/holoocean-docs/v2.3.0/holoocean/agents.html), [agent development](https://byu-holoocean.github.io/holoocean-docs/v2.3.0/develop/agents.html) | Physical properties belong to the C++ asset; Python attributes are not physics setters |
| S21 | HoloOcean 2.3.0 [ocean currents](https://byu-holoocean.github.io/holoocean-docs/v2.3.0/agents/docs/currents.html), [Fossen-based dynamics](https://byu-holoocean.github.io/holoocean-docs/v2.3.0/agents/docs/fossen-based-dynamics.html) | Public current API for native agents; Fossen limitations and control semantics |
| S22 | Unreal Engine 5.3.2 source, `PhysicsCore/Private/ChaosScene.cpp` (`FChaosScene::SetUpForFrame`) | Physics step `min(DeltaSeconds, MaxPhysicsDeltaTime)` without substepping |
| S23 | Unreal Engine 5.3.2 source, `Engine/Private/PhysicsEngine/PhysicsSettings.cpp` and `BaseEngine.ini` | Defaults `MaxPhysicsDeltaTime = 1/30 s`, no substepping, no async physics |
| S24 | Unreal Engine 5.3.2 source, `Chaos/PBDRigidsEvolutionGBF.h` (`Integrate`) | Integration order `V += a dt; V *= max(0, 1 - c dt); X += V dt` (force reconstruction) |
| S25 | HoloOcean 2.3.0 source: `HolodeckWorldSettings`, `AdjustTPSCommand.cpp`, client `environments.py`, `DynamicsSensor.cpp` | Client clock and world tick advance `1/ticks_per_sec` |
| S26 | Epic Developer Community Forums, [ConcurrentLinearAllocator.h `__has_feature` C4668](https://forums.unrealengine.com/t/bug-engine-source-runtime-core-public-experimental-concurrentlinearallocator-h/2143771) | Context of the syntax-only build fixes |
| S27 | Official HoloOcean 2.3.0 Ocean `Holodeck.pdb` and executable strings | Toolchain of the official binary |
| S28 | Hu, X., Li, S., Peng, H. (2012). A comparative study of equivalent circuit models for Li-ion batteries. *J. Power Sources* 198, 359–367. [doi:10.1016/j.jpowsour.2011.10.013](https://doi.org/10.1016/j.jpowsour.2011.10.013) | First- and second-order RC (Thevenin) equivalent circuits for lithium-ion cells |

Epic source files are cited by path and not redistributed. Sources used for the hydrodynamic
comparison (Gabl et al. 2020, 2021; von Benzon et al. 2022; Wu 2018) are cited in
[bluerov2_hydrodynamic_external_comparison.md](bluerov2_hydrodynamic_external_comparison.md);
sources for the cell-level 30Q proxy (Song and Lee 2023; Lv et al. 2020), T200 inflow data
(Lam et al. 2023) and comparator models are recorded in the evidence registry.

## 2. Model decisions

Conventions: voltages and resistance are pack-level, current is positive in discharge, SOC is a
fraction, time is in seconds.

### Battery fidelity

L0 is an ideal energy bucket for accounting baselines. L1 is an open-circuit-voltage source with
a series effective DC resistance: it captures sag and resistive loss with two states
(reference SOC and average pack temperature). L2 adds one to three first-order RC branches
(Thevenin equivalent circuit, S2, S28), which represent the polarisation that builds up under
sustained current and relaxes at rest. Diffusion, hysteresis, ageing and charging are excluded
at every level. L2 needs pulse and relaxation measurements, which the reference BlueROV2 pack
does not have, so the packaged vehicle profiles stay at L1. Both levels have been validated at
cell level only, on public data for one cell
([battery validation](../experiments/battery_validation/README.md)).

### L0 energy bucket (`models/battery.py`)

* Equations: `E_used += P_terminal dt / 3600`; `SOC = SOC_0 - E_used / E_capacity`;
  `I = P / V_nominal`.
* Source values (S5): 18 Ah × 14.8 V = 266.4 Wh for the nominal pack.
* To calibrate: usable Wh, initial charge, application limits.
* Simplifications: constant voltage, no sag, internal loss or temperature effect.

### L1 discharge, SOC and voltage (`models/battery.py`)

* Equations: `V = U_oc(SOC_ref, T) - I R(T)`; `P_terminal = I V`;
  `SOC_ref,next = SOC_ref - I dt / (3600 Q_ref)`. For constant power,
  `I = 2P / (U + sqrt(U² - 4RP))` (the stable high-voltage root; `I = P / U` at `R = 0`).
* Source values (S5): 18 Ah, 14.8 V nominal, 12 V cutoff, 60 A continuous; the 132 A / 10 s
  burst rating is not used; no pack BMS is assumed.
* To calibrate: pack DC pulse resistance, relaxed OCV–SOC curve, usable capacity. The packaged
  `R = 0.04 Ω` and the interior OCV knots of the reference pack are placeholders; the 12 V and
  16.8 V end points follow operating bounds, not measured relaxed OCV. A cell-level OCV proxy
  for the 30Q cell is available as a separate profile
  (`batteries/bluerobotics_4s18ah_30q_proxy.yaml`, grade C).
* A measured `R(SOC, T)` surface (S2 §3.3, S11) can replace `R(T)`: bilinear interpolation on a
  common SOC grid per temperature, values clamped and flagged outside the measured domain; it
  supersedes both `R_ref` and its temperature factor.

### L2 Thevenin polarisation (`models/battery.py`)

* Equations: `V = U_oc(SOC_ref, T) - I R0(T) - sum_k v_k`; each branch
  `dv_k/dt = (R_k I - v_k) / tau_k`. For the current held over a step (zero-order hold) every
  quantity is exact, with `a_k = e^(-dt/tau_k)` and `b_k = tau_k (1 - a_k) / dt`:
  branch update `v_k,next = v_k a_k + R_k I (1 - a_k)`; interval-average voltage
  `V = (U_oc - sum_k v_k b_k) - I (R0 + sum_k R_k (1 - b_k))`, to which the constant-power root
  of L1 is applied, so `P = I V` holds exactly over the step; internal loss `I (U_oc - V)`, so
  chemical power equals terminal power plus loss at every step.
* Cutoff: the current limit keeps the terminal voltage at or above the cutoff at both ends of the
  step (`V_end = U_oc - sum_k v_k a_k - I (R0 + sum_k R_k (1 - a_k))`), hence over all of it.
  The pack latches off only when the open-circuit voltage itself (the relaxed voltage) reaches
  the cutoff, so a polarised pack recovers at rest as a real cell does. If polarisation alone
  holds the bus below the measured thruster tables, propulsion is withheld for that step rather
  than extrapolated.
* Heat: the power entering a branch, `I v_k`, is booked as heat when it enters, and the
  anticipatory thermal limit includes it; its release over `tau_k` (seconds to a minute for the
  fitted cell) is not resolved, which is short against the pack's thermal time constant.
* To calibrate: `R0`, `R_k` and `tau_k` from pulse responses with their relaxation (S11, S28).
  `experiments/battery_validation/calibrate.py` fits them by linear least squares on a grid of
  time constants over the HPPC pulses of the validation cell.
* `with_fidelity(config, "L1")` drops the branches of an L2 profile and keeps `U_oc` and `R0`;
  no level is ever synthesised from a lower one.

### Temperature dependence and accessible capacity

* S3 motivates OCV characterization at several temperatures and S4 the identification of
  capacity and electrical parameters across temperature. HoloEnergy represents such
  measurements as piecewise-linear tables (in SOC, then temperature): `U_oc(SOC_ref, T)`,
  `R(T) = R_ref f_R(T)`, `I_rating(T) = I_ref f_I(T)`. No coefficient is copied from S3 or S4,
  and no Arrhenius activation energy or Peukert exponent is assigned without pack data.
* The default tables contain only the identity at 25 °C: cold-temperature effects are not
  characterized by the packaged profiles, and logs flag temperatures outside calibration.
* Accessible capacity (an engineering convention): `Q_eff(T) = Q_ref f_Q(T)` with
  `0 < f_Q ≤ 1`, `Q_available = Q_ref max(0, SOC_ref - (1 - f_Q))`. Cold-inaccessible charge
  occupies a tail of the reference interval; the reference SOC does not change with temperature
  alone. Accessibility and sag should be fitted jointly, otherwise loaded-cutoff measurements
  count sag twice.

### Deliverable current and power (`models/battery.py`, `models/power_manager.py`)

* `I_lim = min(I_rating(T) g_thermal, U / 2R, (U - V_cut) / R, 3600 Q_available / dt, I_heat)`;
  `P_available = I_lim (U - I_lim R)`, optionally bounded by `max_power_W`. OCV at or below
  cutoff yields zero power.
* To calibrate: wiring and connector limits, current map against temperature, enclosure cooling.
* Simplifications: no burst budget, BMS hysteresis or recovery; cutoff latches until reset;
  event timing resolution is one step.

### Thermal dynamics and battery efficiency (`models/thermal.py`)

* `C_th dT/dt = Q_heat - k (T - T_water)` with `Q_heat = I² R - I T_K dU_oc/dT` (S1, S2 Eq. 7b);
  the reversible term only with a measured entropy curve. For heat held constant over a step:
  `T_next = T_water + (T - T_water) e^(-k dt / C_th) + (Q_heat / k)(1 - e^(-k dt / C_th))`
  (`T + Q_heat dt / C_th` at `k = 0`), which avoids explicit-Euler cooling instability. A
  predictive current bound keeps the heat held over a step below cutoff.
* S5 gives 50 °C as the maximum operating temperature of the pack.
* To calibrate: `C_th`, effective pack-to-water `k`, entropy coefficient. The packaged
  `C_th = 1200 J/K`, `k = 2 W/K` and derating onset of 40 °C are placeholders; the linear current
  ramp between derating and cutoff is a configurable policy.
* Simplifications: one uniform node; `k` combines internal air, enclosure and external
  exchange; radiation and electronics heat are not included.
* Battery efficiency is `P_terminal / (U_oc I) = V / U_oc` for `I > 0`; there is no additional
  temperature-efficiency multiplier. `chemical_energy_used_Wh` integrates `U_oc I`, a work
  estimate, not complete chemical enthalpy.

### Thruster consumption (`models/propulsion.py`, `tools/import_t200.py`)

* Source: S6 workbook, tested at 10, 12, 14, 16, 18 and 20 V. `u = (PWM_us - 1500) / 400`;
  `F_N = F_kgf × 9.80665`. Power is interpolated along command or force, then voltage, with
  separate forward and reverse tables. The workbook bytes, SHA256, processing and row anomalies
  are retained; CI reproduces the import.
* Cumulative-maximum envelopes remove nine monotonicity inversions. Workbook power is already
  electrical input, so ESC losses are not added. Inverse force–power interpolation uses only
  adjacent measured voltages and requires force support in both tables. A requested force beyond
  the measured domain is capped for the demand estimate and flagged `requested_power_is_capped`;
  applied energy is never extrapolated.
* Source anomaly: at 14 V and 1548 µs the workbook lists 0.01 A and 1.4 W, while `V I` is 0.14 W.
  The published power is retained and flagged.
* Simplifications: static bollard curves (S6a); no inflow, vehicle-speed, interaction or
  installation effects (S18) and no thruster dynamics (S19). The measured inflow series of Lam
  et al. (2023) is registered for sensitivity studies only.

### Sensors, payload and hotel load (`models/components.py`, `models/payload.py`, `models/hotel_load.py`)

* `E = Σ P_state × time_in_state / 3600`; startup and periodic-ping durations are integrated
  exactly across step boundaries.
* Source values: camera at most 1.1 W (S7), Ping360 at most 5 W (S8). A published maximum used
  as a value is an upper bound and is reported as such.
* The aggregate hotel load of 15 W in the reference vehicle profile is a placeholder. `OFF = 0 W`
  assumes a physical power gate. Electrical states do not switch simulator sensors on or off.
* Mapping the Ping360 (a mechanical scanning sonar) to a HoloOcean `ImagingSonar` is an
  electrical proxy, not equivalent imaging physics.
* Optional supply policy (S13 for the concept; thresholds are user parameters): a payload is
  disconnected for a step when the bus voltage or the supplied fraction falls below its
  threshold (`BROWNOUT`), then stays off (`latch_off`) or retries after a delay
  (`auto_restart`). This is not a model of a supervisor circuit, hold-up or reboot.

### Conversion losses (`models/converters.py`, `models/rails.py`)

* `P_in = P_out / eta`, `P_loss = P_in - P_out` per rail (S9).
* No converter hardware is identified for the reference vehicle; the packaged payload and hotel
  efficiencies of 0.9 are placeholders. A rail without efficiency evidence is charged at
  `eta = 1` (lower bound) and reported as unverified. Propulsion distribution uses `eta = 1`.

### Allocation and derating (`models/power_manager.py`, `env_wrapper.py`)

Auxiliary loads take priority over propulsion. Bisection finds the action factor from the
nonlinear consumption, then solves the coupled terminal-voltage and load point; force capability
at the minimum permitted voltage gives a conservative action ceiling. The action factor is not a
power ratio. When auxiliaries exceed the supply their service is reduced and propulsion is zero
(`auxiliary_service_factor`, `unmet_power_W`): an accounting approximation, not a reboot model.
`LOW_SOC` at 20 % is a user policy, not a chemistry constant.

### Coupling with the simulator

| Model | Equation or contract | Domain | Parameter origin |
| --- | --- | --- | --- |
| Effort-based electrical power | `P_i = lookup(effort_i, V)`, `P_prop = Σ P_i` | quasi-static, inside the table domain | S6 measured; custom curves user-supplied |
| Vehicle and physical payload | backend dynamics produce the effort; `W = m g`, `B = rho g V` conceptually (S14) | no mass-to-power formula; descriptive profiles do not change native physics | the dynamics backend |
| Currents | relative flow in dynamics and controller → effort → electrical lookup | native current API or adapter (S21); no current power multiplier | S14–S17 conceptual basis |
| Variable component | `P = lookup(x)` in the configured states | only the supplied input domain | datasheet, measurement or user |
| Water temperature | battery thermal ambient | one node | S1, S2 |
| Remaining energy (L1) | `Q_ref ∫ U_oc(s, T) ds` over the accessible SOC | current temperature, future sag excluded: an upper bound | derived |
| Endurance | remaining energy / present or rolling-mean power | an observed-load estimate, not mission completion | derived |

In the HoloOcean 2.3.0 source the BlueROV2 thruster input is labelled in newtons, converted to
Unreal units and applied at the thruster locations; `BR_MAX_THRUST = 10 × 11.5 / 4 = 28.75 N`,
matching the `[-28.75, 28.75]` bounds of the Python action space. These are simulator limits,
not T200 ratings. The native drag omits the newton-to-Unreal conversion; its consequences and
the correction are documented in [holoocean_backend.md](holoocean_backend.md). Source paths,
hashes and line anchors are in
[`experiments/results/holoocean_backend/source_inspection.json`](../experiments/results/holoocean_backend/source_inspection.json).

### Studies and residual metrics (`holoenergy.analysis`)

Monte Carlo studies use only user-assigned, explicitly independent distributions (S12); invalid
draws remain failures. One-at-a-time perturbations are user inputs, not priors on vehicle
parameters. MAE, RMSE and maximum absolute error are the usual arithmetic definitions; energy
uses trapezoidal integration of instantaneous power or exact interval means. Sampling, coverage
and manifest rules are in [experimental_tooling.md](experimental_tooling.md).

## 3. Status of the parameters

* Verified software behaviour: automated equation and accounting checks, native simulator force,
  motion and lifecycle checks ([verification.md](verification.md)).
* Datasheet-based: pack ratings, T200 characterization, sensor and modem maxima.
* Placeholders: the reference pack's OCV and resistance maps, effective thermal values, hotel
  load and converter efficiencies.
* Experimentally calibrated or validated for the reference vehicle: none. Importing a user CSV
  or passing CI does not change this status.
