"""Tests for the map picture (pure string building)."""

from __future__ import annotations

from xml.etree import ElementTree as ET

import pytest

from custom_components.bermuda.map_render import SERIES, _grid_step, render_svg
from custom_components.bermuda.map_walls import parse_fml
from tests.test_map_walls import fml_text

SVG = "{http://www.w3.org/2000/svg}"


def _snapshot():
    return {
        "proxies": [
            {"address": "a", "name": "Proxy A", "area": "Kitchen", "floor": "Main", "x": 0.0, "y": 0.0, "pinned": True},
            {"address": "b", "name": "Proxy B", "area": None, "floor": "Main", "x": 6.0, "y": 0.0, "pinned": False},
            {"address": "c", "name": "Proxy C", "area": "Attic", "floor": "Top", "x": None, "y": None, "pinned": False},
        ],
        "devices": [
            {"address": "d1", "name": "Keys <spare>", "area": "Kitchen", "x": 1.0, "y": 1.0, "error": 1.5, "slot": 0},
            {"address": "d2", "name": None, "area": None, "x": 14.0, "y": 0.5, "error": 12.0, "slot": 40},
        ],
        "pairs": [
            {"a": "A", "b": "B", "a_address": "a", "b_address": "b", "samples": 20, "metres": 6.0},
            {"a": "A", "b": "C", "a_address": "a", "b_address": "c", "samples": 3, "metres": None},
        ],
    }


def _texts(svg: str) -> list[str]:
    return [node.text or "" for node in ET.fromstring(svg).iter(f"{SVG}text")]  # noqa: S314 (our own output)


def test_the_picture_is_well_formed_and_names_everything():
    svg = render_svg(_snapshot())
    texts = _texts(svg)  # parses, so it is well-formed even with "<spare>" in a name
    assert "Kitchen" in texts  # a proxy is labelled with its room...
    assert "Proxy B" in texts  # ...or its name when it has no room
    assert "Keys <spare>" in texts
    assert "within 1.5 m · Kitchen" in texts
    assert "d2" in texts  # a nameless device falls back to its address
    assert "within 12.0 m" in texts
    assert any(text.startswith("Not placed yet: Attic") for text in texts)


def test_labels_that_would_collide_are_moved_apart_and_tied_back_to_their_dots():
    snapshot = _snapshot()
    snapshot["devices"] = [
        {
            "address": f"d{i}",
            "name": f"Device number {i}",
            "area": "Kitchen",
            "x": 3.0,
            "y": 0.0,
            "error": 1.0,
            "slot": i,
        }
        for i in range(12)
    ]
    root = ET.fromstring(render_svg(snapshot))  # noqa: S314
    rows = {
        (node.get("x"), node.get("y"))
        for node in root.iter(f"{SVG}text")
        if (node.text or "").startswith("Device number")
    }
    assert len(rows) >= 9  # every free row around the dot is used before any label has to share one
    leaders = [
        node for node in root.iter(f"{SVG}line") if node.get("class") == "axis" and not node.get("stroke-dasharray")
    ]
    assert len(leaders) >= 8


def test_proxies_in_a_line_get_a_hint_until_three_are_pinned():
    snapshot = _snapshot()
    snapshot["proxies"][2].update(x=-5.0, y=0.0)
    assert any("one straight line" in text for text in _texts(render_svg(snapshot)))
    snapshot["proxies"][2].update(y=4.0)
    assert not any("one straight line" in text for text in _texts(render_svg(snapshot)))
    snapshot["proxies"][2].update(y=0.0)
    for proxy in snapshot["proxies"]:
        proxy["pinned"] = True
    assert not any("one straight line" in text for text in _texts(render_svg(snapshot)))
    for proxy in snapshot["proxies"]:
        proxy.update(x=1.0, y=1.0, pinned=False)  # all on one spot is a line too
    assert any("one straight line" in text for text in _texts(render_svg(snapshot)))


def test_devices_past_the_last_colour_are_grey_and_the_far_right_label_flips():
    root = ET.fromstring(render_svg(_snapshot()))  # noqa: S314
    classes = [node.get("class", "") for node in root.iter(f"{SVG}circle")]
    assert "s0" in classes
    assert f"s{SERIES}" in classes  # slot 40 folds into the grey "other" colour
    anchors = {node.text: node.get("text-anchor") for node in root.iter(f"{SVG}text")}
    assert anchors["Keys <spare>"] == "start"
    assert anchors["d2"] == "end"  # near the right edge: written to the left of its dot


