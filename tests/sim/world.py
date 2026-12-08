"""
The simulated world: a two-storey house, its proxies, and what the radio does between them.

**The house** is drawn with the same shapes a scanned floor plan gives (``map_walls``), so the
code that reads walls from a scan can be run on it as it is.

**The radio** is the textbook indoor model, with every effect the map maths has to cope with:

* path loss that falls with distance at an open-air rate, *plus* a loss for every wall the straight
  line crosses (walls differ: one downstairs is brick) and for the floor between storeys;
* **shadowing**: a few dB that depend on where the device is (furniture, pipes, the fridge), the
  same every time it is there, smooth over a couple of metres, different for every proxy;
* **fast fading**: reflections add up or cancel within centimetres, differently on each of the
  three advertising channels. In dB this is lopsided: deep dips, shallow peaks. For a device lying
  still it barely changes with time, so each channel keeps its own level;
* a proxy listens to one channel at a time and only part of the time, and cannot decode what
  arrives too weak: adverts are **missed**, the weak ones first;
* devices differ in loudness, proxies in how well they hear, and readings are whole dB.

Everything is drawn from a seed, so a run can be repeated exactly.
"""

from __future__ import annotations

import cmath
import math
import random
from dataclasses import dataclass, field

from custom_components.bermuda.map_walls import Opening, Room, ScannedFloor, Wall

WAVELENGTH = 0.125  # metres, 2.4 GHz
FLOOR_HEIGHT = 2.8
OPEN_AIR_RATE = 2.1  # the fade rate with nothing in the way
DRYWALL_DB = 3.0
BRICK_DB = 8.0
OUTSIDE_WALL_DB = 10.0
FLOOR_DB = 9.0  # a timber floor and the ceiling under it
SHADOW_DB = 3.5  # how much a place's own surroundings shift a reading (standard deviation)
SHADOW_METRES = 2.0  # ...and over what distance that changes
TYPICAL_POWER = -59.0  # dBm at 1 m from a device of ordinary loudness, heard by an ordinary proxy
SCAN_SECONDS = 0.32  # a proxy listens on one advertising channel for this long, then the next


def _box(name: str, x1: float, y1: float, x2: float, y2: float) -> Room:
    return Room(name, ((x1, y1), (x2, y1), (x2, y2), (x1, y2)), ((x1 + x2) / 2, (y1 + y2) / 2))


@dataclass(frozen=True)
class Door:
    """A way from one room into the next: the two rooms and the middle of the doorway."""

    a: str
    b: str
    x: float
    y: float


@dataclass
class Storey:
    """One floor of the house: its plan, how lossy each wall is, and its doors."""

    level: int
    plan: ScannedFloor
    wall_db: list[float]
    doors: list[Door]

    def room_of(self, x: float, y: float) -> str | None:
        room = self.plan.room_at(x, y)
        return room.name if room else None


def _storey(level: int, name: str, rooms: list[Room], walls: list[tuple], doors: list[tuple]) -> Storey:
    """``walls``: (x1, y1, x2, y2, dB); ``doors``: (room a, room b, x1, y1, x2, y2) along a wall."""
    return Storey(
        level,
        ScannedFloor(
            name,
            tuple(rooms),
            tuple(Wall(x1, y1, x2, y2, 0.1) for x1, y1, x2, y2, _db in walls),
            tuple(Opening("door", x1, y1, x2, y2) for _a, _b, x1, y1, x2, y2 in doors),
        ),
        [db for *_ends, db in walls],
        [Door(a, b, (x1 + x2) / 2, (y1 + y2) / 2) for a, b, x1, y1, x2, y2 in doors if b],
    )


