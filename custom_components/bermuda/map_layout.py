"""
Where the proxies are on the plan, worked out from what they hear (no tape measure).

To put a device on a map, the proxies have to be on it first. Rather than ask for coordinates,
Bermuda measures how far the proxies are from *each other* and draws the only plan that fits:

* **Collecting distances.** Whenever any Bluetooth device is right beside proxy A (within a
  metre or so), the distance proxy B measures to that device is, near enough, the distance from
  B to A. Phones carried past, a thermometer on the shelf next to a proxy, a proxy that itself
  transmits: each adds samples, and the middle value (median) of many is kept per pair.
* **Drawing the plan.** A set of distances between points fixes their arrangement (classical
  multidimensional scaling), give or take measurement error. Pairs that never produced a
  distance are bridged through proxies they both have distances to, and the result is then
  relaxed like a net of springs so the measured pairs fit as well as they can.

**What the plan is, and is not.** Its distances are *radio* distances: a wall between two
proxies makes them look further apart than a tape measure would say. Device distances are
stretched by the same walls, so positions on this plan are consistent with it, but it is a
sketch of the house as radio sees it, not a survey. It also cannot know which way is north or
whether it is mirrored: left to itself it puts the first proxy at the origin and the second on
the x axis. **Pins** fix that: give two or more proxies real coordinates and the whole plan is
moved, turned, scaled (and with three, un-mirrored) to match them, the pinned proxies landing
exactly where they were put.

Pure maths, no Home Assistant imports.
"""

from __future__ import annotations

import math
from statistics import median
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

MAX_SAMPLES = 200  # samples kept per pair (the oldest are dropped)
MIN_SAMPLES = 8  # a pair needs this many before its distance is believed
MIN_SEPARATION = 0.5  # m: two proxies are never drawn closer than this
RELAX_STEPS = 400
PIN_MIRROR_MIN = 3  # pins needed before the plan's handedness can be decided


def pair_key(a: str, b: str) -> str:
    """One key for a pair of proxies, whichever way round they are given."""
    return "|".join(sorted((a, b)))


class PairDistances:
    """Samples of the distance between each pair of proxies."""

    def __init__(self) -> None:
        """Start with nothing measured."""
        self.samples: dict[str, list[float]] = {}

    def add(self, a: str, b: str, metres: float) -> None:
        """Record one sample of the distance between proxies ``a`` and ``b``."""
        if a == b or not math.isfinite(metres) or metres <= 0:
            return
        values = self.samples.setdefault(pair_key(a, b), [])
        values.append(round(metres, 2))
        del values[:-MAX_SAMPLES]

    def count(self, a: str, b: str) -> int:
        """How many samples a pair has."""
        return len(self.samples.get(pair_key(a, b), ()))

    def distance(self, a: str, b: str) -> float | None:
        """The pair's distance (median of its samples), or None until there are enough."""
        values = self.samples.get(pair_key(a, b), ())
        return float(median(values)) if len(values) >= MIN_SAMPLES else None

    def forget(self, address: str | None = None) -> None:
        """Forget every pair involving one proxy (it was moved), or everything."""
        if address is None:
            self.samples.clear()
            return
        for key in [k for k in self.samples if address in k.split("|")]:
            del self.samples[key]

    def to_dict(self) -> dict[str, Any]:
        """Serialise for the Store."""
        return {"pairs": {key: list(values) for key, values in self.samples.items()}}

    def load(self, raw: Any) -> None:
        """Replace the contents with :meth:`to_dict` output, skipping anything malformed."""
        self.samples = {}
        pairs = raw.get("pairs") if isinstance(raw, dict) else None
        for key, values in (pairs or {}).items():
            try:
                clean = [float(v) for v in values][-MAX_SAMPLES:]
            except TypeError, ValueError:
                continue
            if isinstance(key, str) and key.count("|") == 1 and clean:
                self.samples[key] = clean


