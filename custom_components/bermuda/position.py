"""
Where a device is on the map: a position from the distances several proxies measure.

Bermuda already turns each proxy's signal strength into a distance. With the proxies placed on a
plan (see ``map_layout``), those distances pin the device down: this module finds the point that
fits them best, says how far off it may be, and steadies it over time.

**Why the fit is done on ratios.** A signal-strength reading is off by a few dB either way, and
a few dB is a *factor* in distance (6 dB is roughly half or double), not a number of meters. So a
proxy that says "10 m" may mean 5 to 20 m, while one that says "1 m" means 0.5 to 2 m. The fit
therefore scores each proxy by the ratio between its measured distance and the distance to the
candidate point (the difference of their logarithms). Near proxies then pin the point down
tightly and far ones only nudge it, without any hand-tuned weights. Under the usual model of
indoor radio (log-normal shadowing) this is the most likely position given the readings.

**Walls and weak transmitters.** A wall or a body in the way only ever makes a proxy read *too
far*, so a reading that is farther than fits is forgiven more than one that is nearer than fits.
And a device that transmits weakly (or loudly) makes *every* proxy read too far (or too near) by
the same factor; with three or more proxies that common factor is estimated and taken out. One
fix says little about it, and it changes slowly (a phone goes into a pocket and stays there for
minutes), so ``PositionTracker`` carries it from fix to fix: each fix that can tell nudges it, and
a fix from one or two proxies, which cannot, still has it taken out.

**How sure it is.** The answer comes with an error radius worked out from the geometry: three
proxies around the device give a small radius; two proxies, or proxies all in a line, cannot
tell one side of the line from the other, and the radius says so. A reading that fits badly (the
circles do not meet) widens it further. Leaning on the fix before narrows where the device is put,
but a ``PositionTracker`` never reports a radius smaller than one set of readings on its own has
given: what is wrong with the readings the same way every time (a proxy behind a wall reading
6 dB low) does not average out, however many fixes are folded together.

**Two places that fit equally well.** Proxies in a row (or only two of them) cannot tell a point
from its mirror image on the other side of the row. Rather than pick a side at random, the fit
tries several starting points, and when the best answer's mirror image fits as well as it does,
the position reported is the point between the two with a radius that covers both.

**Proxies that hear nothing.** A proxy that is listening and does not hear the device says
something too: the device is probably not close to it. Each such proxy (``Silent``) makes the
places within its reach less likely, by no more than how sure one can be that it would have
heard the device there (a quiet tag is missed often, a proxy that listens only part of the time
misses more). With a row of proxies this is often what tells the two sides of the row apart.
It only ever counts for a little: one real reading outweighs it, however many proxies are silent
they weigh together no more than two of them would, and a position they lead to that the
readings fit clearly worse than their own is not taken.

A proxy's reach depends on how loud the device is, which is not known. So the reach is not used
as a number of meters: it is used against the proxies that do hear the device. If a proxy hears
the device 15 dB above the weakest signal the silent proxy still reports, the silent proxy must
be about three times as far from the device as that one is, however loud the device. And when
the readings contradict each other, the distances are off for a reason the fit does not know,
and the reach with them: silence then counts for less, or nothing.

**Steadying.** Each new fix starts from the previous one: the device cannot have moved further
than a person walks in the time since, so the previous position counts as one more (soft)
measurement. That removes most of the second-to-second jitter and keeps the answer on the right
side of the line when only two proxies can hear the device, as long as it was known before.

Pure math, no Home Assistant imports.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from statistics import median
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .position_grid import Grid

# How far off one distance is, as a ratio (natural log units), when a reading does not say itself:
# 0.5 is about 6.5 dB at the usual indoor fade rate, i.e. a reading of 4 m most often means 2.4 to 6.6 m.
RATIO_SIGMA = 0.5
DRIFT_SPEED = 1.0  # m/s: how far a device has typically moved since a reading was taken
# A proxy on another floor hears through the ceiling, which adds an unknown loss: trust it less.
OTHER_FLOOR_SIGMA = 2.0  # multiplies RATIO_SIGMA
CORE_METERS = 0.3  # nothing is treated as closer to a proxy than this (the fit is singular at zero)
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
LOUDNESS_SECONDS = 300.0  # what was learned of a device's loudness fades over about this long
NEW_PLACE_METERS = 2.0  # further than this from where it was, a device's readings are new evidence of its loudness
# ...once every fix has put it that far off for this long. One fix that jumps is not a move: a still
# tag heard now and then is put a few meters off by a single poor reading and is back the next time.
AWAY_SECONDS = 10.0
RING_STARTS = 4  # the fit is also started from this many points on the nearest proxy's ring
NEAR_STARTS = 3  # ...and from this many of the nearest proxies themselves
SAME_PLACE = 0.25  # m: two answers closer than this are the same answer
AMBIGUOUS_COST = 1.0  # a mirror image fitting this nearly as well cannot be told from the answer itself
FORGET_SECONDS = 120.0  # an old fix says nothing about where the device is after this long unheard
# A proxy's reach is only roughly known (walls, how the device is held), so its edge is this many
# times softer than a reading's scatter: at the reach itself the proxy is taken to hear half the time.
SILENT_SIGMA = 1.5  # multiplies RATIO_SIGMA
# However long a proxy has heard nothing, it is never taken to be surer than this that it would
# have heard a device well inside its reach. That caps what silence can cost a place at about
# what a reading 1.8 scatters off costs, so silence breaks ties and never overrules readings.
SILENT_SURE = 0.8
# Silence counts in full while the readings agree with each other this well (see Fix.misfit),
# and not at all once they disagree this badly; in between, in proportion.
SILENT_MISFIT_FINE, SILENT_MISFIT_MOST = 0.4, 0.8
# Proxies that hear nothing are not so many witnesses. What makes one's silence mislead (the device
# is quieter than its settings say, lies in a pocket, the reach is out) makes them all mislead at
# once. So however many are silent, together they cost a place no more than this many of them could,
# each as sure as it gets: beyond that number every one's cost is cut to its share of that. One
# budget, shared, and not each cut by the square root of how many there are: that would still grow
# without end as proxies are added to a home, and with it what silence could overrule.
SILENT_TOGETHER = 2.0
# With the silent proxies counted in, the readings may fit worse than they did alone by no more than
# readings may disagree and still count as agreeing (SILENT_MISFIT_FINE, on top of the misfit they
# had: costs add up, so misfits add in squares). If they do, silence is trusted half as much and
# the fit is done again, this many times in all; after that the position is the readings' own.
SILENT_TRIES = 3


@dataclass(frozen=True)
class Reading:
    """One proxy's view of the device."""

    x: float  # the proxy's place on the plan, meters
    y: float
    distance: float  # how far away it measures the device, meters (straight line)
    dz: float = 0.0  # height difference between the proxy and the device's floor, meters
    other_floor: bool = False  # the proxy is on a different floor from the device
    # How far off this distance may be, as a ratio (natural log units): see ``reading_sigma``.
    sigma: float = RATIO_SIGMA
    proxy: str = ""  # which proxy (its address): what a ``position_grid.Grid`` knows it by


