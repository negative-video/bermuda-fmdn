"""Tests for reading a scanned floor plan (an FML file): pure parsing and geometry."""

from __future__ import annotations

import json
import math

import pytest

from custom_components.bermuda import map_walls
from custom_components.bermuda.map_walls import (
    BESIDE_WALL,
    TWIN_WALL,
    Opening,
    ScannedFloor,
    Wall,
    WallsError,
    label_point,
    load_walls,
    match_floor,
    matched_rooms,
    parse_fml,
    plain,
    solid_walls,
    walls_between,
)


def _corners(*points: tuple[float, float]) -> list[dict[str, float]]:
    return [{"x": x, "y": y} for x, y in points]


def _wall(a: tuple[float, float], b: tuple[float, float], openings: list[dict] | None = None, **more) -> dict:
    return {
        "a": {"x": a[0], "y": a[1]},
        "b": {"x": b[0], "y": b[1]},
        "thickness": 10,
        "openings": openings or [],
    } | more


def fml_house() -> dict:
    """
    A made-up two-story house as an FML export, in centimeters, with its corner at (-100, -200).

    Ground: a 4 x 3 m Kitchen and, to its right, an L-shaped Lounge. First: a Bedroom over the kitchen.
    """
    ground = {
        "name": "Ground",
        "level": 0,
        "designs": [
            {"name": "Empty first design", "walls": [], "areas": []},
            {
                "name": "As scanned",
                "areas": [
                    {
                        "name": "Kitchen",
                        # The outline comes back to its start and stutters on one corner, as exports do.
                        "poly": _corners((-100, -200), (300, -200), (300, -200), (300, 100), (-100, 100), (-100, -200)),
                    },
                    {
                        "name": " Lounge ",
                        "poly": _corners((300, -200), (900, -200), (900, 400), (700, 400), (700, 100), (300, 100)),
                    },
                    {"name": "Sliver", "poly": _corners((0, 0), (10, 0))},  # not a room: left out
                ],
                "walls": [
                    _wall((-100, -200), (300, -200), [{"type": "window", "t": 0.5, "width": 100}]),
                    _wall(
                        (300, -200),
                        (300, 100),
                        [
                            {"type": "door", "t": 0.5, "width": 90},
                            {"type": "entryway", "t": 0.95, "width": 60},  # runs past the wall's end: cut off there
                            {"type": "fireplace", "t": 0.2, "width": 50},  # not something Bermuda draws
                            {"type": "door", "t": 0.5, "width": 0},  # no width: nothing to draw
                        ],
                    ),
                    _wall((900, -200), (900, 400), thickness=None),
                    _wall((500, 0), (500, 0)),  # no length: left out
                ],
            },
        ],
    }
    first = {
        "name": "First",
        "level": 1,
        "designs": [
            {
                "areas": [{"name": "Bedroom", "poly": _corners((-100, -200), (300, -200), (300, 100), (-100, 100))}],
                "walls": [_wall((-100, -200), (300, -200))],
            }
        ],
    }
    # Floors with nothing usable on them are left out: only a sliver of a room, or no design at all.
    attic = {
        "name": "Attic",
        "designs": [{"walls": [], "areas": [{"name": "Sliver", "poly": _corners((0, 0), (9, 0))}]}],
    }
    cellar = {"name": "Cellar", "designs": []}
    return {"name": "A house", "floors": [ground, first, attic, cellar, "not a floor"]}


def fml_text() -> str:
    return json.dumps(fml_house())


def test_a_scan_is_read_in_meters_with_its_corner_at_zero():
    ground, first = parse_fml(fml_text())  # the attic and the cellar have nothing on them and are left out
    assert (ground.name, first.name) == ("Ground", "First")
    assert ground.bounds() == (0.0, 0.0, 10.0, 6.0)
    assert first.bounds() == (0.0, 0.0, 4.0, 3.0)  # moved by the same amount: still over the kitchen

    kitchen, lounge = ground.rooms
    assert kitchen.name == "Kitchen"
    assert kitchen.outline == ((0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0))  # no repeated corners
    assert kitchen.label == pytest.approx((2.0, 1.5), abs=0.3)
    assert lounge.name == "Lounge"
    assert len(lounge.outline) == 6

    assert [(w.x1, w.y1, w.x2, w.y2) for w in ground.walls] == [
        (0.0, 0.0, 4.0, 0.0),
        (4.0, 0.0, 4.0, 3.0),
        (10.0, 0.0, 10.0, 6.0),
    ]
    assert [wall.thickness for wall in ground.walls] == [0.1, 0.1, 0.1]  # 10 cm when the file does not say
    assert [(o.kind, o.x1, o.y1, o.x2, o.y2) for o in ground.openings] == [
        ("window", 1.5, 0.0, 2.5, 0.0),
        ("door", 4.0, 1.05, 4.0, 1.95),
        ("entryway", 4.0, 2.55, 4.0, 3.0),
    ]


