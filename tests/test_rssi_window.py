"""Tests for the level a proxy hears a device at over its last readings (pure maths)."""

from __future__ import annotations

import math
import random
import statistics

import pytest

from custom_components.bermuda.rssi_window import (
    LEVEL_QUANTILE,
    RECENT_SECONDS,
    WINDOW_SECONDS,
    STEADY_DB,
    STEADY_LEAST_DB,
    Level,
    scatter_db,
    steady_db,
    window_level,
)


def _fading(rng: random.Random) -> float:
    """One reading's fast fading in dB (reflections only: deep dips, shallow peaks)."""
    return 10 * math.log10(rng.expovariate(1.0))


def test_nothing_in_the_window_gives_no_level():
    assert window_level([], [], 100.0) is None
    assert window_level([100.0 - WINDOW_SECONDS - 1], [-60], 100.0) is None
    # Heard, but only before the device was put down where it is now.
    assert window_level([90.0, 95.0], [-60, -62], 100.0, since=95.0) is None


def test_a_single_reading_is_the_level():
    level = window_level([97.0], [-71], 100.0)
    assert level == Level(-71.0, pytest.approx(1.0), 0.0, pytest.approx(3.0))


def test_the_level_is_high_up_the_readings_but_not_their_maximum():
    stamps = [100.0] * 20
    readings = [-80, -78, -76, -74, -73, -72, -71, -70, -70, -69, -68, -68, -67, -66, -66, -65, -64, -63, -62, -45]
    level = window_level(stamps, readings, 100.0)  # the last one is a freak strong reading
    assert level.rssi == pytest.approx(-62.5)  # nine tenths of the way up: between the 18th and 19th of twenty
    assert statistics.median(readings) < level.rssi < -62
    assert level.samples == pytest.approx(20.0)
    assert level.spread == pytest.approx(statistics.pstdev(readings))
    assert level.age == 0.0
    # The order they are given in does not matter.
    assert window_level(stamps, readings[::-1], 100.0).rssi == level.rssi
    # Two readings: the stronger. Weaker than any reading it never is, nor stronger.
    assert window_level([100.0, 100.0], [-70, -60], 100.0).rssi == -60.0
    assert LEVEL_QUANTILE == 0.9


def test_newer_readings_count_for_more():
    # It was close (strong) a quarter of a minute ago and has been far (weak) for the last twelve seconds.
    stamps = [81.0, 82.0, 83.0, 84.0, *(float(second) for second in range(89, 101))]
    readings = [-50, -51, -50, -52, -80, -81, -79, -80, -82, -80, -81, -79, -80, -81, -80, -79]
    level = window_level(stamps, readings, 100.0)
    as_old = window_level([100.0] * len(stamps), readings, 100.0)  # the same readings, all taken just now
    assert as_old.rssi > -52
    assert level.rssi < -65  # the old strong readings no longer hold the level up
    assert level.samples < len(readings)
    assert level.age == 0.0
    only_new = window_level(stamps, readings, 100.0, since=88.0)
    assert only_new.rssi == pytest.approx(-79.0, abs=0.5)
    assert math.exp(-WINDOW_SECONDS / RECENT_SECONDS) < 0.1  # by the end of the window a reading hardly counts


def test_a_future_stamp_counts_as_just_now():
    level = window_level([100.5], [-60], 100.0)
    assert level.age == 0.0
    assert level.samples == pytest.approx(1.0)


def test_the_level_does_not_climb_with_the_number_of_readings_as_a_maximum_does():
    rng = random.Random(4)

    def typical(count: int, pick) -> float:
        return statistics.mean(pick([-70 + _fading(rng) for _ in range(count)]) for _ in range(400))

    def level_of(readings: list[float]) -> float:
        return window_level([100.0] * len(readings), readings, 100.0).rssi

    # From 5 readings to 19 a maximum gains about 2.5 dB; the level stays where it was.
    assert typical(19, max) - typical(5, max) > 2.0
    assert abs(typical(19, level_of) - typical(5, level_of)) < 0.8
    # ...and it wanders less from one window to the next than the middle reading does.
    levels = [level_of([-70 + _fading(rng) for _ in range(9)]) for _ in range(600)]
    medians = [statistics.median([-70 + _fading(rng) for _ in range(9)]) for _ in range(600)]
    assert statistics.pstdev(levels) < statistics.pstdev(medians)


def test_a_level_from_many_agreeing_readings_is_surer_than_one_from_few():
    once = scatter_db(Level(-70.0, samples=1.0, spread=0.0, age=0.0))
    thrice = scatter_db(Level(-70.0, samples=3.0, spread=3.0, age=0.0))
    often = scatter_db(Level(-70.0, samples=18.0, spread=3.0, age=0.0))
    assert once > thrice > often > STEADY_DB  # never surer than the place lets it be
    assert often == pytest.approx(STEADY_DB, abs=0.2)
    assert once == pytest.approx(math.hypot(STEADY_DB, 5.0))  # one reading: the usual spread stands in for its own
    # Readings that are all over the place make for a less sure level than ones that agree.
    assert scatter_db(Level(-70.0, 6.0, 9.0, 0.0)) > scatter_db(Level(-70.0, 6.0, 1.0, 0.0))


def test_a_home_that_was_measured_is_taken_at_its_own_figure():
    often = Level(-70.0, samples=18.0, spread=3.0, age=0.0)
    # Nothing known of the home: the cautious guess.
    assert steady_db(None) == STEADY_DB
    assert scatter_db(often, steady_db(None)) == scatter_db(often)
    # Its known places put the model 5.4 dB off at a place it has not seen: that is the figure, and levels are surer.
    assert steady_db(5.4) == 5.4
    assert scatter_db(often, steady_db(5.4)) == pytest.approx(5.4, abs=0.3)
    assert scatter_db(often, 5.4) < scatter_db(often)
    # A fit that flatters itself is not believed all the way, and a poor one is no worse than knowing nothing.
    assert steady_db(0.4) == STEADY_LEAST_DB
    assert steady_db(11.0) == STEADY_DB
    assert steady_db(math.inf) == STEADY_DB
