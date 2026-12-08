"""
The map as a picture: the coordinator's map snapshot drawn as an SVG.

Proxies are neutral squares (filled when pinned by the user, hollow when placed automatically),
joined by the proxy-to-proxy distances the plan was drawn from. Each tracked device is a
coloured dot inside a circle showing how far off its position may be, with its name, that error
and its room written beside it, so nothing depends on telling colours apart. A device keeps its
colour for as long as Bermuda runs; past the eighth colour, devices are drawn in grey.

x runs to the right and y runs *down* the picture, the same way pixel positions run on a floor
plan image.

Pure string building, no Home Assistant imports.
"""

from __future__ import annotations

import math
from html import escape
from typing import Any

WIDTH = 800.0  # px
MIN_HEIGHT = 420.0
MAX_HEIGHT = 1000.0
MARGIN_METRES = 1.5  # room left around everything drawn
MIN_SPAN_METRES = 6.0  # never zoom in closer than this
ERROR_IN_VIEW = 3.0  # m: an error circle makes room for itself up to this radius
PAD = 28.0  # px kept clear at the picture's edges
FOOTER = 44.0  # px kept for the scale bar and the status line
FLIP_LABEL_AT = 0.72  # labels right of this share of the width are written to the left instead
SERIES = 8  # colours available; later devices are grey

# A validated colour-blind-safe order (light surface, dark surface). Text never wears these.
_STYLE = """
.bg{fill:#ffffff}.grid{stroke:#e7e7e7}.axis{stroke:#c2c2c2}.ink{fill:#191919}.ink2{fill:#666666}
.proxy{fill:#191919;stroke:#ffffff}.proxy-auto{fill:#ffffff;stroke:#191919}.ring{stroke:#ffffff}
.s0{color:#257de0}.s1{color:#f47230}.s2{color:#00b894}.s3{color:#f2a600}
.s4{color:#ee7fac}.s5{color:#008a17}.s6{color:#6a4ce2}.s7{color:#ec4647}.s8{color:#8a8a8a}
text{font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
@media (prefers-color-scheme: dark){
.bg{fill:#191919}.grid{stroke:#303030}.axis{stroke:#474747}.ink{fill:#efefef}.ink2{fill:#9c9c9c}
.proxy{fill:#efefef;stroke:#191919}.proxy-auto{fill:#191919;stroke:#efefef}.ring{stroke:#191919}
.s0{color:#338ced}.s1{color:#e76624}.s2{color:#00a888}.s3{color:#d28e05}
.s4{color:#e24d8b}.s5{color:#0aac23}.s6{color:#9887ef}.s7{color:#eb6263}.s8{color:#8a8a8a}
}
""".strip()


def _grid_step(span: float) -> float:
    """Metres between grid lines: 1 m in a normal home, coarser when the plan is large."""
    for step, limit in ((1.0, 20.0), (2.0, 40.0), (5.0, 100.0)):
        if span <= limit:
            return step
    return 10.0


def _metres(value: float) -> str:
    return f"{value:.1f} m"


def _empty(snapshot: dict[str, Any]) -> str:
    """The picture before there is a plan: say what Bermuda is waiting for."""
    proxies = len(snapshot.get("proxies", ()))
    possible = proxies * (proxies - 1) // 2
    measured = sum(1 for pair in snapshot.get("pairs", ()) if pair.get("metres") is not None)
    if proxies == 0:
        lines = ["No Bluetooth proxies found yet."]
    else:
        lines = [
            f"Measuring the distances between your {proxies} proxies: {measured} of {possible} so far.",
            "They fill in as Bluetooth devices pass close to each proxy.",
            "To place proxies by hand instead, use the bermuda.pin_proxy action.",
        ]
    text = "".join(
        f'<text x="{WIDTH / 2:.0f}" y="{MIN_HEIGHT / 2 + 26 * i:.0f}" text-anchor="middle" font-size="15" '
        f'class="ink2">{escape(line)}</text>'
        for i, line in enumerate(lines)
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH:.0f} {MIN_HEIGHT:.0f}" '
        f'width="{WIDTH:.0f}" height="{MIN_HEIGHT:.0f}" role="img" aria-label="Bermuda map: no plan yet">'
        f'<style>{_STYLE}</style><rect class="bg" width="100%" height="100%" rx="12"/>'
        f'<text x="{WIDTH / 2:.0f}" y="{MIN_HEIGHT / 2 - 34:.0f}" text-anchor="middle" font-size="20" '
        f'font-weight="600" class="ink">No plan yet</text>{text}</svg>'
    )