def test_a_scan_that_grew_can_be_anchored_to_the_corner_it_had():
    ground, first = parse_fml(fml_text())
    assert ground.corner == first.corner == (-1.0, -2.0)  # in the file's own coordinates, meters
    assert ground.anchored((-1.0, -2.0)) is ground
    assert ground.moved(3, 3).corner == (-1.0, -2.0)

    house = fml_house()
    house["floors"][1]["designs"][0]["areas"].append(
        {"name": "Balcony", "poly": _corners((-250, -200), (-100, -200), (-100, 100), (-250, 100))}
    )
    grown, up = parse_fml(json.dumps(house))
    assert grown.corner == (-2.5, -2.0)
    assert grown.rooms[0].outline[0] == (1.5, 0.0)  # the kitchen, pushed along by the balcony upstairs
    back = grown.anchored(ground.corner)
    assert (back.corner, back.rooms, back.walls, back.openings) == (
        (-1.0, -2.0),
        ground.rooms,
        ground.walls,
        ground.openings,
    )
    assert up.anchored(ground.corner).rooms[1].outline[0] == (-1.5, 0.0)


def test_a_floor_can_be_moved_and_is_handed_on_as_plain_numbers():
    ground = parse_fml(fml_text())[0].moved(1.5, -2.0)
    assert ground.bounds() == (1.5, -2.0, 11.5, 4.0)
    assert ground.rooms[0].outline[0] == (1.5, -2.0)
    assert ground.openings[0].x1 == 3.0
    drawing = ground.drawing()
    assert drawing["name"] == "Ground"
    assert drawing["bounds"] == [1.5, -2.0, 11.5, 4.0]
    assert drawing["rooms"][0] == {
        "name": "Kitchen",
        "outline": [[1.5, -2.0], [5.5, -2.0], [5.5, 1.0], [1.5, 1.0]],
        "label": list(ground.rooms[0].label),
    }
    assert drawing["walls"][0] == [1.5, -2.0, 5.5, -2.0, 0.1]
    assert drawing["openings"][0] == {"kind": "window", "line": [3.0, -2.0, 4.0, -2.0]}
    assert json.loads(json.dumps(drawing)) == drawing


def test_a_rooms_name_is_written_inside_the_room():
    lounge = parse_fml(fml_text())[0].rooms[1]
    # The middle of the L's box (7, 3) is outside the room; the name goes in its widest part.
    assert map_walls._inside(*lounge.label, lounge.outline)
    assert not map_walls._inside(5.0, 4.5, lounge.outline)
    assert lounge.label[1] < 3.0
    # A shape with no inside at all still gets a place: the middle of its box.
    assert label_point(((0.0, 0.0), (10.0, 0.0), (4.0, 0.0))) == (5.0, 0.0)


def test_the_nearest_place_inside_a_room():
    kitchen, lounge = parse_fml(fml_text())[0].rooms  # the kitchen is 4 x 3 m; the lounge an L to its right
    assert kitchen.nearest_inside(2.0, 1.0) == (2.0, 1.0)  # inside already: where it is
    # Beyond a wall: straight back through it, a little way in.
    assert kitchen.nearest_inside(5.0, 1.5) == pytest.approx((3.75, 1.5))
    assert kitchen.nearest_inside(2.0, -3.0) == pytest.approx((2.0, 0.25))
    assert kitchen.nearest_inside(5.0, 1.5, margin=0.5) == pytest.approx((3.5, 1.5))
    # Beyond a corner: in from the corner, toward the middle of the room.
    x, y = kitchen.nearest_inside(6.0, 5.0)
    assert map_walls._inside(x, y, kitchen.outline)
    assert math.hypot(x - 4.0, y - 3.0) == pytest.approx(0.25, abs=0.01)
    # In the notch of the L: into the L, not across it.
    x, y = lounge.nearest_inside(5.0, 4.5)
    assert map_walls._inside(x, y, lounge.outline)
    assert math.hypot(x - 5.0, y - 4.5) < 2.0
    # A room too thin to go that far into: as far in as there is room for.
    sliver = map_walls.Room("Gap", ((0.0, 0.0), (5.0, 0.0), (5.0, 0.2), (0.0, 0.2)), (2.5, 0.1))
    x, y = sliver.nearest_inside(2.0, 3.0)
    assert (x, y) == pytest.approx((2.0, 0.1375))
    # No inside at all: the nearest point of its edge.
    line = map_walls.Room("Line", ((0.0, 0.0), (4.0, 0.0)), (2.0, 0.0))
    assert line.nearest_inside(1.0, 2.0) == (1.0, 0.0)
    dot = map_walls.Room("Dot", ((1.0, 1.0),), (1.0, 1.0))
    assert dot.nearest_inside(3.0, 1.0) == (1.0, 1.0)