def build_storeys() -> list[Storey]:
    """A 12 m x 9 m house: six rooms downstairs, five upstairs."""
    out = OUTSIDE_WALL_DB
    edge = [(0, 0, 12, 0, out), (12, 0, 12, 9, out), (12, 9, 0, 9, out), (0, 9, 0, 0, out)]
    down = _storey(
        0,
        "Downstairs",
        [
            _box("Living Room", 0, 0, 5.5, 5),
            _box("Kitchen", 5.5, 0, 12, 4),
            _box("Hall", 5.5, 4, 12, 5.5),
            _box("Media Room", 0, 5, 5.5, 9),
            _box("Workshop", 5.5, 5.5, 9, 9),
            _box("Bathroom", 9, 5.5, 12, 9),
        ],
        [
            *edge,
            (5.5, 0, 5.5, 9, BRICK_DB),  # the old outside wall, from before the house was extended
            (0, 5, 5.5, 5, DRYWALL_DB),
            (5.5, 4, 12, 4, DRYWALL_DB),
            (5.5, 5.5, 12, 5.5, DRYWALL_DB),
            (9, 5.5, 9, 9, DRYWALL_DB),
        ],
        [
            ("Living Room", "Hall", 5.5, 4.1, 5.5, 4.9),
            ("Living Room", "Media Room", 2.0, 5, 2.9, 5),
            ("Kitchen", "Hall", 8.0, 4, 8.9, 4),
            ("Hall", "Workshop", 6.5, 5.5, 7.4, 5.5),
            ("Hall", "Bathroom", 10.0, 5.5, 10.8, 5.5),
            ("Hall", "", 12, 4.3, 12, 5.2),  # the front door
        ],
    )
    up = _storey(
        1,
        "Upstairs",
        [
            _box("Master Bedroom", 0, 0, 6, 5),
            _box("Bedroom", 6, 0, 12, 5),
            _box("Landing", 3.5, 5, 12, 6.5),
            _box("Master Bath", 0, 5, 3.5, 9),
            _box("Office", 3.5, 6.5, 12, 9),
        ],
        [
            *edge,
            (6, 0, 6, 5, DRYWALL_DB),
            (0, 5, 12, 5, DRYWALL_DB),
            (3.5, 5, 3.5, 9, DRYWALL_DB),
            (3.5, 6.5, 12, 6.5, DRYWALL_DB),
        ],
        [
            ("Master Bedroom", "Landing", 4.5, 5, 5.4, 5),
            ("Master Bedroom", "Master Bath", 1.0, 5, 1.9, 5),
            ("Bedroom", "Landing", 7.0, 5, 7.9, 5),
            ("Master Bath", "Landing", 3.5, 5.3, 3.5, 6.2),
            ("Office", "Landing", 8.0, 6.5, 8.9, 6.5),
        ],
    )
    return [down, up]


def _crosses(ax: float, ay: float, bx: float, by: float, cx: float, cy: float, dx: float, dy: float) -> float | None:
    """Where along c-d (0..1) the stretch a-b crosses it, or None."""
    rx, ry, sx, sy = bx - ax, by - ay, dx - cx, dy - cy
    cross = rx * sy - ry * sx
    if abs(cross) < 1e-12:
        return None
    t = ((cx - ax) * sy - (cy - ay) * sx) / cross
    u = ((cx - ax) * ry - (cy - ay) * rx) / cross
    return u if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0 else None


def wall_loss(storey: Storey, ax: float, ay: float, bx: float, by: float) -> tuple[float, int]:
    """The dB lost to the walls between two places on one floor, and how many walls that is (doorways are free)."""
    total, count = 0.0, 0
    for wall, db in zip(storey.plan.walls, storey.wall_db, strict=True):
        along = _crosses(ax, ay, bx, by, wall.x1, wall.y1, wall.x2, wall.y2)
        if along is None:
            continue
        px, py = wall.x1 + along * (wall.x2 - wall.x1), wall.y1 + along * (wall.y2 - wall.y1)
        in_doorway = any(
            min(o.x1, o.x2) - 1e-6 <= px <= max(o.x1, o.x2) + 1e-6
            and min(o.y1, o.y2) - 1e-6 <= py <= max(o.y1, o.y2) + 1e-6
            for o in storey.plan.openings
        )
        if not in_doorway:
            total += db
            count += 1
    return total, count


@dataclass
class Proxy:
    """A Bluetooth proxy: where it is and how it hears."""

    address: str
    name: str
    x: float
    y: float
    level: int
    gain: float = 0.0  # dB it hears louder (+) or quieter (-) than an ordinary proxy
    floor_dbm: float = -94.0  # adverts weaker than about this are not decoded
    duty: float = 0.6  # the share of the time it is listening at all
    phase: float = 0.0  # where in its channel round it started


