"""Figures 2 and 6: the HoloEnergy web application, captured from a running dashboard.

    python make_fig_app.py <project_url> <run_file> [out_dir]   (needs playwright and pillow)

<project_url> is the project's address in the running application, ending in "/" (for example
http://localhost:8798/#/p/<project id>/); <run_file> is the saved run shown in Results.
The project must use the mission as an editable plan ("Edit as my own plan" on the Mission page).

Figure 2 (configuration): the stage bar, (a) the top of the equipment catalogue, (b) the first two
installed devices with their initial states and power, (c) the first mission phase with its device states.
Figure 6 (results of the same mission): the summary tiles, (a) planned route and recorded track,
(b) energy by subsystem, (c) energy by device, (d) power over time.

Only page chrome is hidden (the "Show table" buttons, notes under the charts, the depth, cumulative
energy, state-of-charge and voltage charts, the other phases, the route sketch already shown in Figure 6); values,
labels and layout are those of the application. Pages are rendered with a 900 px (Figure 2) or 760 px (Figure 6) content column at 3x, so that the text stays legible at print width;
only the stage bar is rendered wider and scaled down to that width, because it truncates its labels.
"""

import pathlib
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

SCALE = 3
GAP = 16 * SCALE
CONTENT = 760  # CSS px of the composed Figure 6
CONTENT2 = 900  # CSS px of the composed Figure 2 (forms need less height when wider)
HALF = (CONTENT2 - 16) // 2
ROUTE = 380
WIDE = CONTENT - 16 - ROUTE
LABEL_H = 26 * SCALE
STAGES_W = 1040
WIDTH = CONTENT + 2 * 16  # viewport: page padding around a CONTENT-wide main column
WIDTH2 = CONTENT2 + 2 * 16
BG = (241, 245, 249)

HIDE_COMMON = "main .chart-fig button, main .chart-fig .tbl-toggle"
HIDE_RESULTS = ", ".join(
    [
        "section[aria-labelledby=rt-h] > p",
        "section[aria-labelledby=rt-h] .route-results > .chart-fig",
        "section[aria-labelledby=ts-h] .chart-stack > figure:nth-child(2)",
        "section[aria-labelledby=ts-h] .chart-stack > figure:nth-child(n+3)",
    ]
)
HIDE_PHASES = "#phases .plan-route, #phases li.phase:nth-child(n+2), #phases li.phase .phase-tools, #phases > button"


def hide(page, selector):
    page.evaluate(f"document.querySelectorAll({selector!r}).forEach(e => e.style.display = 'none')")
    page.wait_for_timeout(300)


def shoot(locator, path, max_h=None, width=None, until=None):
    if width:
        locator.evaluate(
            f"e => {{ e.style.width = '{width}px'; e.style.maxWidth = '{width}px'; "
            "e.style.boxSizing = 'border-box'; e.style.flex = 'none'; }"
        )
        locator.page.wait_for_timeout(400)
    box = locator.bounding_box()
    if until:  # crop just below the n-th item of a long list
        sel, n = until
        item = locator.locator(sel).nth(n - 1).bounding_box()
        max_h = item["y"] + item["height"] + 6 - box["y"]
    if max_h:
        box = {**box, "height": min(box["height"], max_h)}
    locator.page.screenshot(path=str(path), clip=box, full_page=True)