def test_floors_without_a_name_or_with_the_same_name_are_told_apart():
    house = fml_house()
    house["floors"][1]["name"] = "Ground"
    house["floors"][2] = {"designs": [{"walls": [_wall((0, 0), (100, 0))]}]}  # walls only, and no name
    names = [floor.name for floor in parse_fml(json.dumps(house))]
    assert names == ["Ground", "Ground (2)", "Floor 3"]
    assert parse_fml(json.dumps(house))[2].rooms == ()


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("<fml/>", "not an FML floor plan"),
        ("[1, 2]", "no list of floors"),
        ('{"floors": "two"}', "no list of floors"),
        ('{"floors": []}', "no walls or rooms"),
        ('{"floors": [{"designs": [{"walls": [{"a": {"x": 1}}]}]}]}', "cannot read"),
        ('{"floors": [{"designs": [{"areas": [{"poly": [{"x": "wide", "y": 0}]}]}]}]}', "cannot read"),
    ],
)
def test_files_that_are_not_a_scan_are_refused_in_plain_words(text, says):
    with pytest.raises(WallsError, match=says):
        parse_fml(text)


def test_reading_from_disk(tmp_path, monkeypatch):
    file = tmp_path / "home.fml"
    file.write_text(fml_text())
    assert [floor.name for floor in load_walls(file)] == ["Ground", "First"]
    with pytest.raises(WallsError, match="cannot be read"):
        load_walls(tmp_path / "gone.fml")
    monkeypatch.setattr(map_walls, "MAX_BYTES", 100)
    with pytest.raises(WallsError, match="far more than a floor plan"):
        load_walls(file)


def test_names_are_compared_without_case_or_punctuation():
    assert plain("Master-Bath") == plain(" master  bath ") == "master bath"


def test_a_scanned_floor_is_paired_by_its_rooms_then_by_its_name():
    ground, first = parse_fml(fml_text())
    areas = {"kitchen": "main", "LOUNGE": "main", "Bedroom": "up", "Workshop": None}
    floors = {"Main Floor": "main", "Upstairs": "up", "First": "attic"}
    assert match_floor(ground, areas, floors) == "main"
    assert match_floor(first, areas, floors) == "up"  # its room decides, though a floor has its very name
    assert match_floor(first, {}, floors) == "attic"  # no room is a known area: the name decides
    assert match_floor(ground, {}, floors) is None
    # Rooms that pull both ways settle nothing; an area on no floor says nothing.
    assert match_floor(ground, {"Kitchen": "main", "Lounge": "up"}, {"ground": "cellar"}) == "cellar"
    assert match_floor(ground, {"Kitchen": None}, {}) is None

    assert matched_rooms(ground, ["kitchen", "Hall"]) == (["Kitchen"], ["Lounge"])


def test_a_signal_goes_through_walls_and_not_through_their_doors():
    floor = ScannedFloor(
        "Ground",
        (),
        (
            Wall(4.0, 0.0, 4.0, 6.0, 0.1),  # between two rooms, with a door and a window in it
            Wall(4.0, 6.0, 4.0, 0.0, 0.1),  # the same wall, brought along by the other room
            Wall(0.0, 3.0, 4.0, 3.0, 0.1),
            Wall(2.0, 2.0, 2.0, 2.0, 0.1),  # no length: not a wall
        ),
        (
            Opening("door", 4.0, 1.0, 4.0, 2.0),
            Opening("window", 4.0, 5.5, 4.0, 7.0),  # runs past the wall's end
            Opening("door", 1.0, 3.3, 2.0, 3.3),  # near the other wall, but not in it
        ),
    )
    solid = solid_walls(floor)
    assert solid == [
        pytest.approx((4.0, 0.0, 4.0, 1.0)),
        pytest.approx((4.0, 2.0, 4.0, 5.5)),
        pytest.approx((0.0, 3.0, 4.0, 3.0)),
    ]
    proxy = (1.0, 1.5)
    assert walls_between(solid, proxy, (7.0, 2.5)) == 1  # through the wall between the rooms
    assert walls_between(solid, proxy, (7.0, 1.5)) == 0  # through its door
    assert walls_between(solid, proxy, (3.0, 1.0)) == 0  # the same room
    assert walls_between(solid, proxy, (1.0, 5.0)) == 1
    assert walls_between(solid, proxy, (7.0, 5.9)) == 2
    assert walls_between(solid, (1.0, 5.0), (7.0, 6.5)) == 0  # through the window
    assert walls_between(solid, (1.0, 5.0), (7.0, 0.5)) == 2
    assert walls_between(solid, proxy, (-3.0, 3.5)) == 0  # past the end of a wall is not through it
    # A proxy hanging on a wall is on neither side of it: its pin may be a hand's width off either way.
    on_the_wall = (4.0 + BESIDE_WALL / 2, 4.0)
    assert walls_between(solid, on_the_wall, (1.0, 4.0)) == 0
    assert walls_between(solid, (4.0 + 2 * BESIDE_WALL, 4.0), (1.0, 4.0)) == 1


