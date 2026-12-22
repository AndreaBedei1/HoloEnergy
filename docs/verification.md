# Verification

HoloEnergy is verified at three levels: an automated test suite that runs without a simulator,
continuous integration of the package, and verification tools that run against a real
HoloOcean package or DESERT engine. Verification establishes that the software implements its
stated equations and contracts; it does not validate energy predictions against a physical
vehicle (no physical measurements are bundled).

## 1. Test suite

```powershell
uv run pytest -q
```

The suite (`tests/`) never starts HoloOcean or DESERT. Where a simulator process is needed it
uses test doubles (`tests/native_fakes.py`, `tests/native_fake_runner.py`) in place of the
simulator, with the real HoloEnergy runner, launcher and control channel. It covers:

| Area | Examples of what is checked |
| --- | --- |
| Battery and thermal models | L0, L1 and L2 integration, Coulomb counting, voltage sag, current/power/charge limits, temperature and R(SOC, T) maps, cutoff, exact thermal solution, entropy sign |
| Accounting | per-category and per-device energy balance (terminal = loads + conversion losses; OCV work = terminal + battery losses), multi-tick steps, phases, reset, logs and provenance sidecars |
| Actuation | allocation methods, saturation and residuals, direct and wrench-equivalent mapping, derating applied to the backend actions |
| Configuration | schema validation and rejected keys, packaged profiles and placeholders, rails, components and states, the Python builder |
| Evidence | grade capping by relation, units, stale links, double counting, energy intervals, requirement and comparison verdicts |
| Missions | energy-only missions, pre-flight checks, native plan validation, manual piloting limits and watchdog |
| Native execution | job validation, launcher containment and locking, control-channel authentication and limits, the runner with a simulator double, DESERT coupling with a network double |
| Web application | API endpoints, projects, results, route view, live view, ready scenarios against the package scenario files |
| Backend verification tooling | drag-audit oracle and classification, backend-check verdict logic, time-step reanalysis of the archived raw data, chain closure, verified-backend archive, build-script checks, trace archive |
| Examples | the documented examples run on the energy-only backend; native examples refuse a step longer than 1/30 s |

Tests that need optional software are skipped when it is absent: browser tests need
`playwright` (with `HOLOENERGY_REQUIRE_BROWSER=1` a missing browser is a failure), DESERT tests
need `holo_desert`, and one live-view test needs Pillow. The native tests in
`tests/test_native_holoocean.py` start the real simulator and run only with
`HOLOENERGY_NATIVE=1` and a configured HoloOcean interpreter and package
([ui_quickstart.md](ui_quickstart.md)):

```powershell
$env:HOLOENERGY_NATIVE = "1"; uv run pytest -q tests/test_native_holoocean.py
```

## 2. Continuous integration

`.github/workflows/ci.yml` runs on Ubuntu and Windows with Python 3.10–3.13: the test suite,
`ruff check` and `ruff format --check`, a reproduction of the T200 manufacturer-table import
(`tools/import_t200.py` followed by `git diff --exit-code` on the generated profile), a wheel and
source build, and a check of the installed wheel in a clean environment
(`tools/check_installed_wheel.py` and the `holoenergy` command on packaged profiles).

## 3. Verification against the simulator

These tools run on a machine with HoloOcean (and, where stated, a DESERT engine). They are not
part of CI.

| Tool | What it verifies |
| --- | --- |
| `tools/check_holoocean_backend.py` | applied drag equals the source drag law and the physics step equals the client step ([holoocean_backend.md](holoocean_backend.md)) |
| `tools/audit_holoocean_drag.py`, `examples/verify_holoocean_drag_units.py`, `tools/audit_holoocean_timestep.py` | full drag-unit and time-step audits on any package |
| `tools/verify_energy_chain.py` | tick-by-tick closure from the drag equation to the electrical power on closed-loop traces |
| `tools/native_smoke.py` | native missions of the web-application runner: default mission, still water, passive drift, station keeping in a current, component states, SOC consistency, power limit, manual piloting over the control channel |
| `tools/verify_scenarios.py` | the ready scenarios: completion, tracking, collisions (collision sensor) and clearance (range finders) |
| `experiments/verify_final_energy.py` | independent recomputation of energies and conservation from the per-tick traces of native runs |
| `tools/check_desert_noninterference.py` | that observing DESERT for energy accounting does not change the network simulation (identical command logs and results) |
| `tools/desert_check.py` | the native runner against a real DESERT engine: modem energy recomputed independently from DESERT's event log, and the failure path when the engine stops during a run |
| `tools/verify_trace_archive.py` | integrity of a trace archive produced by `tools/make_trace_archive.py` |