def _largest_group(nodes: Sequence[str], known: Mapping[tuple[int, int], float]) -> list[int]:
    """Indexes of the biggest set of proxies linked to each other by measured distances."""
    neighbours: dict[int, set[int]] = {i: set() for i in range(len(nodes))}
    for i, j in known:
        neighbours[i].add(j)
        neighbours[j].add(i)
    seen: set[int] = set()
    best: list[int] = []
    for start in range(len(nodes)):
        if start in seen:
            continue
        group, queue = [], [start]
        seen.add(start)
        while queue:
            node = queue.pop()
            group.append(node)
            for other in neighbours[node] - seen:
                seen.add(other)
                queue.append(other)
        if len(group) > len(best):
            best = sorted(group)
    return best


def _top_vector(matrix: list[list[float]]) -> tuple[float, list[float]]:
    """Largest eigenvalue and its vector of a symmetric matrix (power iteration)."""
    n = len(matrix)
    vector = [1.0 + 0.37 * i for i in range(n)]  # fixed start, so the same data gives the same plan
    value = 0.0
    for _ in range(500):
        product = [sum(matrix[i][j] * vector[j] for j in range(n)) for i in range(n)]
        norm = math.sqrt(sum(p * p for p in product))
        if norm < 1e-12:
            return 0.0, [0.0] * n
        new = [p / norm for p in product]
        value = sum(new[i] * sum(matrix[i][j] * new[j] for j in range(n)) for i in range(n))
        if sum((new[i] - vector[i]) ** 2 for i in range(n)) < 1e-18:
            vector = new
            break
        vector = new
    return value, vector


def _classical_mds(dist: list[list[float]]) -> list[list[float]]:
    """Points in the plane whose distances approximate ``dist`` (a full symmetric matrix)."""
    n = len(dist)
    squared = [[dist[i][j] ** 2 for j in range(n)] for i in range(n)]
    row = [sum(squared[i]) / n for i in range(n)]
    total = sum(row) / n
    gram = [[-0.5 * (squared[i][j] - row[i] - row[j] + total) for j in range(n)] for i in range(n)]
    # Shift so every eigenvalue is positive: power iteration then finds the largest, not the
    # largest in size (bad distances can give a big negative one).
    shift = max(sum(abs(v) for v in line) for line in gram)
    points = [[0.0, 0.0] for _ in range(n)]
    for axis in range(2):
        shifted = [[gram[i][j] + (shift if i == j else 0.0) for j in range(n)] for i in range(n)]
        value, vector = _top_vector(shifted)
        value -= shift
        if value <= 1e-9:
            break  # the proxies are (as far as the distances say) all in one line
        scale = math.sqrt(value)
        for i in range(n):
            points[i][axis] = vector[i] * scale
        for i in range(n):
            for j in range(n):
                gram[i][j] -= value * vector[i] * vector[j]
    return points


def _relax(points: list[list[float]], known: Mapping[tuple[int, int], float]) -> None:
    """Nudge the points, like a net of springs, until the measured pairs fit as well as they can."""
    if len(points) <= 2:
        return
    for step in range(RELAX_STEPS):
        rate = 0.2 * (1 - step / RELAX_STEPS) + 0.02
        for (i, j), want in known.items():
            dx = points[j][0] - points[i][0]
            dy = points[j][1] - points[i][1]
            have = math.hypot(dx, dy)
            if have < 1e-6:
                dx, dy, have = 1e-3 * (1 + i), 1e-3 * (1 + j), 1e-3
            move = rate * (have - want) / have / 2
            points[i][0] += dx * move
            points[i][1] += dy * move
            points[j][0] -= dx * move
            points[j][1] -= dy * move


def _standard_frame(order: Sequence[str], points: Mapping[str, tuple[float, float]]) -> dict[str, tuple[float, float]]:
    """First proxy at the origin, second on the +x axis, third on the +y side: the same data, the same plan."""
    names = [name for name in order if name in points]
    origin = points[names[0]]
    moved = {name: (points[name][0] - origin[0], points[name][1] - origin[1]) for name in names}
    if len(names) > 1:
        angle = math.atan2(moved[names[1]][1], moved[names[1]][0])
        cos, sin = math.cos(-angle), math.sin(-angle)
        moved = {name: (x * cos - y * sin, x * sin + y * cos) for name, (x, y) in moved.items()}
    off_axis = next((moved[name][1] for name in names[2:] if abs(moved[name][1]) > 1e-6), 1.0)
    flip = -1.0 if off_axis < 0 else 1.0
    # (+ 0.0 turns a rounded "-0.0" into plain zero, which is what gets shown and saved.)
    return {name: (round(x, 2) + 0.0, round(y * flip, 2) + 0.0) for name, (x, y) in moved.items()}


