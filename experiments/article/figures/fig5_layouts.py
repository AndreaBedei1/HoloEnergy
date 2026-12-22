"""Figure 5: propulsion power of seven thruster layouts under three current directions (21 runs).

One row per layout, with its top-view thruster sketch; one column per current direction
(head-on, oblique 45°, lateral; 0.5 m/s). Each cell gives the mean propulsion power over the
last 30 s of the 90 s station-keeping run and its difference from the native BlueROV2 Heavy
(L8-HV) under the same current; the cell colour encodes the power (one hue, light to dark).
Cells where the vehicle did not hold its position (steady window with allocation residual or
saturation, the criterion of experiments/make_final_figures.py) are drawn hatched and grey.
Data: experiments/results/final/final_runs.json (the values are also written as CSV); thruster
geometry: LAYOUTS in experiments/run_native_campaign.py.

    uv run --with matplotlib python experiments/article/figures/fig5_layouts.py [--out DIR]
"""

from __future__ import annotations

import argparse
import csv
import json
import sys

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.patches import FancyArrow, FancyBboxPatch, Rectangle
from style import FAIL, INK, INK_2, MUTED, ROOT, num, save, setup

sys.path.insert(0, str(ROOT / "experiments"))
sys.path.insert(0, str(ROOT))

ROWS = [
    ("L8-HV", "EXP3-L8-HV", "8 thrusters, native"),
    ("L6-STD", "EXP3-L6-STD", "6 thrusters"),
    ("L4-H45", "EXP3-L4-H45", "4 vectored horizontal"),
    ("L4-2H2V", "EXP3-L4-2H2V", "2 horizontal, 2 vertical"),
    ("L8-VEC30", "EXP3-L8-VEC30", "8 vectored on three axes"),
    ("L8-HV 30°", "EXP4-a30", "horizontal at 30°"),
    ("L8-HV 60°", "EXP4-a60", "horizontal at 60°"),
]
GEOMETRY = {
    "L8-HV": "L8-HV",
    "L6-STD": "L6-STD",
    "L4-H45": "L4-H45",
    "L4-2H2V": "L4-2H2V",
    "L8-VEC30": "L8-VEC30",
    "L8-HV 30°": "L8-HV-a30",
    "L8-HV 60°": "L8-HV-a60",
}
COLS = [
    ("headon0.5", "Head-on", 180.0),
    ("oblique0.5", "Oblique 45°", 225.0),
    ("sway0.5", "Lateral", 270.0),
]
RAMP = LinearSegmentedColormap.from_list("blue", ["#eef3fa", "#9fbbe0", "#2763b0", "#173d72"])


def runs():
    data = json.loads(
        (ROOT / "experiments/results/final/final_runs.json").read_text(encoding="utf-8")
    )
    return {r["label"]: r for r in data["runs"]}


def geometry():
    from run_native_campaign import LAYOUTS  # noqa: PLC0415 - heavy import, figure-only

    return {k: LAYOUTS[v][0] for k, v in GEOMETRY.items()}


def sketch(ax, cx, cy, geo, scale):
    """Top view: hull outline, horizontal thrusters as arrows along their thrust axis, vertical
    thrusters as rings (tilted ones as rings with a short tick)."""
    hull = FancyBboxPatch(
        (cx - 0.24 * scale, cy - 0.17 * scale),
        0.48 * scale,
        0.34 * scale,
        boxstyle=f"round,pad=0,rounding_size={0.05 * scale}",
        fc="white",
        ec=INK,
        lw=0.7,
        zorder=2,
    )
    ax.add_patch(hull)
    ax.add_patch(
        FancyArrow(
            cx + 0.24 * scale,
            cy,
            0.06 * scale,
            0,
            width=0.0,
            head_width=0.08 * scale,
            head_length=0.05 * scale,
            color=INK,
            lw=0,
            zorder=2,
        )
    )
    for g in geo:
        x, y = cx + g.position_m[0] * scale, cy + g.position_m[1] * scale
        dx, dy, dz = g.direction
        if abs(dz) > 0.85:  # vertical (possibly tilted)
            ax.plot([x], [y], marker="o", ms=3.6, mfc="white", mec=INK_2, mew=0.8, zorder=3)
            if abs(dz) < 0.99:
                ax.plot(
                    [x, x + dx * 0.07 * scale],
                    [y, y + dy * 0.07 * scale],
                    color=INK_2,
                    lw=0.7,
                    zorder=3,
                )
        else:
            n = np.hypot(dx, dy)
            ux, uy = dx / n, dy / n
            ln = 0.15 * scale
            ax.add_patch(
                FancyArrow(
                    x - ux * ln / 2,
                    y - uy * ln / 2,
                    ux * ln,
                    uy * ln,
                    width=0.012 * scale,
                    head_width=0.055 * scale,
                    head_length=0.04 * scale,
                    length_includes_head=True,
                    color="#2763b0",
                    lw=0,
                    zorder=3,
                )
            )