def capture(base, run_file, d):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": WIDTH, "height": 1000}, device_scale_factor=SCALE
        )
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base + "equipment")
        page.wait_for_selector("#installed")
        page.wait_for_timeout(800)
        hide(page, "#installed details")
        page.set_viewport_size(
            {"width": STAGES_W, "height": 1000}
        )  # the stage bar truncates when narrow
        page.wait_for_timeout(500)
        shoot(page.locator("nav[aria-label=Stages]"), d / "stages.png")
        page.set_viewport_size({"width": WIDTH2, "height": 1000})
        page.wait_for_timeout(500)
        shoot(
            page.locator("section.catalogue"),
            d / "catalogue.png",
            width=HALF,
            until=("li.cat-item", 1),
        )
        shoot(page.locator("#installed"), d / "installed.png", width=HALF, until=("li.inst", 2))
        page.goto(base + "mission")
        page.wait_for_selector("#phases li.phase")
        page.evaluate("document.querySelector('#phases details.phase-eq').open = true")
        hide(page, HIDE_PHASES)
        shoot(page.locator("#phases"), d / "phases.png")
        page.set_viewport_size({"width": WIDTH, "height": 1000})
        page.goto(base + "results/" + run_file)
        page.wait_for_selector("#res-route svg.route-map")
        page.wait_for_timeout(800)
        hide(page, HIDE_RESULTS)
        hide(page, HIDE_COMMON)
        shoot(page.locator("dl.tiles").first, d / "tiles.png")
        shoot(page.locator("#res-route"), d / "route.png", width=ROUTE)
        page.evaluate(
            "document.querySelector('section[aria-labelledby=bd-h] .breakdowns').style.display = 'block'"
        )
        page.wait_for_timeout(800)
        shoot(
            page.locator("section[aria-labelledby=ts-h] .chart-stack > figure").first,
            d / "time.png",
        )
        bars = page.locator("section[aria-labelledby=bd-h] .breakdowns > figure")
        shoot(bars.nth(0), d / "subsystem.png", width=WIDE)
        shoot(bars.nth(1), d / "device.png", width=WIDE)
        browser.close()
    if errors:
        sys.exit(f"page errors: {errors}")


def font(size):
    for name in ("Inter-SemiBold.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def label(img, text):
    out = Image.new("RGB", (img.width, img.height + LABEL_H), BG)
    ImageDraw.Draw(out).text((2 * SCALE, 2 * SCALE), text, fill=(15, 23, 42), font=font(16 * SCALE))
    out.paste(img, (0, LABEL_H))
    return out


def column(images):
    width = max(i.width for i in images)
    out = Image.new("RGB", (width, sum(i.height for i in images) + GAP * (len(images) - 1)), BG)
    y = 0
    for i in images:
        out.paste(i, (0, y))
        y += i.height + GAP
    return out


def row(*images):
    out = Image.new(
        "RGB",
        (sum(i.width for i in images) + GAP * (len(images) - 1), max(i.height for i in images)),
        BG,
    )
    x = 0
    for i in images:
        out.paste(i, (x, 0))
        x += i.width + GAP
    return out


def crop_w(img, width):
    """Full-width captures are cropped (never scaled) to the figure width."""
    return img.crop((0, 0, min(width, img.width), img.height))


def compose(d, out):
    def o(n):
        return Image.open(d / f"{n}.png").convert("RGB")

    w = CONTENT2 * SCALE
    stages = o("stages")
    stages = stages.resize(
        (w, round(stages.height * w / stages.width)), Image.LANCZOS
    )  # only element scaled
    fig2 = column(
        [
            stages,
            row(label(o("catalogue"), "(a)"), label(o("installed"), "(b)")),
            label(crop_w(o("phases"), w), "(c)"),
        ]
    )
    w = CONTENT * SCALE
    fig6 = column(
        [
            crop_w(o("tiles"), w),
            row(
                label(o("route"), "(a)"),
                column([label(o("subsystem"), "(b)"), label(o("device"), "(c)")]),
            ),
            label(crop_w(o("time"), w), "(d)"),
        ]
    )
    for img, name in ((fig2, "fig2_application.png"), (fig6, "fig6_mission_results.png")):
        pad = Image.new("RGB", (img.width + 2 * GAP, img.height + 2 * GAP), BG)
        pad.paste(img, (GAP, GAP))
        pad.save(out / name, dpi=(300, 300), optimize=True)
        print(out / name, pad.size)


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    out = (
        pathlib.Path(sys.argv[3])
        if len(sys.argv) > 3
        else pathlib.Path(__file__).resolve().parents[1]
    )
    with tempfile.TemporaryDirectory() as tmp:
        capture(sys.argv[1], sys.argv[2], pathlib.Path(tmp))
        compose(pathlib.Path(tmp), out)


if __name__ == "__main__":
    main()