def render_svg(snapshot: dict[str, Any]) -> str:
    """Draw ``BermudaMapMixin.map_snapshot()`` output as an SVG document."""
    placed = [p for p in snapshot.get("proxies", ()) if p.get("x") is not None and p.get("y") is not None]
    if not placed:
        return _empty(snapshot)
    unplaced = [p for p in snapshot.get("proxies", ()) if p.get("x") is None or p.get("y") is None]
    devices = list(snapshot.get("devices", ()))

    # --- what has to fit ----------------------------------------------------
    xs = [p["x"] for p in placed]
    ys = [p["y"] for p in placed]
    for device in devices:
        reach = min(device["error"], ERROR_IN_VIEW)
        xs += [device["x"] - reach, device["x"] + reach]
        ys += [device["y"] - reach, device["y"] + reach]
    span_x = max(max(xs) - min(xs) + 2 * MARGIN_METRES, MIN_SPAN_METRES)
    span_y = max(max(ys) - min(ys) + 2 * MARGIN_METRES, MIN_SPAN_METRES)
    mid_x, mid_y = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2

    inner_width = WIDTH - 2 * PAD
    height = min(max(inner_width * span_y / span_x + 2 * PAD + FOOTER, MIN_HEIGHT), MAX_HEIGHT)
    inner_height = height - 2 * PAD - FOOTER
    scale = min(inner_width / span_x, inner_height / span_y)  # px per metre

    def px(x: float, y: float) -> tuple[float, float]:
        return (WIDTH / 2 + (x - mid_x) * scale, PAD + inner_height / 2 + (y - mid_y) * scale)

    out: list[str] = [
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH:.0f} {height:.0f}" width="{WIDTH:.0f}" '
            f'height="{height:.0f}" role="img" aria-label="Bermuda map: {len(placed)} proxies, {len(devices)} devices">'
        ),
        f"<style>{_STYLE}</style>",
        '<rect class="bg" width="100%" height="100%" rx="12"/>',
    ]

    # --- grid (recessive) ---------------------------------------------------
    step = _grid_step(max(span_x, span_y))
    left, right = mid_x - WIDTH / 2 / scale, mid_x + WIDTH / 2 / scale
    top, bottom = mid_y - (PAD + inner_height / 2) / scale, mid_y + (inner_height / 2 + PAD) / scale
    grid_bottom = height - FOOTER
    out.append('<g class="grid" stroke-width="1">')
    for k in range(math.ceil(left / step), math.floor(right / step) + 1):
        gx = px(k * step, 0)[0]
        out.append(f'<line x1="{gx:.1f}" y1="0" x2="{gx:.1f}" y2="{grid_bottom:.1f}"/>')
    for k in range(math.ceil(top / step), math.floor(bottom / step) + 1):
        gy = px(0, k * step)[1]
        if gy <= grid_bottom:
            out.append(f'<line x1="0" y1="{gy:.1f}" x2="{WIDTH:.0f}" y2="{gy:.1f}"/>')
    out.append("</g>")

    # --- the distances the plan was drawn from ------------------------------
    where = {p["address"]: px(p["x"], p["y"]) for p in placed}
    for pair in snapshot.get("pairs", ()):
        a, b = where.get(pair.get("a_address")), where.get(pair.get("b_address"))
        if a is None or b is None or pair.get("metres") is None:
            continue
        out.append(
            f'<line class="axis" x1="{a[0]:.1f}" y1="{a[1]:.1f}" x2="{b[0]:.1f}" y2="{b[1]:.1f}" '
            'stroke-width="1" stroke-dasharray="4 4"/>'
            f'<text x="{(a[0] + b[0]) / 2:.1f}" y="{(a[1] + b[1]) / 2 - 5:.1f}" text-anchor="middle" '
            f'font-size="11" class="ink2">{_metres(pair["metres"])}</text>'
        )

    # --- devices: error circles first, so no dot hides under another's circle ---
    for device in devices:
        cx, cy = px(device["x"], device["y"])
        slot = min(int(device.get("slot", SERIES)), SERIES)
        out.append(
            f'<circle class="s{slot}" cx="{cx:.1f}" cy="{cy:.1f}" r="{max(device["error"] * scale, 8):.1f}" '
            'fill="currentColor" fill-opacity="0.10" stroke="currentColor" stroke-opacity="0.55" stroke-width="1"/>'
        )

    # --- proxies ------------------------------------------------------------
    for proxy in placed:
        cx, cy = where[proxy["address"]]
        label = proxy.get("area") or proxy.get("name") or proxy["address"]
        out.append(
            f'<rect class="{"proxy" if proxy.get("pinned") else "proxy-auto"}" x="{cx - 6:.1f}" y="{cy - 6:.1f}" '
            'width="12" height="12" rx="3" stroke-width="2"/>'
            f'<text x="{cx:.1f}" y="{cy + 22:.1f}" text-anchor="middle" font-size="12" class="ink">'
            f"{escape(str(label))}</text>"
        )

    # --- device dots and labels ---------------------------------------------
    for device in devices:
        cx, cy = px(device["x"], device["y"])
        slot = min(int(device.get("slot", SERIES)), SERIES)
        flip = cx > WIDTH * FLIP_LABEL_AT
        tx, anchor = (cx - 12, "end") if flip else (cx + 12, "start")
        detail = f"within {_metres(device['error'])}"
        if device.get("area"):
            detail += f" · {device['area']}"
        out.append(
            f'<circle class="s{slot} ring" cx="{cx:.1f}" cy="{cy:.1f}" r="6" fill="currentColor" stroke-width="2"/>'
            f'<text x="{tx:.1f}" y="{cy - 1:.1f}" text-anchor="{anchor}" font-size="13" font-weight="600" '
            f'class="ink">{escape(str(device.get("name") or device["address"]))}</text>'
            f'<text x="{tx:.1f}" y="{cy + 14:.1f}" text-anchor="{anchor}" font-size="11" class="ink2">'
            f"{escape(detail)}</text>"
        )

    # --- footer: scale bar, key, status -------------------------------------
    bar_y = height - 18
    out.append(
        f'<line class="axis" x1="{PAD:.0f}" y1="{bar_y:.0f}" x2="{PAD + step * scale:.1f}" y2="{bar_y:.0f}" '
        'stroke-width="2" stroke-linecap="round"/>'
        f'<text x="{PAD + step * scale + 8:.1f}" y="{bar_y + 4:.0f}" font-size="11" class="ink2">'
        f"{step:.0f} m</text>"
    )
    key_x = PAD + step * scale + 60
    out.append(
        f'<rect class="proxy" x="{key_x:.1f}" y="{bar_y - 5:.0f}" width="10" height="10" rx="2.5" stroke-width="1"/>'
        f'<text x="{key_x + 16:.1f}" y="{bar_y + 4:.0f}" font-size="11" class="ink2">proxy, pinned</text>'
        f'<rect class="proxy-auto" x="{key_x + 100:.1f}" y="{bar_y - 5:.0f}" width="10" height="10" rx="2.5" '
        'stroke-width="1.5"/>'
        f'<text x="{key_x + 116:.1f}" y="{bar_y + 4:.0f}" font-size="11" class="ink2">proxy, placed by Bermuda</text>'
    )
    if unplaced:
        names = ", ".join(str(p.get("area") or p.get("name") or p["address"]) for p in unplaced)
        out.append(
            f'<text x="{WIDTH - PAD:.0f}" y="{bar_y + 4:.0f}" text-anchor="end" font-size="11" class="ink2">'
            f"Not placed yet: {escape(names)}</text>"
        )
    out.append("</svg>")
    return "".join(out)