@dataclass
class _Field:
    """A smooth random number for every place: a sum of waves with random directions."""

    waves: list[tuple[float, float, float]]
    scale: float

    def at(self, x: float, y: float) -> float:
        return self.scale * sum(math.cos(kx * x + ky * y + phase) for kx, ky, phase in self.waves)


def _smooth_field(rng: random.Random, sigma: float, metres: float, count: int = 48) -> _Field:
    waves = [(rng.gauss(0, 1 / metres), rng.gauss(0, 1 / metres), rng.uniform(0, 2 * math.pi)) for _ in range(count)]
    return _Field(waves, sigma * math.sqrt(2.0 / count))


@dataclass
class _Ripple:
    """Reflections adding up: a complex number for every place, changing within centimetres."""

    waves: list[tuple[float, float, float]]

    def at(self, x: float, y: float) -> complex:
        return sum(cmath.exp(1j * (kx * x + ky * y + phase)) for kx, ky, phase in self.waves) / math.sqrt(
            len(self.waves)
        )


def _ripple(rng: random.Random, count: int = 16) -> _Ripple:
    k = 2 * math.pi / WAVELENGTH
    waves = []
    for _ in range(count):
        angle = rng.uniform(0, 2 * math.pi)
        waves.append((k * math.cos(angle), k * math.sin(angle), rng.uniform(0, 2 * math.pi)))
    return _Ripple(waves)


@dataclass
class House:
    """The house with its proxies and its radio. Build with ``make_house``."""

    storeys: list[Storey]
    proxies: list[Proxy]
    seed: int
    shadow: dict[tuple[str, int], _Field] = field(default_factory=dict)
    ripple: dict[tuple[str, int, int], _Ripple] = field(default_factory=dict)

    def storey(self, level: int) -> Storey:
        return self.storeys[level]

    def metres(self, proxy: Proxy, x: float, y: float, level: int) -> float:
        """The straight-line distance from a proxy to a place."""
        return math.sqrt((x - proxy.x) ** 2 + (y - proxy.y) ** 2 + (FLOOR_HEIGHT * (level - proxy.level)) ** 2)

    def walls_between(self, proxy: Proxy, x: float, y: float, level: int) -> tuple[float, int]:
        """Wall loss (dB) and wall count from a proxy to a place; between floors each floor's walls count half."""
        if proxy.level == level:
            return wall_loss(self.storey(level), proxy.x, proxy.y, x, y)
        near = wall_loss(self.storey(level), proxy.x, proxy.y, x, y)
        far = wall_loss(self.storey(proxy.level), proxy.x, proxy.y, x, y)
        return (near[0] + far[0]) / 2, round((near[1] + far[1]) / 2)

    def mean_dbm(self, proxy: Proxy, x: float, y: float, level: int, power: float) -> float:
        """What a proxy hears of a device at a place, averaged over the fast fading: the place's own level."""
        loss = 10 * OPEN_AIR_RATE * math.log10(max(self.metres(proxy, x, y, level), 0.3))
        walls, _count = self.walls_between(proxy, x, y, level)
        floors = FLOOR_DB * abs(level - proxy.level)
        return power + proxy.gain - loss - walls - floors + self.shadow[(proxy.address, level)].at(x, y)

    def channel(self, proxy: Proxy, now: float) -> int:
        """Which of the three advertising channels the proxy is listening to."""
        return int((now + proxy.phase) / SCAN_SECONDS) % 3

    def hear(
        self,
        proxy: Proxy,
        x: float,
        y: float,
        level: int,
        power: float,
        now: float,
        rng: random.Random,
        *,
        still: bool = True,
        extra_db: float = 0.0,
    ) -> int | None:
        """One advert sent at ``now``: the whole-dB reading the proxy takes of it, or None when it misses it."""
        if rng.random() > proxy.duty:
            return None
        mean = self.mean_dbm(proxy, x, y, level, power) + extra_db
        _db, walls = self.walls_between(proxy, x, y, level)
        clear = walls == 0 and proxy.level == level
        direct = 4.0 if clear else 0.6  # how much of the signal comes straight (the rest is reflections)
        scattered = self.ripple[(proxy.address, level, self.channel(proxy, now))].at(x, y)
        churn = 0.1 if still else 0.3  # people moving about change the reflections a little
        scattered = math.sqrt(1 - churn) * scattered + math.sqrt(churn) * complex(
            rng.gauss(0, math.sqrt(0.5)), rng.gauss(0, math.sqrt(0.5))
        )
        amplitude = abs(math.sqrt(direct / (direct + 1)) + math.sqrt(1 / (direct + 1)) * scattered)
        dbm = mean + 20 * math.log10(max(amplitude, 1e-4)) + rng.gauss(0, 0.7)
        decoded = 1 / (1 + math.exp(-(dbm - proxy.floor_dbm) / 1.5))
        if rng.random() > decoded:
            return None
        return round(dbm)


