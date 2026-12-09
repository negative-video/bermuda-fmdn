"""
Calibrating distances from devices whose place on the map is known.

Bermuda turns a signal strength into meters with ``10 ** ((ref_power - rssi) / (10 * attenuation))``,
after adding the hearing proxy's own correction to the reading. The guided calibration measures
those numbers with a phone held 1 m and 3 m from a proxy. The map offers something easier: once
the proxies are pinned, every device put down at a known place (a TV that never moves, a phone
set down on a spot for half a minute) has a known distance to every proxy, and each proxy's
reading of it is one equation::

    reading = strength of the device at 1 m - the proxy's correction - 10 * fade rate * log10(meters)

``propose`` solves all of them at once, by least squares, for

* the **fade rate** (``attenuation``), shared by the whole home: here it comes out as the rate
  the home really has, walls included;
* each **proxy's correction** (``rssi_offset``): proxies that hear louder or quieter than the rest;
* each placed **device's own strength** at 1 m (its ``ref_power``).

What the readings cannot tell stays as it is: one device heard by one proxy only settles that
device's strength, and the fade rate moves only when the known distances differ enough to show it
and the readings agree well enough to pin it down, to a rate clearly other than the one in use
(``_rate_error``): noise alone moves the best-fitting rate by a few tenths from one day to the next.
A few readings through a thick wall are weighed down rather than believed (Huber weights), and so
is a known place right beside a proxy, where a pin a hand's width off is worth as much as a wall
(``_pin_weight``).

A proxy heard at fewer than ``MIN_PLACES`` known places keeps the correction it has. One reading
would otherwise set nearly all of it, wall and all: there is nothing to check that reading
against. Such a proxy is held to its present correction, and what it heard says next to nothing
about anything else either (a reading taken with a correction nobody has measured does not tell
how loud the device is). ``Proposal.thin`` names them: they need more known places.

One thing no reading can tell: whether every proxy hears a little better or every device is a
little louder (add the same to every strength and every correction and each reading still fits).
Proxies that hear worse than they should are common (one in a closet loses 20 dB); proxies that
hear better are not. So the proxy in the middle is taken as hearing normally, which several
proxies settle outright. Between two proxies (or the middle two of four) there is room left, and
the devices decide: in the middle, they are as loud as a device usually is (``typical``), as far
as that room allows. See ``_level``.

Pure math: nothing here touches Home Assistant.
"""

from __future__ import annotations

import math
import statistics
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

MIN_READINGS: Final = 5  # readings of a device by a proxy before their middle value counts
NEAREST_METERS: Final = 0.3  # closer than this the formula no longer holds: treated as this far
MIN_ATTENUATION: Final = 2.0  # a fade rate outside this range is not believed: the present one is kept
MAX_ATTENUATION: Final = 5.0  # (2 is open air with nothing in the way; indoors it is higher)
SPARE_READINGS: Final = 4  # readings there must be beyond one per unknown before the fade rate is worked out
MIN_OFFSET: Final = -30.0  # what a proxy's correction may be (the same limits as the setting)
MAX_OFFSET: Final = 30.0
MIN_REF_POWER: Final = -110.0  # what a device's strength at 1 m may be
MAX_REF_POWER: Final = -20.0
HOLD_OFFSET: Final = 0.05  # how firmly a proxy's correction is held to what it is now (a reading weighs 1)
HOLD_UNSETTLED: Final = HOLD_OFFSET / 100  # ...and a proxy never calibrated, beside ones that were (``propose``)
HOLD_ATTENUATION: Final = 1.0  # the same for the fade rate
MIN_PLACES: Final = 3  # known places a proxy must be heard at before the readings may move its correction
HOLD_THIN: Final = 1e4  # how firmly a proxy heard at fewer is held to the correction it has: it does not move
THIN_WEIGHT: Final = 1e-4  # ...and what each of its readings weighs: enough to settle a device nobody else hears
TELLING: Final = 4.0  # the readings must say this many times more about the fade rate than the hold does
RATE_ERROR_MOST: Final = 0.25  # a fitted fade rate that may be further off than this (one standard error) is not taken
RATE_ERRORS_APART: Final = 2.0  # ...nor one within this many standard errors of the rate in use
HUBER_DB: Final = 6.0  # a reading further than this from the fit counts for less
PIN_METERS: Final = 0.3  # how far off a pin or a known place may be on the plan (``_pin_weight``)
PIN_DB: Final = 5.0  # a reading that such an error would shift by this much counts for half
ROUNDS: Final = 4
# The map's own model, with the walls counted (``wall_model``). Each number starts from what homes
# usually have and is held to it as firmly as the given number of ordinary readings would hold it.
OPEN_RATE: Final = 2.2  # the fade rate with nothing in the way
OPEN_RATE_RANGE: Final = (1.6, 3.5)
HOLD_OPEN_RATE: Final = 150.0
WALL_DB: Final = 4.0  # what one inside wall costs (drywall about 3, brick 6 to 10)
WALL_DB_RANGE: Final = (0.0, 12.0)
HOLD_WALL_DB: Final = 3.0
FLOOR_DB: Final = 8.0  # what the floor between two stories costs (timber about 8, concrete twice that)
FLOOR_DB_RANGE: Final = (0.0, 25.0)
HOLD_FLOOR_DB: Final = 1.0


