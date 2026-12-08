"""
Where a device is on the map: a position from the distances several proxies measure.

Bermuda already turns each proxy's signal strength into a distance. With the proxies placed on a
plan (see ``map_layout``), those distances pin the device down: this module finds the point that
fits them best, says how far off it may be, and steadies it over time.

**Why the fit is done on ratios.** A signal-strength reading is off by a few dB either way, and
a few dB is a *factor* in distance (6 dB is roughly half or double), not a number of metres. So a
proxy that says "10 m" may mean 5 to 20 m, while one that says "1 m" means 0.5 to 2 m. The fit
therefore scores each proxy by the ratio between its measured distance and the distance to the
candidate point (the difference of their logarithms). Near proxies then pin the point down
tightly and far ones only nudge it, without any hand-tuned weights. Under the usual model of
indoor radio (log-normal shadowing) this is the most likely position given the readings.

**Walls and weak transmitters.** A wall or a body in the way only ever makes a proxy read *too
far*, so a reading that is farther than fits is forgiven more than one that is nearer than fits.
And a device that transmits weakly (or loudly) makes *every* proxy read too far (or too near) by
the same factor; with three or more proxies that common factor is estimated and taken out.

**How sure it is.** The answer comes with an error radius worked out from the geometry: three
proxies around the device give a small radius; two proxies, or proxies all in a line, cannot
tell one side of the line from the other, and the radius says so. A reading that fits badly (the
circles do not meet) widens it further.

**Two places that fit equally well.** Proxies in a row (or only two of them) cannot tell a point
from its mirror image on the other side of the row. Rather than pick a side at random, the fit
tries several starting points, and when the best answer's mirror image fits as well as it does,
the position reported is the point between the two with a radius that covers both.

**Steadying.** Each new fix starts from the previous one: the device cannot have moved further
than a person walks in the time since, so the previous position counts as one more (soft)
measurement. That removes most of the second-to-second jitter and keeps the answer on the right
side of the line when only two proxies can hear the device, as long as it was known before.

Pure maths, no Home Assistant imports.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from statistics import median
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

# How far off one distance is, as a ratio (natural log units): 0.5 is about 6.5 dB at the usual
# indoor fade rate, i.e. a reading of 4 m most often means 2.4 to 6.6 m.
RATIO_SIGMA = 0.5
# A proxy on another floor hears through the ceiling, which adds an unknown loss: trust it less.
OTHER_FLOOR_SIGMA = 2.0  # multiplies RATIO_SIGMA
CORE_METRES = 0.3  # nothing is treated as closer to a proxy than this (the fit is singular at zero)
WALK_SPEED = 1.5  # m/s: how far a device may have moved since the last fix
STILL_SPEED = 0.2  # m/s: how far it is allowed to drift while the readings say it has not really moved
FIRST_FIX_MIN_SPREAD = 2.0  # m: with no earlier fix, the device is assumed within this of the proxies...
FIRST_FIX_MAX_SPREAD = 15.0  # ...up to this, scaled by how far away the proxies say it is
MAX_ERROR = 30.0  # m: an error radius is never reported larger than this
REACH_FACTOR = 2.0  # the error is at most this many times the nearest proxy's distance
MAX_STEPS = 30
WALL_KNEE = 1.0  # a proxy reading farther than fits, by more than this many scatters, is probably behind a wall
SCALE_MIN_PROXIES = 3  # with fewer, "everything reads far" cannot be told from "it is far"
SCALE_SIGMA = 0.35  # how much a device's own loudness typically shifts every distance (ratio, log units)
SCALE_LIMIT = math.log(2.0)  # never correct by more than a factor of two either way
RING_STARTS = 4  # the fit is also started from this many points on the nearest proxy's ring
NEAR_STARTS = 3  # ...and from this many of the nearest proxies themselves
SAME_PLACE = 0.25  # m: two answers closer than this are the same answer
AMBIGUOUS_COST = 1.0  # a mirror image fitting this nearly as well cannot be told from the answer itself
FORGET_SECONDS = 120.0  # an old fix says nothing about where the device is after this long unheard


@dataclass(frozen=True)
class Reading:
    """One proxy's view of the device."""

    x: float  # the proxy's place on the plan, metres
    y: float
    distance: float  # how far away it measures the device, metres (straight line)
    dz: float = 0.0  # height difference between the proxy and the device's floor, metres
    other_floor: bool = False  # the proxy is on a different floor from the device