@dataclass(frozen=True)
class Silent:
    """A proxy that is listening but does not hear the device."""

    x: float  # the proxy's place on the plan, meters
    y: float
    # meters: how far away this proxy stops hearing the device, by the same sum that gave the readings their meters
    reach: float
    sure: float = SILENT_SURE  # how likely it would have heard the device by now if it were well within reach
    dz: float = 0.0  # height difference between the proxy and the device's floor, meters
    proxy: str = ""  # which proxy (its address): what a ``position_grid.Grid`` knows it by


@dataclass(frozen=True)
class Fix:
    """A position on the plan with how sure it is."""

    x: float
    y: float
    error: float  # meters: the device is most likely within this of (x, y)
    proxies: int  # how many proxies went into it
    misfit: float  # 1.0 = the readings agree as well as expected; larger = they contradict each other
    # When two places fit equally well, (x, y) is the point between them, the error reaches both,
    # and this is one of the two (the other is the same distance away on the opposite side).
    side: tuple[float, float] | None = None
    silent: int = 0  # how many listening proxies that did not hear it were taken into account
    # The factor taken out of every distance for the device's own loudness, as its logarithm:
    # above 0 it is quieter than its settings say (everything read too far), below 0 louder.
    loudness: float = 0.0

    @property
    def ambiguous(self) -> bool:
        """Whether two places fit the readings equally well."""
        return self.side is not None


