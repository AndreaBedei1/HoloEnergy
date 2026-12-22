# HoloOcean 2.3.0 backend: drag units, physics step and verification

HoloEnergy computes the electrical energy of the effort a controller submits to the simulator;
HoloOcean owns the vehicle dynamics. Propulsion energy therefore follows the drag the simulator
applies. This document describes a unit defect in the native drag of HoloOcean 2.3.0, the
one-line correction, how HoloEnergy detects an uncorrected backend, the physics time-step
limit, and the archived evidence. All of it is verification of the simulator implementation
against its own equations; none of it validates the hydrodynamics of a real vehicle (see
[bluerov2_hydrodynamic_external_comparison.md](bluerov2_hydrodynamic_external_comparison.md)).

## 1. The drag-units defect

In `engine/Source/Holodeck/HolodeckCore/Private/HolodeckBuoyantAgent.cpp`
(`AHolodeckBuoyantAgent::ApplyBuoyancyDragForce`, tag `v2.3.0`, commit
`49e70552dfd97273b7dfbe755fbe65d7738b24b7`) the drag force is

```text
v_rel   = v_vehicle - v_current               (m/s, Unreal world axes)
F_drag  = -1/2 rho Cd A |v_rel| v_rel × submerged_ratio      (N)
```

with `rho = 997 kg/m3` and, for the BlueROV2 agent, `Cd = 0.8`, `A = 0.45 m2`
(`k = rho Cd A / 2 = 179.46 N s2/m2`). The result is in newtons. Unreal's
`AddForceAtLocation` works in kilograms and centimetres, so its raw force unit is
kg·cm/s² and 1 N corresponds to 100 raw units. Gravity, buoyancy and thruster forces are
multiplied by 100 before they are applied; the drag force is not. The applied drag is
therefore 1 % of the law written in the source, both for a vehicle held in a current and for
a vehicle moving through still water.

| Quantity | Conversion before `AddForceAtLocation` |
| --- | --- |
| Gravity `m g` (N) | × 100 |
| Buoyancy `rho g V` (N) | × 100 |
| Thruster forces (N, clamped to ±28.75 N per BlueROV2 thruster) | × 100, body to world rotation |
| Drag (N) | none (defect) |

The drag code path is shared by every subclass of `AHolodeckBuoyantAgent` (BlueROV2,
HoveringAUV, TorpedoAUV, CougUV, SurfaceVessel, FixedWing). The unreleased `develop` branch
(commit `f3d1230c`) contains the same omission in `ApplySurfaceBuoyancy`,
`ApplyUnderwaterBuoyancy` and `ApplyWavelessForces` (source review only).

### Runtime evidence on the official binary

Ocean package `Holodeck.exe`, SHA256 `8c206c9cc05c640fb2efea6bd43bda33c585536ab16a931c55780855e7602253`,
world `SimpleUnderwater`, BlueROV2, control scheme 0. The audit
(`tools/audit_holoocean_drag.py`, `examples/verify_holoocean_drag_units.py`) imports only
HoloOcean, sets the vehicle state through the public API and reconstructs the applied force
from the first velocity change with the integration order of the Unreal Chaos solver
(`F = m (v1 / (1 - c dt) - v0) / dt`, linear damping `c = 1 1/s` from the agent source).
The reconstruction is checked against a known net thrust of 10 N and against gravity at every
rate.

| Campaign | Cases | Applied / expected drag |
| --- | ---: | --- |
| Currents 0.1–0.8 m/s along ±X, ±Y, ±Z and with the vehicle yawed 90°, 60/100/200 Hz × 3 repeats | 153 | mean 0.009999999703, range 0.009999999188–0.010000000390 |
| Vehicle moving at 0.2–0.8 m/s in still water, 60/100/200 Hz × 3 repeats | 117 | mean 0.0100001365 (first step), 0.0099999930 (every step) |
| Upstream test `client/tests/scenarios/test_currents.py::test_currents_underwater` (HoveringAUV, 1 m/s, 60 Hz) | 1 | 0.06320976 m/s² = 0.0100000000 × the SI value; the constant expected by the upstream test is 0.06320982 m/s² |

The quadratic law, the sign and the axes are correct: F(0.2)/F(0.1), F(0.4)/F(0.2) and
F(0.8)/F(0.4) are 4 to within 2·10⁻¹³. Only the absolute scale is wrong.