def lay_out(proxies: Sequence[str], distance: Callable[[str, str], float | None]) -> dict[str, tuple[float, float]]:
    """
    Arrange the proxies on a plane from the distances between them.

    ``distance(a, b)`` gives a pair's horizontal distance in metres, or None if unknown. Proxies
    with no measured distance to the rest are left out (they cannot be placed yet). A lone proxy
    sits at the origin.
    """
    nodes = sorted(proxies)
    if not nodes:
        return {}
    known: dict[tuple[int, int], float] = {}
    for i, a in enumerate(nodes):
        for j in range(i + 1, len(nodes)):
            metres = distance(a, nodes[j])
            if metres is not None:
                known[i, j] = max(metres, MIN_SEPARATION)
    group = _largest_group(nodes, known)
    index = {node: k for k, node in enumerate(group)}
    known = {(index[i], index[j]): d for (i, j), d in known.items() if i in index and j in index}
    n = len(group)
    names = [nodes[i] for i in group]
    if n == 1:
        return {names[0]: (0.0, 0.0)}
    # Unmeasured pairs: the shortest way round through measured ones (an upper bound, good enough to start).
    dist = [[0.0 if i == j else math.inf for j in range(n)] for i in range(n)]
    for (i, j), d in known.items():
        dist[i][j] = dist[j][i] = d
    for k in range(n):
        for i in range(n):
            for j in range(n):
                dist[i][j] = min(dist[i][j], dist[i][k] + dist[k][j])
    points = _classical_mds(dist)
    _relax(points, known)
    return _standard_frame(names, {name: (points[k][0], points[k][1]) for k, name in enumerate(names)})


def apply_pins(
    plan: Mapping[str, tuple[float, float]],
    pins: Mapping[str, tuple[float, float]],
    *,
    mirror: bool = False,
) -> dict[str, tuple[float, float]]:
    """
    Move, turn and scale ``plan`` so the pinned proxies land where the user put them.

    One pin moves the plan; two also turn and scale it (``mirror`` chooses the handedness, which
    two points cannot decide); three or more decide the handedness too. Pinned proxies always end
    up exactly at their pins, and pinned proxies missing from the plan are added.
    """
    out = dict(plan)
    if mirror:
        out = {name: (x, -y) for name, (x, y) in out.items()}
    shared = [name for name in sorted(pins) if name in out]
    if shared:
        src = [complex(*out[name]) for name in shared]
        dst = [complex(*pins[name]) for name in shared]

        def fit(points: list[complex]) -> tuple[complex, complex, float]:
            """Best turn-and-scale ``a`` and shift ``b`` taking ``points`` to the pins, and the miss left over."""
            centre = sum(points) / len(points)
            target = sum(dst) / len(dst)
            spread = sum(abs(p - centre) ** 2 for p in points)
            a = (
                sum((d - target) * (p - centre).conjugate() for p, d in zip(points, dst, strict=True)) / spread
                if spread > 1e-9
                else complex(1.0)
            )
            b = target - a * centre
            return a, b, sum(abs(a * p + b - d) ** 2 for p, d in zip(points, dst, strict=True))

        a, b, miss = fit(src)
        flipped = False
        if len(shared) >= PIN_MIRROR_MIN:
            a2, b2, miss2 = fit([p.conjugate() for p in src])
            if miss2 < miss:
                a, b, flipped = a2, b2, True
        moved = {}
        for name, (x, y) in out.items():
            z = a * (complex(x, -y) if flipped else complex(x, y)) + b
            moved[name] = (round(z.real, 2) + 0.0, round(z.imag, 2) + 0.0)
        out = moved
    out.update({name: (float(x), float(y)) for name, (x, y) in pins.items()})
    return out
