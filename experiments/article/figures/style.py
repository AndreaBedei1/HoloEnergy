"""Shared look of the article figures (Section 3): palette, typography, export.

All text inside the figures is in English with a decimal point, whatever the language of the
manuscript, so that one set of files serves every version of the article.

One typeface (Inter, static instances in ./fonts, SIL Open Font License), one ink colour for
text and axes, and three categorical series colours validated for colour-vision deficiency
(the article's dataviz palette check: lightness band, chroma floor, adjacent-pair CVD ΔE and
contrast against white all pass). Every figure is exported as vector PDF (fonts embedded as
TrueType), SVG (text kept as text) and 600 dpi PNG, and drawn at its printed size so that the
type sizes below are the sizes on the page.
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = ROOT / "docs/article/figures"

# Text and structure
INK = "#10294d"  # titles, labels, axes, reference lines
INK_2 = "#3d5170"  # secondary text
MUTED = "#7b8a9e"  # tick labels, notes
GRID = "#e3e8ee"
PANEL = "#f5f7fa"  # light fills (shaded intervals)
# Series (categorical, fixed order: never cycled)
BLUE = "#2763b0"
CORAL = "#e8664a"
TEAL = "#12a3a0"
SERIES = (BLUE, CORAL, TEAL)
# Status-like marks
FAIL = "#b8c2ce"  # cases where the vehicle did not hold position (neutral, not a series)

TEXTWIDTH_IN = 6.3  # elsarticle preprint, 12 pt, A4: \textwidth ≈ 160 mm
COLUMN_IN = 3.1


def setup():
    for path in sorted((HERE / "fonts").glob("Inter-*.ttf")):
        font_manager.fontManager.addfont(str(path))
    plt.rcParams.update(
        {
            "font.family": "Inter",
            "font.size": 8,
            "axes.titlesize": 8.5,
            "axes.titleweight": "semibold",
            "axes.labelsize": 8,
            "axes.labelcolor": INK,
            "axes.edgecolor": INK,
            "axes.linewidth": 0.6,
            "axes.titlecolor": INK,
            "axes.titlelocation": "left",
            "axes.titlepad": 6,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.grid": True,
            "axes.grid.axis": "y",
            "axes.axisbelow": True,
            "grid.color": GRID,
            "grid.linewidth": 0.6,
            "xtick.color": MUTED,
            "ytick.color": MUTED,
            "xtick.labelcolor": INK_2,
            "ytick.labelcolor": INK_2,
            "xtick.labelsize": 7.5,
            "ytick.labelsize": 7.5,
            "xtick.major.size": 2.5,
            "ytick.major.size": 2.5,
            "xtick.major.width": 0.6,
            "ytick.major.width": 0.6,
            "lines.linewidth": 1.4,
            "lines.solid_capstyle": "round",
            "legend.frameon": False,
            "legend.fontsize": 7.5,
            "legend.handlelength": 1.6,
            "figure.dpi": 150,
            "savefig.dpi": 600,
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
            "svg.fonttype": "none",
            "svg.hashsalt": "holoenergy-article",
            "axes.formatter.use_locale": False,
        }
    )


def num(x, decimals=0):
    """A number for labels drawn on the figure: decimal point, typographic minus.

    Figure text is in English (decimal point) so that the same files serve the Italian and the
    English version of the article; captions carry the language of each version.
    """
    return f"{x:.{decimals}f}".replace("-", "−")


def num_axis(ax, which="both", decimals=None):
    """Tick labels with a decimal point and a typographic minus on one or both axes."""
    from matplotlib.ticker import FuncFormatter

    def fmt(v, _pos):
        if decimals is None:
            text = f"{v:g}"
        else:
            text = f"{v:.{decimals}f}"
        return text.replace("-", "−")

    if which in ("x", "both"):
        ax.xaxis.set_major_formatter(FuncFormatter(fmt))
    if which in ("y", "both"):
        ax.yaxis.set_major_formatter(FuncFormatter(fmt))


def dot_key(ax, items, x=0.0, y=1.03, gap=0.16):
    """A compact marker key above an axes: items = [(colour, label)], markers drawn as markers."""
    for i, (colour, label) in enumerate(items):
        xi = x + i * gap
        ax.plot(
            [xi + 0.012],
            [y + 0.022],
            marker="o",
            ms=5,
            color=colour,
            mec="white",
            mew=0.8,
            transform=ax.transAxes,
            clip_on=False,
        )
        ax.text(xi + 0.04, y, label, transform=ax.transAxes, fontsize=7.2, color=INK_2, va="bottom")


def panel_label(ax, letter, x=-0.02, y=1.02):
    ax.text(
        x,
        y,
        f"({letter})",
        transform=ax.transAxes,
        ha="right",
        va="bottom",
        fontsize=8.5,
        fontweight="semibold",
        color=INK,
    )


def save(fig, name, out=None):
    out = Path(out) if out else OUT
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for ext in ("pdf", "svg", "png"):
        path = out / f"{name}.{ext}"
        fig.savefig(path, bbox_inches="tight", pad_inches=0.02, metadata=_meta(ext))
        paths.append(path)
    plt.close(fig)
    return paths


def _meta(ext):
    # Fixed metadata so that rerunning the script gives identical PDF and SVG files.
    if ext == "pdf":
        return {
            "CreationDate": None,
            "ModDate": None,
            "Producer": "matplotlib",
            "Creator": "HoloEnergy",
        }
    if ext == "svg":
        return {"Date": None, "Creator": "HoloEnergy"}
    return {"Software": "HoloEnergy"}
