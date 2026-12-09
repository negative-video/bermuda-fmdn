"""Tests for placing a device on a scanned floor: the squares, the walls between, the answer read from them."""

from __future__ import annotations

import math
from dataclasses import replace

import pytest

from custom_components.bermuda import position_grid
from custom_components.bermuda.map_calibrate import Observation
from custom_components.bermuda.map_walls import Opening, Room, ScannedFloor, Wall, solid_walls, walls_between
from custom_components.bermuda.position import (
    CORE_METERS,
    OTHER_FLOOR_SIGMA,
    Fix,
    PositionTracker,
    Reading,
    Silent,
    solve_position,
)
from tests.test_map_walls import twin_floor
from custom_components.bermuda.position_grid import (
    CELL,
    FLOOR_KNOWN_SIGMA,
    LN10,
    MARGIN,
    SHADOW_DB,
    SHADOW_NOISE_DB,
    Grid,
    GridProxy,
    Known,
    Look,
    Placed,
    _add_prior,
    _add_silence,
    build_shape,
    floor_grids,
    left_over_map,
    walls_on_the_way,
)

PROXIES = {"a": (0.5, 0.6), "b": (7.5, 0.45), "c": (0.6, 5.5), "d": (7.4, 5.6)}
WALLED = (6.0, 5.5)  # a place in the lounge with the wall between it and proxy "a"
BY_DOOR = (6.0, 4.5)  # ...and one that proxy "a" sees through the door


def _box(name: str, x1: float, y1: float, x2: float, y2: float) -> Room:
    return Room(name, ((x1, y1), (x2, y1), (x2, y2), (x1, y2)), ((x1 + x2) / 2, (y1 + y2) / 2))


def _floor(*, wall: bool = True) -> ScannedFloor:
    """An 8 x 6 m floor: a kitchen and a lounge side by side, a wall with a door between them (or none)."""
    edge = [Wall(0, 0, 8, 0, 0.1), Wall(8, 0, 8, 6, 0.1), Wall(8, 6, 0, 6, 0.1), Wall(0, 6, 0, 0, 0.1)]
    between = [Wall(4, 0, 4, 6, 0.1)] if wall else []
    door = (Opening("door", 4, 2.5, 4, 3.5),) if wall else ()
    return ScannedFloor("Ground", (_box("Kitchen", 0, 0, 4, 6), _box("Lounge", 4, 0, 8, 6)), (*edge, *between), door)


def _shape(*, wall: bool = True, proxies=PROXIES):
    return build_shape(_floor(wall=wall), [GridProxy(key, x, y) for key, (x, y) in proxies.items()])


def _heard(
    grid: Grid, point: tuple[float, float], keys=None, factor: float = 1.0, sigma: float = 0.15
) -> list[Reading]:
    """What the proxies read of a device at a point, by the grid's own model (``factor``: every distance out by it)."""
    shape = grid.shape
    square = shape.cell_at(*point)
    readings = []
    for key in keys or grid.expected:
        # The model's figure for the square the point is in, moved from the square's middle to the point itself.
        middle = math.hypot(shape.xs[square] - PROXIES[key][0], shape.ys[square] - PROXIES[key][1], CORE_METERS)
        here = math.hypot(point[0] - PROXIES[key][0], point[1] - PROXIES[key][1], CORE_METERS)
        meters = math.exp(grid.expected[key][square]) * (here / middle) ** grid.slope
        readings.append(Reading(*PROXIES[key], meters * factor, sigma=sigma, proxy=key))
    return readings