| Current (m/s) | Expected `k U²` (N) | Applied, official (N) | Applied, patched (N) |
| ---: | ---: | ---: | ---: |
| 0.1 | 1.794600 | 0.017945999 | 1.794600013 |
| 0.2 | 7.178400 | 0.071783998 | 7.178400053 |
| 0.4 | 28.713600 | 0.287135991 | 28.713600212 |
| 0.8 | 114.854400 | 1.148543966 | 114.854400848 |

Mean of 9 runs per row (3 rates × 3 repeats), first step from rest.

![Expected and applied drag before and after the patch](figures/verified_backend/fig_a_drag_expected_vs_measured.png)

## 2. The correction

[`patches/holoocean-2.3-drag-units.patch`](../patches/holoocean-2.3-drag-units.patch)
(SHA256 `00f1b30383f4f40544a44c8660b84c4ade31c25bf6409b0d662a21728ab488fa`) adds one line
after the drag equation:

```cpp
DragForce *= UEUnitsPerMeter;   // UEUnitsPerMeter == 100
```

It scales the magnitude only; the vector is already in Unreal world axes, so no axis
conversion is applied. Coefficients, gravity, buoyancy, thrusters and damping are unchanged.
Application, reversal and the affected agents are described in
[`patches/README.md`](../patches/README.md); the equivalent change for `develop` is
[`patches/holoocean-develop-drag-units.patch`](../patches/holoocean-develop-drag-units.patch)
(not compiled). The patched package is built with `tools/build_patched_holoocean.py`
([holoocean_patched_build.md](holoocean_patched_build.md)).

Two packages are built from the same tree and toolchain: `rebuilt-before` (unpatched control)
and `patched-after`. The control reproduces the official binary bit for bit on the audit data
(same raw-data SHA256), so every difference between control and patched build is caused by the
patch line.

| Check | Official | Control | Patched |
| --- | --- | --- | --- |
| Drag, 153 current cases | 0.0099999997 | 0.0099999997 | 1.0000000074 |
| Drag, 117 still-water cases (first step) | 0.0100001365 | 0.0100001365 | 1.0000001686 |
| Net thrust 10 N, X/Y/Z: max error | 6.186e−7 N | 6.186e−7 N | 6.186e−7 N |
| Gravity 9.8 m/s²: max error | 7.161e−7 m/s² | 7.161e−7 m/s² | 7.161e−7 m/s² |
| Neutral body at zero current: max speed | 0 | 0 | 0 |
| Upstream `test_currents_underwater` | 0.06320976 m/s² | — | 6.32097578 m/s² (1.0000000104 × SI) |

In every case without drag (thrust, gravity in air, neutral rest, current equal to the vehicle
velocity) velocities and reconstructed forces of the control and the patched build are
bit-identical.

## 3. Backend check

`tools/check_holoocean_backend.py` (also `holoenergy check-backend [--binary ...]` from a
source checkout) starts the given package once, runs a BlueROV2 in a 0.4 m/s current and
moving at 0.4 m/s in still water, validates the force reconstruction with a known 10 N thrust,
and compares the integrated physics step with the client clock.

```powershell
& $py tools/check_holoocean_backend.py --binary <package>/Ocean/Windows/Holodeck/Binaries/Win64/Holodeck.exe --source-dir <HoloOcean checkout> --ticks-per-sec 100 --output check.json
```

The last line of its output is one of

* `PASS` (applied/expected drag 1 and physics step equal to the client step; exit code 0);
* `FAIL: detected ~0.01 drag scaling associated with unpatched HoloOcean 2.3.0` (exit code 1);
* `FAIL` or `INCONCLUSIVE` with the failing part (exit codes 1 and 2).

The check verifies and never compensates: HoloEnergy does not rescale drag, currents, effort
or energy. Results of the packages used for the native results
([`experiments/results/native/backend`](../experiments/results/native/backend)):

| Package | `Holodeck.exe` SHA256 | Drag ratio (current / still water) | Physics / client step | Result |
| --- | --- | --- | --- | --- |
| Official 2.3.0 | `8c206c9c…` | 0.0099999995 / 0.0100003658 | 0.9999999203 | FAIL (0.01 signature) |
| Control `rebuilt-before` | `51e0de81…` | 0.0099999995 / 0.0100003658 | 0.9999999203 | FAIL (0.01 signature) |
| `patched-after` | `9575fb02…` | 1.0000000097 / 1.0000002332 | 0.9999999822 | PASS |

The campaign scripts in `experiments/` refuse a package without a build manifest that records
the patch.

