"""
The map as a picture: the coordinator's map snapshot drawn as an SVG.

Proxies are neutral squares (filled when pinned by the user, hollow when placed automatically),
joined by the proxy-to-proxy distances the plan was drawn from (unless a floor plan is shown). Each tracked device is a
coloured dot inside a circle showing how far off its position may be, with its name, that error
and its room written beside it, so nothing depends on telling colours apart. A device keeps its
colour for as long as Bermuda runs; past the eighth colour, devices are drawn in grey.

x runs to the right and y runs *down* the picture, the same way pixel positions run on a floor
plan image. The metre marks along the top and left edges are there to read coordinates off, for
pinning proxies.

With a floor plan image behind it, the picture always uses its light colours (floor plans are
drawn on white) and is framed around the whole image.

A scanned floor plan (the snapshot's ``walls``: rooms, walls, doors and windows in metres, see
``map_walls``) is drawn as lines in the picture's own colours, so it works in light and dark, with
each room's name in it unless a proxy there already says it.

A snapshot of one floor (it carries the floor's name as ``floor``) is drawn with that name in the
top-right corner, and the proxies on other floors, which still help to place this floor's devices,
faint and with their own floor's name after theirs.

Pure string building, no Home Assistant imports.
"""

from __future__ import annotations

import math
from html import escape
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

WIDTH = 800.0  # px
MIN_HEIGHT = 420.0
MAX_HEIGHT = 1000.0
MARGIN_METRES = 1.0  # room left around everything drawn
IMAGE_MARGIN_METRES = 0.3  # ...and around a floor plan image, which brings its own margins
MIN_SPAN_METRES = 6.0  # never zoom in closer than this
ERROR_IN_VIEW = 3.0  # m: an error circle makes room for itself up to this radius
PAD = 28.0  # px kept clear at the picture's edges
FOOTER = 44.0  # px kept for the scale bar and the key
NOTE_ROW = 20.0  # px more when there is something to tell the user
LABEL_ROW = 34.0  # px a device label is moved by when it would sit on top of another
LINE_METRES = 0.3  # proxies all within this of one straight line count as "in a line"
PINS_FOR_SHAPE = 3
FLIP_LABEL_AT = 0.72  # labels right of this share of the width are written to the left first
SERIES = 8  # colours available; later devices are grey
IMAGE_OPACITY = 0.7  # the floor plan is drawn faint, so what is on it stands out
TICK_GAP = 34.0  # px: metre marks closer together than this are thinned out
OTHER_FLOOR_OPACITY = 0.45  # a proxy on another floor, on one floor's map
MIN_WALL = 2.0  # px: a wall is never drawn thinner than this

# A validated colour-blind-safe order (light surface, dark surface). Text never wears these.
_LIGHT = """
.bg{fill:#ffffff}.grid{stroke:#e7e7e7}.axis{stroke:#c2c2c2}.ink{fill:#191919}.ink2{fill:#666666}
.proxy{fill:#191919;stroke:#ffffff}.proxy-auto{fill:#ffffff;stroke:#191919}.ring{stroke:#ffffff}
.room{fill:#f3f1ec}.wall{stroke:#3d3d3d}.gap{stroke:#f3f1ec}.pane{stroke:#7fa9d1}
.halo{paint-order:stroke;stroke:#ffffff;stroke-width:3px;stroke-linejoin:round}
.s0{color:#257de0}.s1{color:#f47230}.s2{color:#00b894}.s3{color:#f2a600}
.s4{color:#ee7fac}.s5{color:#008a17}.s6{color:#6a4ce2}.s7{color:#ec4647}.s8{color:#8a8a8a}
text{font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
""".strip()
_DARK = """
@media (prefers-color-scheme: dark){
.bg{fill:#191919}.grid{stroke:#303030}.axis{stroke:#474747}.ink{fill:#efefef}.ink2{fill:#9c9c9c}
.proxy{fill:#efefef;stroke:#191919}.proxy-auto{fill:#191919;stroke:#efefef}.ring{stroke:#191919}
.room{fill:#2b2b2b}.wall{stroke:#c9c9c9}.gap{stroke:#2b2b2b}.pane{stroke:#5f8bb3}
.halo{stroke:#191919}
.s0{color:#338ced}.s1{color:#e76624}.s2{color:#00a888}.s3{color:#d28e05}
.s4{color:#e24d8b}.s5{color:#0aac23}.s6{color:#9887ef}.s7{color:#eb6263}.s8{color:#8a8a8a}
}
""".strip()
_STYLE = _LIGHT + _DARK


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
    floor = snapshot.get("floor")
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
        f'font-weight="600" class="ink">{escape(f"{floor}: no plan yet" if floor else "No plan yet")}</text>'
        f"{text}</svg>"
    )