@dataclass(frozen=True)
class Fix:
    """A position on the plan with how sure it is."""

    x: float
    y: float
    error: float  # metres: the device is most likely within this of (x, y)
    proxies: int  # how many proxies went into it
    misfit: float  # 1.0 = the readings agree as well as expected; larger = they contradict each other
    # When two places fit equally well, (x, y) is the point between them, the error reaches both,
    # and this is one of the two (the other is the same distance away on the opposite side).
    side: tuple[float, float] | None = None

    @property
    def ambiguous(self) -> bool:
        """Whether two places fit the readings equally well."""
        return self.side is not None


def _sigma(reading: Reading) -> float:
    return RATIO_SIGMA * (OTHER_FLOOR_SIGMA if reading.other_floor else 1.0)


def _range(reading: Reading, x: float, y: float) -> float:
    """Straight-line distance from a proxy to a point on the device's floor (never quite zero)."""
    return math.sqrt((x - reading.x) ** 2 + (y - reading.y) ** 2 + reading.dz**2 + CORE_METRES**2)


def _start_point(readings: Sequence[Reading]) -> tuple[float, float]:
    """The proxies' average place, nearer ones counting for more: a safe place to start the fit."""
    weights = [1.0 / max(r.distance, CORE_METRES) ** 2 for r in readings]
    total = sum(weights)
    return (
        sum(w * r.x for w, r in zip(weights, readings, strict=True)) / total,
        sum(w * r.y for w, r in zip(weights, readings, strict=True)) / total,
    )


def _loss(residual: float) -> float:
    """
    What one reading's disagreement costs (``residual`` in units of its expected scatter).

    Positive = the proxy measures the device *farther* than the candidate point is. A wall or a
    body in the way does exactly that, so beyond WALL_KNEE the cost only grows in a straight line.
    Measuring it *nearer* than it is has no such excuse and keeps the full squared cost.
    """
    if residual <= WALL_KNEE:
        return residual * residual
    return WALL_KNEE * (2 * residual - WALL_KNEE)


def _fit(
    readings: Sequence[Reading],
    distances: Sequence[float],
    prior: tuple[float, float, float],
    start: tuple[float, float],
) -> tuple[float, float, float, float, float]:
    """Best point from one start: returns (x, y, total cost, cost of the readings alone, error radius)."""
    prior_x, prior_y, prior_sigma = prior
    x, y = start

    def residuals(px: float, py: float) -> list[float]:
        return [math.log(d / _range(r, px, py)) / _sigma(r) for r, d in zip(readings, distances, strict=True)]

    def cost_at(px: float, py: float) -> float:
        return ((px - prior_x) ** 2 + (py - prior_y) ** 2) / prior_sigma**2 + sum(
            _loss(res) for res in residuals(px, py)
        )

    def normal_equations(px: float, py: float) -> tuple[float, float, float, float, float]:
        """Sums for one Gauss-Newton step: the 2x2 matrix (a, b; b, c) and the gradient (gx, gy)."""
        a = c = 1.0 / prior_sigma**2
        b = 0.0
        gx = (px - prior_x) / prior_sigma**2
        gy = (py - prior_y) / prior_sigma**2
        for r, res in zip(readings, residuals(px, py), strict=True):
            rng = _range(r, px, py)
            # Past the knee a reading pulls with constant force: the same as a smaller weight.
            weight = 1.0 if res <= WALL_KNEE else WALL_KNEE / res
            jx = -(px - r.x) / (rng**2 * _sigma(r))
            jy = -(py - r.y) / (rng**2 * _sigma(r))
            a += weight * jx * jx
            b += weight * jx * jy
            c += weight * jy * jy
            gx += weight * jx * res
            gy += weight * jy * res
        return a, b, c, gx, gy

    cost = cost_at(x, y)
    damping = 1e-3
    for _ in range(MAX_STEPS):
        a, b, c, gx, gy = normal_equations(x, y)
        # Levenberg-Marquardt: lean towards a short downhill step whenever a full step overshoots.
        da, dc = a * (1 + damping), c * (1 + damping)
        det = da * dc - b * b
        step_x = -(dc * gx - b * gy) / det
        step_y = -(da * gy - b * gx) / det
        new_cost = cost_at(x + step_x, y + step_y)
        if new_cost <= cost:
            x, y = x + step_x, y + step_y
            improved = cost - new_cost
            cost = new_cost
            damping = max(damping / 3, 1e-6)
            if improved < 1e-6 or math.hypot(step_x, step_y) < 1e-2:
                break
        else:
            damping *= 10
            if damping > 1e9:
                break

    a, b, c, _gx, _gy = normal_equations(x, y)
    # How far off the geometry allows: the trace of the inverse matrix.
    spread = math.sqrt((a + c) / (a * c - b * b))
    data_cost = cost - ((x - prior_x) ** 2 + (y - prior_y) ** 2) / prior_sigma**2
    return x, y, cost, data_cost, spread