@dataclass(frozen=True)
class Observation:
    """What one proxy hears of one device at a known place."""

    device: str  # its address: a device has one strength, wherever it was put down
    proxy: str
    meters: float  # the real distance between them, floors included
    rssi: float  # dBm: the middle of the levels the proxy had of it (``rssi_window``), before its correction
    count: int = MIN_READINGS
    walls: float = 0.0  # walls on the straight line between them, as the scanned plan shows (``wall_model``)
    floors: int = 0  # stories between them


@dataclass(frozen=True)
class Proposal:
    """The settings the known places ask for, and how much better distances would be with them."""

    attenuation: float
    attenuation_fitted: bool  # False: the readings could not tell, so this is the present fade rate
    offsets: dict[str, float]  # proxy -> correction, dB
    ref_powers: dict[str, float]  # device -> strength at 1 m, dBm
    rms: float  # dB: how far the readings are from the fit, typically
    meters_off_before: float  # the middle error of the distances Bermuda gives now, in meters
    meters_off_after: float  # ... and with these settings
    rows: list[dict[str, float | str | int]] = field(default_factory=list)  # one per observation, for the page
    thin: tuple[str, ...] = ()  # proxies heard at too few known places: their correction is the one they had


def _solve(rows: Sequence[Sequence[float]], targets: Sequence[float], size: int) -> list[float]:
    """Least squares by the normal equations: the ``size`` unknowns that best give ``targets`` from ``rows``."""
    a = [[0.0] * (size + 1) for _ in range(size)]
    for row, target in zip(rows, targets, strict=True):
        for i in range(size):
            if row[i]:
                for j in range(size):
                    a[i][j] += row[i] * row[j]
                a[i][size] += row[i] * target
    for col in range(size):
        pivot = max(range(col, size), key=lambda r: abs(a[r][col]))
        a[col], a[pivot] = a[pivot], a[col]
        if abs(a[col][col]) < 1e-12:
            continue  # nothing says anything about this unknown: it stays 0
        for r in range(size):
            if r != col and a[r][col]:
                factor = a[r][col] / a[col][col]
                for c in range(col, size + 1):
                    a[r][c] -= factor * a[col][c]
    return [a[i][size] / a[i][i] if abs(a[i][i]) >= 1e-12 else 0.0 for i in range(size)]


def _log_meters(meters: float) -> float:
    return math.log10(max(meters, NEAREST_METERS))


def _pin_weight(meters: float, rate: float) -> float:
    """
    What a reading counts for (an ordinary one: 1), from how far off its known distance may be.

    A proxy's pin and a known place are put on the plan by hand, and are easily ``PIN_METERS``
    off. Across a room that changes nothing. Right beside the proxy it changes everything: at
    0.3 m, 0.3 m more is 9 dB at a fade rate of 3, more than a wall. So what that error could do
    to the reading (dB, at fade rate ``rate``) is set against ``PIN_DB``, about what a reading
    wanders by anyway, and the reading counts for less as the one passes the other: about a
    quarter right beside a proxy, two thirds at 1 m, all but everything from 3 m.
    """
    pin_db = 10 * rate * math.log10(1 + PIN_METERS / max(meters, NEAREST_METERS))
    return 1.0 / (1.0 + (pin_db / PIN_DB) ** 2)