def _in_a_line(points: list[tuple[float, float]]) -> bool:
    """Whether the points all lie (near enough) on one straight line."""
    (ax, ay), (bx, by) = max(
        ((p, q) for p in points for q in points),
        key=lambda pair: math.hypot(pair[1][0] - pair[0][0], pair[1][1] - pair[0][1]),
    )
    length = math.hypot(bx - ax, by - ay)
    if length < LINE_METRES:
        return True
    return all(abs((bx - ax) * (y - ay) - (by - ay) * (x - ax)) / length <= LINE_METRES for x, y in points)


def _overlaps(box: tuple[float, float, float, float], others: list[tuple[float, float, float, float]]) -> bool:
    return any(box[0] < o[2] and o[0] < box[2] and box[1] < o[3] and o[1] < box[3] for o in others)


def _place_label(
    cx: float,
    cy: float,
    width: float,
    taken: list[tuple[float, float, float, float]],
    bottom: float,
) -> tuple[float, float, str]:
    """
    Where a device's two-line label goes: beside its dot if that is free, else the nearest free row.

    Returns the text's x, the y of the dot's row it sits on, and its anchor; the box is added to ``taken``.
    """
    sides = ("end", "start") if cx > WIDTH * FLIP_LABEL_AT else ("start", "end")
    choice: tuple[float, float, str] | None = None
    for shift in (0, 1, -1, 2, -2, 3, -3, 4, -4):
        row = cy + shift * LABEL_ROW
        for anchor in sides:
            tx = cx + 12 if anchor == "start" else cx - 12
            box = (tx, row - 14, tx + width, row + 19) if anchor == "start" else (tx - width, row - 14, tx, row + 19)
            if choice is None:
                choice = (tx, row, anchor)  # the fallback when the picture is simply full
            if box[0] >= 0 and box[2] <= WIDTH and box[1] >= 0 and box[3] <= bottom and not _overlaps(box, taken):
                taken.append(box)
                return tx, row, anchor
    assert choice is not None  # noqa: S101 (the loop always sets it)
    return choice


def _draw_rooms(walls: dict[str, Any], px: Callable[[float, float], tuple[float, float]], *, clear: bool) -> list[str]:
    """The rooms' floors of a scanned plan, to go under the grid. Over a floor plan image they are left clear."""
    out = [f'<g class="room"{' fill-opacity="0"' if clear else ""}>']
    for room in walls["rooms"]:
        corners = " ".join(f"{x:.1f},{y:.1f}" for x, y in (px(*corner) for corner in room["outline"]))
        out.append(f'<polygon points="{corners}"/>')
    out.append("</g>")
    return out


def _inside(x: float, y: float, outline: list[list[float]]) -> bool:
    """Whether the point is inside the outline (a line from the point crosses its edge an odd number of times)."""
    inside = False
    for (x1, y1), (x2, y2) in zip(outline, outline[1:] + outline[:1], strict=True):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def _draw_walls(
    walls: dict[str, Any],
    px: Callable[[float, float], tuple[float, float]],
    scale: float,
    proxies: list[dict[str, Any]],
) -> list[str]:
    """
    A scanned plan's walls, the doors and windows cut into them, and the rooms' names.

    A room with one of ``proxies`` standing in it under the same name is not named twice.
    """
    thickest = max((wall[4] for wall in walls["walls"]), default=0.1) * scale
    out = ['<g class="wall" stroke-linecap="round">']
    for x1, y1, x2, y2, thickness in walls["walls"]:
        (ax, ay), (bx, by) = px(x1, y1), px(x2, y2)
        out.append(
            f'<line x1="{ax:.1f}" y1="{ay:.1f}" x2="{bx:.1f}" y2="{by:.1f}" '
            f'stroke-width="{max(thickness * scale, MIN_WALL):.1f}"/>'
        )
    out.append("</g>")
    for opening in walls["openings"]:
        (ax, ay), (bx, by) = px(*opening["line"][:2]), px(*opening["line"][2:])
        line = f'x1="{ax:.1f}" y1="{ay:.1f}" x2="{bx:.1f}" y2="{by:.1f}"'
        out.append(f'<line class="gap" {line} stroke-width="{max(thickest, MIN_WALL) + 1.5:.1f}"/>')
        if opening["kind"] == "window":
            out.append(f'<line class="pane" {line} stroke-width="{max(thickest / 3, 1.5):.1f}"/>')
    out.append('<g class="ink2 halo" font-size="11" text-anchor="middle">')
    for room in walls["rooms"]:
        said = any(
            str(proxy.get("area") or "").casefold() == room["name"].casefold()
            and _inside(proxy["x"], proxy["y"], room["outline"])
            for proxy in proxies
        )
        if room["name"] and not said:
            rx, ry = px(*room["label"])
            out.append(f'<text x="{rx:.1f}" y="{ry + 4:.1f}">{escape(room["name"])}</text>')
    out.append("</g>")
    return out


