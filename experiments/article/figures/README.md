# Figures of the article

The scripts generate plots from the archived experimental data and capture the application workspace.

| Script | Figure | Data |
| --- | --- | --- |
| `make_fig_app.py` | 2, configuration in the web application; 6, results of the dam-inspection mission | `experiments/article/app_figures` and the release asset `holoenergy_app_figures.zip` |
| `fig3_validation.py` | 3, battery and propulsion models against public measurements | `experiments/battery_validation/results`, `experiments/vehicle_validation/results/summary.csv` |
| `fig4_battery_constraint.py` | 4, station keeping from a full and an almost empty battery | 0.1 s traces of `EXP3-L8-HV-headon0.5` and `EXP8-lowsoc-headon0.5` |
| `fig5_layouts.py` | 5, seven thruster layouts under three current directions (21 runs) | `experiments/results/final/final_runs.json`; geometry from `experiments/run_native_campaign.py` |

Figure 1 (architecture) is a drawing and has no generator.

`style.py` holds the shared palette (checked for colour-vision deficiency), the typeface (Inter,
in `fonts/`) and the export: vector PDF with embedded fonts, SVG with text kept as text, and
600 dpi PNG, drawn at printed size. Every script also writes the plotted values as CSV.
All text inside the figures is in English with a decimal point.

Figures 3-5 are written to `docs/article/figures` (or `--out DIR`):

    uv run --with matplotlib python experiments/article/figures/fig3_validation.py
    uv run --with matplotlib python experiments/article/figures/fig4_battery_constraint.py
    uv run --with matplotlib python experiments/article/figures/fig5_layouts.py

Rerunning a script gives the same PDF, SVG and CSV bytes (fixed metadata).

Figures 2 and 6 are screenshots of the application. The project and the native run they show
(Dam inspection scenario, BlueROV2 Heavy, Dam world, 100 Hz; 6.63 Wh, as the three reference
repetitions under `scenarios/dam-inspection` in `experiments/article/run_numbers.json`) are in
[`../app_figures`](../app_figures) (project, run summary, job and report) and, with the per-tick
energy records, in the release asset `holoenergy_app_figures.zip`. Unpack the asset into an empty
folder, serve it and capture both figures:

    holoenergy-dashboard --workspace <folder> --port <port>
    uv run --no-project --with playwright==1.65.2 --with pillow python experiments/article/figures/make_fig_app.py "http://127.0.0.1:<port>/#/p/p-2d0f049480e8/" 20261210-135027-e65256-native-dam-inspection-auto.json <out dir>

This reproduces the published PNG files pixel for pixel. The script hides
only page chrome (table buttons, chart notes, charts not shown in the figure); values, labels and
layout are those of the application.