## 4. Physics time step

The HoloOcean client advances its clock by `1/ticks_per_sec` per tick and the world
`DeltaTime` is fixed to the same value. Unreal Engine 5.3 without substepping integrates at
most `MaxPhysicsDeltaTime = 1/30 s` per frame and discards the excess
(`FChaosScene::SetUpForFrame`, default physics settings, not overridden by HoloOcean). The
integrated step is therefore `min(1/ticks_per_sec, 1/30 s)`.

`tools/audit_holoocean_timestep.py` measures the step with four independent estimators
(gravity in air, known thrust from rest, the damping ratio, and kinematics `dx / v`) plus the
`DeltaTime` reported by the dynamics sensor, at 20–200 Hz, three repeats, on the official,
control and patched builds (identical results: the patch does not affect the step).

| Ticks per second | Client step (s) | Integrated step (s) | Physics / client | |
| ---: | ---: | ---: | ---: | --- |
| 20 | 0.050000 | 0.0333333 | 0.6666667 | divergent |
| 30 | 0.033333 | 0.0333333 | 1.0000001 | consistent |
| 40 | 0.025000 | 0.0250000 | 1.0000000 | consistent |
| 60 | 0.016667 | 0.0166667 | 1.0000000 | consistent |
| 100 | 0.010000 | 0.0100000 | 1.0000000 | consistent |
| 200 | 0.005000 | 0.0050000 | 1.0000001 | consistent |

The estimators agree within about 1·10⁻⁸ (relative) and differ from the prediction by at most
1.7·10⁻⁷. Below 30 Hz the client clock, the sensors and any energy model advance 1/tps per
tick while the vehicle moves for 1/30 s: at 20 Hz an energy model would integrate 1.5 times
the power per second of simulated motion. HoloOcean neither documents nor rejects rates below
30 Hz.

With the correct drag the explicit integration also matters numerically. In a still-water
deceleration from 2.5 m/s (patched build) the backend reproduces its own explicit-Euler
update to 1·10⁻⁷ m/s at every rate, but the first-step error with respect to the continuous
solution is −168 % at 20–30 Hz (the velocity reverses in one step), −15 % at 100 Hz and
−3.9 % at 200 Hz.

**HoloEnergy uses 100 Hz** (`dt = 0.01 s`): the physics step equals the client step, and
halving the step to 200 Hz changes propulsion energy by +0.01 % in station keeping in a
0.5 m/s current (3.11578 vs 3.11547 Wh) and by −0.04 % in a 0.2 m/s current mission
(1.48985 vs 1.49038 Wh). The native runner and the native campaign scripts run at 100 Hz;
the native examples refuse an energy step longer than 1/30 s before starting the simulator
(`examples/_common.py`).

## 5. Closed-loop chain closure

`tools/verify_energy_chain.py` checks, tick by tick on recorded 100 Hz closed-loop traces of
the patched build, that the net force obtained from the centre-of-mass velocity change equals
the thrust of the efforts applied by HoloEnergy plus the drag of the source equation, and
that the logged thruster power equals an independent reconstruction from the manufacturer T200
tables at the logged bus voltage.

| Run (patched build) | Ticks | Peak drag (N) | Max force residual (N) | Max thruster power difference (W) | Relative energy difference |
| --- | ---: | ---: | ---: | ---: | ---: |
| Station keeping, 0.2 m/s | 999 | 9.04 | 8.0e−6 | 4e−13 | 9e−16 |
| Station keeping, 0.5 m/s | 999 | 53.39 | 2.9e−5 | 3e−12 | 2e−16 |
| Station keeping, 0.8 m/s | 999 | 88.22 | 5.2e−5 | 4e−12 | 2e−16 |
| Mission, 0.4 m/s | 6699 | 71.07 | 3.3e−5 | 4e−12 | 5e−15 |

The force residual is at the float32 resolution of the velocity sensor. On the official binary
the same traces close only with the 0.01 scale; assuming the SI drag leaves a residual of
45.1 N (station keeping, 0.5 m/s) and 81.8 N (mission). Energy results obtained on the
unpatched binary cannot be corrected by a factor: in station keeping the propulsion energy of
the official binary is 86, 272 and 228 times lower than on the patched build at 0.2, 0.5 and
0.8 m/s, because controller, T200 tables and saturation are nonlinear.

![Propulsion power against current, official and patched builds](figures/verified_backend/fig_c_current_vs_propulsion_power.png)

## 6. Compatibility and rules of use

