# Validation of the L1 and L2 battery models against measured cell data

This study compares HoloEnergy's battery models with public measurements on one lithium-ion
cell: L1 (`RintBattery`: open-circuit voltage table OCV(SOC), series resistance R,
coulomb-counted SOC, terminal voltage OCV − I·R) and L2 (`TheveninBattery`: L1 plus first-order
RC branches). Each model is calibrated on one set of tests and scored on different tests; no
parameter is adjusted on the validation profiles.

## Data

| Item | Value |
| --- | --- |
| Dataset | P. Kollmeyer, *Panasonic 18650PF Li-ion Battery Data*, Mendeley Data V1 (2018), doi:[10.17632/wykht8y7tg.1](https://doi.org/10.17632/wykht8y7tg.1), licence CC BY 4.0 |
| Cell | Panasonic NCR18650PF, 2.9 Ah nominal, new cell, 25 °C chamber |
| Why this dataset | It is the dataset used by gz_ecm_battery_plugin for its drive-cycle validation (SoftwareX 36 (2026) 103143, doi:[10.1016/j.softx.2026.103143](https://doi.org/10.1016/j.softx.2026.103143); software doi:[10.5281/zenodo.22905761](https://doi.org/10.5281/zenodo.22905761), MIT) |

`MANIFEST.json` lists the downloaded files (twelve Panasonic files at 25 °C, of which ten are
used, fourteen at 0 and 10 °C (see "Cold cells" below),
and the gz_ecm_battery_plugin archive), with size, SHA-256 (for the Panasonic files equal to the
hash Mendeley publishes for the archived record) and download URL. The raw files are not stored in this
repository; `fetch_data.py` downloads them and checks every hash. The 25 °C files are also attached
to the GitHub releases (v0.3.0 and later). The CSV files produced by `convert_mat.py` are
format conversions of the `meas` structure (time at full precision, other channels to six
significant digits). Samples whose timestamp repeats the previous one in the original record
are dropped on loading (0 to 4 per file, counted in the metrics files).

## Calibration and validation split

| Role | Test (25 °C) | Used for |
| --- | --- | --- |
| Calibration | 5-pulse HPPC test | capacity, OCV(SOC), R; for L2, R0 and the RC branches |
| Calibration, sensitivity only | C/20 discharge | alternative OCV and capacity |
| Validation | US06, UDDS, LA92, HWFET, mixed cycles 1 and 2 | dynamic drive cycles, 0.1 s sampling, regenerative current in 8–21 % of samples |
| Validation | two 1C constant-current discharges | sustained load, 10 s sampling |

Calibration (`calibrate.py`), fixed before any validation run:

* capacity Q = 2.7728 Ah, the charge discharged in the HPPC session down to 2.5 V;
* OCV(SOC): the rest voltages before each of the 67 HPPC pulses and the final rest voltage,
  made non-decreasing by a least-squares monotone fit;
* R = 25.48 mΩ, the median instantaneous step resistance over 67 pulses (first loaded sample,
  0.10–0.12 s after the step; interquartile range 22.0–28.6 mΩ);
* two declared sensitivity variants: `c20_ocv` (OCV and Q = 2.9973 Ah from the C/20 test) and
  `r_10s` (R = 41.10 mΩ, the median 10 s pulse resistance);
* L2 (`thevenin_1rc`): the same Q and OCV(SOC); R0 = 33.50 mΩ, R1 = 22.21 mΩ and
  τ1 = 26.7 s, fitted jointly to the 64 complete 10 s HPPC pulses and their relaxation
  (99 332 samples; fit RMSE 20.6 mV). The branch regressor is the interval-average form that
  the model reports (`interval_model()`), so the fit and the simulation use the same equations. Each pulse window runs from the rest sample before the
  pulse to the sample before the next pulse and stops at a recording gap longer than 5 s (the
  record omits the samples of the SOC-step discharges, whose charge appears only as a jump of
  the Ah counter). The branch starts relaxed in every window, the local open-circuit voltage is
  the pre-pulse rest voltage corrected along the OCV table for the charge drawn, and τ1 is
  searched on a logarithmic grid of 120 values from 0.5 to 300 s with the resistances solved by
  linear least squares (non-negative solutions only). Eleven windows begin 10 s after a
  recording gap; the recorded voltage is flat there, consistent with a relaxed branch;
* a declared L2 sensitivity variant, `thevenin_2rc`: two branches (τ1 on 0.5–25 s, τ2 on
  30–600 s): R0 = 30.07 mΩ, R1 = 5.93 mΩ, τ1 = 2.0 s, R2 = 24.25 mΩ, τ2 = 47.6 s (fit RMSE
  20.3 mV). No fitted time constant lies on a grid edge. Eleven windows are cut to 70 s by a
  recording gap, so the slow constant rests mainly on the other 53.

The cell is configured through the generic API (`holoenergy.robot.BatteryProfile` →
`to_section()` → `holoenergy.models.battery.make_battery`) as a 1S1P pack: 3.6 V nominal,
2.5 V cut-off, 25 A current limit (the tester rating; the 10 A datasheet rating would clip the
20.8 A peaks of the imposed current), isothermal at 25 °C.

`validate.py` imposes the measured current, held over each sample interval. For a discharge
sample it requests the power P = I·(U − I·R) from the model's `step()`, where V = U − I·R is the
model's interval-average terminal voltage (for L1, U = OCV and R the series resistance; for L2
the RC branches enter exactly); the model's high-voltage root returns exactly I, and the
simulated terminal voltage is compared with the measured one. The packaged models are
discharge-only: for regenerative samples the same equations are applied directly (I < 0, a
coulomb-counted SOC increase and, for L2, the branch voltages advanced with the negative
current). Metrics on discharge and rest samples only are reported as well.

Metrics: the error is model minus measurement, e = V_model − V_measured; RMSE = sqrt(mean(e²))
over the scored samples, MAE = mean(|e|), bias = mean(e). The transient metric uses the
definition that gz_ecm_battery_plugin reports (load transients: top decile of |dI/dt|, mean
removed): the RMSE of e minus its mean over the 10 % of samples with the largest |dI/dt| (ties
in time order), for the drive cycles only.

## Results: L1 (primary calibration)

| Profile | Duration (h) | RMSE (mV) | MAE (mV) | Max \|e\| (mV) | Mean error (mV) | Energy error (%) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| US06 | 1.34 | 87.9 | 74.7 | 636.9 | +74.2 | +3.34 |
| UDDS | 6.24 | 29.7 | 20.1 | 602.9 | +17.7 | +1.55 |
| LA92 | 3.92 | 41.5 | 30.7 | 582.8 | +29.1 | +2.28 |
| HWFET | 2.11 | 85.8 | 64.3 | 699.8 | +64.0 | +2.29 |
| Mixed cycle 1 | 3.05 | 62.5 | 42.9 | 682.9 | +42.0 | +2.73 |
| Mixed cycle 2 | 3.10 | 61.5 | 41.3 | 637.5 | +39.4 | +2.57 |
| 1C discharge (a) | 1.05 | 127.0 | 112.8 | 450.1 | +112.2 | +2.52 |
| 1C discharge (b) | 1.03 | 148.5 | 123.4 | 666.4 | +123.4 | +3.61 |

## Results: L2 (`thevenin_1rc`)

| Profile | RMSE (mV) | MAE (mV) | Max \|e\| (mV) | Mean error (mV) | Energy error (%) | Transient RMSE (mV), L1 → L2 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| US06 | 37.6 | 26.1 | 543.8 | +15.7 | −0.28 | 70.8 → 68.0 |
| UDDS | 16.7 | 7.7 | 570.3 | +4.6 | +0.25 | 28.4 → 22.1 |
| LA92 | 19.5 | 12.2 | 471.9 | +9.1 | +0.01 | 40.4 → 32.8 |
| HWFET | 56.5 | 25.6 | 647.1 | +25.2 | +0.85 | 58.4 → 52.1 |
| Mixed cycle 1 | 36.6 | 18.2 | 629.6 | +15.2 | +0.35 | 58.1 → 47.6 |
| Mixed cycle 2 | 38.2 | 18.0 | 563.6 | +12.8 | +0.20 | 58.7 → 50.6 |
| 1C discharge (a) | 61.5 | 32.5 | 362.5 | +32.0 | +0.07 | |
| 1C discharge (b) | 91.8 | 45.3 | 578.8 | +42.8 | +1.14 | |

On the six drive cycles the RC branch lowers the RMSE from 29.7–87.9 mV (L1) to 16.7–56.5 mV,
the mean error from +17.7…+74.2 mV to +4.6…+25.2 mV and the energy error from +1.6…+3.3 % to
−0.3…+0.9 %. The second branch (`thevenin_2rc`) lowers the drive-cycle RMSE further, to
15.9–54.0 mV. The largest errors are unchanged in kind: they occur at the end-of-discharge
knee, where the OCV table has few points and the cell's diffusion limitation is not modelled.

All samples are scored except, in 1C discharge (a), the last 5 of 379, where the model has
reached its cut-off before the cell (the cell delivered 2.806 Ah, the calibrated capacity is
2.7728 Ah). The error is model minus measurement; the energy error compares ∫V·I dt under the
same current over the scored samples. `results/summary_table.csv` adds the sensitivity variants, the window with reference
SOC ≥ 10 %, the L2 metrics and, for the drive cycles, the values that gz_ecm_battery_plugin
reports for its 1-RC model and its linear baseline on the same files (read from
`validation_data/results/validation_dynamic_profiles.csv` of its Zenodo archive; not
reproduced here). Those values come from that project's own protocol (its initial state,
capacity and OCV source), so they place the HoloEnergy numbers in context rather than rank the
two tools: gz_ecm_battery_plugin reports whole-profile RMSE of 29.5–82.2 mV for its 1-RC model
and 27.8–72.6 mV for its linear baseline, and transient RMSE of 25.2–59.6 mV.
`figures/voltage_validation_Mixed1.*` shows mixed cycle 1 for L1 and L2, chosen as the drive
cycle whose L1 RMSE is closest to the median of the six.

Limits of this validation: one cell, one temperature and one test campaign; the cell warmed
to 26–29.5 °C while the models are isothermal; without an RC branch L1 reads high under
sustained current (the 10 s resistance lowers its RMSE by 19–30 %, but it is reported as a
sensitivity, not chosen after the fact); the largest errors (0.45–0.70 V) occur at the
end-of-discharge knee and fall to 0.15–0.28 V on UDDS, LA92 and HWFET when reference SOC < 10 %
is excluded. The L2 branches were identified on 10 s pulses at one temperature, so their
transfer to other temperatures, pulse lengths or cells is not established. The study validates
the cell-level battery models only, not a vehicle's energy.

## Cold cells: 0 and 10 °C

Seawater is usually colder than 25 °C, so the same record's tests at 0 and 10 °C (HPPC and the
same six drive cycles, 14 files listed in `MANIFEST.json`) were added with a protocol fixed
before any run (`temperature_study.py`):

