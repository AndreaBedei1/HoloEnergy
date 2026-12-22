"""Measured vs HoloEnergy L1 and L2 terminal voltage, with error panel (single column).

Reads only the CSV time series written by validate.py. Usage (any Python with
numpy + matplotlib, isolated mode):

    python -I make_figure.py <results_dir> <figures_dir> [profile_key]

Default profile: the drive cycle whose primary-variant RMSE is closest to the
median RMSE of the six drive cycles (selection rule fixed before plotting).
"""

import csv
import gzip
import json
import pathlib
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

MEASURED = "#000000"
L1_COLOR = "#2a78d6"
L2_COLOR = "#d95f02"
L2_VARIANT = "thevenin_1rc"


def pick_profile(results):
    m = json.loads((results / "metrics_primary.json").read_text())["profiles"]
    drive = {k: p["all"]["rmse_mV"] for k, p in m.items() if p["kind"] == "drive cycle"}
    med = float(np.median(list(drive.values())))
    key = min(drive, key=lambda k: (abs(drive[k] - med), k))
    return key, m[key]


def load_ts(path):
    with gzip.open(path, "rt") as fh:
        rows = list(csv.reader(fh))
    head, data = rows[0], np.array(rows[1:], float)
    return {h: data[:, j] for j, h in enumerate(head)}


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    results, figures = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    figures.mkdir(parents=True, exist_ok=True)
    if len(sys.argv) > 3:
        key = sys.argv[3]
        prof = json.loads((results / "metrics_primary.json").read_text())["profiles"][key]
    else:
        key, prof = pick_profile(results)
    ts = load_ts(results / "timeseries" / f"{key}_primary.csv.gz")
    ts2 = load_ts(results / "timeseries" / f"{key}_{L2_VARIANT}.csv.gz")
    if not np.array_equal(ts["time_s"], ts2["time_s"]):
        sys.exit("L1 and L2 time series differ in time base")
    prof2 = json.loads((results / f"metrics_{L2_VARIANT}.json").read_text())["profiles"][key]
    # Both series must come from the same validation run as their metrics files.
    for series, p in ((ts, prof), (ts2, prof2)):
        e = series["voltage_model_V"] - series["voltage_measured_V"]
        if abs(float(np.sqrt(np.mean(e**2))) * 1e3 - p["all"]["rmse_mV"]) > 0.5:
            sys.exit("time series and metrics disagree: rerun validate.py for all variants")
    t_h = ts["time_s"] / 3600
    err_mV = (ts["voltage_model_V"] - ts["voltage_measured_V"]) * 1e3
    err2_mV = (ts2["voltage_model_V"] - ts["voltage_measured_V"]) * 1e3

    plt.rcParams.update(
        {
            "font.size": 8,
            "axes.labelsize": 8,
            "xtick.labelsize": 7,
            "ytick.labelsize": 7,
            "legend.fontsize": 7,
            "axes.linewidth": 0.6,
            "xtick.major.width": 0.6,
            "ytick.major.width": 0.6,
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
        }
    )
    fig, (ax1, ax2) = plt.subplots(
        2, 1, figsize=(3.5, 3.1), sharex=True, gridspec_kw={"height_ratios": [2.2, 1]}
    )
    ax1.plot(t_h, ts["voltage_measured_V"], color=MEASURED, lw=0.5, label="Measured")
    ax1.plot(t_h, ts["voltage_model_V"], color=L1_COLOR, lw=0.5, alpha=0.85, label="L1 (Rint)")
    ax1.plot(
        t_h, ts2["voltage_model_V"], color=L2_COLOR, lw=0.5, alpha=0.85, label="L2 (Thevenin, 1 RC)"
    )
    ax1.set_ylabel("Cell voltage (V)")
    ax1.legend(loc="lower left", frameon=False, handlelength=1.5)
    ax2.plot(t_h, err_mV, color=L1_COLOR, lw=0.4)
    ax2.plot(t_h, err2_mV, color=L2_COLOR, lw=0.4)
    ax2.axhline(0, color="black", lw=0.5)
    ax2.set_ylabel("Error (mV)")
    ax2.set_xlabel("Time (h)")
    a, b = prof["all"], prof2["all"]
    ax2.text(
        0.01,
        0.95,
        f"RMSE L1 {a['rmse_mV']:.0f} mV, L2 {b['rmse_mV']:.0f} mV",
        transform=ax2.transAxes,
        va="top",
        ha="left",
        fontsize=6.5,
    )
    for ax in (ax1, ax2):
        ax.grid(True, lw=0.3, color="#d9d9d9")
        ax.spines[["top", "right"]].set_visible(False)
    ax2.set_xlim(t_h[0], t_h[-1])
    fig.align_ylabels((ax1, ax2))
    fig.tight_layout(pad=0.6, h_pad=0.4)
    stem = figures / f"voltage_validation_{key}"
    fig.savefig(f"{stem}.pdf")
    fig.savefig(f"{stem}.png", dpi=300)
    print(f"profile {key}: wrote {stem}.pdf/.png")


if __name__ == "__main__":
    main()
