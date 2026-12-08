"""Tests for calibrating distances from devices at known places (the pure maths)."""

from __future__ import annotations

import math
import random

import pytest

from custom_components.bermuda.map_calibrate import (
    MAX_OFFSET,
    MAX_REF_POWER,
    MIN_READINGS,
    Observation,
    metres_from,
    propose,
)

PROXIES = {"kitchen": (8.2, 2.2), "media": (9.2, 8.9), "bath": (7.8, 3.9)}
HEARS = {"kitchen": 0.0, "media": 4.0, "bath": -3.0}  # dB each proxy's readings need adding
PLACES = [
    ("tv", -48.0, (9.5, 9.5)),
    ("relay", -60.0, (2.0, 8.0)),
    ("base", -52.0, (5.0, 6.5)),
    ("phone", -58.0, (1.5, 9.0)),
    ("phone", -58.0, (8.0, 1.2)),
    ("phone", -58.0, (4.5, 10.5)),
]


def _house(rate: float = 2.7, noise: float = 0.0, places=PLACES) -> list[Observation]:
    """What the proxies would hear of devices at those places in a home with that fade rate."""
    rng = random.Random(3)
    seen = []
    for device, power, (x, y) in places:
        for proxy, (px, py) in PROXIES.items():
            metres = math.hypot(x - px, y - py)
            rssi = power - HEARS[proxy] - 10 * rate * math.log10(metres) + (rng.gauss(0, noise) if noise else 0.0)
            seen.append(Observation(device, proxy, metres, rssi, 20))
    return seen


def _now(seen, power: float = -55.0) -> dict[str, float]:
    return {one.device: power for one in seen}


def test_known_places_give_back_the_homes_real_settings():
    seen = _house()
    found = propose(seen, attenuation=3.0, offsets={}, ref_powers=_now(seen))
    assert found.attenuation_fitted
    assert found.attenuation == pytest.approx(2.7, abs=0.05)
    # Corrections are only known against each other: together they stay where they were (0 on average).
    shift = sum(HEARS.values()) / 3
    assert found.offsets == pytest.approx({proxy: hears - shift for proxy, hears in HEARS.items()}, abs=0.3)
    assert found.ref_powers == pytest.approx(
        {"tv": -48 - shift, "relay": -60 - shift, "base": -52 - shift, "phone": -58 - shift}, abs=1
    )
    assert found.rms < 0.5
    assert found.metres_off_after < 0.3 < found.metres_off_before
    assert len(found.rows) == len(seen)
    assert found.rows[0]["device"] == "tv"
    assert found.rows[0]["metres"] == pytest.approx(found.rows[0]["after"], abs=0.6)


def test_noisy_readings_still_improve_the_distances():
    seen = _house(noise=2.0)
    found = propose(seen, attenuation=3.0, offsets={}, ref_powers=_now(seen))
    assert found.attenuation == pytest.approx(2.7, abs=0.4)
    assert found.metres_off_after < found.metres_off_before
    assert 0.5 < found.rms < 4


def test_a_reading_through_a_thick_wall_does_not_spoil_the_rest():
    seen = _house()
    walled = [
        Observation(o.device, o.proxy, o.metres, o.rssi - (25 if i == 4 else 0), o.count) for i, o in enumerate(seen)
    ]
    found = propose(walled, attenuation=3.0, offsets={}, ref_powers=_now(seen))
    assert found.attenuation == pytest.approx(2.7, abs=0.3)
    assert abs(found.rows[4]["after"] - found.rows[4]["metres"]) > 3  # that one stays wrong: nothing can fix a wall
    assert found.metres_off_after < 0.8


def test_one_device_heard_by_one_proxy_only_settles_its_own_strength():
    seen = _house()[:1]
    found = propose(seen, attenuation=3.0, offsets={"kitchen": 2.0}, ref_powers={"tv": -55.0})
    assert not found.attenuation_fitted
    assert found.attenuation == 3.0
    assert found.offsets == {"kitchen": 2.0}
    assert found.ref_powers == {"tv": pytest.approx(-43.0, abs=1)}
    assert found.metres_off_after < 0.5 < found.metres_off_before


def test_places_all_alike_in_distance_leave_the_fade_rate_alone():
    # Every device the same distance from every proxy: louder devices and deafer proxies explain it all.
    seen = [
        Observation(d, p, 4.0, -70.0 - i - j, 20) for i, d in enumerate(("tv", "relay")) for j, p in enumerate(PROXIES)
    ]
    found = propose(seen, attenuation=3.0, offsets={}, ref_powers=_now(seen))
    assert not found.attenuation_fitted
    assert found.attenuation == 3.0
    assert found.metres_off_after < 0.3


def test_a_fade_rate_no_home_has_is_not_believed():
    seen = _house(rate=7.5)
    found = propose(seen, attenuation=3.0, offsets={}, ref_powers=_now(seen))
    assert not found.attenuation_fitted
    assert found.attenuation == 3.0


def test_settings_stay_within_what_bermuda_allows():
    seen = [Observation("tv", "kitchen", 3.0, -5.0, 20), Observation("tv", "media", 3.0, -95.0, 20)]
    seen += [Observation("relay", "kitchen", 3.0, -5.0, 20), Observation("relay", "media", 3.0, -95.0, 20)]
    found = propose(seen, attenuation=3.0, offsets={}, ref_powers=_now(seen))
    assert max(found.offsets.values()) == MAX_OFFSET
    assert all(power <= MAX_REF_POWER for power in found.ref_powers.values())


def test_too_few_readings_are_nothing_to_go_on():
    assert propose([], attenuation=3.0, offsets={}, ref_powers={}) is None
    thin = [Observation("tv", "kitchen", 3.0, -70.0, MIN_READINGS - 1), Observation("tv", "media", 0.0, -70.0, 20)]
    assert propose(thin, attenuation=3.0, offsets={}, ref_powers={"tv": -55.0}) is None


def test_right_beside_a_proxy_counts_as_a_hand_away():
    found = propose(
        [Observation("tv", "kitchen", 0.01, -40.0, 20)], attenuation=3.0, offsets={}, ref_powers={"tv": -55.0}
    )
    assert found.ref_powers == {"tv": pytest.approx(-56.0, abs=1)}  # as if 0.3 m away, not 1 cm


def test_the_distance_bermuda_gives_a_reading():
    assert metres_from(-55.0, -55.0, 0.0, 3.0) == pytest.approx(1.0)
    assert metres_from(-85.0, -55.0, 0.0, 3.0) == pytest.approx(10.0)
    assert metres_from(-85.0, -55.0, 30.0, 3.0) == pytest.approx(1.0)
