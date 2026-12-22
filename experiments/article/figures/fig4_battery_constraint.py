"""Figure 4: the battery limit changes what the vehicle can do (station keeping, 0.5 m/s current).

Same 90 s station-keeping run with the BlueROV2 Heavy (L8-HV) from a full and from an almost
empty battery. The panels follow the causal chain: terminal voltage reaches the 12 V minimum,
the power manager scales the thrust down, propulsion power falls and the vehicle drifts.
Data: the 0.1 s traces of EXP3-L8-HV-headon0.5 (SOC 100 %) and EXP8-lowsoc-headon0.5 (SOC 3 %)
in experiments/results/final/native. The plotted values are also written as CSV.

    uv run --with matplotlib python experiments/article/figures/fig4_battery_constraint.py [--out DIR]
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math

import matplotlib.pyplot as plt
import numpy as np
from style import BLUE, CORAL, INK, INK_2, MUTED, ROOT, num, save, setup

RUNS = {
    "full": ("EXP3", "EXP3-L8-HV-headon0.5", "initial SOC 100%", BLUE),
    "low": ("EXP8", "EXP8-lowsoc-headon0.5", "initial SOC 3%", CORAL),
}
CUTOFF_V = 12.0
STEADY_S = 30.0


def trace(group, label):
    path = ROOT / f"experiments/results/final/native/{group}/{label}.trace10.jsonl.gz"
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh]
    return {
        "t": np.array([r["time_s"] for r in rows]),
        "voltage": np.array([r["voltage_V"] for r in rows]),
        "factor": np.array([r["derating_factor"] for r in rows]) * 100,
        "power": np.array([r["power_propulsion_W"] for r in rows]),
        "offset": np.array([math.dist(r["position_m"], r["position_ref_m"]) for r in rows]),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    setup()
    data = {k: trace(g, lab) for k, (g, lab, _, _) in RUNS.items()}
    low = data["low"]
    t_cut = float(low["t"][np.argmax(low["voltage"] <= CUTOFF_V + 1e-6)])
    end = float(low["t"][-1])
    steady = {k: float(np.mean(d["power"][d["t"] > end - STEADY_S])) for k, d in data.items()}

    fig, axes = plt.subplots(
        4,
        1,
        figsize=(4.7, 4.9),
        sharex=True,
        gridspec_kw={"height_ratios": [1, 1, 1.1, 1.1], "hspace": 0.42},
    )
    panels = [
        ("voltage", "Terminal voltage (V)", (11.4, 18.2), (12, 14, 16, 18)),
        ("factor", "Available thrust relative to demand (%)", (0, 125), (0, 50, 100)),
        ("power", "Propulsion power (W)", (0, 520), (0, 200, 400)),
        ("offset", "Offset from the reference position (m)", (0, 3.6), (0, 1, 2, 3)),
    ]
    for ax, (key, title, ylim, ticks) in zip(axes, panels, strict=True):
        ax.axvspan(t_cut, end, color=CORAL, alpha=0.07, lw=0)
        ax.axvline(t_cut, color=CORAL, lw=0.8, ls=(0, (3, 2)))
        for k, (_, _, _, colour) in RUNS.items():
            ax.plot(data[k]["t"], data[k][key], color=colour, lw=1.3)
        ax.set_ylim(*ylim)
        ax.set_yticks(ticks)
        ax.text(
            0.0,
            1.0,
            title,
            transform=ax.transAxes,
            ha="left",
            va="bottom",
            fontsize=7.6,
            fontweight="semibold",
            color=INK,
        )
    # Voltage: the cut-off and the direct series labels.
    ax = axes[0]
    ax.axhline(CUTOFF_V, color=INK, lw=0.7, ls=(0, (1, 1.5)))
    ax.text(15, CUTOFF_V + 0.25, "12 V minimum voltage", color=INK_2, fontsize=7, va="bottom")
    ax.text(
        end - 1,
        data["full"]["voltage"][-1] + 0.35,
        RUNS["full"][2],
        color=BLUE,
        fontsize=7.5,
        fontweight="medium",
        ha="right",
        va="bottom",
    )
    ax.text(
        end - 1,
        CUTOFF_V + 0.25,
        RUNS["low"][2],
        color=CORAL,
        fontsize=7.5,
        fontweight="medium",
        ha="right",
        va="bottom",
    )
    ax.text(
        t_cut + 1.2,
        14.4,
        f"12 V at {num(t_cut)} s: thrust is scaled down",
        color=CORAL,
        fontsize=7,
        va="center",
    )
    # Thrust factor: minimum reached.
    ax = axes[1]
    k_min = float(np.min(low["factor"]))
    ax.annotate(
        f"minimum {num(k_min)}%",
        xy=(end, k_min),
        xytext=(end - 3, k_min + 30),
        ha="right",
        fontsize=7,
        color=CORAL,
        arrowprops={"arrowstyle": "-", "color": CORAL, "lw": 0.6},
    )
    # Power: mean of the last 30 s for both runs.
    ax = axes[2]
    for k, dy in (("full", 34), ("low", -40)):
        colour = RUNS[k][3]
        ax.plot(
            [end - STEADY_S, end],
            [steady[k]] * 2,
            color=colour,
            lw=2.4,
            alpha=0.35,
            solid_capstyle="butt",
        )
        ax.text(
            end - STEADY_S - 1,
            steady[k] + dy,
            f"{num(steady[k])} W",
            color=colour,
            fontsize=7.5,
            fontweight="medium",
            ha="right",
            va="center",
        )
    ax.text(
        end - STEADY_S / 2,
        505,
        "mean over the last 30 s",
        color=MUTED,
        fontsize=6.8,
        ha="center",
        va="top",
    )
    # Offset: final value.
    ax = axes[3]
    off = float(low["offset"][-1])
    ax.text(
        end - 1.5,
        off,
        f"{num(off, 2)} m",
        color=CORAL,
        fontsize=7.5,
        fontweight="medium",
        ha="right",
        va="center",
    )
    axes[-1].set_xlabel("Time (s)")
    axes[-1].set_xlim(0, end)
    axes[-1].set_xticks(range(0, 91, 15))
    paths = save(fig, "fig4_battery_constraint", args.out)

    out = paths[0].parent
    with (out / "fig4_battery_constraint.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["quantity", "value", "unit", "source"])
        w.writerow(["time_12V_reached_soc3", f"{t_cut:.2f}", "s", RUNS["low"][1]])
        w.writerow(["min_thrust_factor_soc3", f"{k_min:.2f}", "%", RUNS["low"][1]])
        for k in RUNS:
            w.writerow([f"steady_propulsion_last30s_{k}", f"{steady[k]:.2f}", "W", RUNS[k][1]])
        w.writerow(["final_offset_soc3", f"{off:.3f}", "m", RUNS["low"][1]])
        w.writerow(
            ["final_offset_soc100", f"{data['full']['offset'][-1]:.4f}", "m", RUNS["full"][1]]
        )
    print("wrote", ", ".join(p.name for p in paths), "and fig4_battery_constraint.csv in", out)


if __name__ == "__main__":
    main()
