"""Measured vs predicted BlueROV2 Heavy power and propulsion energy for one docking run.

Run shown: the one whose propulsion-energy ratio (thrusters 7-8 on channels 7-8) is closest to
the median of the runs (selection rule fixed before plotting). The measured series is drawn
shifted back by the run's measurement lag. Predictions are drawn only on the compared intervals
(MPC in control); the shaded spans are joystick control or stale MPC commands, which are not
compared. Needs matplotlib:

    uv run --with matplotlib python -I make_figure.py <csv_dir> <results_dir> <figures_dir>
"""

import json
import pathlib
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import validate_power as vp  # noqa: E402

MEASURED, MODEL, SHADE = "#000000", "#2a78d6", "#ececec"
MAPPING = "ch7_8"


def spans(flag, t, dt):
    """(start, end) of each run of True values, in the units of t."""
    edges = np.flatnonzero(np.diff(np.r_[0, flag.astype(int), 0]))
    return [(t[a], t[b - 1] + dt[b - 1]) for a, b in zip(edges[::2], edges[1::2], strict=True)]


def selected_run(results):
    runs = json.loads((results / "metrics.json").read_text())["mappings"][MAPPING]["runs"]
    ratios = {k: r["propulsion_energy_ratio"] for k, r in runs.items()}
    median = float(np.median(list(ratios.values())))
    run = min(ratios, key=lambda k: (abs(ratios[k] - median), k))
    return run, runs[run]


def main():
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    csv_dir, results, figures = (pathlib.Path(a) for a in sys.argv[1:])
    run, r = selected_run(results)
    prep = vp.prepare(
        vp.thruster_model(),
        vp.load(csv_dir / f"{run}.battery.csv"),
        vp.load(csv_dir / f"{run}.pwm.csv"),
    )
    check = vp.metrics(prep, MAPPING, r["hotel_W"])["energy_measured_Wh"]
    if abs(check - r["energy_measured_Wh"]) > 1e-9:
        sys.exit("series and metrics disagree: rerun validate_power.py")
    fig = plot(prep, r)
    figures.mkdir(parents=True, exist_ok=True)
    stem = figures / "vehicle_power"
    fig.savefig(f"{stem}.pdf")
    fig.savefig(f"{stem}.png", dpi=300)
    print(f"run {run}: wrote {stem}.pdf/.png")


def plot(prep, r):
    grid, view = prep["grid"], prep["views"]["best"]
    mask = vp.compared(prep)
    t, dt = grid["time_s"] / 60, grid["dt"]
    model, p_meas = view["model"][MAPPING], view["p_meas"]
    p_pred = np.where(mask, model + r["hotel_W"], np.nan)
    e_meas = np.cumsum(np.where(mask, (p_meas - r["hotel_W"]) * dt, 0.0)) / 3600
    e_pred = np.cumsum(np.where(mask, model * dt, 0.0)) / 3600

    plt.rcParams.update({"font.size": 8, "axes.labelsize": 8, "xtick.labelsize": 7,
                         "ytick.labelsize": 7, "legend.fontsize": 7, "axes.linewidth": 0.6,
                         "pdf.fonttype": 42, "ps.fonttype": 42})  # fmt: skip
    fig, (ax1, ax2) = plt.subplots(
        2, 1, figsize=(3.5, 3.1), sharex=True, gridspec_kw={"height_ratios": [1.6, 1]}
    )
    for ax in (ax1, ax2):
        for a, b in spans(np.isnan(grid["mpc_age_s"]), t, dt / 60):
            ax.axvspan(a, b, color=SHADE, lw=0)
    label = f"Measured (pack V x I, {view['lag_s']:.1f} s lag removed)"
    ax1.plot(t, p_meas, color=MEASURED, lw=0.5, label=label)
    ax1.plot(t, p_pred, color=MODEL, lw=0.5, alpha=0.85, label="T200 model + hotel (MPC)")
    ax1.set_ylabel("Power (W)")
    ax1.legend(loc="upper left", frameon=False, handlelength=1.5)
    ax2.plot(t, e_meas, color=MEASURED, lw=0.8)
    ax2.plot(t, e_pred, color=MODEL, lw=0.8)
    ax2.set_ylabel("Propulsion (Wh)")
    ax2.set_xlabel("Time (min)")
    ax2.text(0.01, 0.95, f"Predicted / measured {r['propulsion_energy_ratio']:.2f}",
             transform=ax2.transAxes, va="top", ha="left", fontsize=6.5)  # fmt: skip
    for ax in (ax1, ax2):
        ax.grid(True, lw=0.3, color="#d9d9d9")
        ax.spines[["top", "right"]].set_visible(False)
    ax2.set_xlim(t[0], t[-1] + dt[-1] / 60)
    fig.align_ylabels((ax1, ax2))
    fig.tight_layout(pad=0.6, h_pad=0.4)
    return fig


if __name__ == "__main__":
    main()