def test_pinned_and_automatic_proxies_are_drawn_differently():
    root = ET.fromstring(render_svg(_snapshot()))  # noqa: S314
    classes = [node.get("class") for node in root.iter(f"{SVG}rect")]
    assert "proxy" in classes
    assert "proxy-auto" in classes


def test_no_plan_says_what_it_is_waiting_for():
    snapshot = _snapshot()
    for proxy in snapshot["proxies"]:
        proxy["x"] = proxy["y"] = None
    texts = _texts(render_svg(snapshot))
    assert "No plan yet" in texts
    assert any("1 of 3" in text for text in texts)
    assert any("pin_proxy" in text for text in texts)
    assert "No Bluetooth proxies found yet." in _texts(render_svg({}))


def test_a_big_plan_gets_a_coarser_grid():
    assert _grid_step(8) == 1.0
    assert _grid_step(30) == 2.0
    assert _grid_step(80) == 5.0
    assert _grid_step(500) == 10.0
    snapshot = _snapshot()
    snapshot["proxies"][1]["x"] = 300.0
    assert "10 m" in _texts(render_svg(snapshot))


def _background():
    return {"x": 0.0, "y": 0.0, "width": 12.0, "height": 8.0}


def test_a_floor_plan_is_drawn_behind_everything_in_light_colours():
    snapshot = _snapshot() | {"background": _background()}
    svg = render_svg(snapshot, "data:image/png;base64,AAAA")
    root = ET.fromstring(svg)  # noqa: S314 (our own output)
    image = root.find(f".//{SVG}image")
    assert image.get("href") == "data:image/png;base64,AAAA"
    assert float(image.get("width")) / float(image.get("height")) == pytest.approx(12.0 / 8.0, rel=1e-2)
    assert "prefers-color-scheme" not in svg  # floor plans are drawn on white
    assert "stroke-dasharray" not in svg  # no distance lines across the rooms
    assert "stroke-dasharray" in render_svg(_snapshot())
    children = [node.tag for node in root.find(f"{SVG}g")]
    assert children.index(f"{SVG}image") == 0  # under the grid, the proxies and the devices

    # Without the image itself (the map action's snapshot only says where it goes), nothing is drawn.
    plain = render_svg(snapshot)
    assert "<image" not in plain
    assert "prefers-color-scheme" in plain


def test_a_floor_plan_alone_is_shown_so_proxies_can_be_pinned_on_it():
    snapshot = {"proxies": [_snapshot()["proxies"][2]], "devices": [], "pairs": [], "background": _background()}
    svg = render_svg(snapshot, "data:image/png;base64,AAAA")
    assert "<image" in svg
    notes = [text for text in _texts(svg) if text.startswith("No proxies placed yet")]
    assert len(notes) == 1
    assert "No plan yet" not in _texts(svg)


def test_metre_marks_run_along_the_top_and_left_edges():
    marks = ET.fromstring(render_svg(_snapshot())).find(f".//{SVG}g[@font-size='10']")  # noqa: S314
    top = [node.text for node in marks if node.get("y") == "11"]
    left = [node.text for node in marks if node.get("x") == "4"]
    assert {"0", "5", "10"} <= set(top)
    assert "0" in left
    # A big plan has grid lines close together: not every one is numbered.
    wide = _snapshot()
    wide["proxies"][1]["x"] = 90.0
    marks = ET.fromstring(render_svg(wide)).find(f".//{SVG}g[@font-size='10']")  # noqa: S314
    top = [float(node.text) for node in marks if node.get("y") == "11"]
    assert all(b - a >= 5 for a, b in zip(top, top[1:], strict=False))


def test_proxies_say_their_floor_when_the_plan_spans_floors():
    assert "Kitchen" in _texts(render_svg(_snapshot()))  # one floor placed: no need to say it
    two = _snapshot()
    two["proxies"][2].update(x=3.0, y=4.0)
    texts = _texts(render_svg(two))
    assert "Kitchen (Main)" in texts
    assert "Attic (Top)" in texts