def test_a_floor_is_cut_into_squares_with_the_walls_to_each_counted():
    shape = _shape()
    assert (shape.x0, shape.y0, shape.cell) == (-MARGIN, -MARGIN, CELL)
    assert (shape.cols, shape.rows) == (math.ceil(12 / CELL), math.ceil(10 / CELL))
    assert len(shape.xs) == len(shape.ys) == shape.cols * shape.rows
    square = shape.cell_at(*WALLED)
    assert abs(shape.xs[square] - 6.0) <= CELL / 2
    assert abs(shape.ys[square] - 5.5) <= CELL / 2
    assert shape.cell_at(-2.5, 0.0) is None
    assert shape.cell_at(0.0, 9.0) is None
    assert shape.log_range["a"][square] == pytest.approx(
        math.log(math.hypot(shape.xs[square] - 0.5, shape.ys[square] - 0.6, CORE_METERS))
    )
    # Counting from a proxy to every square at once gives what counting one line at a time gives.
    solid = solid_walls(_floor())
    for key, place in PROXIES.items():
        assert shape.walls[key] == [
            float(walls_between(solid, place, there)) for there in zip(shape.xs, shape.ys, strict=True)
        ]
    # ...also where the wall between two rooms is drawn twice, once from each side.
    twin = build_shape(twin_floor(), [GridProxy(key, x, y) for key, (x, y) in PROXIES.items()])
    for key, place in PROXIES.items():
        assert twin.walls[key] == [
            float(walls_between(solid_walls(twin_floor()), place, there))
            for there in zip(twin.xs, twin.ys, strict=True)
        ]
    assert twin.walls["a"][twin.cell_at(*WALLED)] == 1.0  # one wall, not two
    assert shape.walls["a"][square] == 1.0  # through the wall between the rooms
    assert shape.walls["a"][shape.cell_at(*BY_DOOR)] == 0.0  # through its door
    assert shape.walls["d"][square] == 0.0
    assert shape.walls["a"][shape.cell_at(9.5, 5.0)] == 2.0  # out on the sidewalk: the outside wall as well
    assert shape.floors == dict.fromkeys(PROXIES, 0)


def test_a_floor_too_large_for_fine_squares_gets_larger_ones(monkeypatch):
    monkeypatch.setattr(position_grid, "MOST_CELLS", 40)
    shape = build_shape(_floor(), [])
    assert shape.cell == pytest.approx(math.sqrt(120 / 40))
    assert shape.cols * shape.rows <= 48
    assert build_shape(_floor(), [], cell=2.0, margin=0.0).cols == 4


def test_the_squares_reach_what_was_pinned_outside_the_scan():
    """A workshop across the yard was never scanned: a proxy pinned there is still a place a device can be."""
    plain = build_shape(_floor(), [])
    shape = build_shape(_floor(), [], reach=[(4.0, -9.0)])
    assert shape.y0 == pytest.approx(-9.0 - position_grid.MARGIN)
    assert (shape.x0, shape.cols) == (plain.x0, plain.cols)
    assert shape.rows > plain.rows
    near = shape.cell_at(4.0, -9.0)
    assert math.hypot(shape.xs[near] - 4.0, shape.ys[near] + 9.0) <= shape.cell

    # A pin dropped a mile off by mistake does not stretch the squares over the whole street.
    far = build_shape(_floor(), [], reach=[(4.0, -9.0 - position_grid.REACH_MOST)])
    assert (far.y0, far.rows) == (plain.y0, plain.rows)


def test_a_homes_grid_reaches_a_proxy_on_no_floor_and_a_place_put_down_outside():
    plans, levels = {"down": _floor(), "up": _floor(wall=False)}, {"down": 0, "up": 1}
    settings = {"height": 2.8, "rate": 3.0, "offsets": {}, "typical": -59.0}
    inside = floor_grids(plans, levels, [Placed("a", 1.0, 1.0, "down", 0)], [], **settings)
    workshop = Placed("workshop", 4.0, -9.0, None, None)
    out = floor_grids(plans, levels, [Placed("a", 1.0, 1.0, "down", 0), workshop], [], **settings)
    # On no floor: it may be level with either, so both floors' squares reach it.
    assert out.shapes["down"].y0 < inside.shapes["down"].y0
    assert out.shapes["up"].y0 < inside.shapes["up"].y0

    # A proxy upstairs does not stretch the squares downstairs, but a known place put down there does.
    upstairs = Placed("far", 30.0, 3.0, "up", 1)
    known = [Known(Observation("tv", "a", 12.0, -80.0, 20), 13.0, 3.0, "down")]
    out = floor_grids(plans, levels, [Placed("a", 1.0, 1.0, "down", 0), upstairs], known, **settings)
    down, same = out.shapes["down"], inside.shapes["down"]
    assert down.x0 + down.cols * down.cell < 30.0
    assert down.x0 + down.cols * down.cell > same.x0 + same.cols * same.cell
    assert out.shapes["up"].x0 + out.shapes["up"].cols * out.shapes["up"].cell >= 30.0