The archived outputs of the backend verification are listed in
[holoocean_backend.md](holoocean_backend.md#7-archived-evidence-and-reproduction).

## 4. Checks that need no simulator

The published numbers can be checked on any machine with the locked environment
(`uv sync --extra dev`), without HoloOcean, Unreal Engine or DESERT:

| Check | Command | Expected result |
| --- | --- | --- |
| Energy of the 41 final native runs, recomputed from their 100 Hz traces | download `holoenergy_final_traces.zip` from the release, unpack its `traces/` into `logs/final/full/`, then `uv run python experiments/verify_final_energy.py --output <scratch>/energy_verification.json` | `PASS` for 41 of 41 runs, worst relative error about 2.5e-13 |
| Integrity of the trace archive | `python tools/verify_trace_archive.py holoenergy_final_traces.zip` | every SHA-256 in the archive manifest matches |
| Battery-model validation (L1 and L2) | the commands in [battery validation](../experiments/battery_validation/README.md#reproduce) | the metrics committed in `experiments/battery_validation/results/` |
| Offline studies on the archived backend traces | `uv run python experiments/run_offline_campaign.py --output <scratch>` | the files in `experiments/results/offline/` |
| Numbers of the reference missions | download `holoenergy_native_app_runs.zip`, then `uv run python experiments/article/collect_run_numbers.py <unpacked folder>` | `experiments/article/run_numbers.json` |

## 5. Validation and cost

Verification is separate from validation against measurements. The battery model is calibrated on the HPPC test of a
Panasonic NCR18650PF cell from a public dataset, it is scored on six drive cycles and two 1C
discharges that were not used for calibration
([../experiments/battery_validation](../experiments/battery_validation/README.md)). The
wall-clock cost of HoloEnergy on a native HoloOcean run is measured by
`experiments/benchmark_native_overhead.py`, which times the simulator step separately from the
energy layer (`experiments/results/final/native_overhead.json`).

In summary:

* **Verification.** The unit and integration tests run on Linux and Windows with Python
  3.10–3.13 in CI, with test doubles in place of the simulators; the browser tests of the web
  application run where Playwright is installed. Native checks recompute every reported energy
  from the per-tick traces and check the coupling with DESERT and the current and voltage
  limits in closed loop (section 3).
* **Battery models.** Calibrated on the HPPC test of a Panasonic NCR18650PF cell (public
  dataset, Kollmeyer 2018), the L1 model reproduces six independent drive cycles at 25 °C with
  a terminal-voltage RMSE of 30–88 mV and two 1C discharges with 127–149 mV; the L2 model (one
  RC branch fitted to the same pulses) gives 17–57 mV and 62–92 mV
  ([battery validation](../experiments/battery_validation/README.md)). In the cold the 25 °C
  parameters do not transfer (L1: 66–148 mV at 10 °C, 130–334 mV at 0 °C); L2 calibrated at the
  test temperature gives 22–78 mV at 10 °C and 50–159 mV at 0 °C, and L1 temperature tables
  interpolated between 0 and 25 °C predict 10 °C as well as a 10 °C calibration. L2 tables with
  the RC branch interpolated between 0 and 25 °C give 30–72 mV at 10 °C.
* **Simulator backend.** HoloOcean 2.3.0 applies 1 % of the force of its own BlueROV2 drag law
  (a missing newton to Unreal-centimetre conversion). The backend check detects it and
  [../patches](../patches) corrects it; this verifies the simulator's implementation of its
  declared law, not the vehicle's hydrodynamics.
* **Vehicle-level check of the propulsion power model.** Public recordings of a BlueROV2 Heavy
  docking in waves (five runs) contain 733 s in which the vehicle's MPC controller commanded
  each thruster directly. Over those intervals, with the 0.4–0.9 s delay between commands and
  measured power removed, the T200 table predicts 0.99–1.10 times the measured propulsion energy
  per run ([vehicle validation](../experiments/vehicle_validation/README.md)).
  * The pooled value is 1.04.
  * Bootstrap intervals with the lag and hotel load held fixed span 0.98–1.08.
  * The analysis choices move the pooled value within 1.02–1.09.
  * Most of the energy comes from forward commands up to |u| = 0.75 on the horizontal
    thrusters. Reverse and vertical commands stay within |u| ≤ 0.25.
  * The result is subject to the vehicle's current-sensor calibration, which is not
    documented.
  * Joystick intervals, which ArduSub mixes, are not compared.
* **Not validated.** No simulated mission has been compared with a measured mission: in
  simulation the commands come from HoloOcean's hydrodynamics and the demonstration controller,
  which have not been compared with a real vehicle; the default open-circuit curve of the
  reference battery pack is a placeholder.
* **Cost.** The energy layer adds a median 3.9 ms (mean 5.9 ms, 95th percentile 8.1 ms) to a
  median HoloOcean step of 33 ms, 13 % of the mean step time.