def current_glyph(ax, cx, cy, heading_deg):
    """Small arrow showing the direction the current flows, for a vehicle facing right (+x)."""
    a = np.radians(heading_deg)
    ux, uy = np.cos(a), np.sin(a)
    ax.add_patch(
        FancyArrow(
            cx - ux * 0.09,
            cy - uy * 0.09,
            ux * 0.18,
            uy * 0.18,
            width=0.008,
            head_width=0.05,
            head_length=0.045,
            length_includes_head=True,
            color=MUTED,
            lw=0,
        )
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    setup()
    r = runs()
    geo = geometry()
    held_power = [
        r[f"{p}-{c}"]["steady_propulsion_W"]
        for _, p, _ in ROWS
        for c, _, _ in COLS
        if f"{p}-{c}" in r and r[f"{p}-{c}"]["steady_window_request_met"]
    ]
    vmin, vmax = 150.0, max(held_power)
    native = {c: r[f"EXP3-L8-HV-{c}"]["steady_propulsion_W"] for c, _, _ in COLS}

    x0, cw, ch = 2.45, 1.25, 0.6  # first cell column, cell width and height (inches = data units)
    width, top = x0 + 3 * cw + 0.02, 0.62
    height = top + (len(ROWS) - 0.5) * ch + 0.05
    fig = plt.figure(figsize=(width, height))
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_axis_off()
    ax.grid(False)
    rows_out = []
    for j, (_, title, heading) in enumerate(COLS):
        xc = x0 + j * cw + cw / 2
        ax.text(
            xc + 0.1,
            0.45,
            title,
            ha="center",
            va="center",
            fontsize=8,
            fontweight="semibold",
            color=INK,
        )
        current_glyph(ax, xc - 0.47, 0.45, heading)
    for i, (name, prefix, desc) in enumerate(ROWS):
        y = -i * ch
        sketch(ax, 0.33, y, geo[name], 1.0)
        ax.text(
            0.78,
            y + 0.09,
            name,
            ha="left",
            va="center",
            fontsize=8,
            fontweight="semibold",
            color=INK,
        )
        ax.text(0.78, y - 0.1, desc, ha="left", va="center", fontsize=6.6, color=INK_2)
        for j, (case, _, _) in enumerate(COLS):
            run = r.get(f"{prefix}-{case}")
            if run is None:
                raise SystemExit(f"missing run {prefix}-{case}")
            x = x0 + j * cw
            held = bool(run["steady_window_request_met"])
            p = float(run["steady_propulsion_W"])
            if held:
                u = (p - vmin) / (vmax - vmin)
                fc = RAMP(float(np.clip(u, 0, 1)))
                light = u < 0.55
                ax.add_patch(
                    Rectangle(
                        (x + 0.03, y - ch / 2 + 0.03),
                        cw - 0.06,
                        ch - 0.06,
                        fc=fc,
                        ec="none",
                        zorder=1,
                    )
                )
                tc = INK if light else "white"
                ax.text(
                    x + cw / 2,
                    y + 0.07,
                    f"{num(p)} W",
                    ha="center",
                    va="center",
                    fontsize=8.5,
                    fontweight="semibold",
                    color=tc,
                )
                diff = 100 * (p / native[case] - 1)
                if name == "L8-HV":
                    label = "reference"
                elif abs(diff) < 0.05:
                    label = "same as L8-HV"
                else:
                    label = f"{'+' if diff >= 0 else '−'}{num(abs(diff))}%"
                ax.text(
                    x + cw / 2,
                    y - 0.12,
                    label,
                    ha="center",
                    va="center",
                    fontsize=6.8,
                    color=INK_2 if light else "#dbe6f5",
                )
            else:
                ax.add_patch(
                    Rectangle(
                        (x + 0.03, y - ch / 2 + 0.03),
                        cw - 0.06,
                        ch - 0.06,
                        fc="#f1f3f6",
                        ec=FAIL,
                        lw=0.6,
                        hatch="////",
                        zorder=1,
                    )
                )
                ax.text(
                    x + cw / 2,
                    y,
                    "position\nnot held",
                    ha="center",
                    va="center",
                    fontsize=6.6,
                    color=INK_2,
                    linespacing=1.15,
                    bbox={"fc": "#f1f3f6", "ec": "none", "pad": 0.8},
                )
            rows_out.append(
                {
                    "layout": name,
                    "current": case,
                    "run": run["label"],
                    "steady_propulsion_W": round(p, 3),
                    "held": held,
                    "vs_native_percent": round(100 * (p / native[case] - 1), 2) + 0.0
                    if held
                    else None,
                    "steady_tracking_error_m": run.get("steady_mean_tracking_error_m"),
                }
            )
    plt.rcParams["hatch.color"] = FAIL
    ax.set_xlim(0, width)
    ax.set_ylim(top - height, top)
    paths = save(fig, "fig5_layouts", args.out)

    out = paths[0].parent
    with (out / "fig5_layouts.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows_out[0]))
        w.writeheader()
        w.writerows(rows_out)
    print("wrote", ", ".join(p.name for p in paths), "and fig5_layouts.csv in", out)


if __name__ == "__main__":
    main()