def _telling(
    observations: Sequence[Observation], devices: Sequence[str], proxies: Sequence[str], weights: Sequence[float]
) -> float:
    """
    How much the readings can say about the fade rate.

    Only distances that differ in a way neither "this device is louder" nor "this proxy hears
    better" could explain tell the fade rate apart from those. So: what is left of the distances
    (their logarithms) once every device and every proxy has had its own level taken out, each
    reading counting for its weight.
    """
    size = len(devices) + len(proxies)
    rows, targets = [], []
    for seen, weight in zip(observations, weights, strict=True):
        root = math.sqrt(weight)
        row = [0.0] * size
        row[devices.index(seen.device)] = root
        row[len(devices) + proxies.index(seen.proxy)] = root
        rows.append(row)
        targets.append(root * _log_meters(seen.meters))
    for i in range(size):  # a breath of hold, so levels nothing pins down are still solved
        rows.append([1e-3 if j == i else 0.0 for j in range(size)])
        targets.append(0.0)
    levels = _solve(rows, targets, size)
    left = [
        target - sum(c * v for c, v in zip(row, levels, strict=True)) for row, target in zip(rows, targets, strict=True)
    ]
    return sum((10 * value) ** 2 for value in left[: len(observations)])


def _rate_error(left: Sequence[float], spare: int, tells: float) -> float:
    """
    How far off a fitted fade rate may be (one standard error).

    The usual figure of least squares: how far the readings are from the fit (``left``, dB, each
    times the root of its weight), with the allowance for a fit sitting closer to its own
    readings than to new ones (the readings there are over the ``spare`` ones), over the root of
    how much the known distances can say about the rate (``_telling``).
    """
    scatter = math.sqrt(sum(r * r for r in left) / spare)
    return scatter / math.sqrt(tells)


def _fit(
    observations: Sequence[Observation],
    devices: Sequence[str],
    proxies: Sequence[str],
    attenuation: float,
    offsets: Mapping[str, float],
    *,
    free_attenuation: bool,
    base: Sequence[float],
    holds: Sequence[float],
) -> tuple[dict[str, float], dict[str, float], float, list[float]]:
    """
    Strengths, corrections, fade rate and each observation's distance from the fit (dB).

    ``base`` is what each observation weighs before its distance from the fit is looked at, and
    ``holds`` how firmly each proxy's correction is held to what it is now (an ordinary reading
    weighs 1).
    """
    size = len(devices) + len(proxies) + (1 if free_attenuation else 0)
    weights = list(base)
    answer: list[float] = []
    residuals: list[float] = []
    for _ in range(ROUNDS):
        rows, targets = [], []
        for seen, weight in zip(observations, weights, strict=True):
            root = math.sqrt(weight)
            row = [0.0] * size
            row[devices.index(seen.device)] = root
            row[len(devices) + proxies.index(seen.proxy)] = -root
            fade = -10 * _log_meters(seen.meters)
            if free_attenuation:
                row[-1] = root * fade
                targets.append(root * seen.rssi)
            else:
                targets.append(root * (seen.rssi - fade * attenuation))
            rows.append(row)
        for i, (proxy, hold) in enumerate(zip(proxies, holds, strict=True)):  # each correction held to what it is now
            row = [0.0] * size
            row[len(devices) + i] = math.sqrt(hold)
            rows.append(row)
            targets.append(math.sqrt(hold) * offsets.get(proxy, 0.0))
        if free_attenuation:
            row = [0.0] * size
            row[-1] = math.sqrt(HOLD_ATTENUATION)
            rows.append(row)
            targets.append(math.sqrt(HOLD_ATTENUATION) * attenuation)
        answer = _solve(rows, targets, size)
        rate = answer[-1] if free_attenuation else attenuation
        residuals = [
            seen.rssi
            - (
                answer[devices.index(seen.device)]
                - answer[len(devices) + proxies.index(seen.proxy)]
                - 10 * rate * _log_meters(seen.meters)
            )
            for seen in observations
        ]
        weights = [
            weight if abs(r) <= HUBER_DB else weight * HUBER_DB / abs(r)
            for weight, r in zip(base, residuals, strict=True)
        ]
    powers = dict(zip(devices, answer[: len(devices)], strict=True))
    corrections = dict(zip(proxies, answer[len(devices) : len(devices) + len(proxies)], strict=True))
    return powers, corrections, (answer[-1] if free_attenuation else attenuation), residuals


