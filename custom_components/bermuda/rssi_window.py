"""
How loud a proxy hears a device, as one number in dB taken from its last readings.

The map works out a position from how loud each proxy hears a device. A single reading is a
poor measure of that: reflections add up or cancel within centimetres, differently on each of
the three channels a device advertises on, and a proxy does not say which channel a reading
came from. In dB that scatter is lopsided. A reading is often 10 dB *below* what the place
really gives and seldom more than 3 dB above it, so the strong readings are the ones that
agree with each other.

``window_level`` therefore takes the readings of the last ``WINDOW_SECONDS`` and returns a
level nine tenths of the way up them (``LEVEL_QUANTILE``):

* not their **average**, which the deep dips drag down by an amount that depends on luck;
* not their **maximum**, which keeps climbing the more readings there are, so a phone heard
  every second would seem nearer than a tag heard every five;
* newer readings count for more (``RECENT_SECONDS``), so a device that walks away is followed
  without waiting for its strong readings to leave the window;
* the window is long enough for a proxy to have been round all three channels, and for a tag
  heard once every several seconds to have been heard more than once.

It also says how much went into the level (the number of readings, their spread and the age of
the newest), from which ``scatter_db`` puts a figure on how far off the level may be: the map
then leans on a proxy that heard a device twenty times more than on one that heard it once.

The same level is used when a device at a known place is listened to for calibrating (see
``coordinator_map_known``), so the settings are worked out from the numbers they are used with.

Pure maths, no Home Assistant imports.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Sequence

WINDOW_SECONDS: Final = 20.0  # readings older than this say nothing about the level now
RECENT_SECONDS: Final = 8.0  # a reading this old counts about a third of a new one
LEVEL_QUANTILE: Final = 0.9  # the level is this far up the readings, weakest to strongest
KEEP_READINGS: Final = 24  # readings an advert keeps for this (one a second fills the window)
STEADY_DB: Final = 8.0  # how far off a level stays however long a proxy listens: what the place itself does to it
STEADY_LEAST_DB: Final = 3.0  # ...and the least a home's own figure for that is taken to be (see ``steady_db``)
FADING_DB: Final = 5.0  # how far single readings are from each other, typically (reflections)
FADING_READINGS: Final = 2.0  # the readings' own spread is believed over that figure as they pass this many


@dataclass(frozen=True)
class Level:
    """A proxy's level of a device over the last seconds."""

    rssi: float  # dBm, as the proxy reported it (no correction added)
    samples: float  # how many readings it rests on; older ones count for less, so not a whole number
    spread: float  # dB: how far the readings were from each other (0 for a single reading)
    age: float  # seconds since the newest reading


def steady_db(unseen_rms: float | None) -> float:
    """
    What a place does to a level in this home, in dB, from how well the map's wall model fits its known places.

    ``STEADY_DB`` is a guess for a home nothing is known of, and a cautious one. Where devices have
    been put down at known places, how far the fitted model is off at a place it has not seen
    (``unseen_rms``, see ``map_calibrate.WallModel``) is that same figure measured, and it is
    usually smaller. It matters where every place on a floor is weighed (``position_grid``): with
    too large a figure no place is ruled out firmly, and the middle of all that is left is the
    middle of the home. On a real two-storey house (2026-12-08, eleven known places, each left out
    in turn) 8 dB put a speaker in a corner 4 m towards the middle; the house's own 5.4 dB put it
    within 3 m, and the typical miss went from 2.1 m to 1.7 m. Never below ``STEADY_LEAST_DB`` and
    never above the guess. None: no model, so the guess.
    """
    return STEADY_DB if unseen_rms is None else min(max(unseen_rms, STEADY_LEAST_DB), STEADY_DB)


def scatter_db(level: Level, steady: float = STEADY_DB) -> float:
    """
    How far off a level may be, in dB (one standard deviation).

    Two things add up. What the place does to the signal (furniture, a wall the fade rate only
    allows for on average) shifts every reading taken there alike: no amount of listening
    removes it. On top of that the level wanders with the luck of the readings it was taken
    from, the less so the more of them there are and the closer they agree. A tag heard once is
    therefore trusted less than a phone heard twenty times, and that single reading's spread is
    taken to be the usual one, as one reading says nothing about it.

    ``steady``: what the place does, where the home has its own figure for it (``steady_db``).
    """
    told = max(level.samples - 1.0, 0.0)  # one reading has no spread: only the ones after it tell
    spread_squared = (FADING_READINGS * FADING_DB**2 + told * level.spread**2) / (FADING_READINGS + told)
    return math.sqrt(steady**2 + spread_squared / level.samples)


def window_level(
    stamps: Sequence[float], readings: Sequence[float], now: float, *, since: float | None = None
) -> Level | None:
    """
    The level of the readings taken in the window that ends ``now`` (None: there are none).

    ``stamps`` and ``readings`` go together (when each was taken, and its dBm), in any order.
    ``since`` leaves out readings taken at or before that moment: what was heard before a device
    was put down on a spot says nothing about the spot.
    """
    oldest = now - WINDOW_SECONDS if since is None else max(now - WINDOW_SECONDS, since)
    newest = -math.inf
    weighed = []
    for stamp, reading in zip(stamps, readings, strict=False):
        if stamp < oldest or (since is not None and stamp <= since):
            continue
        newest = max(newest, stamp)
        weighed.append((float(reading), math.exp(-max(now - stamp, 0.0) / RECENT_SECONDS)))
    if not weighed:
        return None
    weighed.sort()
    total = sum(weight for _reading, weight in weighed)
    mean = sum(reading * weight for reading, weight in weighed) / total
    spread = math.sqrt(sum(weight * (reading - mean) ** 2 for reading, weight in weighed) / total)
    samples = total**2 / sum(weight**2 for _reading, weight in weighed)
    # Each reading stands at the middle of its own share of the weight; the level is read off between two
    # of them (the weakest stands below the half-way mark, so there is always one before).
    below = 0.0
    level = last_reading = weighed[0][0]
    last_place = 0.0
    for reading, weight in weighed:
        place = (below + weight / 2) / total
        below += weight
        if place >= LEVEL_QUANTILE:
            level = last_reading + (reading - last_reading) * (LEVEL_QUANTILE - last_place) / (place - last_place)
            break
        level, last_reading, last_place = reading, reading, place
    return Level(level, samples, spread, max(now - newest, 0.0))