def _starts(
    readings: Sequence[Reading], distances: Sequence[float], first: tuple[float, float]
) -> list[tuple[float, float]]:
    """Places to start the fit from: one start can settle in a poor answer when proxies are in a row."""
    order = sorted(range(len(readings)), key=lambda i: distances[i])
    nearest = readings[order[0]]
    radius = math.sqrt(max(distances[order[0]] ** 2 - nearest.dz**2, CORE_METRES**2))
    ring = [
        (
            nearest.x + radius * math.cos(2 * math.pi * k / RING_STARTS),
            nearest.y + radius * math.sin(2 * math.pi * k / RING_STARTS),
        )
        for k in range(RING_STARTS)
    ]
    return [first, *ring, *((readings[i].x, readings[i].y) for i in order[:NEAR_STARTS])]


def _mirror(readings: Sequence[Reading], x: float, y: float) -> tuple[float, float]:
    """
    The other place the readings would fit as well if the proxies cannot tell sides apart.

    That is the point's mirror image in the line the proxies lie along; with a single proxy (or
    several in one spot), which cannot tell any direction from another, the point straight across it.
    """
    n = len(readings)
    mean_x, mean_y = sum(r.x for r in readings) / n, sum(r.y for r in readings) / n
    sxx = sum((r.x - mean_x) ** 2 for r in readings)
    syy = sum((r.y - mean_y) ** 2 for r in readings)
    sxy = sum((r.x - mean_x) * (r.y - mean_y) for r in readings)
    if sxx + syy < CORE_METRES**2:
        return 2 * mean_x - x, 2 * mean_y - y
    angle = 0.5 * math.atan2(2 * sxy, sxx - syy)  # direction of the proxies' longest spread
    ux, uy = math.cos(angle), math.sin(angle)
    along = (x - mean_x) * ux + (y - mean_y) * uy
    foot_x, foot_y = mean_x + along * ux, mean_y + along * uy
    return 2 * foot_x - x, 2 * foot_y - y