def test_a_proxy_on_another_floor_has_half_of_each_floors_walls_in_the_way():
    upstairs = [(2.0, 0.0, 2.0, 6.0)]  # one wall up there, where there is none down here
    here = solid_walls(_floor())
    shape = build_shape(
        _floor(),
        [GridProxy("up", 0.5, 0.6, 2.8, 1, upstairs), GridProxy("loft", 0.5, 0.6, 5.6, 2), GridProxy("a", 0.5, 0.6)],
    )
    square = shape.cell_at(*WALLED)
    assert shape.walls["a"][square] == 1.0
    assert shape.walls["up"][square] == 1.0  # half of the one down here and half of the one up there
    assert shape.walls["up"][shape.cell_at(3.0, 4.5)] == 0.5
    assert shape.walls["loft"][square] == 1.0  # a floor that was not scanned: as if it had this floor's walls
    assert shape.floors == {"up": 1, "loft": 2, "a": 0}
    assert shape.log_range["up"][square] > shape.log_range["a"][square]
    place = (shape.xs[square], shape.ys[square])
    assert walls_on_the_way(here, None, (0.5, 0.6), place) == 1.0
    assert walls_on_the_way(here, upstairs, (0.5, 0.6), place) == 1.0
    assert walls_on_the_way(here, upstairs, (0.5, 0.6), (3.0, 4.5)) == 0.5


def test_every_square_is_weighed_and_the_likely_ones_give_the_position():
    grid = Grid(_shape(wall=False), rate=3.0)
    assert grid.slope == 1.0
    fix = grid.fix(_heard(grid, (5.2, 3.9)))
    assert isinstance(fix, Fix)
    assert math.hypot(fix.x - 5.2, fix.y - 3.9) < 0.4
    assert 0.3 < fix.error < 2.0
    assert (fix.proxies, fix.silent, fix.side) == (4, 0, None)
    assert fix.misfit < 0.5
    assert fix.loudness == pytest.approx(0.0, abs=0.05)
    # Nothing to go on: no answer.
    assert grid.fix([]) is None
    assert grid.look([Reading(0.5, 0.5, 0.0, proxy="a"), Reading(0.5, 0.5, 3.0, proxy="elsewhere")]) is None
    assert grid.covers(_heard(grid, (5.2, 3.9)))
    assert not grid.covers([Reading(0.5, 0.5, 3.0, proxy="elsewhere")])


def test_walls_on_the_way_make_a_reading_mean_less_distance():
    shape = _shape()
    walled = Grid(shape, rate=3.0, open_rate=2.2, wall_db=8.0, offsets={"a": 2.0})
    assert walled.slope == pytest.approx(2.2 / 3.0)
    square = shape.cell_at(*WALLED)
    # Across open floor a device reads nearer than it is (the home's fade rate has walls folded in)...
    assert walled.expected["d"][square] == pytest.approx(2.2 / 3.0 * shape.log_range["d"][square])
    # ...behind a wall farther by the wall's loss, and a proxy whose correction the model has differently by that.
    assert walled.expected["a"][square] == pytest.approx(
        2.2 / 3.0 * shape.log_range["a"][square] + LN10 / 30.0 * (8.0 + 2.0)
    )
    point = (6.3, 5.6)
    readings = _heard(walled, point)
    with_walls = walled.fix(readings)
    assert math.hypot(with_walls.x - point[0], with_walls.y - point[1]) < 0.5
    # The same readings with no walls counted: the two proxies behind the wall push the device away from them.
    without = Grid(shape, rate=3.0).fix(readings)
    assert math.hypot(without.x - point[0], without.y - point[1]) > 0.8