def reading_sigma(scatter_db: float, attenuation: float, age: float = 0.0, meters: float = 1.0) -> float:
    """
    How far off a distance may be, as a ratio, from how far off its signal strength may be.

    ``scatter_db`` dB either way is a factor of ``10 ** (scatter_db / (10 * attenuation))`` in
    distance either way: the same few dB mean more meters at 10 m than at 1 m, and more at a low
    fade rate than at a high one. A reading taken ``age`` seconds ago is also out by however far
    the device has moved since, which matters most for a proxy it is close to (``meters``).
    """
    ratio = scatter_db * math.log(10.0) / (10.0 * max(attenuation, 1.0))
    return math.hypot(ratio, DRIFT_SPEED * max(age, 0.0) / max(meters, 1.0))


def _sigma(reading: Reading) -> float:
    return reading.sigma * (OTHER_FLOOR_SIGMA if reading.other_floor else 1.0)


def _range(reading: Reading | Silent, x: float, y: float) -> float:
    """Straight-line distance from a proxy to a point on the device's floor (never quite zero)."""
    return math.sqrt((x - reading.x) ** 2 + (y - reading.y) ** 2 + reading.dz**2 + CORE_METERS**2)


def _start_point(readings: Sequence[Reading]) -> tuple[float, float]:
    """The proxies' average place, nearer ones counting for more: a safe place to start the fit."""
    weights = [1.0 / max(r.distance, CORE_METERS) ** 2 for r in readings]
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


def _silence(
    silent: Silent, x: float, y: float, readings: Sequence[Reading] = (), distances: Sequence[float] = ()
) -> tuple[float, float, float, float]:
    """
    What one listening proxy's silence says about a point: (cost, pull, slope along x, slope along y).

    The proxy would be hearing a device at this point with a chance that falls from ``sure`` well
    inside its reach to nothing well outside it (a smooth edge, as the reach is only roughly known).
    The cost is how unlikely its silence then is, on the same scale as a reading's squared miss.
    ``pull`` and the slopes are what the fit needs to move away from the proxy.

    The reach is stretched or shrunk by how much nearer or farther this point is from the proxies
    that hear the device than they measured: a point nearer to them than they say means a quieter
    device, which the silent proxy loses sooner too. That makes the comparison one of signal
    strengths between proxies, which does not depend on how loud the device is.
    """
    rng = _range(silent, x, y)
    inside = math.log(silent.reach / rng)  # positive = within reach
    sx, sy = -(x - silent.x) / rng**2, -(y - silent.y) / rng**2
    total = sum(1.0 / _sigma(r) ** 2 for r in readings)
    for r, d in zip(readings, distances, strict=True):
        share = 1.0 / (_sigma(r) ** 2 * total)
        near = _range(r, x, y)
        inside -= share * math.log(d / near)
        sx += share * (x - r.x) / near**2
        sy += share * (y - r.y) / near**2
    sigma = RATIO_SIGMA * SILENT_SIGMA
    inside /= sigma
    sure = min(max(silent.sure, 0.0), SILENT_SURE)
    miss = 1.0 - sure * 0.5 * (1.0 + math.erf(inside / math.sqrt(2.0)))
    pull = sure * math.exp(-0.5 * inside * inside) / (math.sqrt(2.0 * math.pi) * miss)
    return -2.0 * math.log(miss), pull, sx / sigma, sy / sigma