| Backend | Vehicle drag | Physics step | Status in HoloEnergy |
| --- | --- | --- | --- |
| 2.3.0 official Ocean package | 0.01 × the source law | consistent at ≥ 30 Hz, capped at 1/30 s below | supported with a warning: energy under currents or vehicle motion is software-coupling evidence only; the backend check reports FAIL |
| 2.3.0 + drag-units patch, separate build | applied/expected 1.0000000 ± 1·10⁻⁷ | as above | recommended, at 100 Hz |
| 2.3.0 rebuilt without the patch | identical to the official package | as above | verification control only |
| `develop` (unreleased) | same omission (source review) | not tested | not supported |
| Other versions | not tested | not tested | run the backend check and the audits before use |

* Run the backend check before any quantitative study with currents or vehicle motion.
* Use `ticks_per_sec >= 30`; HoloEnergy's native paths use 100 Hz.
* A corrected backend is the only supported correction; nothing is rescaled in HoloEnergy.
* The other buoyant agents share the drag code but only BlueROV2 (full audit) and HoveringAUV
  (upstream test) were run. Fossen-based dynamics is a separate contract and is not covered.
* The BlueROV2 agent also enables Unreal linear damping (1 1/s) on the absolute world velocity,
  in addition to the drag on the velocity relative to the current. This is simulator behaviour,
  not affected by the patch; its consequences are discussed in
  [app/native_missions.md](app/native_missions.md#9-physics-notes-and-limits) and
  [bluerov2_hydrodynamic_external_comparison.md](bluerov2_hydrodynamic_external_comparison.md).

Not established by this work: the drag coefficients of any real vehicle (Cd and A are simulator
literals), added mass and other hydrodynamic terms, the runtime behaviour of the other agents,
of `develop`, of other versions and of Linux builds, and the exact source commit of the
official binary (toolchain and sampled behaviour match the `v2.3.0` tag).

## 7. Archived evidence and reproduction

| Location | Content |
| --- | --- |
| [`experiments/results/holoocean_backend/verified_backend`](../experiments/results/holoocean_backend/verified_backend) | official/control/patched campaigns (`drag_*`, `autodrag_*`, `timestep_*`, `check_*`), build provenance, energy campaigns, chain closure (`chain_*`), upstream test, native suite summary (`native_suite.json`) |
| [`experiments/results/holoocean_backend/source_inspection.json`](../experiments/results/holoocean_backend/source_inspection.json) | source paths, hashes and line anchors of the inspected HoloOcean files |
| [`experiments/results/native/backend`](../experiments/results/native/backend) | backend checks and build manifests of the packages used for the native results |
| [`figures/verified_backend`](figures/verified_backend), [`figures/holoocean_drag_units.png`](figures/holoocean_drag_units.png) | figures (PNG) with their CSV, drawn by `tools/plot_verified_backend.py` and `tools/plot_holoocean_drag_audit.py` from the archived reports |
| release asset `holoenergy_backend_logs.zip` (v1.0.0) | console logs of the campaign runs and Unreal build logs of the two packages, listed with their hashes in `archive_index.json` and in the asset's MANIFEST.json |

```powershell
$py = '<HoloOcean 2.3.0 python>'
$bin = '<build-root>/packages/patched-after/Ocean/Windows/Holodeck/Binaries/Win64/Holodeck.exe'
& $py tools/audit_holoocean_drag.py --source-dir <HoloOcean checkout>   # source review and SI oracle
& $py examples/verify_holoocean_drag_units.py --source-dir <checkout> --binary $bin --ticks-per-sec 60 100 200 --repeats 3 --steps-per-case 8 --output-dir logs/drag_after
& $py tools/audit_holoocean_timestep.py --source-dir <checkout> --binary $bin --drag-stability --output-dir logs/timestep_after
& $py tools/reproduce_upstream_currents_test.py --binary $bin --output logs/upstream_test_after.json
```

Without the simulator, the time-step evaluation is recomputed from the archived raw data with
`tools/audit_holoocean_timestep.py --output-dir <copy of timestep_patched> --reanalyze` (the
archive stores `raw.jsonl.gz`; decompress it to `raw.jsonl` in the copy first). This
reanalysis, the backend-check logic, the chain closure and the archive verdicts are covered by
the test suite (`tests/test_timestep_audit.py`, `test_backend_check.py`, `test_energy_chain.py`,
`test_archive_verified_backend.py`, `test_drag_audit.py`).
