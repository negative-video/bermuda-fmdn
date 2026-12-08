"""
Calibrating distances from devices whose place on the map is known.

Bermuda turns a signal strength into metres with ``10 ** ((ref_power - rssi) / (10 * attenuation))``,
after adding the hearing proxy's own correction to the reading. The guided calibration measures
those numbers with a phone held 1 m and 3 m from a proxy. The map offers something easier: once
the proxies are pinned, every device put down at a known place (a TV that never moves, a phone
set down on a spot for half a minute) has a known distance to every proxy, and each proxy's
reading of it is one equation::

    reading = strength of the device at 1 m - the proxy's correction - 10 * fade rate * log10(metres)

``propose`` solves all of them at once, by least squares, for

* the **fade rate** (``attenuation``), shared by the whole home: here it comes out as the rate
  the home really has, walls included;
* each **proxy's correction** (``rssi_offset``): proxies that hear louder or quieter than the rest;
* each placed **device's own strength** at 1 m (its ``ref_power``).

What the readings cannot tell stays as it is: one device heard by one proxy only settles that
device's strength, and the fade rate moves only when the known distances differ enough to show it.
A few readings through a thick wall are weighed down rather than believed (Huber weights).

One thing no reading can tell: whether every proxy hears a little better or every device is a
little louder (add the same to every strength and every correction and each reading still fits).
Proxies that hear worse than they should are common (one in a cupboard loses 20 dB); proxies that
hear better are not. So the proxy in the middle is taken as hearing normally, which several
proxies settle outright. Between two proxies (or the middle two of four) there is room left, and
the devices decide: in the middle, they are as loud as a device usually is (``typical``), as far
as that room allows. See ``_level``.

Pure maths: nothing here touches Home Assistant.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

MIN_READINGS: Final = 5  # readings of a device by a proxy before their middle value counts
NEAREST_METRES: Final = 0.3  # closer than this the formula no longer holds: treated as this far
MIN_ATTENUATION: Final = 2.0  # a fade rate outside this range is not believed: the present one is kept
MAX_ATTENUATION: Final = 5.0  # (2 is open air with nothing in the way; indoors it is higher)
SPARE_READINGS: Final = 4  # readings there must be beyond one per unknown before the fade rate is worked out
MIN_OFFSET: Final = -30.0  # what a proxy's correction may be (the same limits as the setting)
MAX_OFFSET: Final = 30.0
MIN_REF_POWER: Final = -110.0  # what a device's strength at 1 m may be
MAX_REF_POWER: Final = -20.0
HOLD_OFFSET: Final = 0.05  # how firmly a proxy's correction is held to what it is now (a reading weighs 1)
HOLD_ATTENUATION: Final = 1.0  # the same for the fade rate
TELLING: Final = 4.0  # the readings must say this many times more about the fade rate than the hold does
HUBER_DB: Final = 6.0  # a reading further than this from the fit counts for less
ROUNDS: Final = 4


@dataclass(frozen=True)
class Observation:
    """What one proxy hears of one device at a known place."""

    device: str  # its address: a device has one strength, wherever it was put down
    proxy: str
    metres: float  # the real distance between them, floors included
    rssi: float  # dBm: the middle of the levels the proxy had of it (``rssi_window``), before its correction
    count: int = MIN_READINGS


@dataclass(frozen=True)
class Proposal:
    """The settings the known places ask for, and how much better distances would be with them."""

    attenuation: float
    attenuation_fitted: bool  # False: the readings could not tell, so this is the present fade rate
    offsets: dict[str, float]  # proxy -> correction, dB
    ref_powers: dict[str, float]  # device -> strength at 1 m, dBm
    rms: float  # dB: how far the readings are from the fit, typically
    metres_off_before: float  # the middle error of the distances Bermuda gives now, in metres
    metres_off_after: float  # ... and with these settings
    rows: list[dict[str, float | str | int]] = field(default_factory=list)  # one per observation, for the page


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


def _log_metres(metres: float) -> float:
    return math.log10(max(metres, NEAREST_METRES))


def _telling(observations: Sequence[Observation], devices: Sequence[str], proxies: Sequence[str]) -> float:
    """
    How much the readings can say about the fade rate.

    Only distances that differ in a way neither "this device is louder" nor "this proxy hears
    better" could explain tell the fade rate apart from those. So: what is left of the distances
    (their logarithms) once every device and every proxy has had its own level taken out.
    """
    size = len(devices) + len(proxies)
    rows, targets = [], []
    for seen in observations:
        row = [0.0] * size
        row[devices.index(seen.device)] = 1.0
        row[len(devices) + proxies.index(seen.proxy)] = 1.0
        rows.append(row)
        targets.append(_log_metres(seen.metres))
    for i in range(size):  # a breath of hold, so levels nothing pins down are still solved
        rows.append([1e-3 if j == i else 0.0 for j in range(size)])
        targets.append(0.0)
    levels = _solve(rows, targets, size)
    left = [
        target - sum(c * v for c, v in zip(row, levels, strict=True)) for row, target in zip(rows, targets, strict=True)
    ]
    return sum((10 * value) ** 2 for value in left[: len(observations)])


def _fit(
    observations: Sequence[Observation],
    devices: Sequence[str],
    proxies: Sequence[str],
    attenuation: float,
    offsets: Mapping[str, float],
    *,
    free_attenuation: bool,
) -> tuple[dict[str, float], dict[str, float], float, list[float]]:
    """Strengths, corrections, fade rate and each observation's distance from the fit (dB)."""
    size = len(devices) + len(proxies) + (1 if free_attenuation else 0)
    weights = [1.0] * len(observations)
    answer: list[float] = []
    residuals: list[float] = []
    for _ in range(ROUNDS):
        rows, targets = [], []
        for seen, weight in zip(observations, weights, strict=True):
            root = math.sqrt(weight)
            row = [0.0] * size
            row[devices.index(seen.device)] = root
            row[len(devices) + proxies.index(seen.proxy)] = -root
            fade = -10 * _log_metres(seen.metres)
            if free_attenuation:
                row[-1] = root * fade
                targets.append(root * seen.rssi)
            else:
                targets.append(root * (seen.rssi - fade * attenuation))
            rows.append(row)
        for i, proxy in enumerate(proxies):  # each correction held, weakly, to what it is now
            row = [0.0] * size
            row[len(devices) + i] = math.sqrt(HOLD_OFFSET)
            rows.append(row)
            targets.append(math.sqrt(HOLD_OFFSET) * offsets.get(proxy, 0.0))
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
                - 10 * rate * _log_metres(seen.metres)
            )
            for seen in observations
        ]
        weights = [1.0 if abs(r) <= HUBER_DB else HUBER_DB / abs(r) for r in residuals]
    powers = dict(zip(devices, answer[: len(devices)], strict=True))
    corrections = dict(zip(proxies, answer[len(devices) : len(devices) + len(proxies)], strict=True))
    return powers, corrections, (answer[-1] if free_attenuation else attenuation), residuals