def _notes(placed: list[dict[str, Any]], unplaced: list[dict[str, Any]], *, has_plan: bool) -> list[str]:
    """What the user should know about the plan, for the line above the key."""
    notes: list[str] = []
    if unplaced:
        notes.append(
            "Not placed yet: " + ", ".join(str(p.get("area") or p.get("name") or p["address"]) for p in unplaced)
        )
    if (
        len(placed) >= PINS_FOR_SHAPE
        and sum(1 for p in placed if p.get("pinned")) < PINS_FOR_SHAPE
        and _in_a_line([(p["x"], p["y"]) for p in placed])
    ):
        notes.append(
            "The proxies measure as one straight line. Pin them (bermuda.pin_proxy) to give the map its shape."
        )
    if has_plan and not placed:
        notes = ["No proxies placed yet: pin them where they are on the floor plan (Configure, Map)."]
    return notes


def render_svg(snapshot: dict[str, Any], background_href: str | None = None) -> str:
    """
    Draw ``BermudaMapMixin.map_snapshot()`` output as an SVG document.

    ``background_href`` is the floor plan image (a ``data:`` address) to draw where the snapshot's
    ``background`` says it goes.
    """
    placed = [p for p in snapshot.get("proxies", ()) if p.get("x") is not None and p.get("y") is not None]
    image = snapshot.get("background") if background_href else None
    walls = snapshot.get("walls")  # a scanned floor plan: rooms, walls, doors and windows
    if not placed and not image and not walls:
        return _empty(snapshot)
    floor = snapshot.get("floor")  # one floor's map: proxies on other floors are marked ``other_floor``
    unplaced = [
        p
        for p in snapshot.get("proxies", ())
        if (p.get("x") is None or p.get("y") is None) and not p.get("other_floor")
    ]
    devices = list(snapshot.get("devices", ()))

    notes = _notes(placed, unplaced, has_plan=bool(image or walls))
    footer = FOOTER + (NOTE_ROW if notes else 0.0)

    # --- what has to fit ----------------------------------------------------
    xs = [p["x"] + side * MARGIN_METRES for p in placed for side in (-1, 1)]
    ys = [p["y"] + side * MARGIN_METRES for p in placed for side in (-1, 1)]
    for device in devices:
        reach = min(device["error"], ERROR_IN_VIEW) + MARGIN_METRES
        xs += [device["x"] - reach, device["x"] + reach]
        ys += [device["y"] - reach, device["y"] + reach]
    if image:
        xs += [image["x"] - IMAGE_MARGIN_METRES, image["x"] + image["width"] + IMAGE_MARGIN_METRES]
        ys += [image["y"] - IMAGE_MARGIN_METRES, image["y"] + image["height"] + IMAGE_MARGIN_METRES]
    if walls:
        xs += [walls["bounds"][0] - IMAGE_MARGIN_METRES, walls["bounds"][2] + IMAGE_MARGIN_METRES]
        ys += [walls["bounds"][1] - IMAGE_MARGIN_METRES, walls["bounds"][3] + IMAGE_MARGIN_METRES]
    span_x = max(max(xs) - min(xs), MIN_SPAN_METRES)
    span_y = max(max(ys) - min(ys), MIN_SPAN_METRES)
    mid_x, mid_y = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2

    inner_width = WIDTH - 2 * PAD
    height = min(max(inner_width * span_y / span_x + 2 * PAD + footer, MIN_HEIGHT), MAX_HEIGHT)
    inner_height = height - 2 * PAD - footer
    scale = min(inner_width / span_x, inner_height / span_y)  # px per metre
    plot_bottom = height - footer

    def px(x: float, y: float) -> tuple[float, float]:
        return (WIDTH / 2 + (x - mid_x) * scale, PAD + inner_height / 2 + (y - mid_y) * scale)

    which = f", {escape(str(floor))}" if floor else ""
    out: list[str] = [
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH:.0f} {height:.0f}" width="{WIDTH:.0f}" '
            f'height="{height:.0f}" role="img" aria-label="Bermuda map{which}: '
            f'{len(placed)} proxies, {len(devices)} devices">'
        ),
        # A floor plan is drawn on white: over one, the picture keeps its light colours.
        f"<style>{_LIGHT if image else _STYLE}</style>",
        f'<defs><clipPath id="plot"><rect width="{WIDTH:.0f}" height="{plot_bottom:.1f}" rx="12"/></clipPath></defs>',
        '<rect class="bg" width="100%" height="100%" rx="12"/>',
        '<g clip-path="url(#plot)">',
    ]
    if image:
        ix, iy = px(image["x"], image["y"])
        out.append(
            f'<image href="{escape(background_href or "")}" x="{ix:.1f}" y="{iy:.1f}" '
            f'width="{image["width"] * scale:.1f}" height="{image["height"] * scale:.1f}" '
            f'preserveAspectRatio="none" opacity="{IMAGE_OPACITY}"/>'
        )
    if walls:
        out += _draw_rooms(walls, px, clear=bool(image))

    # --- grid (recessive), with metre marks along the top and left edges ------
    step = _grid_step(max(span_x, span_y))
    left, right = mid_x - WIDTH / 2 / scale, mid_x + WIDTH / 2 / scale
    top, bottom = mid_y - (PAD + inner_height / 2) / scale, mid_y + (inner_height / 2 + PAD) / scale
    every = max(1, math.ceil(TICK_GAP / (step * scale)))  # label every line, or every few when they are close
    ticks: list[str] = []
    out.append(f'<g class="grid" stroke-width="1"{' stroke-opacity="0.6"' if image else ""}>')
    for k in range(math.ceil(left / step), math.floor(right / step) + 1):
        gx = px(k * step, 0)[0]
        out.append(f'<line x1="{gx:.1f}" y1="0" x2="{gx:.1f}" y2="{plot_bottom:.1f}"/>')
        if k % every == 0 and 30 < gx < WIDTH - 12:
            ticks.append(f'<text x="{gx + 3:.1f}" y="11">{k * step:g}</text>')
    for k in range(math.ceil(top / step), math.floor(bottom / step) + 1):
        gy = px(0, k * step)[1]
        out.append(f'<line x1="0" y1="{gy:.1f}" x2="{WIDTH:.0f}" y2="{gy:.1f}"/>')
        if k % every == 0 and 18 < gy < plot_bottom - 4:
            ticks.append(f'<text x="4" y="{gy - 3:.1f}">{k * step:g}</text>')
    out.append(f'</g><g class="ink2 halo" font-size="10">{"".join(ticks)}</g>')

    # --- a scanned floor plan: walls, then doors and windows cut into them, then room names ---
    where = {p["address"]: px(p["x"], p["y"]) for p in placed}
    if walls:
        # A room with one of this floor's proxies in it is named by the proxy's label already.
        out += _draw_walls(walls, px, scale, [p for p in placed if not p.get("other_floor")])

    # --- the distances the plan was drawn from ------------------------------
    # (Left out over a floor plan, where they would only be lines across the rooms.)
    for pair in () if image or walls else snapshot.get("pairs", ()):
        a, b = where.get(pair.get("a_address")), where.get(pair.get("b_address"))
        if a is None or b is None or pair.get("metres") is None:
            continue
        out.append(
            f'<line class="axis" x1="{a[0]:.1f}" y1="{a[1]:.1f}" x2="{b[0]:.1f}" y2="{b[1]:.1f}" '
            'stroke-width="1" stroke-dasharray="4 4"/>'
        )

    # --- devices: error circles first, so no dot hides under another's circle ---
    spots = [
        (device, *px(device["x"], device["y"]), min(int(device.get("slot", SERIES)), SERIES)) for device in devices
    ]
    for device, cx, cy, slot in spots:
        radius = max(device["error"] * scale, 8)
        out.append(
            f'<circle class="s{slot}" cx="{cx:.1f}" cy="{cy:.1f}" r="{radius:.1f}" fill="currentColor" '
            # A wide circle says "somewhere around here": the wider, the fainter, so several can overlap.
            f'fill-opacity="{min(max(4.0 / radius, 0.03), 0.12):.3f}" stroke="currentColor" stroke-opacity="0.55" '
            'stroke-width="1"/>'
        )

    # --- proxies ------------------------------------------------------------
    # Boxes no device label may cover: the metre marks, then each proxy and its name.
    taken: list[tuple[float, float, float, float]] = [(0, 0, WIDTH, 13), (0, 0, 24, plot_bottom)]
    if floor:
        title = str(floor)
        taken.append((WIDTH - PAD - len(title) * 8.4, 14, WIDTH, 38))
        out.append(
            f'<text x="{WIDTH - PAD:.0f}" y="32" text-anchor="end" font-size="14" font-weight="600" '
            f'class="ink halo">{escape(title)}</text>'
        )
    floors = {p.get("floor") for p in placed if p.get("floor")}
    for proxy in placed:
        cx, cy = where[proxy["address"]]
        label = str(proxy.get("area") or proxy.get("name") or proxy["address"])
        elsewhere = bool(proxy.get("other_floor"))
        # Floors are drawn on top of each other: say which one. On one floor's map, only for the others.
        if proxy.get("floor") and (elsewhere if floor else len(floors) > 1):
            label += f" ({proxy['floor']})"
        half = max(len(label) * 3.4, 8)
        taken.append((cx - half, cy - 8, cx + half, cy + 27))
        out.append(
            f'<g opacity="{OTHER_FLOOR_OPACITY}">'
            * elsewhere
            + f'<rect class="{"proxy" if proxy.get("pinned") else "proxy-auto"}" x="{cx - 6:.1f}" y="{cy - 6:.1f}" '
            'width="12" height="12" rx="3" stroke-width="2"/>'
            f'<text x="{cx:.1f}" y="{cy + 22:.1f}" text-anchor="middle" font-size="12" class="ink halo">'
            f"{escape(label)}</text>" + "</g>" * elsewhere
        )
    taken += [(cx - 9, cy - 9, cx + 9, cy + 9) for _device, cx, cy, _slot in spots]

    # --- device dots and labels ---------------------------------------------
    for device, cx, cy, slot in spots:
        name = str(device.get("name") or device["address"])
        # a device the user put at its place is there, not "within" anything
        detail = "fixed in place" if device.get("placed") else f"within {_metres(device['error'])}"
        if device.get("area"):
            detail += f" · {device['area']}"
        tx, row, anchor = _place_label(cx, cy, max(len(name) * 7.6, len(detail) * 6.0) + 4, taken, plot_bottom)
        if row != cy:  # moved out of the way: a thin line ties the label back to its dot
            out.append(
                f'<line class="axis" x1="{cx:.1f}" y1="{cy:.1f}" x2="{tx + (-4 if anchor == "start" else 4):.1f}" '
                f'y2="{row + 2:.1f}" stroke-width="1"/>'
            )
        out.append(
            f'<circle class="s{slot} ring" cx="{cx:.1f}" cy="{cy:.1f}" r="6" fill="currentColor" stroke-width="2"/>'
            f'<text x="{tx:.1f}" y="{row - 1:.1f}" text-anchor="{anchor}" font-size="13" font-weight="600" '
            f'class="ink halo">{escape(name)}</text>'
            f'<text x="{tx:.1f}" y="{row + 14:.1f}" text-anchor="{anchor}" font-size="11" class="ink2 halo">'
            f"{escape(detail)}</text>"
        )
    out.append("</g>")

    # --- footer: scale bar, key, notes --------------------------------------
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
        f'<text x="{WIDTH - PAD:.0f}" y="{bar_y + 4:.0f}" text-anchor="end" font-size="11" class="ink2">'
        "circle = how far off a device may be</text>"
    )
    if notes:
        out.append(
            f'<text x="{PAD:.0f}" y="{bar_y - NOTE_ROW + 2:.0f}" font-size="11" class="ink2">'
            f"{escape(' · '.join(notes))}</text>"
        )
    out.append("</svg>")
    return "".join(out)