def test_one_floors_map_names_its_floor_and_draws_the_other_floors_proxies_faintly():
    snapshot = _snapshot() | {"floor": "Main <ground>"}
    for proxy in snapshot["proxies"]:
        proxy["other_floor"] = proxy["floor"] != "Main"
    svg = render_svg(snapshot)
    texts = _texts(svg)
    assert "Main <ground>" in texts  # the floor's name, in the corner
    assert ET.fromstring(svg).get("aria-label").startswith("Bermuda map, Main <ground>:")  # noqa: S314
    assert not any(text.startswith("Not placed yet") for text in texts)  # the attic's proxy is not this floor's

    snapshot["proxies"][2].update(x=3.0, y=4.0)
    root = ET.fromstring(render_svg(snapshot))  # noqa: S314
    faint = [group for group in root.iter(f"{SVG}g") if group.get("opacity") == "0.45"]
    assert [[node.text for node in group.iter(f"{SVG}text")] for group in faint] == [["Attic (Top)"]]
    assert "Kitchen" in _texts(render_svg(snapshot))  # this floor's own proxies need no floor after their name

    snapshot["proxies"][0].update(x=None, y=None)  # one of this floor's own is not placed
    assert any(text == "Not placed yet: Kitchen" for text in _texts(render_svg(snapshot)))

    for proxy in snapshot["proxies"]:
        proxy["x"] = proxy["y"] = None
    assert "Main <ground>: no plan yet" in _texts(render_svg(snapshot))


def test_a_scanned_plan_is_drawn_as_rooms_walls_doors_and_windows():
    drawing = parse_fml(fml_text())[0].drawing()  # a kitchen and a lounge; three walls, a window, a door, an entry
    snapshot = _snapshot() | {"floor": "Main", "walls": drawing}
    for proxy in snapshot["proxies"]:
        proxy["other_floor"] = proxy["floor"] != "Main"
    svg = render_svg(snapshot)
    root = ET.fromstring(svg)  # noqa: S314 (our own output)
    assert len(root.findall(f".//{SVG}g[@class='room']/{SVG}polygon")) == 2
    assert len(root.findall(f".//{SVG}g[@class='wall']/{SVG}line")) == 3
    assert len([node for node in root.iter(f"{SVG}line") if node.get("class") == "gap"]) == 3
    assert len([node for node in root.iter(f"{SVG}line") if node.get("class") == "pane"]) == 1  # the window
    texts = _texts(svg)
    assert "Lounge" in texts
    assert texts.count("Kitchen") == 1  # the proxy in the kitchen names it already
    assert "stroke-dasharray" not in svg  # no distance lines across the rooms
    assert "prefers-color-scheme" in svg  # drawn in the picture's own colours: fine in the dark too
    # The picture is framed around the whole plan (10 m wide), not just around the proxies.
    marks = root.find(f".//{SVG}g[@font-size='10']")
    assert {"0", "10"} <= {node.text for node in marks if node.get("y") == "11"}

    # A proxy on another floor that happens to sit over the kitchen does not name this floor's kitchen.
    snapshot["proxies"][0].update(other_floor=True, floor="Cellar")
    texts = _texts(render_svg(snapshot))
    assert "Kitchen" in texts
    assert "Kitchen (Cellar)" in texts

    # Nor does a kitchen proxy that is not in the kitchen (not pinned on the plan yet, say): the room keeps its name.
    snapshot["proxies"][0].update(other_floor=False, floor="Main", x=-30.0, y=-30.0)
    assert _texts(render_svg(snapshot)).count("Kitchen") == 2

    # Over a floor plan image the rooms are left clear, to show the image.
    both = render_svg(snapshot | {"background": _background()}, "data:image/png;base64,AAAA")
    assert 'class="room" fill-opacity="0"' in both
    assert "<image" in both


def test_a_scanned_plan_alone_is_shown_so_proxies_can_be_pinned_on_it():
    drawing = parse_fml(fml_text())[1].drawing()
    svg = render_svg({"proxies": [], "devices": [], "pairs": [], "floor": "Upstairs", "walls": drawing})
    texts = _texts(svg)
    assert "Bedroom" in texts
    assert "Upstairs" in texts
    assert len([text for text in texts if text.startswith("No proxies placed yet")]) == 1
    assert "Upstairs: no plan yet" not in texts


def test_a_device_put_at_its_place_is_said_to_be_fixed_not_within_a_distance():
    snapshot = _snapshot()
    snapshot["devices"][0].update(placed=True, error=0.0, estimate={"x": 2.0, "y": 2.0, "error": 1.5})
    texts = _texts(render_svg(snapshot))
    assert "fixed in place · Kitchen" in texts
    assert not any(text.startswith("within 0") for text in texts)