def _level(corrections: Mapping[str, float], powers: Mapping[str, float], typical: float) -> float:
    """
    What to add to every strength and every correction, which no reading can settle.

    The fit leaves the corrections where they were on average. From there the level may move
    until the middle proxy (either of the middle two) has no correction at all, and within that
    room it goes to where the middle device is as loud as ``typical``. A lone proxy has nothing to
    be compared with, so its correction is left alone.

    In whole dB (towards no change): strengths are kept in whole dB, and a level that is not would
    round each of them differently from the corrections it belongs with.
    """
    if len(corrections) < 2:
        return 0.0
    ordered = sorted(corrections.values())
    low, high = ordered[(len(ordered) - 1) // 2], ordered[len(ordered) // 2]
    room = (min(-high, 0.0), max(-low, 0.0))
    wanted = typical - statistics.median(powers.values())
    return float(math.trunc(min(max(wanted, room[0]), room[1])))


def metres_from(rssi: float, ref_power: float, offset: float, attenuation: float) -> float:
    """The distance Bermuda gives a raw reading with these settings."""
    return float(10 ** ((ref_power - (rssi + offset)) / (10 * attenuation)))


def propose(
    observations: Sequence[Observation],
    *,
    attenuation: float,
    offsets: Mapping[str, float],
    ref_powers: Mapping[str, float],
    typical: float,
) -> Proposal | None:
    """
    The settings that best explain what the proxies hear of devices at known places.

    ``attenuation``, ``offsets`` (per proxy) and ``ref_powers`` (per device, the one in use for
    it now) are the present settings: where the readings start from, and what "before" means.
    ``typical`` is the strength at 1 m of a device with no setting of its own (the reference
    power). Nothing to go on (no observations): None.
    """
    seen = [o for o in observations if o.count >= MIN_READINGS and o.metres > 0]
    if not seen:
        return None
    devices = sorted({o.device for o in seen})
    proxies = sorted({o.proxy for o in seen})
    # Every device and every proxy is an unknown (less one: see ``_level``), and so is the fade rate. With
    # barely more readings than that, a fade rate can be found that fits them all and means nothing: three
    # devices heard by two proxies came out at 1.7 one hour and off the scale the next.
    spare = len(seen) - (len(devices) + len(proxies) - 1) - 1
    fitted = spare >= SPARE_READINGS and _telling(seen, devices, proxies) >= TELLING * HOLD_ATTENUATION

    def settings(*, free: bool) -> Proposal:
        """The proposal with the fade rate worked out (``free``) or kept as it is."""
        powers, corrections, rate, residuals = _fit(seen, devices, proxies, attenuation, offsets, free_attenuation=free)
        rate = round(rate, 2) if free else attenuation
        level = _level(corrections, powers, typical)
        new_offsets = {
            proxy: round(min(max(value + level, MIN_OFFSET), MAX_OFFSET), 1) for proxy, value in corrections.items()
        }
        new_powers = {
            device: float(round(min(max(value + level, MIN_REF_POWER), MAX_REF_POWER)))
            for device, value in powers.items()
        }
        rows: list[dict[str, float | str | int]] = []
        for o in seen:
            before = metres_from(o.rssi, ref_powers[o.device], offsets.get(o.proxy, 0.0), attenuation)
            after = metres_from(o.rssi, new_powers[o.device], new_offsets[o.proxy], max(rate, 0.1))
            rows.append(
                {
                    "device": o.device,
                    "proxy": o.proxy,
                    "metres": round(o.metres, 2),
                    "before": round(before, 2),
                    "after": round(after, 2),
                    "rssi": round(o.rssi, 1),
                    "readings": o.count,
                }
            )

        def off(key: str) -> float:
            return round(statistics.median(abs(float(row[key]) - float(row["metres"])) for row in rows), 2)

        return Proposal(
            attenuation=rate,
            attenuation_fitted=free,
            offsets=new_offsets,
            ref_powers=new_powers,
            rms=round(math.sqrt(sum(r * r for r in residuals) / len(residuals)), 1),
            metres_off_before=off("before"),
            metres_off_after=off("after"),
            rows=rows,
        )

    kept = settings(free=False)
    if not fitted:
        return kept
    found = settings(free=True)
    if not MIN_ATTENUATION <= found.attenuation <= MAX_ATTENUATION:
        return kept  # a fade rate no home has: the places or the pins are off somewhere, so it is left alone
    # The settings are there to give distances. A lower fade rate can follow the readings a little more
    # closely in dB and still give worse distances, as it turns every dB a reading wanders into more
    # metres. A fade rate that does not better the distances of the one in use is not taken.
    return found if found.metres_off_after < kept.metres_off_after else kept