def silence_trust(misfit: float) -> float:
    """How far silence is trusted (0 to 1) when the readings agree with each other this well (``Fix.misfit``)."""
    trust = (SILENT_MISFIT_MOST - misfit) / (SILENT_MISFIT_MOST - SILENT_MISFIT_FINE)
    return min(max(trust, 0.0), 1.0)


def silence_share(count: int) -> float:
    """What each of ``count`` silent proxies' cost is multiplied by, so that together they keep to SILENT_TOGETHER."""
    return min(1.0, SILENT_TOGETHER / count) if count > 0 else 0.0


def silence_went_too_far(misfit: float, alone: float) -> bool:
    """
    Whether counting the silent proxies in made the readings fit clearly worse.

    ``misfit``: the readings' own at the position found with silence, the device taken to be as
    loud as it was found without; ``alone``: their misfit at the position found without.
    """
    return misfit > math.hypot(alone, SILENT_MISFIT_FINE)


def _fit(
    readings: Sequence[Reading],
    distances: Sequence[float],
    prior: tuple[float, float, float],
    start: tuple[float, float],
    silent: Sequence[Silent] = (),
    share: float = 1.0,
) -> tuple[float, float, float, float, float]:
    """
    Best point from one start: returns (x, y, total cost, cost of the readings alone, error radius).

    ``share``: what each silent proxy's cost is multiplied by (``silence_share``).
    """
    prior_x, prior_y, prior_sigma = prior
    x, y = start

    def residuals(px: float, py: float) -> list[float]:
        return [math.log(d / _range(r, px, py)) / _sigma(r) for r, d in zip(readings, distances, strict=True)]

    def silence_at(px: float, py: float) -> float:
        return share * sum(_silence(s, px, py, readings, distances)[0] for s in silent)

    def cost_at(px: float, py: float) -> float:
        return (
            ((px - prior_x) ** 2 + (py - prior_y) ** 2) / prior_sigma**2
            + sum(_loss(res) for res in residuals(px, py))
            + silence_at(px, py)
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
        for s in silent:
            _cost, pull, sx, sy = _silence(s, px, py, readings, distances)
            a += share * pull * pull * sx * sx
            b += share * pull * pull * sx * sy
            c += share * pull * pull * sy * sy
            gx += share * pull * sx
            gy += share * pull * sy
        return a, b, c, gx, gy

    cost = cost_at(x, y)
    damping = 1e-3
    for _ in range(MAX_STEPS):
        a, b, c, gx, gy = normal_equations(x, y)
        # Levenberg-Marquardt: lean toward a short downhill step whenever a full step overshoots.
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
    data_cost = cost - ((x - prior_x) ** 2 + (y - prior_y) ** 2) / prior_sigma**2 - silence_at(x, y)
    return x, y, cost, data_cost, spread


def _starts(
    readings: Sequence[Reading], distances: Sequence[float], first: tuple[float, float]
) -> list[tuple[float, float]]:
    """Places to start the fit from: one start can settle in a poor answer when proxies are in a row."""
    order = sorted(range(len(readings)), key=lambda i: distances[i])
    nearest = readings[order[0]]
    radius = math.sqrt(max(distances[order[0]] ** 2 - nearest.dz**2, CORE_METERS**2))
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
    if sxx + syy < CORE_METERS**2:
        return 2 * mean_x - x, 2 * mean_y - y
    angle = 0.5 * math.atan2(2 * sxy, sxx - syy)  # direction of the proxies' longest spread
    ux, uy = math.cos(angle), math.sin(angle)
    along = (x - mean_x) * ux + (y - mean_y) * uy
    foot_x, foot_y = mean_x + along * ux, mean_y + along * uy
    return 2 * foot_x - x, 2 * foot_y - y


def _usable(readings: Sequence[Reading]) -> list[Reading]:
    """The readings that say something: a real distance."""
    return [r for r in readings if r.distance > 0 and math.isfinite(r.distance)]


def solve_position(
    readings: Sequence[Reading],
    prior: tuple[float, float, float] | None = None,
    *,
    other: tuple[float, float] | None = None,
    silent: Sequence[Silent] = (),
    loudness: tuple[float, float] | None = None,
) -> Fix | None:
    """
    The point that best fits the proxies' distances, or None when there are no readings.

    See :func:`_solve` for ``prior``, ``other`` and ``loudness``. ``silent`` is the proxies that are
    listening and do not hear the device: places within their reach become less likely (see
    :class:`Silent`). They never make a position on their own, and they count for less the worse
    the readings agree with each other (SILENT_MISFIT_FINE to SILENT_MISFIT_MOST): the position is
    first worked out from the readings alone to see.

    However many proxies are silent, together they weigh no more than SILENT_TOGETHER of them
    would. And the position they lead to has to be one the readings still fit about as well as
    the one they found alone: if not, silence is trusted half as much and the fit done again
    (SILENT_TRIES), and failing that the readings' own position stands.
    """
    fix = _solve(readings, prior, other, loudness=loudness)
    if fix is None or not silent:
        return fix
    trust = silence_trust(fix.misfit)
    silent = [
        replace(s, sure=min(s.sure, SILENT_SURE))
        for s in silent
        if s.sure > 0 and s.reach > 0 and math.isfinite(s.reach)
    ]
    if trust <= 0 or not silent:
        return fix
    share = silence_share(len(silent))
    for _ in range(SILENT_TRIES):
        told = _solve(readings, prior, other, [replace(s, sure=s.sure * trust) for s in silent], loudness, share)
        if told is not None and not silence_went_too_far(_misfit_at(readings, told, fix.loudness), fix.misfit):
            return told
        trust /= 2.0
    return fix


def _misfit_at(readings: Sequence[Reading], fix: Fix, loudness: float) -> float:
    """
    How well the readings fit a position (as ``Fix.misfit``), the device being as loud as ``loudness`` says.

    A fit is free to take the device for quieter or louder, and with three proxies that alone lets
    it move a long way with the readings still agreeing. Held to one loudness, they show how far
    it went. Of two places that fit equally well, one is looked at.
    """
    readings = _usable(readings)
    x, y = fix.side or (fix.x, fix.y)
    cost = sum(
        _loss(math.log(max(r.distance, CORE_METERS) / math.exp(loudness) / _range(r, x, y)) / _sigma(r))
        for r in readings
    )
    return math.sqrt(cost / len(readings))


def _solve(
    readings: Sequence[Reading],
    prior: tuple[float, float, float] | None,
    other: tuple[float, float] | None,
    silent: Sequence[Silent] = (),
    loudness: tuple[float, float] | None = None,
    share: float = 1.0,
) -> Fix | None:
    """
    The point that best fits the proxies' distances, or None when there are no readings.

    ``prior`` is ``(x, y, sigma)``: where the device was last believed to be and how far it may
    have got since (meters). Without one, a loose assumption that the device is somewhere around
    the proxies that hear it stands in, which keeps the answer sensible with one or two proxies.

    ``other`` is for an earlier fix that was between two equally good places: pass one of the two
    as the prior and the second here. Each is then followed up on its own, and the device is only
    put on one side when the readings make that side clearly the better fit, never by chance.

    ``loudness`` is what is known already of the factor the device's own loudness puts on every
    distance: its logarithm and how unsure that is (see ``Fix.loudness``). It is taken out before
    the fit, and three or more proxies then correct it. Without it nothing is known: no factor,
    give or take SCALE_SIGMA.

    ``silent`` and ``share`` (what each silent proxy's cost is multiplied by): see
    :func:`solve_position`, which is what to call.
    """
    readings = _usable(readings)
    if not readings:
        return None
    known, unsure = loudness if loudness is not None else (0.0, SCALE_SIGMA)
    measured = [max(r.distance, CORE_METERS) for r in readings]
    distances = [d / math.exp(known) for d in measured]
    # A reach is in the same meters as the distances, so it is corrected with them (here and below).
    silent = [replace(s, reach=s.reach / math.exp(known)) for s in silent]
    center = _start_point(readings)
    if prior is None:
        spread = min(max(median(distances), FIRST_FIX_MIN_SPREAD), FIRST_FIX_MAX_SPREAD)
        prior = (*center, spread)
        start = center
        other = None
    else:
        prior = (prior[0], prior[1], max(prior[2], CORE_METERS))
        # Start from the earlier position: with two proxies that is what keeps it on the right side.
        start = (prior[0], prior[1])

    x, y, cost, data_cost, spread = min(
        (_fit(readings, distances, prior, point, silent, share) for point in _starts(readings, distances, start)),
        key=lambda fit: fit[2],
    )
    factor = known
    if len(readings) >= SCALE_MIN_PROXIES:
        # A weak or strong transmitter (a phone in a pocket, a loud beacon) makes every proxy read
        # too far or too near by the same factor. Estimate that factor from how the readings miss
        # on average (the surer readings counting for more), held back toward what was known of
        # it, and fit again without it.
        weights = [1.0 / _sigma(r) ** 2 for r in readings]
        miss = [math.log(d / _range(r, x, y)) for r, d in zip(readings, distances, strict=True)]
        more = sum(w * m for w, m in zip(weights, miss, strict=True)) / (sum(weights) + 1.0 / unsure**2)
        factor = min(max(known + more, -SCALE_LIMIT), SCALE_LIMIT)
        distances = [d / math.exp(factor) for d in measured]
        silent = [replace(s, reach=s.reach * math.exp(known - factor)) for s in silent]
        x, y, cost, data_cost, spread = _fit(readings, distances, prior, (x, y), silent, share)
    # Is there a second place that fits as well? Either the mirror image of the answer in the line
    # of proxies, or what the other of two earlier candidates has become.
    mirror = _mirror(readings, x, y)
    if other is None:
        rival = _fit(readings, distances, prior, mirror, silent, share)
    else:
        rival_prior = (other[0], other[1], prior[2])
        rival = min(
            (_fit(readings, distances, rival_prior, point, silent, share) for point in (other, mirror)),
            key=lambda fit: fit[2],
        )
    half_gap = 0.0
    side = None
    gap = math.hypot(rival[0] - x, rival[1] - y)
    if gap > SAME_PLACE:
        if abs(rival[2] - cost) < AMBIGUOUS_COST:
            # Nothing to choose between them: report the point between the two, covering both.
            side = (x, y)
            x, y, half_gap = (x + rival[0]) / 2, (y + rival[1]) / 2, gap / 2
            data_cost, spread = max(data_cost, rival[3]), max(spread, rival[4])
        elif rival[2] < cost:
            x, y, cost, data_cost, spread = rival
    # Readings that contradict each other more than their expected scatter widen the error.
    misfit = math.sqrt(max(data_cost, 0.0) / len(readings))
    # However poor the geometry, the device is no farther from its nearest proxy than that proxy
    # says (give or take), so the geometry's share of the error cannot sensibly be larger than that.
    reach = max(REACH_FACTOR * min(distances), FIRST_FIX_MIN_SPREAD)
    error = math.hypot(min(spread, reach) * max(1.0, misfit), half_gap)
    return Fix(x, y, min(error, MAX_ERROR), len(readings), round(misfit, 2), side, len(silent), round(factor, 3))


def _faded(loudness: float, sigma: float, keep: float) -> tuple[float, float]:
    """What was learned of a device's loudness, ``keep`` of it left: the rest is back to what is usual of a device."""
    return loudness * keep, math.sqrt(sigma**2 * keep**2 + SCALE_SIGMA**2 * (1.0 - keep**2))


@dataclass
class PositionTracker:
    """One device's position over time: each fix leans on the one before."""

    fix: Fix | None = None
    stamp: float = field(default=-math.inf)
    # What the fixes so far say of the device's own loudness (see ``Fix.loudness``), and how unsure that is.
    loudness: float = 0.0
    loudness_sigma: float = SCALE_SIGMA
    loudness_stamp: float = field(default=-math.inf)
    # The same, as it stood before the device came to where it is now, and where that is. Readings
    # at one place are one piece of evidence however often they come round.
    elsewhere: tuple[float, float] = (0.0, SCALE_SIGMA)
    place: tuple[float, float] | None = None
    place_since: float = field(default=-math.inf)
    # Since when every fix has put it farther than NEW_PLACE_METERS from that place (None: the last
    # one did not), and what was known of its loudness when that began.
    away_since: float | None = None
    left_with: tuple[float, float] = (0.0, SCALE_SIGMA)
    # How sure the fix is taking the fixes before it at their word, in meters: what the next one
    # leans on. The fix's own ``error`` is never smaller than ``least``: the smallest radius one
    # set of readings alone has given, as far as the device can have got since.
    sure: float = 0.0
    least: float = 0.0

    def stayed(self, now: float) -> float:
        """
        How many seconds the device has kept within NEW_PLACE_METERS of where it is (0: no place yet).

        Fixes that put it farther off do not end that until they have done so for AWAY_SECONDS.
        """
        return max(now - self.place_since, 0.0) if self.place is not None else 0.0

    def update(
        self, readings: Sequence[Reading], now: float, silent: Sequence[Silent] = (), grid: Grid | None = None
    ) -> Fix | None:
        """
        Fold in this moment's readings (``now`` in monotonic seconds) and return the position.

        With no readings the last fix is kept until FORGET_SECONDS have passed, then dropped.
        ``silent``: the proxies that are listening and do not hear the device (see :class:`Silent`).

        ``grid``: the device's floor cut into squares (``position_grid``). With one, every place
        on the floor is weighed instead of a best point being searched for. A grid that does not
        know one of the proxies is not used.
        """
        elapsed = now - self.stamp
        if self.fix is not None and elapsed > FORGET_SECONDS:
            self.fix, self.place, self.away_since = None, None, None
        if not readings:
            return self.fix
        if grid is not None and not grid.covers(readings):
            grid = None
        # What was learned of the device's loudness fades slowly: back toward "as loud as its settings say".
        keep = math.exp(-max(now - self.loudness_stamp, 0.0) / LOUDNESS_SECONDS)
        self.loudness, self.loudness_sigma = _faded(self.loudness, self.loudness_sigma, keep)
        self.elsewhere = _faded(*self.elsewhere, keep)
        self.loudness_stamp = now
        # With enough proxies to tell "it is quiet" from "it is far", that is worked out from these
        # readings and what was learned at other places, not from the last fix's answer. A device lying
        # still gives the same readings every two seconds: fed its own answer back as something known,
        # each fix found it a little quieter again than the last, until a relay 1 m from a proxy was
        # drawn 3 m away (a real house, 2026-12-08). All that was learned, here too, is for when too
        # few proxies hear it.
        enough = sum(1 for r in _usable(readings) if grid is None or r.proxy in grid.expected) >= SCALE_MIN_PROXIES
        loudness = self.elsewhere if enough else (self.loudness, self.loudness_sigma)
        # Where these readings alone put it. With an earlier fix this only shows whether the device
        # has moved, which the silent proxies add nothing to; the fix proper, below, has them.
        look = grid.look(readings, silent=silent, loudness=loudness) if grid is not None else None
        if look is not None:
            fix: Fix | None = look.fix(rough=self.fix is not None)
        else:
            fix = solve_position(readings, silent=() if self.fix is not None else silent, loudness=loudness)
        alone, drift = fix, 0.0
        if fix is not None and self.fix is not None:
            # Most of the time a device is lying still or in a pocket on a chair, and then the
            # earlier position should count for a lot. Only when the new readings put it clearly
            # somewhere else is it taken to be on the move, and allowed a walking pace.
            jump = math.hypot(fix.x - self.fix.x, fix.y - self.fix.y)
            speed = WALK_SPEED if jump > self.sure + fix.error else STILL_SPEED
            last, sure, other = (self.fix.x, self.fix.y), self.sure, None
            if self.fix.side is not None:
                # The last fix was between two places: follow both up, each with the error it had
                # on its own.
                last = self.fix.side
                other = (2 * self.fix.x - last[0], 2 * self.fix.y - last[1])
                apart = math.hypot(last[0] - self.fix.x, last[1] - self.fix.y)
                sure = math.sqrt(max(sure**2 - apart**2, CORE_METERS**2))
            drift = speed * max(elapsed, 0.0)
            reach = math.hypot(sure, drift)
            if look is not None:
                fix = look.fix((*last, reach), other)
            else:
                fix = solve_position(readings, (*last, reach), other=other, silent=silent, loudness=loudness)
        if fix is not None:
            # Fix after fix of a device lying still narrows the answer as if each were new evidence.
            # What is wrong with the readings the same way every time is not: the circle drawn is
            # never smaller than one set of readings alone has had it. These, or better ones a
            # moment ago: when two of three proxies miss the device for a few seconds it is still
            # known as well as the three knew it, give or take how far it can have got. The next
            # fix leans on the narrow answer all the same, so the position is as steady as before.
            self.sure = fix.error
            if alone is not None:
                self.least = min(alone.error, math.hypot(self.least, drift)) if self.fix is not None else alone.error
                fix = replace(fix, error=max(fix.error, self.least))
            self.fix, self.stamp = fix, now
            if self.place is None:
                self.place, self.place_since = (fix.x, fix.y), now
            elif math.hypot(fix.x - self.place[0], fix.y - self.place[1]) <= NEW_PLACE_METERS:
                self.away_since = None  # still there, or back after a fix that jumped
            else:
                if self.away_since is None:
                    self.away_since, self.left_with = now, (self.loudness, self.loudness_sigma)
                if now - self.away_since >= AWAY_SECONDS:
                    # Somewhere else now: what the last place said of its loudness is learned (as it
                    # stood when the device left, a little faded since).
                    faded = math.exp(-(now - self.away_since) / LOUDNESS_SECONDS)
                    self.elsewhere = _faded(*self.left_with, faded)
                    self.place, self.place_since, self.away_since = (fix.x, fix.y), now, None
            if fix.proxies >= SCALE_MIN_PROXIES:
                # Enough proxies to tell "it is quiet" from "it is far": keep what they said, as sure
                # as one set of readings on top of the other places makes it.
                told = sum(1.0 / _sigma(r) ** 2 for r in _usable(readings))
                self.loudness = fix.loudness
                self.loudness_sigma = 1.0 / math.sqrt(told + 1.0 / loudness[1] ** 2)
        return self.fix

    def reset(self) -> None:
        """Forget the position (eg the proxies were moved on the plan), and what it said of the device's loudness."""
        self.fix = None
        self.stamp = -math.inf
        self.loudness, self.loudness_sigma, self.loudness_stamp = 0.0, SCALE_SIGMA, -math.inf
        self.elsewhere, self.place, self.place_since = (0.0, SCALE_SIGMA), None, -math.inf
        self.away_since, self.left_with = None, (0.0, SCALE_SIGMA)
        self.sure, self.least = 0.0, 0.0