* `transfer`: the 25 °C calibrations unchanged, evaluated at 25 °C: a pack characterised at
  room temperature used in cold water without temperature data;
* `own`: L1 and L2 calibrated on the HPPC test at the test temperature (same procedure as at
  25 °C), isothermal at that temperature;
* `tables`: one L1 pack with HoloEnergy's temperature tables built only from the 0 and 25 °C
  calibrations (OCV per temperature on the reference-SOC axis, a resistance factor and the
  accessible-capacity factor Q_T/Q_25), evaluated at the chamber temperature or at the measured
  cell temperature of each sample. At 10 °C this tests interpolation between calibration
  temperatures.
* `tables_l2_chamber`, added on 2026-12-11 after the results above were known: the same tables
  built from the two L2 calibrations, with the RC branch's resistance and time constant
  interpolated linearly to the chamber temperature. HoloEnergy's RC branches do not depend on
  temperature, so this is the recipe for a pack used at one known water temperature.

HPPC calibrations: Q = 2.4757 Ah at 0 °C and 2.6218 Ah at 10 °C (2.7728 Ah at 25 °C); median
step resistance 47.88 and 34.61 mΩ (25.48 mΩ); L2 branch R1 = 45.70 and 34.12 mΩ with
τ1 = 38.9 and 36.9 s (22.21 mΩ, 26.7 s). Drive-cycle RMSE over the six profiles
(`results/temperature/summary_table.csv`):