@dataclass(frozen=True)
class WallModel:
    """How signals fade in this home with its walls counted: what the map works positions out with."""

    rate: float  # the fade rate with nothing in the way
    wall_db: float  # dB lost to each wall on the way
    floor_db: float  # dB lost to each story between
    offsets: dict[str, float]  # proxy -> correction, dB
    ref_powers: dict[str, float]  # device -> strength at 1 m, dBm
    rms: float  # dB: how far the readings are from the fit, typically
    left_over: list[float] = field(default_factory=list)  # dB each observation is louder than the fit, in their order

    @property
    def unseen_rms(self) -> float:
        """
        How far off the model is, typically, at a place it was not fitted to (dB).

        More than ``rms``: the fit had a level of its own to spend on every device and proxy, and
        the wall and story losses, so it sits closer to its own readings than to new ones. The
        usual allowance for that is made here (the readings there are over the readings to spare).
        On a real house with 47 readings from eleven places, each place left out in turn, the
        fit's 4.7 dB stood against 5.7 dB at the place left out; this gives 5.4.
        """
        readings = len(self.left_over)
        spare = readings - (len(self.offsets) + len(self.ref_powers) - 1 + 2)
        return self.rms * math.sqrt(readings / spare) if spare > 0 else math.inf


def wall_model(
    observations: Sequence[Observation], *, offsets: Mapping[str, float], typical: float
) -> WallModel | None:
    """
    The fade rate, the loss per wall and per story, and every proxy's and device's own level.

    The same sum as ``propose``, with two more terms: every reading is also weaker by ``wall_db``
    for each wall on the way and by ``floor_db`` for each story. The fade rate that comes out is
    then the one of open air, lower than the home's overall rate, which has the walls folded in.

    Few homes have enough known places to tell a wall's loss from the fade rate with confidence
    (far places are also the ones behind many walls). So each of the three is held toward what
    homes usually have, firmly enough that a handful of readings cannot run off with it, and kept
    within what walls and floors can be. With too little to go on at all: None.

    These numbers are the map's alone. The distance sensors and the room logic keep the settings
    ``propose`` gives, which make a distance right on average with no plan to look at.
    """
    seen = [o for o in observations if o.count >= MIN_READINGS and o.meters > 0]
    devices = sorted({o.device for o in seen})
    proxies = sorted({o.proxy for o in seen})
    if len(seen) - (len(devices) + len(proxies) - 1) < SPARE_READINGS:
        return None
    levels = len(devices) + len(proxies)
    size = levels + 3
    starts = (OPEN_RATE, WALL_DB, FLOOR_DB)
    ranges = (OPEN_RATE_RANGE, WALL_DB_RANGE, FLOOR_DB_RANGE)
    holds = [HOLD_OPEN_RATE, HOLD_WALL_DB, HOLD_FLOOR_DB]
    held = list(starts)
    # A known place right beside a proxy counts for less (the fade rate is held near the open one: by that).
    base = [_pin_weight(o.meters, OPEN_RATE) for o in seen]
    weights = list(base)
    answer: list[float] = []
    residuals: list[float] = []
    for _ in range(ROUNDS + len(starts)):
        rows, targets = [], []
        for o, weight in zip(seen, weights, strict=True):
            root = math.sqrt(weight)
            row = [0.0] * size
            row[devices.index(o.device)] = root
            row[len(devices) + proxies.index(o.proxy)] = -root
            row[levels:] = [-root * 10 * _log_meters(o.meters), -root * o.walls, -root * o.floors]
            rows.append(row)
            targets.append(root * o.rssi)
        for i, proxy in enumerate(proxies):
            row = [0.0] * size
            row[len(devices) + i] = math.sqrt(HOLD_OFFSET)
            rows.append(row)
            targets.append(math.sqrt(HOLD_OFFSET) * offsets.get(proxy, 0.0))
        for i, (hold, value) in enumerate(zip(holds, held, strict=True)):
            row = [0.0] * size
            row[levels + i] = math.sqrt(hold)
            rows.append(row)
            targets.append(math.sqrt(hold) * value)
        answer = _solve(rows, targets, size)
        rate, wall_db, floor_db = answer[levels:]
        residuals = [
            o.rssi
            - (
                answer[devices.index(o.device)]
                - answer[len(devices) + proxies.index(o.proxy)]
                - 10 * rate * _log_meters(o.meters)
                - wall_db * o.walls
                - floor_db * o.floors
            )
            for o in seen
        ]
        weights = [
            weight if abs(r) <= HUBER_DB else weight * HUBER_DB / abs(r)
            for weight, r in zip(base, residuals, strict=True)
        ]
        for i, (value, (least, most)) in enumerate(zip(answer[levels:], ranges, strict=True)):
            if not least <= value <= most:
                # Out of what it can be: nailed to the nearest end, and the rest worked out again around it.
                held[i], holds[i] = min(max(value, least), most), 1e9
    powers = dict(zip(devices, answer[: len(devices)], strict=True))
    corrections = dict(zip(proxies, answer[len(devices) : levels], strict=True))
    level = _level(corrections, powers, typical)
    return WallModel(
        rate=round(min(max(rate, OPEN_RATE_RANGE[0]), OPEN_RATE_RANGE[1]), 2),
        wall_db=round(min(max(wall_db, WALL_DB_RANGE[0]), WALL_DB_RANGE[1]), 1),
        floor_db=round(min(max(floor_db, FLOOR_DB_RANGE[0]), FLOOR_DB_RANGE[1]), 1),
        offsets={
            proxy: round(min(max(value + level, MIN_OFFSET), MAX_OFFSET), 1) for proxy, value in corrections.items()
        },
        ref_powers={
            device: round(min(max(value + level, MIN_REF_POWER), MAX_REF_POWER), 1) for device, value in powers.items()
        },
        rms=round(math.sqrt(sum(r * r for r in residuals) / len(residuals)), 1),
        left_over=[round(r, 1) for r in residuals],
    )


