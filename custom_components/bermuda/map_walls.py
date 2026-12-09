"""
A scanned floor plan behind the map: the walls, rooms, doors and windows of each floor.

Room-scanning apps (RoomScan LiDAR, magicplan, Floorplanner and others) can export a home as an
FML file: JSON holding every floor with its walls as lines, its rooms as named outlines and the
doors and windows along each wall, all in centimeters. This module reads such a file into plain
shapes in meters, which the map picture then draws behind a floor's proxies and devices. Unlike
a picture of a floor plan, the scale is known and the rooms have names.

**One set of coordinates.** Every floor of a file is moved by the same amount, so that the
top-left corner of everything scanned is at (0, 0). Floors that line up in the scan therefore
still line up here; a floor can afterward be moved on its own (``ScannedFloor.moved``) when the
app placed it apart from the others.

**Which floor is which.** A file names its floors freely ("1st Floor"), so ``match_floor`` pairs
a scanned floor with a Home Assistant floor by the rooms on it: the floor most of its room names
belong to, or failing that the floor of the same name.

Pure geometry and parsing, no Home Assistant imports: the caller checks that the path may be read.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

MAX_BYTES = 5_000_000  # a whole house is tens of kilobytes; this only keeps a wrong file from being swallowed
CENTIMETERS = 0.01  # FML lengths are centimeters
MIN_ROOM_CORNERS = 3
LABEL_GRID = 14  # a room's name is put at the best of this many squared candidate points
LABEL_NEARLY = 0.85  # candidates with this share of the most space count as equally good
OPENING_KINDS = ("door", "entryway", "window")
INSIDE_MARGIN = 0.25  # meters from the wall a place is put that is moved into a room
ON_WALL = 0.05  # meters: an opening this close to a wall's line is in that wall
SAME_WALL = 0.02  # meters: two stretches of wall whose ends are this close are one stretch drawn twice
# A scan outlines every room on its own, so the wall between two rooms is in it twice: two stretches
# side by side, a wall's thickness apart. Closer than this, and running the same way to within
# about five degrees, they are one wall.
TWIN_WALL = 0.25  # meters
TWIN_SLANT = math.sin(math.radians(5.0))
BESIDE_WALL = 0.3  # meters: a wall this close to a proxy is the one it hangs on, whichever side its pin is
_WORDS = re.compile(r"[^a-z0-9]+")


class WallsError(ValueError):
    """The file cannot be used; the message says why in plain words."""


@dataclass(frozen=True)
class Room:
    """A room: its name and its outline, corner by corner, in meters."""

    name: str
    outline: tuple[tuple[float, float], ...]
    label: tuple[float, float]  # where the name is best written: the point furthest from every wall

    def nearest_inside(self, x: float, y: float, margin: float = INSIDE_MARGIN) -> tuple[float, float]:
        """
        The place in the room nearest to a point: the point itself, or just inside the nearest wall.

        "Just inside" is ``margin`` from the wall, less where the room is too narrow for that there.
        """
        if _inside(x, y, self.outline):
            return (x, y)
        nearest = (math.inf, x, y, 0.0, 0.0)
        for (ax, ay), (bx, by) in zip(self.outline, self.outline[1:] + self.outline[:1], strict=True):
            length_squared = (bx - ax) ** 2 + (by - ay) ** 2
            along = ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / length_squared if length_squared else 0.0
            along = min(max(along, 0.0), 1.0)
            wx, wy = ax + along * (bx - ax), ay + along * (by - ay)
            nearest = min(nearest, (math.hypot(x - wx, y - wy), wx, wy, bx - ax, by - ay))
        _, wx, wy, ex, ey = nearest
        length = math.hypot(ex, ey)
        to_label = math.hypot(self.label[0] - wx, self.label[1] - wy)
        steps = (margin, margin / 2, margin / 4)
        # Straight in from the wall, on whichever side the room is. That ends up a step from the wall,
        # unless it is past the room's other side: then a shorter step.
        for step in steps if length else ():
            for dx, dy in ((-ey / length, ex / length), (ey / length, -ex / length)):
                inside = (wx + step * dx, wy + step * dy)
                if _inside(*inside, self.outline) and _to_edge(*inside, self.outline) >= step * 0.7:
                    return inside
        # At a corner neither way is inside: toward the room's middle.
        for step in steps if to_label else ():
            inside = (wx + step * (self.label[0] - wx) / to_label, wy + step * (self.label[1] - wy) / to_label)
            if _inside(*inside, self.outline):
                return inside
        return (wx, wy)


@dataclass(frozen=True)
class Wall:
    """A wall as the line along its middle, and how thick it is (meters)."""

    x1: float
    y1: float
    x2: float
    y2: float
    thickness: float


@dataclass(frozen=True)
class Opening:
    """A door, an open entryway or a window: the stretch of a wall it takes up."""

    kind: str
    x1: float
    y1: float
    x2: float
    y2: float


@dataclass(frozen=True)
class ScannedFloor:
    """One floor of a scan."""

    name: str
    rooms: tuple[Room, ...]
    walls: tuple[Wall, ...]
    openings: tuple[Opening, ...]
    corner: tuple[float, float] = (0.0, 0.0)  # the place in the file's own coordinates that was made (0, 0)

    def points(self) -> list[tuple[float, float]]:
        """Every corner and wall end on the floor."""
        points = [corner for room in self.rooms for corner in room.outline]
        points += [end for wall in self.walls for end in ((wall.x1, wall.y1), (wall.x2, wall.y2))]
        return points

    def bounds(self) -> tuple[float, float, float, float]:
        """The box around everything on the floor: left, top, right, bottom."""
        xs, ys = zip(*self.points(), strict=True)
        return (min(xs), min(ys), max(xs), max(ys))

    def room_at(self, x: float, y: float) -> Room | None:
        """The room a place is in, if it is in one."""
        return next((room for room in self.rooms if _inside(x, y, room.outline)), None)

    def moved(self, dx: float, dy: float) -> ScannedFloor:
        """The same floor, shifted by ``(dx, dy)`` meters (and every number rounded to the millimeter)."""

        def at(x: float, y: float) -> tuple[float, float]:
            return (round(x + dx, 3), round(y + dy, 3))

        return ScannedFloor(
            self.name,
            tuple(
                replace(room, outline=tuple(at(*corner) for corner in room.outline), label=at(*room.label))
                for room in self.rooms
            ),
            tuple(Wall(*at(w.x1, w.y1), *at(w.x2, w.y2), w.thickness) for w in self.walls),
            tuple(Opening(o.kind, *at(o.x1, o.y1), *at(o.x2, o.y2)) for o in self.openings),
            self.corner,
        )

    def anchored(self, corner: tuple[float, float]) -> ScannedFloor:
        """
        The same floor with another place of the file as its (0, 0).

        A scan that grew upward or to the left has a new top-left corner. Anchored to the corner
        it had before, every wall is where it was drawn then, and what was put down on the drawing
        (pins, fixed devices, spots) still sits right; the new rooms are left of or above zero.
        """
        if corner == self.corner:
            return self
        return replace(self.moved(self.corner[0] - corner[0], self.corner[1] - corner[1]), corner=corner)

    def drawing(self) -> dict[str, Any]:
        """The floor as plain lists and numbers, for the map snapshot and the picture."""
        return {
            "name": self.name,
            "bounds": list(self.bounds()),
            "rooms": [
                {"name": room.name, "outline": [list(corner) for corner in room.outline], "label": list(room.label)}
                for room in self.rooms
            ],
            "walls": [[w.x1, w.y1, w.x2, w.y2, w.thickness] for w in self.walls],
            "openings": [{"kind": o.kind, "line": [o.x1, o.y1, o.x2, o.y2]} for o in self.openings],
        }


# --- geometry -----------------------------------------------------------------


def _inside(x: float, y: float, outline: tuple[tuple[float, float], ...]) -> bool:
    """Whether a point is inside an outline (a ray to the right crosses its edge an odd number of times)."""
    inside = False
    for (ax, ay), (bx, by) in zip(outline, outline[1:] + outline[:1], strict=True):
        if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
            inside = not inside
    return inside


def _to_edge(x: float, y: float, outline: tuple[tuple[float, float], ...]) -> float:
    """How far a point is from the nearest stretch of an outline."""
    return min(
        (
            _to_stretch(x, y, ax, ay, bx, by)
            for (ax, ay), (bx, by) in zip(outline, outline[1:] + outline[:1], strict=True)
        ),
        default=math.inf,
    )


def solid_walls(floor: ScannedFloor) -> list[tuple[float, float, float, float]]:
    """
    The stretches of wall a radio signal has to go through: every wall, less its doors and windows.

    Each is ``(x1, y1, x2, y2)``. A wall drawn twice (two rooms each bringing their own) is kept once,
    whether the two lie on top of each other or side by side (``_beside_none``): a line through
    the wall between two rooms goes through one wall, as one through an outside wall does.
    """
    solid: list[tuple[float, float, float, float]] = []
    for wall in floor.walls:
        ex, ey = wall.x2 - wall.x1, wall.y2 - wall.y1
        length = math.hypot(ex, ey)
        if length <= 0:
            continue
        ux, uy = ex / length, ey / length
        gaps = []
        for o in floor.openings:
            ends = [(o.x1, o.y1), (o.x2, o.y2)]
            # An opening belongs to the wall whose line both its ends are on.
            if any(abs((x - wall.x1) * uy - (y - wall.y1) * ux) > ON_WALL for x, y in ends):
                continue
            along = sorted((x - wall.x1) * ux + (y - wall.y1) * uy for x, y in ends)
            if along[1] > 0 and along[0] < length:
                gaps.append((max(along[0], 0.0), min(along[1], length)))
        at = 0.0
        for start, end in [*sorted(gaps), (length, length)]:
            if start - at > SAME_WALL:
                stretch = (wall.x1 + at * ux, wall.y1 + at * uy, wall.x1 + start * ux, wall.y1 + start * uy)
                twice = any(
                    max(map(abs, (a - b for a, b in zip(stretch, other, strict=True)))) <= SAME_WALL
                    or max(map(abs, (a - b for a, b in zip(stretch, (*other[2:], *other[:2]), strict=True))))
                    <= SAME_WALL
                    for other in solid
                )
                if not twice:
                    solid.extend(_beside_none(stretch, solid))
            at = max(at, end)
    return solid


def _beside_none(
    stretch: tuple[float, float, float, float], solid: Sequence[tuple[float, float, float, float]]
) -> list[tuple[float, float, float, float]]:
    """
    The parts of a stretch of wall that do not run alongside a stretch already kept (``solid``).

    Alongside: within TWIN_WALL of it and the same way to within TWIN_SLANT. What is left of the
    second of two such walls is where the first has an opening that the second does not: that
    stays closed, and a doorway both have stays open.
    """
    x1, y1, x2, y2 = stretch
    length = math.hypot(x2 - x1, y2 - y1)
    ux, uy = (x2 - x1) / length, (y2 - y1) / length
    covered = []
    for ox1, oy1, ox2, oy2 in solid:
        if abs(ux * (oy2 - oy1) - uy * (ox2 - ox1)) > TWIN_SLANT * math.hypot(ox2 - ox1, oy2 - oy1):
            continue
        # Where the other stretch's ends are along this one, and how far to the side of it.
        (a1, d1), (a2, d2) = sorted(
            ((x - x1) * ux + (y - y1) * uy, (x - x1) * uy - (y - y1) * ux) for x, y in ((ox1, oy1), (ox2, oy2))
        )
        start, end = max(a1, 0.0), min(a2, length)
        if end - start <= SAME_WALL:
            continue  # end to end, or nowhere near
        aside = max(abs(d1 + (d2 - d1) * (at - a1) / (a2 - a1)) for at in (start, end))
        if aside < TWIN_WALL:
            covered.append((start, end))
    left, at = [], 0.0
    for start, end in [*sorted(covered), (length, length)]:
        if start - at > SAME_WALL:
            left.append((x1 + at * ux, y1 + at * uy, x1 + start * ux, y1 + start * uy))
        at = max(at, end)
    return left


def walls_between(
    solid: Sequence[tuple[float, float, float, float]], proxy: tuple[float, float], place: tuple[float, float]
) -> int:
    """
    How many walls the straight line from a proxy to a place goes through (``solid``: see ``solid_walls``).

    A wall right beside the proxy (within BESIDE_WALL) is left out. Proxies hang on walls and sit
    in outlets, and a pin put down a hand's width off would otherwise put one on the wrong side of
    its own wall, with a wall too many, or one too few, to everywhere.
    """
    px, py = proxy
    cx, cy = place
    count = 0
    for x1, y1, x2, y2 in solid:
        ex, ey = x2 - x1, y2 - y1
        proxy_side = ex * (py - y1) - ey * (px - x1)
        place_side = ex * (cy - y1) - ey * (cx - x1)
        if proxy_side * place_side >= 0:
            continue  # both on one side of the wall's line
        # ...and the wall's two ends on either side of the line from the proxy to the place.
        rx, ry = cx - px, cy - py
        if (rx * (y1 - py) - ry * (x1 - px)) * (rx * (y2 - py) - ry * (x2 - px)) > 0:
            continue
        if _to_stretch(px, py, x1, y1, x2, y2) < BESIDE_WALL:
            continue
        count += 1
    return count


def _to_stretch(x: float, y: float, ax: float, ay: float, bx: float, by: float) -> float:
    """How far a point is from a stretch of line."""
    length_squared = (bx - ax) ** 2 + (by - ay) ** 2
    along = ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / length_squared if length_squared else 0.0
    along = min(max(along, 0.0), 1.0)
    return math.hypot(x - (ax + along * (bx - ax)), y - (ay + along * (by - ay)))


def label_point(outline: tuple[tuple[float, float], ...]) -> tuple[float, float]:
    """
    Where to write a room's name: inside the room, with as much space around it as there is.

    The middle of an L-shaped room can lie outside the room, so candidate points on a grid over
    the room are tried instead. Of those with (nearly) the most space around them, the one nearest
    the middle of the room's box is taken, which in a plain rectangle is its center.
    """
    xs, ys = zip(*outline, strict=True)
    left, top, width, height = min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)
    middle = (left + width / 2, top + height / 2)
    spaced = []
    for i in range(LABEL_GRID):
        for j in range(LABEL_GRID):
            x, y = left + width * (i + 0.5) / LABEL_GRID, top + height * (j + 0.5) / LABEL_GRID
            if _inside(x, y, outline):
                spaced.append((_to_edge(x, y, outline), (x, y)))
    if not spaced:
        return (round(middle[0], 3), round(middle[1], 3))
    most = max(space for space, _point in spaced)
    roomy = [point for space, point in spaced if space >= LABEL_NEARLY * most]
    best = min(roomy, key=lambda point: math.dist(point, middle))
    return (round(best[0], 3), round(best[1], 3))


# --- reading a file -----------------------------------------------------------


def _point(raw: Any) -> tuple[float, float]:
    return (float(raw["x"]) * CENTIMETERS, float(raw["y"]) * CENTIMETERS)


def _read_floor(raw: dict[str, Any], number: int) -> ScannedFloor | None:
    """One floor of an FML file, in the file's own coordinates (meters); None when nothing is drawn on it."""
    designs = [design for design in raw.get("designs") or () if isinstance(design, dict)]
    design = next((d for d in designs if d.get("walls") or d.get("areas")), None)
    if design is None:
        return None
    rooms = []
    for area in design.get("areas") or ():
        outline: list[tuple[float, float]] = []
        for corner in area.get("poly") or ():
            point = _point(corner)
            if not outline or math.dist(point, outline[-1]) > CENTIMETERS:
                outline.append(point)
        if len(outline) > 1 and math.dist(outline[0], outline[-1]) <= CENTIMETERS:
            outline.pop()
        if len(outline) >= MIN_ROOM_CORNERS:
            rooms.append(Room(str(area.get("name") or "").strip(), tuple(outline), (0.0, 0.0)))
    walls, openings = [], []
    for wall in design.get("walls") or ():
        (ax, ay), (bx, by) = _point(wall["a"]), _point(wall["b"])
        length = math.hypot(bx - ax, by - ay)
        if length <= CENTIMETERS:
            continue
        walls.append(Wall(ax, ay, bx, by, float(wall.get("thickness") or 10.0) * CENTIMETERS))
        for opening in wall.get("openings") or ():
            kind = str(opening.get("type") or "")
            if kind not in OPENING_KINDS:
                continue
            middle = float(opening.get("t", 0.5))
            half = float(opening.get("width") or 0.0) * CENTIMETERS / 2 / length
            start, end = max(middle - half, 0.0), min(middle + half, 1.0)
            if end > start:
                openings.append(
                    Opening(
                        kind,
                        ax + (bx - ax) * start,
                        ay + (by - ay) * start,
                        ax + (bx - ax) * end,
                        ay + (by - ay) * end,
                    )
                )
    if not rooms and not walls:
        return None
    name = str(raw.get("name") or "").strip() or f"Floor {number}"
    return ScannedFloor(name, tuple(rooms), tuple(walls), tuple(openings))