| Variant | 0 °C | 10 °C |
| --- | ---: | ---: |
| L1, 25 °C calibration | 130–334 mV | 66–148 mV |
| L2, 25 °C calibration | 107–310 mV | 46–111 mV |
| L1, calibrated at the test temperature | 92–204 mV | 50–125 mV |
| L2, calibrated at the test temperature | 50–159 mV | 22–78 mV |
| L1 with 0/25 °C tables, chamber temperature | 92–207 mV | 46–119 mV |
| L1 with 0/25 °C tables, measured cell temperature | 94–225 mV | 48–125 mV |
| L2 with 0/25 °C tables and interpolated branch, chamber temperature | 50–163 mV | 30–72 mV |

Findings, all with the model reading high (positive mean error) in the cold:

* parameters identified at 25 °C do not transfer: for L1 the RMSE of each cycle grows by a
  factor of 1.3–2.2 at 10 °C and 2.5–5.4 at 0 °C against the same cycle at 25 °C;
* L2 identified at the operating temperature recovers most of the accuracy at 10 °C (22–78 mV,
  energy error −1.7…+1.2 %) and roughly halves the transferred error at 0 °C (50–159 mV,
  −2.3…+1.9 %);
* the L1 tables interpolated between 0 and 25 °C predict the 10 °C cycles at least as well as an
  L1 calibration made at 10 °C (46–119 mV against 50–125 mV);