def _level(corrections: Mapping[str, float], powers: Mapping[str, float], typical: float) -> float:
    """
    What to add to every strength and every correction, which no reading can settle.

    The fit leaves the corrections where they were on average. From there the level may move
    until the middle proxy (either of the middle two) has no correction at all, and within that
    room it goes to where the middle device is as loud as ``typical``. A lone proxy has nothing to
    be compared with, so its correction is left alone.

    In whole dB (toward no change): strengths are kept in whole dB, and a level that is not would
    round each of them differently from the corrections it belongs with.
    """
    if len(corrections) < 2:
        return 0.0
    ordered = sorted(corrections.values())
    low, high = ordered[(len(ordered) - 1) // 2], ordered[len(ordered) // 2]
    room = (min(-high, 0.0), max(-low, 0.0))
    wanted = typical - statistics.median(powers.values())
    # (Rounded first to a millionth of a dB: a level of 10 that the sums made 9.9999999999999 is 10, not 9.)
    return float(math.trunc(round(min(max(wanted, room[0]), room[1]), 6)))


def meters_from(rssi: float, ref_power: float, offset: float, attenuation: float) -> float:
    """The distance Bermuda gives a raw reading with these settings."""
    return float(10 ** ((ref_power - (rssi + offset)) / (10 * attenuation)))


def propose(
    observations: Sequence[Observation],
    *,
    attenuation: float,
    offsets: Mapping[str, float],
    ref_powers: Mapping[str, float],
    typical: float,
    settled: Collection[str] = (),
) -> Proposal | None:
    """
    The settings that best explain what the proxies hear of devices at known places.

    ``attenuation``, ``offsets`` (per proxy) and ``ref_powers`` (per device, the one in use for
    it now) are the present settings: where the readings start from, and what "before" means.
    ``typical`` is the strength at 1 m of a device with no setting of its own (the reference
    power). Nothing to go on (no observations): None.

    A proxy heard at fewer than ``MIN_PLACES`` known places keeps its correction (but for the level
    every correction shares, see ``_level``) and is named in ``Proposal.thin``.

    ``settled`` are the proxies whose present correction came from an earlier calibration. What no
    reading can settle (the same added to every correction and strength) is fixed by holding each
    correction weakly to what it is now: on average, they do not change. A new proxy that needs
    20 dB would so take a few dB off each of the others. With settled proxies in the fit, the ones
    that are not are held a hundred times more weakly, so the settled ones decide that level and a
    new proxy takes its whole correction itself. None given (a first calibration): all are held alike.
    """
    seen = [o for o in observations if o.count >= MIN_READINGS and o.meters > 0]
    if not seen:
        return None
    devices = sorted({o.device for o in seen})
    proxies = sorted({o.proxy for o in seen})
    # A proxy heard at too few known places keeps its correction. Holding it is not enough: a reading
    # believed at a correction that cannot move would pull every device it heard, and through them every
    # other proxy, toward itself (all of them shifting together costs next to nothing). So its readings
    # count for next to nothing as well, which still settles the strength of a device nobody else hears.
    places = Counter(o.proxy for o in seen)
    thin = tuple(proxy for proxy in proxies if places[proxy] < MIN_PLACES)
    # A known place right beside a proxy counts for less: its distance is the least sure (``_pin_weight``).
    pins = [_pin_weight(o.meters, attenuation) for o in seen]
    base = [pin * (THIN_WEIGHT if o.proxy in thin else 1.0) for o, pin in zip(seen, pins, strict=True)]
    anchors = {proxy for proxy in settled if proxy in proxies and proxy not in thin}
    holds = [
        HOLD_THIN if proxy in thin else HOLD_OFFSET if proxy in anchors or not anchors else HOLD_UNSETTLED
        for proxy in proxies
    ]
    telling = [o for o in seen if o.proxy not in thin]
    telling_pins = [pin for o, pin in zip(seen, pins, strict=True) if o.proxy not in thin]
    told_devices = sorted({o.device for o in telling})
    told_proxies = sorted({o.proxy for o in telling})
    # Every device and every proxy is an unknown (less one: see ``_level``), and so is the fade rate. With
    # barely more readings than that, a fade rate can be found that fits them all and means nothing: three
    # devices heard by two proxies came out at 1.7 one hour and off the scale the next.
    spare = len(telling) - (len(told_devices) + len(told_proxies) - 1) - 1
    tells = _telling(telling, told_devices, told_proxies, telling_pins) if spare >= SPARE_READINGS else 0.0

    def settings(*, free: bool) -> tuple[Proposal, list[float]]:
        """The proposal with the fade rate worked out (``free``) or kept, and how far each reading is from it."""
        powers, corrections, rate, residuals = _fit(
            seen, devices, proxies, attenuation, offsets, free_attenuation=free, base=base, holds=holds
        )
        rate = round(rate, 2) if free else attenuation
        # The level is found among the proxies the readings say something of, and every proxy takes it:
        # one left out would give other distances than before to devices whose strength moved with it.
        level = _level({proxy: value for proxy, value in corrections.items() if proxy not in thin}, powers, typical)
        # How far the readings are from the fit: those of a proxy that was not fitted say nothing of that.
        told = [r for o, r in zip(seen, residuals, strict=True) if o.proxy not in thin] or residuals
        new_offsets = {  # (+ 0.0: a correction held at nothing is 0.0, not -0.0)
            proxy: round(min(max(value + level, MIN_OFFSET), MAX_OFFSET), 1) + 0.0
            for proxy, value in corrections.items()
        }
        new_powers = {
            device: float(round(min(max(value + level, MIN_REF_POWER), MAX_REF_POWER)))
            for device, value in powers.items()
        }
        rows: list[dict[str, float | str | int]] = []
        for o in seen:
            before = meters_from(o.rssi, ref_powers[o.device], offsets.get(o.proxy, 0.0), attenuation)
            after = meters_from(o.rssi, new_powers[o.device], new_offsets[o.proxy], max(rate, 0.1))
            rows.append(
                {
                    "device": o.device,
                    "proxy": o.proxy,
                    "meters": round(o.meters, 2),
                    "before": round(before, 2),
                    "after": round(after, 2),
                    "rssi": round(o.rssi, 1),
                    "readings": o.count,
                }
            )

        def off(key: str) -> float:
            return round(statistics.median(abs(float(row[key]) - float(row["meters"])) for row in rows), 2)

        proposal = Proposal(
            attenuation=rate,
            attenuation_fitted=free,
            offsets=new_offsets,
            ref_powers=new_powers,
            rms=round(math.sqrt(sum(r * r for r in told) / len(told)), 1),
            meters_off_before=off("before"),
            meters_off_after=off("after"),
            rows=rows,
            thin=thin,
        )
        return proposal, told

    kept, _told = settings(free=False)
    if tells < TELLING * HOLD_ATTENUATION:
        return kept
    found, told = settings(free=True)
    if not MIN_ATTENUATION <= found.attenuation <= MAX_ATTENUATION:
        return kept  # a fade rate no home has: the places or the pins are off somewhere, so it is left alone
    # A rate that fits a little better is found in any readings, noise alone moving it by a few tenths. It is
    # taken only when the readings pin it down, and to a rate that is clearly another than the one in use.
    left = [r * math.sqrt(pin) for r, pin in zip(told, telling_pins, strict=True)]
    error = _rate_error(left, spare, tells)
    if error > RATE_ERROR_MOST or abs(found.attenuation - attenuation) < RATE_ERRORS_APART * error:
        return kept
    # The settings are there to give distances. A lower fade rate can follow the readings a little more
    # closely in dB and still give worse distances, as it turns every dB a reading wanders into more
    # meters. A fade rate that does not better the distances of the one in use is not taken.
    return found if found.meters_off_after < kept.meters_off_after else kept