def parse_fml(text: str | bytes) -> list[ScannedFloor]:
    """
    Read an FML file's text into its floors, in meters, top-left corner of the whole scan at (0, 0).

    Each floor says where that corner is in the file's own coordinates (``corner``), so a later
    export of a scan that grew can be anchored to the corner it had before (``anchored``).
    Floors keep the order they have in the file. Floors with nothing drawn on them are left out,
    and two floors by one name are told apart by a number after the second.
    """
    try:
        data = json.loads(text)
    except ValueError as err:
        msg = "The file is not an FML floor plan (FML files are JSON text). Export it again as 'FML (standard)'."
        raise WallsError(msg) from err
    if not isinstance(data, dict) or not isinstance(data.get("floors"), list):
        msg = "The file is JSON, but not an FML floor plan: it has no list of floors."
        raise WallsError(msg)
    floors: list[ScannedFloor] = []
    try:
        for number, raw in enumerate(data["floors"], start=1):
            floor = _read_floor(raw, number) if isinstance(raw, dict) else None
            if floor is not None:
                floors.append(floor)
    except (KeyError, TypeError, ValueError) as err:
        msg = f"The FML file has a wall or a room Bermuda cannot read ({type(err).__name__}: {err})."
        raise WallsError(msg) from err
    if not floors:
        msg = "The FML file has no walls or rooms in it. Scan at least one room before exporting."
        raise WallsError(msg)

    names: Counter[str] = Counter()
    left = min(floor.bounds()[0] for floor in floors)
    top = min(floor.bounds()[1] for floor in floors)
    placed = []
    for floor in floors:
        names[floor.name] += 1
        named = replace(floor, name=floor.name if names[floor.name] == 1 else f"{floor.name} ({names[floor.name]})")
        shifted = named.moved(-left, -top)
        placed.append(
            replace(
                shifted,
                rooms=tuple(replace(room, label=label_point(room.outline)) for room in shifted.rooms),
                corner=(round(left, 4), round(top, 4)),
            )
        )
    return placed