def test_a_story_between_and_what_is_left_over_shift_what_a_square_reads():
    shape = build_shape(_floor(), [GridProxy("up", 0.5, 0.5, 2.8, 1), GridProxy("a", 0.5, 0.5)])
    square = shape.cell_at(2.0, 2.0)
    louder = [0.0] * len(shape.xs)
    louder[square] = 5.0
    grid = Grid(shape, rate=3.0, open_rate=3.0, floor_db=9.0, shifts={"a": louder})
    assert grid.expected["up"][square] == pytest.approx(shape.log_range["up"][square] + LN10 / 30.0 * 9.0)
    # Heard 5 dB louder there than the model has it: a device there reads nearer by that.
    assert grid.expected["a"][square] == pytest.approx(shape.log_range["a"][square] - LN10 / 30.0 * 5.0)
    assert grid.expected["a"][square + 1] == pytest.approx(shape.log_range["a"][square + 1])
    # A proxy on another floor counts for less; less so once the floor's loss is part of the model.
    assert grid.floor_sigma == FLOOR_KNOWN_SIGMA < OTHER_FLOOR_SIGMA
    assert Grid(shape, rate=3.0).floor_sigma == OTHER_FLOOR_SIGMA
    through = [Reading(0.5, 0.5, 4.0, 2.8, True, sigma=0.2, proxy="up")]
    assert Grid(shape, rate=3.0).fix(through).error > Grid(shape, rate=3.0, open_rate=3.0).fix(through).error


def _row() -> Grid:
    """Two proxies in a row across the middle of the floor: they cannot tell one side of the row from the other."""
    return Grid(_shape(wall=False, proxies={"a": (2.0, 3.0), "b": (6.0, 3.0)}), rate=3.0)


def _row_heard(point: tuple[float, float], sigma: float = 0.15) -> list[Reading]:
    return [
        Reading(x, y, math.hypot(point[0] - x, point[1] - y, CORE_METERS), sigma=sigma, proxy=key)
        for key, (x, y) in {"a": (2.0, 3.0), "b": (6.0, 3.0)}.items()
    ]


def test_two_places_that_fit_alike_are_reported_as_two():
    grid = _row()
    readings = _row_heard((4.0, 5.5))  # its mirror image in the row is (4, 0.5)
    fix = grid.fix(readings)
    assert fix.ambiguous
    assert (fix.x, fix.y) == (pytest.approx(4.0, abs=0.4), pytest.approx(3.0, abs=0.4))
    assert fix.side[0] == pytest.approx(4.0, abs=0.5)
    assert abs(fix.side[1] - 3.0) == pytest.approx(2.5, abs=0.6)
    assert fix.error > 2.0  # it reaches both
    # Known to have been on one side a moment ago: that side it is.
    settled = grid.fix(readings, (4.0, 5.5, 1.0))
    assert not settled.ambiguous
    assert (settled.x, settled.y) == (pytest.approx(4.0, abs=0.4), pytest.approx(5.5, abs=0.5))
    assert settled.error < fix.error
    # Known to have been on one side or the other: still either.
    still = grid.fix(readings, (4.0, 5.5, 1.0), other=(4.0, 0.5))
    assert still.ambiguous
    # A rough look does not ask: one place, in the middle.
    rough = grid.look(readings).fix(rough=True)
    assert not rough.ambiguous
    assert rough.y == pytest.approx(3.0, abs=0.4)


def test_a_proxy_that_hears_nothing_tips_the_scales():
    grid = Grid(_shape(wall=False, proxies={"a": (2.0, 3.0), "b": (6.0, 3.0), "quiet": (4.0, 0.5)}), rate=3.0)
    readings = _row_heard((4.0, 5.5), sigma=0.3)
    assert grid.fix(readings).ambiguous
    listening = Silent(4.0, 0.5, 2.5, 0.8, proxy="quiet")
    fix = grid.fix(readings, silent=[listening, Silent(1.0, 1.0, 2.5, 0.8, proxy="unknown"), Silent(4.0, 0.5, 0.0)])
    assert fix.silent == 1
    assert not fix.ambiguous
    assert fix.y > 3.7  # not beside the proxy that would have heard it
    # Readings that contradict each other are off for a reason the grid does not know, and the reach with them.
    muddled = [*readings, Reading(2.0, 3.0, 0.4, sigma=0.2, proxy="a"), Reading(2.0, 3.0, 9.0, sigma=0.2, proxy="a")]
    assert grid.fix(muddled, silent=[listening]).silent == 0