* the L2 tables, with the branch interpolated between 0 and 25 °C, predict the 10 °C cycles
  with 30–72 mV, close to the L2 calibration made at 10 °C (22–78 mV; energy error −3.4…+0.7 %
  against −1.7…+1.2 %). The interpolation is worse on US06 and the two mixed cycles (by
  7–20 mV) and within 7 mV of the 10 °C calibration on the other three. At 0 °C the
  interpolation weight is zero and the variant reproduces the 0 °C calibration within 5 mV
  (the OCV is resampled on the reference-SOC axis);
* driving the tables with the measured cell temperature (which rises by up to 18 °C at 0 °C
  and 13 °C at 10 °C) does not improve on the chamber temperature: lumping the cell's warming
  into one temperature does not capture its effect on these profiles;
* at 0 °C the models reach the cutoff before the cell on the two mixed cycles (88.6–91.9 % of
  the samples are scored): the cell, warmed by the load, delivered more charge than its cold
  HPPC capacity.

The RC branch parameters are not temperature-dependent in HoloEnergy, so an L2 pack has one
set of branches; only its OCV, series resistance and accessible capacity can follow tables.
For a mission at one water temperature, branches interpolated from two calibrations bracketing
it gave the accuracy above; a pack whose temperature changes during the mission keeps the
branches of one temperature.

## Reproduce

```bash
uv sync --extra dev
uv run python experiments/battery_validation/fetch_data.py data/external/battery_validation --with-gz
uv run --with scipy python experiments/battery_validation/convert_mat.py data/external/battery_validation/panasonic_18650pf/25degC data/external/battery_validation/derived
uv run python experiments/battery_validation/calibrate.py data/external/battery_validation/derived experiments/battery_validation/results
uv run python experiments/battery_validation/validate.py data/external/battery_validation/derived experiments/battery_validation/results
uv run --with matplotlib python experiments/battery_validation/make_figure.py experiments/battery_validation/results experiments/battery_validation/figures
# cold cells (0 and 10 degC), after converting their folders like the 25 degC one
uv run --with scipy python experiments/battery_validation/convert_mat.py data/external/battery_validation/panasonic_18650pf/0degC data/external/battery_validation/derived
uv run --with scipy python experiments/battery_validation/convert_mat.py data/external/battery_validation/panasonic_18650pf/10degC data/external/battery_validation/derived
uv run python experiments/battery_validation/temperature_study.py data/external/battery_validation/derived experiments/battery_validation/results
```

`summary_table.py <results_dir> <gz validation_dynamic_profiles.csv>` rebuilds the summary
table from the metrics and the reported gz_ecm_battery_plugin values (extract the CSV from the
downloaded Zenodo archive first; no code of that archive is executed). `validate.py` also
writes per-sample time series to `results/timeseries/` (not committed; included in the
release archive).