def check_size(name: str, size: int) -> None:
    """Refuse a file far too big to be a floor plan export, before it is read."""
    if size > MAX_BYTES:
        msg = f"'{name}' is {size / 1e6:.1f} MB, which is far more than a floor plan export. Is it the FML file?"
        raise WallsError(msg)


def load_walls(path: str | Path) -> list[ScannedFloor]:
    """Read an FML file from disk. Blocking."""
    file = Path(path)
    try:
        check_size(file.name, file.stat().st_size)
        data = file.read_bytes()
    except OSError as err:
        msg = f"The floor plan file '{file}' cannot be read ({err.strerror or err})."
        raise WallsError(msg) from err
    return parse_fml(data)


# --- which floor is which -----------------------------------------------------


def plain(name: str) -> str:
    """A name as it is compared: lower case, with punctuation and spacing evened out ("Master-Bath" = "master bath")."""
    return _WORDS.sub(" ", name.casefold()).strip()


def match_floor(floor: ScannedFloor, area_floors: dict[str, str | None], floor_names: dict[str, str]) -> str | None:
    """
    The Home Assistant floor a scanned floor is: by its rooms, else by its name.

    ``area_floors`` maps each Home Assistant area's name to its floor's id (None when the area is
    on no floor) and ``floor_names`` each floor's name to its id; both are compared with ``plain``.
    """
    areas = {plain(name): floor_id for name, floor_id in area_floors.items()}
    votes = Counter(areas[plain(room.name)] for room in floor.rooms if areas.get(plain(room.name)))
    if votes:
        (winner, most), *rest = votes.most_common(2)
        if not rest or rest[0][1] < most:
            return winner
    return {plain(name): floor_id for name, floor_id in floor_names.items()}.get(plain(floor.name))


def matched_rooms(floor: ScannedFloor, area_names: list[str]) -> tuple[list[str], list[str]]:
    """The floor's room names, split into those that are a Home Assistant area's name and those that are not."""
    known = {plain(name) for name in area_names}
    names = [room.name for room in floor.rooms if room.name]
    return ([n for n in names if plain(n) in known], [n for n in names if plain(n) not in known])