def test_many_proxies_that_hear_nothing_do_not_outvote_the_ones_that_hear(monkeypatch):
    # Three proxies around the device measure it exactly; six more, close by on one side, hear nothing.
    hearing = {"a": (1.0, 1.0), "b": (7.0, 1.0), "c": (4.0, 5.5)}
    truth = (4.375, 3.625)  # the middle of a square
    quiet = {f"q{n}": (truth[0] - 0.6 - 0.5 * (n // 3), truth[1] - 1.0 + n % 3) for n in range(6)}
    grid = Grid(_shape(wall=False, proxies={**hearing, **quiet}), rate=3.0)
    readings = [
        Reading(x, y, math.hypot(truth[0] - x, truth[1] - y, CORE_METERS), sigma=0.15, proxy=key)
        for key, (x, y) in hearing.items()
    ]
    silent = [Silent(x, y, 3.0, proxy=key) for key, (x, y) in quiet.items()]
    before = (truth[0] + 0.3, truth[1] - 0.2, 1.5)  # about where it was a moment ago, as a tracker has it
    alone = grid.fix(readings, before)
    assert math.hypot(alone.x - truth[0], alone.y - truth[1]) < 0.5
    look = grid.look(readings, silent=silent)
    assert (look.silent, look.trust) == (6, 1.0)
    fix = look.fix(before)
    assert fix.silent == 6
    assert math.hypot(fix.x - truth[0], fix.y - truth[1]) < 1.0
    assert math.hypot(fix.x - alone.x, fix.y - alone.y) < 0.5
    # Each taken at its word and nobody asking the readings afterward, they push it a room's width away.
    cost = _add_prior(look.cost, grid.shape.xs, grid.shape.ys, before, None)
    pushed, _fit = look._read(_add_silence(cost, look.hush, look.trust, 1.0), 6, rough=False)
    assert math.hypot(pushed.x - truth[0], pushed.y - truth[1]) > 1.5
    # With no tries left for trusting silence less, the readings' own position stands.
    monkeypatch.setattr(position_grid, "SILENT_TRIES", 1)
    assert look.fix(before) == alone


def test_a_lesser_patch_far_off_widens_the_radius_and_does_not_move_the_answer():
    shape = _shape(wall=False)
    here, there = shape.cell_at(2.0, 3.0), shape.cell_at(6.0, 3.0)
    cost = [50.0] * len(shape.xs)
    for square, low in ((here, 0.0), (there, 3.0)):  # the second place about a fifth as likely as the first
        for near in (square - 1, square, square + 1, square - shape.cols, square + shape.cols):
            cost[near] = low + (0.0 if near == square else 1.0)
    look = Look(shape, cost, [0.0] * len(cost), [0.1] * len(cost), 3, 0, 0.2)
    fix = look.fix()
    assert not fix.ambiguous
    assert math.hypot(fix.x - shape.xs[here], fix.y - shape.ys[here]) < 0.2
    assert 1.0 < fix.error < 3.0  # far more than the patch it is in
    assert fix.loudness == pytest.approx(0.3)
    # With the two alike it is two places; with one alone, one place and a small radius.
    cost[there] -= 3.0
    assert Look(shape, cost, [0.0] * len(cost), [0.0] * len(cost), 3, 0, 0.0).fix().ambiguous
    alone = [50.0] * len(shape.xs)
    alone[here] = 0.0
    one = Look(shape, alone, [8.0] * len(cost), [0.0] * len(cost), 2, 0, 0.0).fix()
    assert (one.x, one.y) == (shape.xs[here], shape.ys[here])
    assert one.misfit == 2.0
    assert one.error == pytest.approx(shape.cell / 2 * 2.0)  # never finer than a square; wider for the misfit


def test_a_quiet_device_is_placed_right_and_said_to_be_quiet():
    grid = Grid(_shape(wall=False), rate=3.0)
    point = (5.0, 2.0)
    fix = grid.fix(_heard(grid, point, factor=1.3))
    assert math.hypot(fix.x - point[0], fix.y - point[1]) < 0.7
    assert fix.loudness == pytest.approx(math.log(1.3), abs=0.12)
    # Two proxies cannot tell quiet from far: what is known of its loudness is taken out and reported as it was.
    known = grid.fix(_heard(grid, point, keys=["a", "b"], factor=1.3), loudness=(math.log(1.3), 0.05))
    assert known.loudness == pytest.approx(math.log(1.3), abs=0.001)
    unknown = grid.fix(_heard(grid, point, keys=["a", "b"], factor=1.3))
    assert unknown.loudness == 0.0


def test_a_tracker_follows_a_device_on_a_grid():
    grid = Grid(_shape(), rate=3.0, open_rate=2.2, wall_db=6.0)
    tracker = PositionTracker()
    first = tracker.update(_heard(grid, (1.5, 4.0)), 100.0, grid=grid)
    assert math.hypot(first.x - 1.5, first.y - 4.0) < 0.6
    # Still there: the earlier position steadies it.
    again = tracker.update(_heard(grid, (1.5, 4.0)), 102.0, grid=grid)
    assert math.hypot(again.x - first.x, again.y - first.y) < 0.3
    # Gone to the other room: it is let go.
    moved = tracker.update(_heard(grid, (6.5, 1.5)), 110.0, grid=grid)
    assert math.hypot(moved.x - 6.5, moved.y - 1.5) < 1.0
    # A proxy the grid does not know (pinned since it was built): the search is used instead, as with no grid.
    stranger = [*_heard(grid, (6.5, 1.5)), Reading(4.0, 3.0, 2.9, proxy="new")]
    fallback = PositionTracker()
    assert fallback.update(stranger, 100.0, grid=grid) == solve_position(stranger)


def test_the_circle_on_a_grid_is_never_smaller_than_the_readings_alone_justify():
    # A device lying still in the lounge, proxy "b" reading it 6 dB low every time.
    grid = Grid(_shape(wall=False), rate=3.0)
    truth = (5.2, 3.9)
    heard = _heard(grid, truth)
    heard[1] = replace(heard[1], distance=heard[1].distance * 10 ** (6.0 / 30.0))
    single = grid.look(heard).fix(rough=True)
    assert grid.fix(heard).error == single.error  # one patch of likely squares: looked at closely or not
    tracker = PositionTracker()
    for step in range(120):
        fix = tracker.update(heard, 2.0 * step, grid=grid)
        assert fix.error >= single.error
    assert tracker.sure < 0.8 * single.error  # what the next fix leans on has narrowed, the circle has not
    assert tracker.least == single.error == fix.error


def test_what_is_left_over_at_known_places_is_filled_in_around_them():
    xs, ys = [2.0, 2.5, 4.0, 12.0], [3.0, 3.0, 3.0, 3.0]
    assert left_over_map([], xs, ys) == [0.0] * 4
    one = left_over_map([(2.0, 3.0, 6.0)], xs, ys)
    # At the place itself most of it is believed (one place's figure is only so sure), fading with distance.
    assert one[0] == pytest.approx(6.0 * SHADOW_DB**2 / (SHADOW_DB**2 + SHADOW_NOISE_DB**2))
    assert one[0] > one[1] > one[2] > one[3]
    assert one[3] == pytest.approx(0.0, abs=1e-3)
    # Two places side by side that say the same are believed more, and are not added up.
    two = left_over_map([(2.0, 3.0, 6.0), (2.1, 3.0, 6.0)], xs, ys)
    assert one[0] < two[0] < 6.0
    # Each side of the floor keeps its own.
    both = left_over_map([(2.0, 3.0, 6.0), (12.0, 3.0, -4.0)], xs, ys)
    assert both[0] == pytest.approx(one[0], abs=0.01)
    assert both[3] < -2.0


def _known(model: dict[str, float], floor: str = "down", count: int = 20) -> list[Known]:
    """What four proxies hear of a phone set down on twelve spots, in a home with the given wall loss."""
    solid = solid_walls(_floor())
    known = []
    for number in range(12):
        x, y = 0.8 + 6.4 * (number % 4) / 3, 0.8 + 4.4 * (number // 4) / 2
        for key, place in PROXIES.items():
            meters = math.hypot(x - place[0], y - place[1])
            walls = walls_between(solid, place, (x, y))
            rssi = -59.0 - 10 * model["rate"] * math.log10(max(meters, 0.3)) - model["wall_db"] * walls
            if key == "b" and number == 5:
                rssi += 6.0  # heard louder than the model has it at one spot
            known.append(Known(Observation("phone", key, meters, rssi, count), x, y, floor))
    return known


def test_a_homes_grids_come_with_the_wall_model_its_known_places_give():
    plans = {"down": _floor(), "up": _floor(wall=False)}
    levels = {"down": 0, "up": 1}
    proxies = [Placed(key, x, y, "down", 0) for key, (x, y) in PROXIES.items()]
    proxies += [
        Placed("landing", 4.0, 3.0, "up", 1),
        Placed("loft", 4.0, 3.0, "attic", 2),
        Placed("lost", 1.0, 1.0, None, None),
    ]
    settings = {"height": 2.8, "rate": 3.0, "offsets": {"a": 1.0}, "typical": -59.0}

    plain = floor_grids(plans, levels, proxies, [], **settings)
    assert plain.model is None
    assert set(plain.grids) == set(plain.shapes) == {"down", "up"}
    assert plain.grids["down"].slope == 1.0
    assert plain.shapes["down"].floors == {"a": 0, "b": 0, "c": 0, "d": 0, "landing": 1, "loft": 2, "lost": 0}
    assert plain.shapes["up"].floors["a"] == 1
    square = plain.shapes["up"].cell_at(*WALLED)
    assert plain.shapes["up"].walls["a"][square] == 0.5  # half of downstairs' wall
    assert plain.shapes["down"].walls["loft"][square] == 0.0

    truth = {"rate": 2.2, "wall_db": 7.0}
    known = [
        *_known(truth),
        *_known(truth, floor="garage")[:4],  # a floor that was not scanned: its walls are not known
        Known(Observation("phone", "gone", 3.0, -70.0, 20), 1.0, 1.0, "down"),  # a proxy no longer on the plan
        Known(Observation("phone", "a", 3.0, -70.0, 2), 1.0, 1.0, "down"),  # heard too seldom to count
    ]
    built = floor_grids(plans, levels, proxies, known, shapes=plain.shapes, **settings)
    assert built.shapes["down"] is plain.shapes["down"]  # the slow part is not done again
    assert built.model.rate == pytest.approx(2.2, abs=0.05)
    assert built.model.wall_db == pytest.approx(7.0, abs=1.2)  # held toward what walls usually cost
    assert len(built.model.left_over) == 48
    down = built.grids["down"]
    assert down.slope == pytest.approx(built.model.rate / 3.0)
    # The spot where one proxy heard the phone louder than the model has it: a device there reads nearer at
    # it (by a little: the spots around it, where nothing was left over, have their say too).
    flat = floor_grids(plans, levels, proxies, known, shapes=plain.shapes, left_over=False, **settings)
    spot = down.shape.cell_at(0.8 + 6.4 / 3, 0.8 + 2.2)
    assert down.expected["b"][spot] < flat.grids["down"].expected["b"][spot] - 0.03
    far = down.shape.cell_at(7.0, 5.5)
    assert down.expected["b"][far] == pytest.approx(flat.grids["down"].expected["b"][far], abs=0.05)
    # Upstairs nothing was put down: the model holds there as it is.
    assert built.grids["up"].expected["b"] == flat.grids["up"].expected["b"]
