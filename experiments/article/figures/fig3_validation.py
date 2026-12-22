"""Figure 3: battery and propulsion models against public measurements.

(a) Cell voltage, measured and computed by L1 (internal resistance) and L2 (one RC branch), over
    a ten-minute excerpt of the drive cycle whose L1 RMSE is closest to the median of the six
    drive cycles (the selection rule of experiments/battery_validation/make_figure.py). The
    excerpt is the ten-minute window whose L2 RMSE is closest to the RMSE of the whole cycle, so
    that it shows a typical, not a best or worst, stretch.
(b) Voltage RMSE of L1 and L2 for every validation profile (six drive cycles, two 1C discharges)
    at 25 °C, with the reduction obtained by L2.
(c) Propulsion energy of a real BlueROV2 Heavy measured and estimated, per trial (thrusters
    7–8 on RC channels 7–8, the primary mapping of experiments/vehicle_validation).
Data: experiments/battery_validation/results (metrics_*.json, timeseries/) and
experiments/vehicle_validation/results/summary.csv. The plotted values are written as CSV.

    uv run --with matplotlib python experiments/article/figures/fig3_validation.py [--out DIR]
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json

import matplotlib.pyplot as plt
import numpy as np
from style import (
    BLUE,
    CORAL,
    GRID,
    INK,
    INK_2,
    MUTED,
    ROOT,
    TEXTWIDTH_IN,
    dot_key,
    num,
    num_axis,
    panel_label,
    save,
    setup,
)

BAT = ROOT / "experiments/battery_validation/results"
VEH = ROOT / "experiments/vehicle_validation/results/summary.csv"
L2 = "thevenin_1rc"
WINDOW_S = 600.0
NAMES = {"CC1C_a": "1C (a)", "CC1C_b": "1C (b)"}


def series(key, variant):
    with gzip.open(BAT / "timeseries" / f"{key}_{variant}.csv.gz", "rt") as fh:
        rows = list(csv.reader(fh))
    data = np.array(rows[1:], float)
    return {h: data[:, j] for j, h in enumerate(rows[0])}


def battery():
    m1 = json.loads((BAT / "metrics_primary.json").read_text())["profiles"]
    m2 = json.loads((BAT / f"metrics_{L2}.json").read_text())["profiles"]
    drive = {k: p["all"]["rmse_mV"] for k, p in m1.items() if p["kind"] == "drive cycle"}
    med = float(np.median(list(drive.values())))
    shown = min(drive, key=lambda k: (abs(drive[k] - med), k))
    rmse = [
        (NAMES.get(k, k), m1[k]["all"]["rmse_mV"], m2[k]["all"]["rmse_mV"], m1[k]["kind"])
        for k in m1
    ]
    return shown, rmse


def window(shown):
    a, b = series(shown, "primary"), series(shown, L2)
    if not np.array_equal(a["time_s"], b["time_s"]):
        raise SystemExit("L1 and L2 time series differ in time base")
    t, v, v2 = a["time_s"], a["voltage_measured_V"], b["voltage_model_V"]
    overall = float(np.sqrt(np.mean((v2 - v) ** 2)))
    step = int(np.searchsorted(t, t[0] + WINDOW_S))
    stride = max(1, step // 20)
    starts = range(0, len(t) - step, stride)
    local = [float(np.sqrt(np.mean((v2[i : i + step] - v[i : i + step]) ** 2))) for i in starts]
    i0 = list(starts)[int(np.argmin([abs(r - overall) for r in local]))]
    sel = slice(i0, i0 + step)
    return t[sel], v[sel], a["voltage_model_V"][sel], v2[sel]


def vehicle():
    with VEH.open(encoding="utf-8") as fh:
        rows = [r for r in csv.DictReader(fh) if r["mapping"] == "ch7_8"]
    return [
        {
            "run": r["run"],
            "compared_s": float(r["compared_s"]),
            "measured_Wh": float(r["propulsion_energy_measured_Wh"]),
            "estimated_Wh": float(r["propulsion_energy_predicted_Wh"]),
        }
        for r in rows
    ]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    setup()
    shown, rmse = battery()
    t, v_meas, v1, v2 = window(shown)
    trials = vehicle()

    fig = plt.figure(figsize=(TEXTWIDTH_IN, 4.6))
    gs = fig.add_gridspec(
        2, 2, height_ratios=[1.0, 1.05], width_ratios=[1.12, 1], hspace=0.62, wspace=0.34
    )
    # (a) voltage excerpt
    ax = fig.add_subplot(gs[0, :])
    tm = (t - t[0]) / 60
    ax.plot(tm, v_meas, color=INK, lw=1.5, label="measured")
    ax.plot(tm, v1, color=CORAL, lw=1.0, label="L1, internal resistance")
    ax.plot(tm, v2, color=BLUE, lw=1.0, label="L2, one RC branch")
    ax.set_xlim(0, WINDOW_S / 60)
    ax.set_xlabel(f"Time (min), 10 min excerpt of drive cycle {shown}")
    ax.set_ylabel("Cell voltage (V)")
    num_axis(ax, "y", 2)
    ax.legend(
        ncols=3,
        loc="lower left",
        bbox_to_anchor=(0, 1.0),
        borderaxespad=0.2,
        columnspacing=1.6,
        handlelength=1.8,
    )
    panel_label(ax, "a", x=-0.065)
    # (b) RMSE dumbbell
    ax = fig.add_subplot(gs[1, 0])
    ax.grid(axis="y", visible=False)
    ax.grid(axis="x", color=GRID, lw=0.6)
    for y, (_name, r1, r2, _) in enumerate(rmse):
        ax.plot([r2, r1], [y, y], color="#cfd8e3", lw=2.2, solid_capstyle="round", zorder=1)
        ax.plot([r1], [y], "o", ms=5.2, color=CORAL, mec="white", mew=0.8, zorder=2)
        ax.plot([r2], [y], "o", ms=5.2, color=BLUE, mec="white", mew=0.8, zorder=3)
        ax.text(r1 + 6, y, f"−{num(100 * (1 - r2 / r1))}%", va="center", fontsize=7, color=INK_2)
    ax.set_yticks(range(len(rmse)), [r[0] for r in rmse])
    ax.tick_params(axis="y", length=0, labelcolor=INK)
    ax.invert_yaxis()
    ax.set_xlim(0, 185)
    ax.set_xlabel("Voltage RMSE (mV)")
    ax.spines["left"].set_visible(False)
    dot_key(ax, [(CORAL, "L1"), (BLUE, "L2")], x=0.0, y=1.03, gap=0.16)
    panel_label(ax, "b", x=-0.2)
    # (c) propulsion energy per trial
    ax = fig.add_subplot(gs[1, 1])
    x = np.arange(len(trials))
    w = 0.36
    meas = [r["measured_Wh"] for r in trials]
    est = [r["estimated_Wh"] for r in trials]
    ax.bar(x - w / 2 - 0.01, meas, w, color="#9aa8ba", label="measured", lw=0)
    ax.bar(x + w / 2 + 0.01, est, w, color=BLUE, label="estimated", lw=0)
    for i, (a, b) in enumerate(zip(meas, est, strict=True)):
        ax.text(
            i, max(a, b) + 0.25, f"{num(b / a, 2)}", ha="center", va="bottom", fontsize=7, color=INK
        )
    total = sum(est) / sum(meas)
    ax.set_xticks(x, [str(i + 1) for i in x])
    ax.set_xlabel("Trial (1–4 irregular waves, 5 regular waves)")
    ax.set_ylabel("Propulsion energy (Wh)")
    ax.set_ylim(0, 10.8)
    ax.legend(
        ncols=2,
        loc="lower left",
        bbox_to_anchor=(0, 1.0),
        borderaxespad=0.2,
        handlelength=1.1,
        columnspacing=1.2,
    )
    ax.text(
        0.02,
        0.97,
        f"overall ratio {num(total, 2)}\n({num(sum(r['compared_s'] for r in trials))} s compared)",
        transform=ax.transAxes,
        ha="left",
        va="top",
        fontsize=7,
        color=INK_2,
        linespacing=1.3,
    )
    num_axis(ax, "y")
    panel_label(ax, "c", x=-0.16)
    paths = save(fig, "fig3_validation", args.out)

    out = paths[0].parent
    with (out / "fig3_validation.csv").open("w", newline="", encoding="utf-8") as fh:
        w_ = csv.writer(fh)
        w_.writerow(["panel", "item", "L1_or_measured", "L2_or_estimated", "unit"])
        w_.writerow(["a", f"window {shown} start_s", f"{t[0]:.1f}", f"{t[-1]:.1f}", "s"])
        for name, r1, r2, kind in rmse:
            w_.writerow(["b", f"{name} ({kind})", f"{r1:.2f}", f"{r2:.2f}", "mV"])
        for r in trials:
            w_.writerow(
                ["c", r["run"], f"{r['measured_Wh']:.4f}", f"{r['estimated_Wh']:.4f}", "Wh"]
            )
        w_.writerow(["c", "total ratio", f"{sum(meas):.4f}", f"{sum(est):.4f}", "Wh"])
    print(f"window {t[0]:.0f}-{t[-1]:.0f} s of {shown}; overall propulsion ratio {total:.4f}")
    print("wrote", ", ".join(p.name for p in paths), "and fig3_validation.csv in", out)
    _ = MUTED


if __name__ == "__main__":
    main()
