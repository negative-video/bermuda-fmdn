"""
Where a device is on a scanned floor: every place on the floor weighed, with the walls counted.

``position`` finds the one point that fits the proxies' distances best, taking a signal to fade
with distance alone. In a home most of what weakens a signal is walls: the same reading means 4 m
across an open room and 2 m through two walls. A scanned floor plan (``map_walls``) says where the
walls are, so with one a fix can be worked out differently:

* The floor is cut into squares (``CELL`` meters). For each proxy and each square, the walls on
  the straight line between them are counted once, when the plan or the pins change (doors and
  windows do not count; between two floors, half of what each floor's plan shows on the line).
  With what one wall costs in dB (found from devices at known places, see
  ``map_calibrate.wall_model``) that gives, for each proxy, the reading a device in each square
  would have: farther-seeming behind walls, by the right amount.
* A fix then scores **every** square against the readings, the same way ``position`` scores a
  point (ratios of distances, a reading farther than fits forgiven more than one nearer, proxies
  that hear nothing counting against the places within their reach, the device's own loudness
  taken out). What comes back is not one best point but how likely each square is.
* The position is the middle of where that likelihood lies, and its radius how far it spreads.
  Two separate patches that are each likely (either side of a row of proxies, or two rooms that
  read alike) are reported as two places, in the same shape ``position`` reports a mirror image.
  Nothing has to be started from a lucky point, and a second place is found wherever it is.

Squares outside every room count like any other (a patio, a garage that was not scanned), out to
``MARGIN`` meters around the scan.

A grid is asked with the same readings ``position`` is: distances by the settings in use.
``Shape`` holds the geometry (slow to work out, done off the event loop), ``Grid`` adds the wall
model (quick).

A fix costs about what ``position``'s search does: scoring the squares (``Grid.look``) is one pass
over plain lists, and it is done once however many times a position is then read from it.

Pure math, no Home Assistant imports.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from .map_calibrate import MIN_READINGS, Observation, WallModel, wall_model
from .map_walls import BESIDE_WALL, ScannedFloor, _to_stretch, solid_walls, walls_between
from .position import (
    CORE_METERS,
    MAX_ERROR,
    OTHER_FLOOR_SIGMA,
    RATIO_SIGMA,
    SCALE_LIMIT,
    SCALE_MIN_PROXIES,
    SCALE_SIGMA,
    SILENT_SIGMA,
    SILENT_SURE,
    SILENT_TRIES,
    WALL_KNEE,
    Fix,
    Reading,
    Silent,
    _usable,
    silence_share,
    silence_trust,
    silence_went_too_far,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    Stretch = tuple[float, float, float, float]

# The side of a square, meters. Finer squares were tried (half a meter, also only around the likely
# places) and placed devices no better: a reading cannot tell places a meter apart, and the position
# is the middle of many squares anyway.
CELL = 0.75
MARGIN = 2.0  # meters around the scanned floor that are still weighed (a patio, the sidewalk)
# What stands beyond that margin (a proxy pinned in a workshop across the yard, a device given a place
# out there) is still on the grid, with the same margin around it, as long as it is no farther out than this.
REACH_MOST = 40.0
MOST_CELLS = 2500  # a floor too large for that many squares gets larger squares
KEEP_COST = 14.0  # squares this much worse than the best (a thousandth as likely) do not count
# A proxy on another floor is trusted less (``position.OTHER_FLOOR_SIGMA``) because the ceiling's
# loss is not known. With a wall model it is, roughly, so such a proxy is trusted less by this much only.
FLOOR_KNOWN_SIGMA = 1.3
TWO_SHARE = 0.25  # a second patch holding at least this share of the likelihood is a second place
VALLEY = 0.3  # ...if somewhere between the two it is this much less likely than at either
LN10 = math.log(10.0)
# What the wall model leaves over at a known place (furniture, a fridge, a thicker wall) is taken
# to hold around that place too, less and less with distance (``left_over_map``).
SHADOW_METERS = 2.0  # how far it holds: at this distance about 60 % of it is left
SHADOW_DB = 3.5  # how much a place's surroundings typically shift a reading
SHADOW_NOISE_DB = 2.5  # how far off the figure from one known place typically is in itself
SHADOW_MOST = 60  # known places taken into account per proxy and floor: the newest


@dataclass(frozen=True)
class GridProxy:
    """A proxy as a grid needs it: where it is, seen from the floor the grid is of."""

    key: str  # its address
    x: float
    y: float
    dz: float = 0.0  # meters above or below that floor
    floors: int = 0  # stories between it and that floor
    # Its own floor's walls (``map_walls.solid_walls``) when it is on another floor that was scanned too.
    walls: Sequence[Stretch] | None = None


def walls_on_the_way(
    here: Sequence[Stretch], there: Sequence[Stretch] | None, proxy: tuple[float, float], place: tuple[float, float]
) -> float:
    """
    How many walls are between a proxy and a place on the floor whose walls are ``here``.

    On the same floor (``there`` is None) that is what the plan shows on the straight line. Between
    two floors the line runs half its way on each, so it is half of what each floor's plan shows
    (``there``: the proxy's floor; when that was not scanned, pass ``here`` again).
    """
    if there is None:
        return float(walls_between(here, proxy, place))
    return 0.5 * (walls_between(here, proxy, place) + walls_between(there, proxy, place))


def _wall_counts(solid: Sequence[Stretch], px: float, py: float, xs: Sequence[float], ys: Sequence[float]) -> list[int]:
    """
    ``walls_between`` from one proxy to many places at once.

    Seen from the proxy every stretch of wall covers a range of directions. A place is behind it
    when it lies in that range and on the other side of the wall's line, so most walls are ruled
    out for a place by its direction alone.
    """
    wedges = []
    for x1, y1, x2, y2 in solid:
        ex, ey = x2 - x1, y2 - y1
        side = ex * (py - y1) - ey * (px - x1)
        if side == 0 or _to_stretch(px, py, x1, y1, x2, y2) < BESIDE_WALL:
            continue
        low, high = sorted((math.atan2(y1 - py, x1 - px), math.atan2(y2 - py, x2 - px)))
        wedges.append((low, high, high - low > math.pi, x1, y1, ex, ey, side))
    counts = []
    for cx, cy in zip(xs, ys, strict=True):
        angle = math.atan2(cy - py, cx - px)
        count = 0
        for low, high, around, x1, y1, ex, ey, side in wedges:
            if (low <= angle <= high) is around:
                continue
            if (ex * (cy - y1) - ey * (cx - x1)) * side < 0:
                count += 1
        counts.append(count)
    return counts


@dataclass
class Shape:
    """A floor cut into squares, and for each proxy how far and behind how many walls each square is."""

    x0: float  # the left and top edge of the first square
    y0: float
    cell: float
    cols: int
    rows: int
    xs: list[float]  # the middle of each square, row by row
    ys: list[float]
    log_range: dict[str, list[float]] = field(default_factory=dict)  # proxy -> ln of the meters to each square
    walls: dict[str, list[float]] = field(default_factory=dict)  # proxy -> walls on the way to each square
    floors: dict[str, int] = field(default_factory=dict)  # proxy -> stories between

    def cell_at(self, x: float, y: float) -> int | None:
        """The square a place is in, if it is on the grid."""
        col, row = math.floor((x - self.x0) / self.cell), math.floor((y - self.y0) / self.cell)
        return row * self.cols + col if 0 <= col < self.cols and 0 <= row < self.rows else None


def build_shape(
    plan: ScannedFloor,
    proxies: Sequence[GridProxy],
    *,
    cell: float | None = None,
    margin: float | None = None,
    reach: Sequence[tuple[float, float]] = (),
) -> Shape:
    """
    Cut a scanned floor into squares and count the walls between every proxy and every square.

    The squares cover the scan and ``margin`` around it, and every place in ``reach`` with the same
    margin: what was pinned or put down outside the scan (a workshop that was never scanned) is a
    place a device can be. A place more than ``REACH_MOST`` out is not followed.

    This is the slow part (tens of thousands of lines checked against every wall): a second or
    so for a large home. Call it off the event loop, and only when the plan or a proxy's place changed.
    """
    cell, margin = CELL if cell is None else cell, MARGIN if margin is None else margin
    left, top, right, bottom = plan.bounds()
    for x, y in reach:
        if left - REACH_MOST <= x <= right + REACH_MOST and top - REACH_MOST <= y <= bottom + REACH_MOST:
            left, top, right, bottom = min(left, x), min(top, y), max(right, x), max(bottom, y)
    left, top, right, bottom = left - margin, top - margin, right + margin, bottom + margin
    cell = max(cell, math.sqrt((right - left) * (bottom - top) / MOST_CELLS))
    cols, rows = max(math.ceil((right - left) / cell), 1), max(math.ceil((bottom - top) / cell), 1)
    xs = [left + (col + 0.5) * cell for _row in range(rows) for col in range(cols)]
    ys = [top + (row + 0.5) * cell for row in range(rows) for _col in range(cols)]
    shape = Shape(left, top, cell, cols, rows, xs, ys)
    here = solid_walls(plan)
    for proxy in proxies:
        shape.log_range[proxy.key] = [
            0.5 * math.log((x - proxy.x) ** 2 + (y - proxy.y) ** 2 + proxy.dz**2 + CORE_METERS**2)
            for x, y in zip(xs, ys, strict=True)
        ]
        counts = _wall_counts(here, proxy.x, proxy.y, xs, ys)
        if proxy.floors:
            there = _wall_counts(proxy.walls, proxy.x, proxy.y, xs, ys) if proxy.walls is not None else counts
            shape.walls[proxy.key] = [0.5 * (a + b) for a, b in zip(counts, there, strict=True)]
        else:
            shape.walls[proxy.key] = [float(count) for count in counts]
        shape.floors[proxy.key] = proxy.floors
    return shape


class Grid:
    """A floor's squares with, for each proxy, the distance a device in each square would read at."""

    def __init__(
        self,
        shape: Shape,
        *,
        rate: float,
        open_rate: float | None = None,
        wall_db: float = 0.0,
        floor_db: float = 0.0,
        offsets: Mapping[str, float] | None = None,
        shifts: Mapping[str, Sequence[float]] | None = None,
    ) -> None:
        """
        ``rate`` is the fade rate the readings' distances were worked out with (the one in use).

        With no more than that, a device in a square reads at the square's own distance. The rest
        is the map's wall model: ``open_rate`` the fade rate with nothing in the way, ``wall_db``
        what one wall costs and ``floor_db`` what one story costs (dB), and ``offsets`` what each
        proxy's correction is by that model beyond the one in use (dB). ``shifts``, per proxy, is
        how many dB louder than all that a device in each square is known to be heard (a map of
        what is left over at known places).
        """
        self.shape = shape
        self.floor_sigma = FLOOR_KNOWN_SIGMA if open_rate is not None else OTHER_FLOOR_SIGMA
        per_db = LN10 / (10.0 * max(rate, 1.0))
        # How much of a doubling in real distance shows as a doubling in what is read, across open floor.
        self.slope = slope = (open_rate if open_rate is not None else rate) / max(rate, 1.0)
        # ln of the meters a device in each square reads at, by the settings in use: nearer than it
        # is across open floor (which fades less than the home does on average), farther for every
        # wall and story between.
        self.expected: dict[str, list[float]] = {}
        for key, log_range in shape.log_range.items():
            fixed = per_db * (floor_db * shape.floors[key] + (offsets.get(key, 0.0) if offsets is not None else 0.0))
            louder = shifts.get(key) if shifts is not None else None
            if louder is None:
                louder = [0.0] * len(log_range)
            self.expected[key] = [
                slope * meters + fixed + per_db * (wall_db * walls - shift)
                for meters, walls, shift in zip(log_range, shape.walls[key], louder, strict=True)
            ]

    def covers(self, readings: Sequence[Reading]) -> bool:
        """Whether every proxy that gives a reading is on this grid."""
        return all(reading.proxy in self.expected for reading in readings)

    def look(
        self,
        readings: Sequence[Reading],
        *,
        silent: Sequence[Silent] = (),
        loudness: tuple[float, float] | None = None,
    ) -> Look | None:
        """
        Score every square against the readings; None when there are none.

        ``silent`` and ``loudness`` mean what they do for ``position.solve_position``. This is the
        costly half of a fix; what comes back gives a position for any earlier belief cheaply.
        """
        readings = [r for r in _usable(readings) if r.proxy in self.expected]
        if not readings:
            return None
        known, unsure = loudness if loudness is not None else (0.0, SCALE_SIGMA)
        logs = [math.log(max(r.distance, CORE_METERS)) - known for r in readings]
        sigmas = [r.sigma * (self.floor_sigma if r.other_floor else 1.0) for r in readings]
        data, more, lean = _readings_cost([self.expected[r.proxy] for r in readings], logs, sigmas, known, unsure)
        cost = [d + (m / unsure) ** 2 for d, m in zip(data, more, strict=True)]
        # Silence counts for less the worse the readings agree at the place they fit best.
        trust = silence_trust(math.sqrt(max(min(data), 0.0) / len(readings)))
        hush = [
            (min(s.sure, SILENT_SURE), _would_hear(self.expected[s.proxy], lean, s, known))
            for s in silent
            if trust > 0 and s.proxy in self.expected and s.sure > 0 and s.reach > 0 and math.isfinite(s.reach)
        ]
        return Look(self.shape, cost, data, more, len(readings), len(hush), known, hush, trust)

    def fix(
        self,
        readings: Sequence[Reading],
        prior: tuple[float, float, float] | None = None,
        *,
        other: tuple[float, float] | None = None,
        silent: Sequence[Silent] = (),
        loudness: tuple[float, float] | None = None,
    ) -> Fix | None:
        """Where the readings put the device, or None when there are none: ``position.solve_position`` on a grid."""
        look = self.look(readings, silent=silent, loudness=loudness)
        return look.fix(prior, other) if look is not None else None


@dataclass
class Look:
    """Every square of a floor scored against one moment's readings (``Grid.look``)."""

    shape: Shape
    cost: list[float]  # each square's cost before any silence: the readings and the loudness it asks for
    data: list[float]  # the readings' share of that
    more: list[float]  # the loudness each square asks for, beyond what was known
    proxies: int
    silent: int  # how many proxies that hear nothing there are to count in
    known: float
    # Each of those proxies: how sure it is, and how likely it would be hearing a device in each square (0 to 1).
    hush: list[tuple[float, list[float]]] = field(default_factory=list)
    trust: float = 0.0  # how far their silence is trusted, by how well the readings agree where they fit best

    def fix(
        self,
        prior: tuple[float, float, float] | None = None,
        other: tuple[float, float] | None = None,
        *,
        rough: bool = False,
    ) -> Fix:
        """
        The position, its radius and whether it is two places.

        ``prior`` and ``other`` mean what they do for ``position.solve_position``. ``rough`` leaves
        out the search for a second place: enough to see whether a device has moved.

        The proxies that hear nothing are counted in as ``position.solve_position`` does it: all
        together for no more than SILENT_TOGETHER of them, and only as far as the readings still
        fit where that puts the device about as well as where they put it alone. A position here
        is the middle of where the likelihood lies, so how well the readings fit is asked of all
        those squares, each counted by how likely it is.
        """
        shape = self.shape
        cost = self.cost if prior is None else _add_prior(self.cost, shape.xs, shape.ys, prior, other)
        alone, fit = self._read(cost, 0, rough=rough)
        trust, share = self.trust, silence_share(len(self.hush))
        for _ in range(SILENT_TRIES if self.hush else 0):
            told, strained = self._read(_add_silence(cost, self.hush, trust, share), len(self.hush), rough=rough)
            if not silence_went_too_far(strained, fit):
                return told
            trust /= 2.0
        return alone

    def _read(self, cost: list[float], silent: int, *, rough: bool) -> tuple[Fix, float]:
        """
        The position the squares' costs give (see ``fix``), and how well the readings fit where it lies.

        ``silent``: how many proxies that hear nothing are counted into those costs. The second
        figure is on the scale of ``Fix.misfit``: what the readings, and the loudness they ask
        for, cost in the squares the position was read from, each counted by how likely it is.
        """
        shape = self.shape
        low = min(cost)
        # Only the squares that matter: the rest together hold a thousandth of the likelihood or so.
        live = [i for i, c in enumerate(cost) if c <= low + KEEP_COST]
        xs, ys = [shape.xs[i] for i in live], [shape.ys[i] for i in live]
        data, more = [self.data[i] for i in live], [self.more[i] for i in live]
        weights = [math.exp(-0.5 * (cost[i] - low)) for i in live]
        top = max(range(len(weights)), key=weights.__getitem__)
        whole = _Patch.of(weights, xs, ys, more, data, range(len(weights)))
        x, y, spread, misfit_cost = whole.x, whole.y, whole.spread, data[top]
        side, half_gap = None, 0.0
        split = None if rough else _two_patches(weights, xs, ys, top)
        if split is not None:
            first, second = (_Patch.of(weights, xs, ys, more, data, members) for members in split)
            gap = math.hypot(second.x - first.x, second.y - first.y)
            if gap > 2 * shape.cell and self._valley_between(dict(zip(live, weights, strict=True)), first, second):
                if second.mass >= TWO_SHARE * whole.mass:
                    # Nothing to choose between them: the point between the two, covering both.
                    side = (first.x, first.y)
                    x, y, half_gap = (first.x + second.x) / 2, (first.y + second.y) / 2, gap / 2
                    spread, misfit_cost = max(first.spread, second.spread), max(first.data, second.data)
                else:
                    # The lesser patch is unlikely but there: the device is put in the greater one,
                    # and the radius reaches as far as the lesser one weighs.
                    x, y = first.x, first.y
                    spread = math.sqrt(
                        sum(w * ((px - x) ** 2 + (py - y) ** 2) for w, px, py in zip(weights, xs, ys, strict=True))
                        / whole.mass
                    )
        misfit = math.sqrt(max(misfit_cost, 0.0) / self.proxies)
        # A square is as fine as the answer gets; readings that contradict each other widen it.
        error = math.hypot(max(spread, shape.cell / 2) * max(1.0, misfit), half_gap)
        factor = min(max(self.known + whole.more, -SCALE_LIMIT), SCALE_LIMIT)
        fit = sum(w * self.cost[i] for w, i in zip(weights, live, strict=True)) / (whole.mass * self.proxies)
        fix = Fix(x, y, min(error, MAX_ERROR), self.proxies, round(misfit, 2), side, silent, round(factor, 3))
        return fix, math.sqrt(max(fit, 0.0))

    def _valley_between(self, where: Mapping[int, float], first: _Patch, second: _Patch) -> bool:
        """Whether somewhere on the way from one patch's likeliest square to the other's it is much less likely."""
        lowest = math.inf
        for part in (0.25, 0.5, 0.75):
            index = self.shape.cell_at(
                first.top_x + part * (second.top_x - first.top_x), first.top_y + part * (second.top_y - first.top_y)
            )
            # A square that does not matter is a thousandth as likely as the best: as good as nothing.
            lowest = min(lowest, where.get(index, 0.0) if index is not None else 0.0)
        return lowest < VALLEY * min(first.top, second.top)


def _readings_cost(
    expected: Sequence[Sequence[float]], logs: Sequence[float], sigmas: Sequence[float], known: float, unsure: float
) -> tuple[list[float], list[float], list[float]]:
    """
    What the readings cost in each square, the loudness each square asks for, and the readings' average miss.

    A square where every proxy reads too far by the same factor asks for a quieter device than was
    known (``more``, held back toward what was known); with three or more proxies that is taken
    out before the readings are scored, as ``position`` does it for its one point.
    """
    count = len(expected[0])
    weights = [1.0 / s**2 for s in sigmas]
    total = sum(weights)
    misses = [[log - e for e in column] for log, column in zip(logs, expected, strict=True)]
    lean = [0.0] * count
    for weight, miss in zip(weights, misses, strict=True):
        lean = [so_far + weight * m for so_far, m in zip(lean, miss, strict=True)]
    if len(logs) >= SCALE_MIN_PROXIES:
        hold = total + 1.0 / unsure**2
        least, most = -SCALE_LIMIT - known, SCALE_LIMIT - known
        more = [min(max(value / hold, least), most) for value in lean]
    else:
        more = [0.0] * count
    data = [0.0] * count
    knee = WALL_KNEE
    for sigma, miss in zip(sigmas, misses, strict=True):
        data = [
            so_far + (r * r if r <= knee else knee * (2 * r - knee))
            for so_far, r in zip(data, [(m - extra) / sigma for m, extra in zip(miss, more, strict=True)], strict=True)
        ]
    return data, more, [value / total for value in lean]


def _would_hear(expected: Sequence[float], lean: Sequence[float], silent: Silent, known: float) -> list[float]:
    """
    How likely a proxy that hears nothing would be hearing a device in each square, were it sure to within its reach.

    The same comparison of signal strengths between proxies as ``position._silence``: a square is
    within the silent proxy's reach by as much as its reach exceeds the reading a device there
    would have, less how far the proxies that do hear the device read beyond what that square
    gives them.
    """
    reach = math.log(silent.reach) - known
    scale = 1.0 / (RATIO_SIGMA * SILENT_SIGMA * math.sqrt(2.0))
    erf = math.erf
    return [0.5 * (1.0 + erf((reach - e - miss) * scale)) for e, miss in zip(expected, lean, strict=True)]


def _add_silence(
    cost: list[float], hush: Sequence[tuple[float, Sequence[float]]], trust: float, share: float
) -> list[float]:
    """
    The costs with the silence of the proxies that hear nothing counted in (see ``position._silence``).

    ``hush``: for each of them, how sure it is and what ``_would_hear`` gives. ``trust`` scales how
    sure each is taken to be, ``share`` what each one's silence costs (``position.silence_share``).
    """
    log = math.log
    for sure, heard in hush:
        level = sure * trust
        cost = [c - 2.0 * share * log(1.0 - level * h) for c, h in zip(cost, heard, strict=True)]
    return cost


def _add_prior(
    cost: list[float],
    xs: Sequence[float],
    ys: Sequence[float],
    prior: tuple[float, float, float],
    other: tuple[float, float] | None,
) -> list[float]:
    """The costs with where the device was last believed to be counted in (either of two places, with ``other``)."""
    px, py, reach = prior
    scale = 1.0 / max(reach, CORE_METERS) ** 2
    if other is None:
        return [c + ((x - px) ** 2 + (y - py) ** 2) * scale for c, x, y in zip(cost, xs, ys, strict=True)]
    ox, oy = other
    out = []
    for c, x, y in zip(cost, xs, ys, strict=True):
        a, b = ((x - px) ** 2 + (y - py) ** 2) * scale, ((x - ox) ** 2 + (y - oy) ** 2) * scale
        out.append(c + min(a, b) - 2.0 * math.log(0.5 * (1.0 + math.exp(-0.5 * abs(a - b)))))
    return out


@dataclass
class _Patch:
    """A patch of squares taken together: how likely, where, how spread out."""

    mass: float
    x: float
    y: float
    spread: float  # meters: how far its likelihood lies from its middle, typically
    more: float  # the loudness its squares ask for, on average
    data: float  # the readings' cost at its likeliest square
    top: float  # how likely that square is
    top_x: float
    top_y: float

    @classmethod
    def of(
        cls,
        weights: Sequence[float],
        xs: Sequence[float],
        ys: Sequence[float],
        more: Sequence[float],
        data: Sequence[float],
        members: Sequence[int],
    ) -> _Patch:
        mass = sum(weights[i] for i in members)
        x = sum(weights[i] * xs[i] for i in members) / mass
        y = sum(weights[i] * ys[i] for i in members) / mass
        spread = math.sqrt(sum(weights[i] * ((xs[i] - x) ** 2 + (ys[i] - y) ** 2) for i in members) / mass)
        top = max(members, key=weights.__getitem__)
        return cls(
            mass,
            x,
            y,
            spread,
            sum(weights[i] * more[i] for i in members) / mass,
            data[top],
            weights[top],
            xs[top],
            ys[top],
        )


def _two_patches(
    weights: Sequence[float], xs: Sequence[float], ys: Sequence[float], top: int
) -> tuple[list[int], list[int]] | None:
    """
    The squares split into two patches, the likelier first: None when they are all in one spot.

    One patch starts at the likeliest square, the other where much likelihood lies far from it;
    each square then joins the nearer patch's middle, three times over.
    """
    ax, ay = xs[top], ys[top]
    far = max(range(len(weights)), key=lambda i: weights[i] * ((xs[i] - ax) ** 2 + (ys[i] - ay) ** 2))
    bx, by = xs[far], ys[far]
    if far == top or weights[far] <= 0:
        return None
    first: list[int] = []
    second: list[int] = []
    for _ in range(3):
        first, second = [], []
        for i, (x, y) in enumerate(zip(xs, ys, strict=True)):
            (second if (x - ax) ** 2 + (y - ay) ** 2 > (x - bx) ** 2 + (y - by) ** 2 else first).append(i)
        if not first or not second:
            return None
        mass_a, mass_b = sum(weights[i] for i in first), sum(weights[i] for i in second)
        if mass_a <= 0 or mass_b <= 0:
            return None
        ax, ay = sum(weights[i] * xs[i] for i in first) / mass_a, sum(weights[i] * ys[i] for i in first) / mass_a
        bx, by = sum(weights[i] * xs[i] for i in second) / mass_b, sum(weights[i] * ys[i] for i in second) / mass_b
    return (first, second) if mass_a >= mass_b else (second, first)


# --- what is left over at known places -------------------------------------------------------


def left_over_map(
    points: Sequence[tuple[float, float, float]], xs: Sequence[float], ys: Sequence[float]
) -> list[float]:
    """
    How many dB louder than the wall model one proxy hears a device, for every square.

    ``points`` are known places with what was left over there: ``(x, y, dB louder than the fit)``.
    A square gets the average of them, each counting for less the farther it is, and the whole
    held toward nothing: far from every known place the wall model alone holds, and right at a
    lone one only part of its figure is believed. Two known places side by side count as one
    better figure, not as twice the shift.

    (A Gaussian process with the wall model as its mean was tried in its place and placed devices
    no better in the simulator; this is the simpler of the two.)
    """
    reach = 2.0 * SHADOW_METERS**2
    top, bottom = [0.0] * len(xs), [(SHADOW_NOISE_DB / SHADOW_DB) ** 2] * len(xs)
    for px, py, left in list(points)[-SHADOW_MOST:]:
        near = [math.exp(-((x - px) ** 2 + (y - py) ** 2) / reach) for x, y in zip(xs, ys, strict=True)]
        top = [so_far + n * left for so_far, n in zip(top, near, strict=True)]
        bottom = [so_far + n for so_far, n in zip(bottom, near, strict=True)]
    return [t / b for t, b in zip(top, bottom, strict=True)]


# --- a home's grids -----------------------------------------------------------------------


@dataclass(frozen=True)
class Placed:
    """A proxy on the plan: where it is and on which floor."""

    key: str  # its address
    x: float
    y: float
    floor: str | None  # the floor's id
    level: int | None  # ...and how high that floor is in the home (0 = ground)


@dataclass(frozen=True)
class Known:
    """What a proxy heard of a device at a known place, with the place."""

    seen: Observation
    x: float
    y: float
    floor: str | None


@dataclass
class FloorGrids:
    """Every scanned floor's grid, and what they were worked out from."""

    shapes: dict[str, Shape] = field(default_factory=dict)  # floor id -> its squares and wall counts
    grids: dict[str, Grid] = field(default_factory=dict)  # floor id -> those with the model applied
    model: WallModel | None = None  # None: too little is known for one; the grids then count no walls


def floor_grids(
    plans: Mapping[str, ScannedFloor],
    levels: Mapping[str, int | None],
    proxies: Sequence[Placed],
    known: Sequence[Known],
    *,
    height: float,
    rate: float,
    offsets: Mapping[str, float],
    typical: float,
    shapes: Mapping[str, Shape] | None = None,
    left_over: bool = True,
) -> FloorGrids:
    """
    A grid for every scanned floor, with the wall model the known places give.

    ``plans`` and ``levels`` are the scanned floors by id; ``height`` is one story in meters;
    ``rate``, ``offsets`` (per proxy) and ``typical`` (a device's usual strength at 1 m) are the
    settings in use. ``shapes`` are floors' squares worked out before that still hold (same plan,
    same proxies): passing them saves the slow part. ``left_over`` is whether what the wall model
    leaves over at the known places is mapped and used too (``left_over_map``).

    Slow without ``shapes`` (see ``build_shape``): call it off the event loop.
    """
    solid = {floor: solid_walls(plan) for floor, plan in plans.items()}
    by_key = {proxy.key: proxy for proxy in proxies}

    def stories(floor: str, proxy: Placed) -> int:
        level = levels.get(floor)
        return abs(proxy.level - level) if proxy.level is not None and level is not None else 0

    out = FloorGrids()
    for floor, plan in plans.items():
        if shapes is not None and floor in shapes:
            out.shapes[floor] = shapes[floor]
            continue
        on_grid = []
        for proxy in proxies:
            between = stories(floor, proxy)
            # A proxy on a floor that was not scanned has the walls of this one above or below it.
            there = solid.get(proxy.floor or "") if between else None
            on_grid.append(GridProxy(proxy.key, proxy.x, proxy.y, height * between, between, there))
        # Proxies on this floor's own level, or on no floor at all, and the known places put down on
        # this floor: the grid reaches each of them, wherever outside the scan it is.
        out_there = [(proxy.x, proxy.y) for proxy in proxies if not stories(floor, proxy)]
        out_there += [(one.x, one.y) for one in known if one.floor == floor]
        out.shapes[floor] = build_shape(plan, on_grid, reach=out_there)

    seen, places = [], []
    for one in known:
        heard_by = by_key.get(one.seen.proxy)
        if heard_by is None or one.floor not in solid:
            continue  # the walls between them are not on any plan
        between = stories(one.floor, heard_by)
        there = solid.get(heard_by.floor or "", solid[one.floor]) if between else None
        walls = walls_on_the_way(solid[one.floor], there, (heard_by.x, heard_by.y), (one.x, one.y))
        seen.append(replace(one.seen, walls=walls, floors=between))
        places.append(one)
    out.model = wall_model(seen, offsets=offsets, typical=typical)
    for floor, shape in out.shapes.items():
        if out.model is None:
            out.grids[floor] = Grid(shape, rate=rate)
        else:
            # The model only says something of the readings it was fitted to (those heard often enough).
            fitted = [one for one in places if one.seen.count >= MIN_READINGS and one.seen.meters > 0]
            shifts: dict[str, list[float]] = {}
            for key in shape.log_range if left_over else ():
                points = [
                    (one.x, one.y, left)
                    for one, left in zip(fitted, out.model.left_over, strict=True)
                    if one.floor == floor and one.seen.proxy == key
                ]
                if points:
                    shifts[key] = left_over_map(points, shape.xs, shape.ys)
            out.grids[floor] = Grid(
                shape,
                rate=rate,
                open_rate=out.model.rate,
                wall_db=out.model.wall_db,
                floor_db=out.model.floor_db,
                offsets={proxy: offset - offsets.get(proxy, 0.0) for proxy, offset in out.model.offsets.items()},
                shifts=shifts,
            )
    return out
