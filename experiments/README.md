# Experiments

Scripts that produce the published results, the committed results themselves, and the scripts
that turn results into figures and article numbers. Native results use HoloOcean 2.3.0 with the
drag-units patch at 100 Hz (BlueROV2 body with HoloOcean's own mass properties, isotropic
quadratic drag and Unreal linear damping). These hydrodynamics are simulator properties and are
not a validated BlueROV2 model. Each result records the commit, a dirty flag, the SHA-256 of the
simulator executable and of every resolved configuration and trace.

## Experiment set

| ID | Question | Script | Output |
| --- | --- | --- | --- |
| EXP1 | Does the backend apply its declared drag law at the client step? | `tools/check_holoocean_backend.py` (patched build and unpatched control) | `results/final/backend/` |
| EXP2 | Are component values reproduced from their records? | `tests/`, `tools/build_parameter_audit.py` | `data/evidence/final_parameter_audit.*` |
| EXP3 | Actuator count and layout (4/6/8 thrusters): feasibility and propulsion energy in head-on, oblique and lateral current | `run_final_experiments.py` | `results/final/native/EXP3/` |
| EXP4 | Horizontal thruster angle (30°, 45°, 60°): head-on versus lateral cost | same | `results/final/native/EXP4/` |
| EXP5 | Station keeping and transit energy versus current (0, 0.2, 0.4 m/s) | same | `results/final/native/EXP5/` |
| EXP6 | Payload suites, continuous versus phase-scheduled | same | `results/final/native/EXP6/` |
| EXP7 | Communication energy: acoustic and optical links, acknowledgements, multihop, relays (20 seeds) | `run_comm_matrix.py`, `run_crosslayer.py` | `results/final/comm_matrix.json`, `crosslayer.json` |
| EXP8 | Battery model L0 versus L1; voltage-limited operation at low state of charge | `run_final_experiments.py` | `results/final/native/EXP8/` |
| EXP9 | HoloOcean surge resistance against published BlueROV2 measurements | `run_offline_campaign.py` | `results/offline/` |
| EXP10 | Sensitivity: drag model, acoustic modem settings and interface, allocator, drag anisotropy, T200 inflow | `run_sensitivity.py` | `results/final/sensitivity.json` |
| EXP11 | Evidence-qualified decisions on a 77 s inspection mission | `run_decision_case.py` | `results/final/decision_case.json` |
| EXP12 | The same on a 60-minute inspection (EXP6 cycle repeated 47 times at 10 Hz) with three sonar suites | `run_decision_case2.py` | `results/final/decision_case2.json` |
| EXP13 | Integrating the same thrust trace with the same T200 table at fixed voltage, against HoloEnergy; constant-power and speed-cubic baselines | `run_trace_baseline.py`, `run_tool_comparison.py` | `results/final/trace_baseline.json`, `tool_comparison.json` |
| EXP14 | Coupling on a second dynamic class (TorpedoAUV, REMUS-derived proxy profile) | `../examples/native_torpedo_cruise.py` | `results/final/native/EXP14/` |
| EXP15 | Repeatability of four reference missions started from the application | `../tools/run_benchmark.py`, `../tools/native_smoke.py` | `article/run_numbers.json` and release archive |
| BV | Battery models L1 and L2 against measured cell data (Panasonic NCR18650PF: six drive cycles and two 1C discharges at 25 °C; the same drive cycles at 0 and 10 °C) | `battery_validation/` | `battery_validation/results/` |
| VV | T200 propulsion power model against the measured electrical power of a BlueROV2 Heavy docking in waves (public recordings, intervals under per-thruster MPC commands) | `vehicle_validation/` | `vehicle_validation/results/` |
| OH | Wall-clock cost of HoloEnergy on a native HoloOcean run | `benchmark_native_overhead.py` | `results/final/native_overhead.json` |