# Where the proxies are: three as in a sparsely covered home (two downstairs, one upstairs), or six.
PROXY_PLACES = {
    3: [("Kitchen", 9.0, 0.6, 0), ("Media Room", 0.6, 7.0, 0), ("Master Bath", 1.6, 8.4, 1)],
    6: [
        ("Kitchen", 9.0, 0.6, 0),
        ("Media Room", 0.6, 7.0, 0),
        ("Living Room", 2.5, 0.5, 0),
        ("Workshop", 8.5, 8.4, 0),
        ("Master Bath", 1.6, 8.4, 1),
        ("Bedroom", 11.4, 2.0, 1),
    ],
}


def make_house(proxies: int, seed: int) -> House:
    """A house with 3 or 6 proxies; the seed settles how each proxy hears and what every place does to a reading."""
    rng = random.Random(f"house-{seed}-{proxies}")
    placed = []
    for i, (name, x, y, level) in enumerate(PROXY_PLACES[proxies]):
        placed.append(
            Proxy(
                address=f"aa:aa:aa:aa:aa:{i:02x}",
                name=name,
                x=x,
                y=y,
                level=level,
                gain=rng.choice([0.0, 0.0, -3.0, 2.0, -6.0]),
                floor_dbm=rng.uniform(-96.0, -92.0),
                duty=rng.uniform(0.45, 0.9),
                phase=rng.uniform(0, 3 * SCAN_SECONDS),
            )
        )
    house = House(build_storeys(), placed, seed)
    for proxy in placed:
        for storey in house.storeys:
            house.shadow[(proxy.address, storey.level)] = _smooth_field(rng, SHADOW_DB, SHADOW_METRES)
            for channel in range(3):
                house.ripple[(proxy.address, storey.level, channel)] = _ripple(rng)
    return house


def random_place(house: House, rng: random.Random, level: int | None = None) -> tuple[float, float, int]:
    """Somewhere inside a room, not right against a wall."""
    storey = house.storey(rng.randrange(len(house.storeys)) if level is None else level)
    room = rng.choice(storey.plan.rooms)
    xs, ys = zip(*room.outline, strict=True)
    return (
        rng.uniform(min(xs) + 0.4, max(xs) - 0.4),
        rng.uniform(min(ys) + 0.4, max(ys) - 0.4),
        storey.level,
    )


def walk(house: House, rng: random.Random, level: int, seconds: float, step: float = 0.25) -> list[tuple[float, float]]:
    """
    A walk about one floor, as a place every ``step`` seconds: room to room through the doors, with stops.

    About 1.1 m/s while moving, and a stop of some seconds in most rooms.
    """
    storey = house.storey(level)
    centres = {room.name: room.label for room in storey.plan.rooms}
    room = rng.choice(list(centres))
    at = centres[room]
    path: list[tuple[float, float]] = []

    def go(to: tuple[float, float]) -> None:
        nonlocal at
        steps = max(1, round(math.dist(at, to) / (1.1 * step)))
        for i in range(1, steps + 1):
            path.append((at[0] + (to[0] - at[0]) * i / steps, at[1] + (to[1] - at[1]) * i / steps))
        at = to

    while len(path) * step < seconds:
        ways = [door for door in storey.doors if room in (door.a, door.b)]
        door = rng.choice(ways)
        room = door.b if door.a == room else door.a
        go((door.x, door.y))
        xs, ys = zip(*next(r for r in storey.plan.rooms if r.name == room).outline, strict=True)
        go((rng.uniform(min(xs) + 0.6, max(xs) - 0.6), rng.uniform(min(ys) + 0.6, max(ys) - 0.6)))
        path.extend([at] * round(rng.choice([0, 6, 12, 20]) / step))
    return path[: round(seconds / step)]