def twin_floor() -> ScannedFloor:
    """Two rooms side by side, each outlined on its own: the wall between them is there twice, 10 cm apart."""
    kitchen = [Wall(0.0, 0.0, 4.0, 0.0, 0.1), Wall(4.0, 0.0, 4.0, 6.0, 0.1), Wall(4.0, 6.0, 0.0, 6.0, 0.1)]
    lounge = [Wall(4.1, 6.0, 4.1, 0.0, 0.1), Wall(4.1, 0.0, 8.0, 0.0, 0.1), Wall(8.0, 0.0, 8.0, 6.0, 0.1)]
    return ScannedFloor(
        "Ground",
        (),
        (*kitchen, *lounge, Wall(0.0, 6.0, 0.0, 0.0, 0.1), Wall(8.0, 6.0, 4.1, 6.0, 0.1)),
        (
            Opening("door", 4.0, 1.0, 4.0, 2.0),  # the doorway between them, seen from the kitchen...
            Opening("door", 4.1, 2.0, 4.1, 1.0),  # ...and from the lounge
            Opening("entryway", 4.0, 4.0, 4.0, 5.0),  # drawn in the kitchen's wall only: the lounge's closes it
        ),
    )


def test_a_wall_between_two_rooms_drawn_from_each_side_is_one_wall():
    solid = solid_walls(twin_floor())
    between = [stretch for stretch in solid if stretch[0] in (4.0, 4.1) and stretch[2] in (4.0, 4.1)]
    assert between == [
        pytest.approx((4.0, 0.0, 4.0, 1.0)),
        pytest.approx((4.0, 2.0, 4.0, 4.0)),
        pytest.approx((4.0, 5.0, 4.0, 6.0)),
        pytest.approx((4.1, 5.0, 4.1, 4.0)),  # what the lounge's wall adds: where the kitchen's is open and it is not
    ]
    assert len(solid) == len(between) + 6  # the outside walls and the two rooms' own are all still there
    kitchen = (1.0, 3.0)
    assert walls_between(solid, kitchen, (7.0, 3.0)) == 1  # one wall between the rooms, not two
    assert walls_between(solid, kitchen, (7.0, 0.2)) == 0  # the doorway both rooms have is a gap
    assert walls_between(solid, kitchen, (7.0, 5.8)) == 1  # an opening only one of them has is not
    assert walls_between(solid, kitchen, (9.0, 3.0)) == 2  # and an outside wall counts as much as the one between
    assert walls_between(solid, kitchen, (-1.0, 3.0)) == 1

    def count(*walls: Wall) -> int:
        return len(solid_walls(ScannedFloor("Ground", (), walls, ())))

    first = Wall(0.0, 0.0, 6.0, 0.0, 0.1)
    # Side by side is: closer than TWIN_WALL, the same way to within a few degrees, and alongside for some length.
    assert count(first, Wall(0.0, TWIN_WALL - 0.01, 6.0, TWIN_WALL - 0.01, 0.1)) == 1
    assert count(first, Wall(0.0, TWIN_WALL + 0.01, 6.0, TWIN_WALL + 0.01, 0.1)) == 2
    assert count(first, Wall(1.0, 0.05, 2.0, 0.05 + math.tan(math.radians(3.0)), 0.1)) == 1
    assert count(first, Wall(1.0, 0.05, 2.0, 0.05 + math.tan(math.radians(8.0)), 0.1)) == 2
    assert count(first, Wall(6.0, 0.1, 9.0, 0.1, 0.1)) == 2  # it goes on where the first ends
    assert count(first, Wall(3.0, 0.0, 3.0, 4.0, 0.1)) == 2  # a wall that meets it
    # A second wall that runs on past the first keeps the part beyond it.
    longer = solid_walls(ScannedFloor("Ground", (), (first, Wall(8.0, 0.1, 2.0, 0.1, 0.1)), ()))
    assert longer == [pytest.approx((0.0, 0.0, 6.0, 0.0)), pytest.approx((8.0, 0.1, 6.0, 0.1))]