`run_final_experiments.py` defines the native protocol: head-on currents meet the bow (the
horizontal thrusters work on the forward T200 branch), 90 s station keeping with the last 30 s as
the steady window, transits that end at rest at the start point, the same wrench controller on
simulator ground truth for every run, and payload schedules that switch the payload on only at
the inspection site. Layouts other than the native one are wrench-equivalent on the native body.
`verify_final_energy.py` recomputes every energy from the 100 Hz traces;
`analyze_final_experiments.py` writes `results/final/final_runs.{json,csv}`;
`make_final_figures.py` draws `docs/figures/final/`.

`run_native_campaign.py` holds the native run machinery that the final experiments import;
`results/native/` keeps only the backend checks and build manifests of the packages used for the
native results (`backend/`) and the native DESERT non-interference checks (`desert/`).
`run_offline_campaign.py` runs the offline studies on the archived traces (`results/offline/`).

`article/` holds the scripts that compute the numbers and figures of the software article from
the run reports (`collect_run_numbers.py` → `run_numbers.json`) and from the committed results.

## Reproducing the native runs

1. Build HoloOcean 2.3.0 with the drag-units patch ([../patches](../patches),
   [../docs/holoocean_patched_build.md](../docs/holoocean_patched_build.md)) and check it:
   `python tools/check_holoocean_backend.py --binary <Holodeck.exe>` must report PASS.
2. Use a Python 3.10 environment with HoloOcean 2.3.0, `holo_desert` and HoloEnergy
   (`results/final/environment.json` and `environment_freeze.txt` record the versions used).
   The recorded runs used `holo_desert` 1.1.0; release 1.2.0, installed by `setup-backend`,
   changes only its web dashboard and gives identical DESERT results.
3. For communication runs, start the DESERT Underwater engine image of `holo_desert` as a
   separate container on a free port and pass `--port`.
4. From a clean checkout of the recorded commit:

   ```bash
   python experiments/run_final_experiments.py --binary <Holodeck.exe> --source-dir <patched sources>
   python experiments/run_comm_matrix.py --port <port> --seeds 1 ... 20 --output experiments/results/final/comm_matrix.json
   python experiments/run_crosslayer.py --binary <Holodeck.exe> --port <port> --output experiments/results/final/crosslayer.json
   python experiments/verify_final_energy.py
   python experiments/analyze_final_experiments.py
   python experiments/run_sensitivity.py
   uv run --with matplotlib python experiments/make_final_figures.py
   python experiments/benchmark_native_overhead.py --holoocean-binary <Holodeck.exe>
   ```

The 100 Hz traces and the run reports are not committed. They are attached to the GitHub
release (`holoenergy_final_traces.zip` and `holoenergy_native_app_runs.zip`, with `SHA256SUMS`); EXP11–EXP13 and
`verify_final_energy.py` read them from `logs/final/full`. The same release holds the application
workspace of Figures 2 and 6 (`holoenergy_app_figures.zip`) and the logs of the backend
verification campaign (`holoenergy_backend_logs.zip`). Instance isolation and the
reproducibility metadata are described in [../docs/native_runs.md](../docs/native_runs.md).

## Portable provenance records

Run summaries and reports record the git state of the checkout that produced them. The
committed copies keep the status codes of that state but not the file paths, and Windows
toolchain folders appear as `<ProgramFiles>`; numbers are unchanged.
[`results/provenance_sanitisation.json`](results/provenance_sanitisation.json) lists, for each
rewritten file, the SHA-256 of the original content (the value that `final_runs.json`,
`archive_index.json` and the archive manifests refer to) and of the committed content;
`tools/sanitize_provenance.py --check` and `tests/test_provenance_sanitisation.py` verify it.

## Recording measured runs

`schema/` defines the metadata and time-series format for physical calibration and validation
runs (`holoenergy.analysis.datasets`, `tools/check_experiment_run.py`). Calibration and held-out
validation runs belong to different roles and a physical cycle never crosses roles.

## What these experiments do not show

No result is a comparison with the measured energy of a vehicle. Comparisons with simple
baselines are model against model. Equal energies of layouts that share the four vectored
horizontal thrusters are a property of the decoupled, neutrally buoyant simulated body.