def solve_position(
    readings: Sequence[Reading],
    prior: tuple[float, float, float] | None = None,
    *,
    side_known: bool = True,
) -> Fix | None:
    """
    The point that best fits the proxies' distances, or None when there are no readings.

    ``prior`` is ``(x, y, sigma)``: where the device was last believed to be and how far it may
    have got since (metres). Without one, a loose assumption that the device is somewhere around
    the proxies that hear it stands in, which keeps the answer sensible with one or two proxies.

    ``side_known`` says whether that earlier position can be trusted about which side of a row of
    proxies the device is on. It cannot when it came from a fix that was itself between two equally
    good places (pass one of those two as the prior): then only the readings may decide, or the
    answer would settle on one side by chance.
    """
    readings = [r for r in readings if r.distance > 0 and math.isfinite(r.distance)]
    if not readings:
        return None
    distances = [max(r.distance, CORE_METRES) for r in readings]
    centre = _start_point(readings)
    mirrored_prior = prior is not None and not side_known
    if prior is None:
        spread = min(max(median(distances), FIRST_FIX_MIN_SPREAD), FIRST_FIX_MAX_SPREAD)
        prior = (*centre, spread)
        start = centre
        side_known = False
    else:
        prior = (prior[0], prior[1], max(prior[2], CORE_METRES))
        # Start from the earlier position: with two proxies that is what keeps it on the right side.
        start = (prior[0], prior[1])

    x, y, cost, data_cost, spread = min(
        (_fit(readings, distances, prior, point) for point in _starts(readings, distances, start)),
        key=lambda fit: fit[2],
    )
    if len(readings) >= SCALE_MIN_PROXIES:
        # A weak or strong transmitter (a phone in a pocket, a loud beacon) makes every proxy read
        # too far or too near by the same factor. Estimate that factor from how the readings miss
        # on average, held back towards "no correction", and fit again without it.
        weights = [1.0 / _sigma(r) ** 2 for r in readings]
        miss = [math.log(d / _range(r, x, y)) for r, d in zip(readings, distances, strict=True)]
        factor = sum(w * m for w, m in zip(weights, miss, strict=True)) / (sum(weights) + 1.0 / SCALE_SIGMA**2)
        factor = min(max(factor, -SCALE_LIMIT), SCALE_LIMIT)
        distances = [d / math.exp(factor) for d in distances]
        x, y, cost, data_cost, spread = _fit(readings, distances, prior, (x, y))
    # A mirror image that fits as well as the answer: report the point between them, covering both.
    half_gap = 0.0
    side = None
    # An earlier position that did not know its side is as good a guess mirrored.
    other_prior = (*_mirror(readings, prior[0], prior[1]), prior[2]) if mirrored_prior else prior
    other = _fit(readings, distances, other_prior, _mirror(readings, x, y))
    gap = math.hypot(other[0] - x, other[1] - y)
    if gap > SAME_PLACE:
        if side_known:  # the earlier position counts towards telling the two apart
            tied = other[2] - cost < AMBIGUOUS_COST
        else:  # only the readings do, and they may prefer the mirror image
            tied = abs(other[3] - data_cost) < AMBIGUOUS_COST
            if not tied and other[3] < data_cost:
                # The guess carried forward was the wrong one of the two, so it says nothing
                # about where on this side the device is: fit again as if for the first time.
                fresh = (*centre, min(max(median(distances), FIRST_FIX_MIN_SPREAD), FIRST_FIX_MAX_SPREAD))
                x, y, cost, data_cost, spread = _fit(readings, distances, fresh, (other[0], other[1]))
        if tied:
            side = (x, y)
            x, y, half_gap = (x + other[0]) / 2, (y + other[1]) / 2, gap / 2
            data_cost, spread = max(data_cost, other[3]), max(spread, other[4])
    # Readings that contradict each other more than their expected scatter widen the error.
    misfit = math.sqrt(max(data_cost, 0.0) / len(readings))
    # However poor the geometry, the device is no farther from its nearest proxy than that proxy
    # says (give or take), so the geometry's share of the error cannot sensibly be larger than that.
    reach = max(REACH_FACTOR * min(distances), FIRST_FIX_MIN_SPREAD)
    error = math.hypot(min(spread, reach) * max(1.0, misfit), half_gap)
    return Fix(x, y, min(error, MAX_ERROR), len(readings), round(misfit, 2), side)


@dataclass
class PositionTracker:
    """One device's position over time: each fix leans on the one before."""

    fix: Fix | None = None
    stamp: float = field(default=-math.inf)

    def update(self, readings: Sequence[Reading], now: float) -> Fix | None:
        """
        Fold in this moment's readings (``now`` in monotonic seconds) and return the position.

        With no readings the last fix is kept until FORGET_SECONDS have passed, then dropped.
        """
        elapsed = now - self.stamp
        if self.fix is not None and elapsed > FORGET_SECONDS:
            self.fix = None
        if not readings:
            return self.fix
        fix = solve_position(readings)  # where these readings alone put it
        if fix is not None and self.fix is not None:
            # Most of the time a device is lying still or in a pocket on a chair, and then the
            # earlier position should count for a lot. Only when the new readings put it clearly
            # somewhere else is it taken to be on the move, and allowed a walking pace.
            jump = math.hypot(fix.x - self.fix.x, fix.y - self.fix.y)
            speed = WALK_SPEED if jump > self.fix.error + fix.error else STILL_SPEED
            last, sure = (self.fix.x, self.fix.y), self.fix.error
            if self.fix.side is not None:
                # The last fix was between two places: lean on one of them (the solver treats its
                # mirror image alike), with the error that place had on its own.
                last = self.fix.side
                apart = math.hypot(last[0] - self.fix.x, last[1] - self.fix.y)
                sure = math.sqrt(max(sure**2 - apart**2, CORE_METRES**2))
            reach = math.hypot(sure, speed * max(elapsed, 0.0))
            fix = solve_position(readings, (*last, reach), side_known=self.fix.side is None)
        if fix is not None:
            self.fix, self.stamp = fix, now
        return self.fix

    def reset(self) -> None:
        """Forget the position (eg the proxies were moved on the plan)."""
        self.fix = None
        self.stamp = -math.inf
