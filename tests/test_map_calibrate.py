"""Tests for calibrating distances from devices at known places (the pure math)."""

from __future__ import annotations

import math
import random
from dataclasses import replace

import pytest

from custom_components.bermuda.map_calibrate import (
    MAX_OFFSET,
    MAX_REF_POWER,
    MIN_OFFSET,
    MIN_PLACES,
    MIN_READINGS,
    Observation,
    meters_from,
    propose,
    WallModel,
    _pin_weight,
    wall_model,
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
            meters = math.hypot(x - px, y - py)
            rssi = power - HEARS[proxy] - 10 * rate * math.log10(meters) + (rng.gauss(0, noise) if noise else 0.0)
            seen.append(Observation(device, proxy, meters, rssi, 20))
    return seen


def _now(seen, power: float = -55.0) -> dict[str, float]:
    return {one.device: power for one in seen}


POWERS = {"tv": -50.0, "relay": -60.0, "base": -53.0, "phone": -57.0}


def _home(
    hears: dict[str, float], places: int = 8, *, rate: float = 3.0, noise: float = 0.0, seed: int = 5
) -> list[Observation]:
    """What proxies that hear so (dB to add) make of three fixed devices and of a phone set down at the other places."""
    rng = random.Random(seed)
    pins = {proxy: (rng.uniform(0.0, 12.0), rng.uniform(0.0, 9.0)) for proxy in hears}
    seen = []
    for number in range(places):
        device = ("tv", "relay", "base")[number] if number < 3 else "phone"
        x, y = rng.uniform(0.0, 12.0), rng.uniform(0.0, 9.0)
        for proxy, (px, py) in pins.items():
            meters = max(math.hypot(x - px, y - py), 0.5)
            rssi = (
                POWERS[device] - hears[proxy] - 10 * rate * math.log10(meters) + (rng.gauss(0, noise) if noise else 0)
            )
            seen.append(Observation(device, proxy, meters, rssi, 20))
    return seen


def _closet_hears(meters: float, device: str = "phone", power: float = -57.0) -> Observation:
    """What a proxy in a closet, 20 dB hard of hearing, hears of a device that far away (fade rate 3)."""
    return Observation(device, "closet", meters, power - 20.0 - 30 * math.log10(meters), 20)


def test_known_places_give_back_the_homes_real_settings():
    seen = _house()
    found = propose(seen, attenuation=3.0, offsets={}, ref_powers=_now(seen), typical=-55.0)
    assert found.attenuation_fitted
    assert found.attenuation == pytest.approx(2.7, abs=0.05)
    # Corrections are only known against each other: the proxy in the middle is the one that hears normally
    # (to within the whole dB the shared level is kept in).
    assert found.offsets == pytest.approx(HEARS, abs=0.5)
    assert found.ref_powers == pytest.approx({"tv": -48, "relay": -60, "base": -52, "phone": -58}, abs=1)
    assert found.rms < 0.5
    assert found.meters_off_after < 0.3 < found.meters_off_before
    assert len(found.rows) == len(seen)
    assert found.rows[0]["device"] == "tv"
    assert found.rows[0]["meters"] == pytest.approx(found.rows[0]["after"], abs=0.6)


def test_noisy_readings_still_improve_the_distances():
    seen = _house(noise=2.0)
    found = propose(seen, attenuation=3.0, offsets={}, ref_powers=_now(seen), typical=-55.0)
    # These readings fit 2.9 best, give or take 0.14: not clearly another rate than the 3.0 in use, which stays.
    assert not found.attenuation_fitted
    assert found.attenuation == 3.0
    assert found.meters_off_after < found.meters_off_before
    assert 0.5 < found.rms < 4


def test_a_reading_through_a_thick_wall_does_not_spoil_the_rest():
    seen = _house()
    walled = [
        Observation(o.device, o.proxy, o.meters, o.rssi - (25 if i == 4 else 0), o.count) for i, o in enumerate(seen)
    ]
    found = propose(walled, attenuation=3.0, offsets={}, ref_powers=_now(seen), typical=-55.0)
    # (Readings that disagree by this much do not pin the fade rate down, so the one in use stays.)
    assert not found.attenuation_fitted
    assert abs(found.rows[4]["after"] - found.rows[4]["meters"]) > 3  # that one stays wrong: nothing can fix a wall
    assert found.meters_off_after < 0.8


def test_one_device_heard_by_one_proxy_only_settles_its_own_strength():
    seen = _house()[:1]
    found = propose(seen, attenuation=3.0, offsets={"kitchen": 2.0}, ref_powers={"tv": -55.0}, typical=-55.0)
    assert not found.attenuation_fitted
    assert found.attenuation == 3.0
    assert found.offsets == {"kitchen": 2.0}
    assert found.ref_powers == {"tv": pytest.approx(-43.0, abs=1)}
    assert found.meters_off_after < 0.5 < found.meters_off_before


def _closet() -> list[Observation]:
    """Two proxies, one of them in a closet and 20 dB hard of hearing, and three devices of ordinary strength."""
    proxies = {"media": ((5.9, 8.0), 0.0), "kitchen": ((7.1, 5.3), 20.0)}
    devices = {"speaker": (-47.0, (9.3, 0.9)), "relay": (-55.0, (6.4, 4.6)), "tv": (-58.0, (3.8, 3.3))}
    seen = []
    for device, (power, (x, y)) in devices.items():
        for proxy, ((px, py), deaf) in proxies.items():
            meters = math.hypot(x - px, y - py)
            seen.append(Observation(device, proxy, meters, power - deaf - 30 * math.log10(meters), 30))
    return seen


def test_a_proxy_in_a_closet_takes_the_whole_correction_not_half_of_it():
    seen = _closet()
    found = propose(seen, attenuation=3.0, offsets={}, ref_powers=_now(seen), typical=-55.0)
    # Splitting 20 dB evenly would call the good proxy 10 dB too keen and every device 10 dB quiet.
    # The devices are of ordinary strength, so the good proxy is the normal one.
    # (The first time round the gap comes out a little short, as every correction is held weakly to what it was.)
    assert found.offsets["kitchen"] - found.offsets["media"] == pytest.approx(20.0, abs=1.5)
    assert abs(found.offsets["media"]) <= 3.0
    assert found.ref_powers == pytest.approx({"speaker": -47, "relay": -55, "tv": -58}, abs=3)


def test_settings_already_in_use_are_not_moved_again():
    seen = _closet()
    right = {"speaker": -47.0, "relay": -55.0, "tv": -58.0}
    found = propose(seen, attenuation=3.0, offsets={"media": 0.0, "kitchen": 20.0}, ref_powers=right, typical=-55.0)
    assert found.offsets == pytest.approx({"media": 0.0, "kitchen": 20.0}, abs=0.1)
    assert found.ref_powers == right
    assert found.meters_off_after == found.meters_off_before < 0.05


def test_an_even_split_made_earlier_is_put_right():
    seen = _closet()
    found = propose(
        seen,
        attenuation=3.0,
        offsets={"media": -10.0, "kitchen": 10.0},
        ref_powers={"speaker": -57.0, "relay": -65.0, "tv": -68.0},
        typical=-55.0,
    )
    assert found.offsets == pytest.approx({"media": 0.0, "kitchen": 20.0}, abs=0.5)
    assert found.ref_powers == pytest.approx({"speaker": -47, "relay": -55, "tv": -58}, abs=1)
    assert found.meters_off_after == pytest.approx(found.meters_off_before, abs=0.05)  # the same distances


def test_quiet_devices_do_not_make_two_good_proxies_look_deaf():
    # Three weak beacons heard alike by two proxies: the proxies agree, so neither is corrected.
    seen = [
        Observation(device, proxy, meters, -75.0 - 30 * math.log10(meters), 30)
        for device, meters in (("a", 2.0), ("b", 4.0), ("c", 6.0))
        for proxy in ("media", "kitchen")
    ]
    found = propose(seen, attenuation=3.0, offsets={}, ref_powers=_now(seen), typical=-55.0)
    assert found.offsets == pytest.approx({"media": 0.0, "kitchen": 0.0}, abs=0.2)
    assert found.ref_powers == pytest.approx({"a": -75, "b": -75, "c": -75}, abs=1)


def test_places_all_alike_in_distance_leave_the_fade_rate_alone():
    # Every device the same distance from every proxy: louder devices and deafer proxies explain it all.
    seen = [
        Observation(d, p, 4.0, -70.0 - i - j, 20)
        for i, d in enumerate(("tv", "relay", "base", "phone"))
        for j, p in enumerate(PROXIES)
    ]
    found = propose(seen, attenuation=3.0, offsets={}, ref_powers=_now(seen), typical=-55.0)
    assert not found.attenuation_fitted
    assert found.attenuation == 3.0
    assert found.meters_off_after < 0.3


def test_barely_more_readings_than_unknowns_do_not_settle_the_fade_rate():
    # Three devices heard by two proxies, as read in a real home: six readings for six unknowns but one.
    seen = [
        Observation("speaker", "kitchen", 4.89, -85.0, 29),
        Observation("speaker", "media", 7.86, -72.0, 31),
        Observation("relay", "kitchen", 0.93, -84.0, 48),
        Observation("relay", "media", 3.43, -76.0, 51),
        Observation("tv", "kitchen", 3.82, -88.0, 51),
        Observation("tv", "media", 5.15, -74.0, 50),
    ]
    found = propose(seen, attenuation=3.0, offsets={}, ref_powers=_now(seen), typical=-55.0)
    assert not found.attenuation_fitted  # a rate of 1.7 would fit them almost exactly, and mean nothing
    assert found.attenuation == 3.0
    assert found.offsets["kitchen"] - found.offsets["media"] == pytest.approx(20.0, abs=3.0)
    # A phone set down in four more places is enough to go on.
    more = [
        Observation("phone", proxy, meters, -58.0 - hears - 27 * math.log10(meters), 12)
        for place in ((1.0, 6.0), (2.5, 2.0), (7.0, 9.0), (3.0, 12.0))
        for proxy, meters, hears in (("kitchen", place[0], 20.0), ("media", place[1], 0.0))
    ]
    assert propose(
        seen + more, attenuation=3.0, offsets={}, ref_powers=_now(seen + more), typical=-55.0
    ).attenuation_fitted


def test_a_fade_rate_that_follows_the_readings_better_but_gives_worse_distances_is_not_taken():
    # Four fixed devices and a phone set down in seven places, heard by four proxies, as read in a real home.
    # A fade rate of 2.1 fits these a little more closely in dB (4.5 against 4.9) and puts the middle
    # distance 0.4 m further off than the 3.0 in use: at a low rate every dB of wander is more meters.
    heard = {
        "speaker": [(4.89, -83), (8.01, -76), (7.86, -71), (13.38, -95)],
        "relay": [(0.93, -89), (4.15, -81), (3.43, -75), (8.86, -99)],
        "sensor": [(4.46, -88), (0.52, -62), (4.59, -77), (6.16, -82)],
        "tv": [(3.82, -89), (3.69, -86), (5.15, -75), (8.37, -92)],
        "phone": [
            (4.91, -83), (7.16, -85), (3.33, -58), (8.79, -87),
            (8.62, -89), (6.5, -82), (6.18, -71), (2.8, -71),
            (0.94, -73), (4.72, -78), (3.86, -71), (9.52, -92),
            (3.78, -80), (4.81, -74), (5.98, -74), (9.96, -93),
            (6.38, -89), (4.68, -72.5), (3.95, -60), (4.05, -71),
            (3.22, -79), (5.11, -62), (5.12, -71), (10.06, -81),
            (6.19, -91.5), (3.65, -74), (4.01, -74), (3.23, -77),
        ],
    }  # fmt: skip
    proxies = ("kitchen", "bath", "media", "bedroom")
    seen = [
        Observation(device, proxies[i % 4], meters, rssi, 30)
        for device, readings in heard.items()
        for i, (meters, rssi) in enumerate(readings)
    ]
    found = propose(
        seen,
        attenuation=3.0,
        offsets={"media": -6.9, "bath": 5.5, "bedroom": 3.9, "kitchen": 11.6},
        ref_powers={"speaker": -50.0, "relay": -67.0, "sensor": -55.0, "tv": -62.0, "phone": -52.0},
        typical=-55.0,
    )
    assert not found.attenuation_fitted
    assert found.attenuation == 3.0
    # The settings in use already fit these places about as well as any: nothing here moves far.
    assert abs(found.meters_off_after - found.meters_off_before) < 0.2
    assert all(abs(found.offsets[proxy] - now) < 4 for proxy, now in (("media", -6.9), ("kitchen", 11.6)))


SEVEN = {"hall": -3.0, "kitchen": -1.0, "media": 0.0, "bath": 0.0, "bedroom": 2.0, "office": 4.0, "den": 1.0}


def test_noise_alone_seldom_moves_the_fade_rate():
    # A home the size of a real one (seven proxies, eleven known places) whose fade rate is the one in use,
    # with readings 5 dB off, typically. Some other rate always fits them a little better; it is not taken.
    moved = 0
    for seed in range(200):
        seen = _home(SEVEN, 11, noise=5.0, seed=seed)
        found = propose(seen, attenuation=3.0, offsets=SEVEN, ref_powers=POWERS, typical=-55.0)
        moved += found.attenuation != 3.0
    assert moved < 20  # (it was every other time)


def test_a_fade_rate_the_readings_pin_down_is_taken():
    # The same home with the rate in use 0.8 off and readings that agree to 2 dB.
    for seed in range(20):
        seen = _home(SEVEN, 11, noise=2.0, seed=seed)
        found = propose(seen, attenuation=2.2, offsets=SEVEN, ref_powers=POWERS, typical=-55.0)
        assert found.attenuation_fitted
        assert found.attenuation == pytest.approx(3.0, abs=0.25)


def test_a_fade_rate_no_home_has_is_not_believed():
    seen = _house(rate=7.5)
    found = propose(seen, attenuation=3.0, offsets={}, ref_powers=_now(seen), typical=-55.0)
    assert not found.attenuation_fitted
    assert found.attenuation == 3.0


def test_settings_stay_within_what_bermuda_allows():
    seen = [
        Observation(device, proxy, 3.0, rssi, 20)
        for device in ("tv", "relay", "base")
        for proxy, rssi in (("kitchen", -5.0), ("media", -95.0))
    ]
    found = propose(seen, attenuation=3.0, offsets={}, ref_powers=_now(seen), typical=-55.0)
    assert min(found.offsets.values()) == MIN_OFFSET
    assert all(MIN_OFFSET <= offset <= MAX_OFFSET for offset in found.offsets.values())
    assert all(power <= MAX_REF_POWER for power in found.ref_powers.values())


def test_a_proxy_heard_at_fewer_than_three_known_places_keeps_the_correction_it_has():
    hears = {"hall": -2.0, "kitchen": -1.0, "media": 0.0, "bath": 1.0, "bedroom": 2.0}
    now = {**hears, "closet": 3.0}
    # A new proxy in a closet heard the phone at one of the places, and a tag nobody else hears.
    seen = [*_home(hears), _closet_hears(4.0), _closet_hears(2.0, "tag", -60.0)]
    assert MIN_PLACES == 3
    found = propose(seen, attenuation=3.0, offsets=now, ref_powers={**POWERS, "tag": -55.0}, typical=-55.0)
    assert found.thin == ("closet",)
    # Two readings are not enough to believe 20 dB of: the closet stays as it was, and nobody else moves for it.
    assert found.offsets == pytest.approx(now, abs=0.05)
    assert found.offsets["closet"] == 3.0
    assert found.ref_powers == pytest.approx({**POWERS, "tag": -77.0}, abs=0.5)  # the tag: as the closet hears now
    assert found.rms < 0.2  # how far the closet's readings are from the fit is not held against the rest
    assert len(found.rows) == len(seen)
    # A third known place, and the readings are believed.
    found = propose(
        [*seen, _closet_hears(2.5)], attenuation=3.0, offsets=now, ref_powers={**POWERS, "tag": -55.0}, typical=-55.0
    )
    assert found.thin == ()
    assert found.offsets["closet"] - found.offsets["media"] == pytest.approx(20.0, abs=1.5)


def test_a_new_proxy_does_not_drag_the_corrections_of_those_already_calibrated():
    # Six proxies calibrated earlier, and a new one in a closet that is 20 dB hard of hearing.
    hears = {"hall": -3.0, "kitchen": -1.0, "media": 0.0, "bath": 0.0, "bedroom": 2.0, "office": 4.0}
    seen = _home({**hears, "closet": 20.0})
    found = propose(seen, attenuation=3.0, offsets=hears, ref_powers=POWERS, typical=-55.0, settled=tuple(hears))
    assert found.thin == ()
    assert {proxy: found.offsets[proxy] for proxy in hears} == pytest.approx(hears, abs=0.5)
    assert found.offsets["closet"] == pytest.approx(20.0, abs=0.5)
    assert found.ref_powers == pytest.approx(POWERS, abs=0.5)
    # Not told which were calibrated, all are held alike: the closet's 20 dB comes partly out of the others.
    alike = propose(seen, attenuation=3.0, offsets=hears, ref_powers=POWERS, typical=-55.0)
    assert alike.offsets["closet"] - alike.offsets["media"] == pytest.approx(20.0, abs=0.5)
    assert alike.offsets["media"] < -0.5
    # Settled proxies that are not in the fit, or heard at too few places to be, decide nothing.
    gone = propose(seen, attenuation=3.0, offsets=hears, ref_powers=POWERS, typical=-55.0, settled=("attic",))
    assert gone.offsets == alike.offsets


def test_proxies_all_heard_at_too_few_known_places_only_settle_the_devices():
    seen = [
        Observation(device, proxy, 3.0, rssi, 20)
        for device in ("tv", "relay")
        for proxy, rssi in (("kitchen", -60.0), ("media", -80.0))
    ]
    found = propose(seen, attenuation=3.0, offsets={"media": 4.0}, ref_powers=_now(seen), typical=-55.0)
    assert found.thin == ("kitchen", "media")
    assert not found.attenuation_fitted
    assert found.offsets == {"kitchen": 0.0, "media": 4.0}
    assert str(found.offsets["kitchen"]) == "0.0"
    # Each device as loud as the two proxies make it between them: -60 and -80 + 4 at 3 m, in the middle.
    assert found.ref_powers == pytest.approx(dict.fromkeys(("tv", "relay"), -68 + 30 * math.log10(3.0)), abs=0.5)


def test_too_few_readings_are_nothing_to_go_on():
    assert propose([], attenuation=3.0, offsets={}, ref_powers={}, typical=-55.0) is None
    thin = [Observation("tv", "kitchen", 3.0, -70.0, MIN_READINGS - 1), Observation("tv", "media", 0.0, -70.0, 20)]
    assert propose(thin, attenuation=3.0, offsets={}, ref_powers={"tv": -55.0}, typical=-55.0) is None


def test_right_beside_a_proxy_counts_as_a_hand_away():
    found = propose(
        [Observation("tv", "kitchen", 0.01, -40.0, 20)],
        attenuation=3.0,
        offsets={},
        ref_powers={"tv": -55.0},
        typical=-55.0,
    )
    assert found.ref_powers == {"tv": pytest.approx(-56.0, abs=1)}  # as if 0.3 m away, not 1 cm


def test_a_known_place_right_beside_a_proxy_counts_for_less():
    # A pin or a place 0.3 m off: 9 dB right beside a proxy at a fade rate of 3, nothing across a room.
    assert _pin_weight(0.3, 3.0) == pytest.approx(1 / (1 + (30 * math.log10(2.0) / 5.0) ** 2))
    assert _pin_weight(0.3, 3.0) == pytest.approx(0.235, abs=0.005)
    assert _pin_weight(0.05, 3.0) == _pin_weight(0.3, 3.0)  # nearer than the formula holds: as at 0.3 m
    assert _pin_weight(1.0, 3.0) == pytest.approx(0.68, abs=0.01)
    assert _pin_weight(10.0, 3.0) > 0.99
    assert _pin_weight(0.3, 2.2) > _pin_weight(0.3, 3.0)  # at a lower fade rate the same error is fewer dB
    # The phone set down right beside the media proxy: 0.3 m away on the plan and 0.6 m really.
    hears = {"hall": -2.0, "kitchen": -1.0, "media": 0.0, "bath": 1.0, "bedroom": 2.0}
    beside = Observation("phone", "media", 0.3, POWERS["phone"] - 30 * math.log10(0.6), 20)
    found = propose([*_home(hears), beside], attenuation=3.0, offsets=hears, ref_powers=POWERS, typical=-55.0)
    assert found.offsets == pytest.approx(hears, abs=0.15)  # (counted in full it made media 0.6 dB deaf)
    assert found.ref_powers == POWERS
    # The map's wall model likewise: most of those dB are left over at that place and not fitted away.
    near = Observation("phone", "media", 0.3, -57.0 - HEARS["media"] - 22 * math.log10(0.6), 20, 0.0, 0)
    walled = wall_model([*_walled(), near], offsets={}, typical=-57.0)
    assert walled.left_over[-1] < -4.6
    assert walled.rate == pytest.approx(2.2, abs=0.08)


def test_the_distance_bermuda_gives_a_reading():
    assert meters_from(-55.0, -55.0, 0.0, 3.0) == pytest.approx(1.0)
    assert meters_from(-85.0, -55.0, 0.0, 3.0) == pytest.approx(10.0)
    assert meters_from(-85.0, -55.0, 30.0, 3.0) == pytest.approx(1.0)


def _walled(wall_db: float = 6.0, floor_db: float = 10.0, rate: float = 2.2, noise: float = 0.0) -> list[Observation]:
    """What three proxies hear in a home where every wall and every story between costs so many dB."""
    rng = random.Random(7)
    seen = []
    for number, (device, power) in enumerate([("tv", -50.0), ("relay", -60.0), ("phone", -57.0)] * 4):
        for proxy, hears in HEARS.items():
            meters = rng.uniform(1.0, 12.0)
            walls, floors = float(rng.randrange(4)), rng.randrange(2)
            rssi = power - hears - 10 * rate * math.log10(meters) - wall_db * walls - floor_db * floors
            seen.append(
                Observation(device, proxy, meters, rssi + (rng.gauss(0, noise) if noise else 0.0), 20, walls, floors)
            )
        if number == 0:
            seen.append(
                Observation("tv", "kitchen", 2.0, -70.0, MIN_READINGS - 1, 0.0, 0)
            )  # too few readings: left out
    return seen


def test_walls_and_stories_get_their_own_loss():
    found = wall_model(_walled(), offsets={}, typical=-57.0)
    assert isinstance(found, WallModel)
    assert found.rate == pytest.approx(2.2, abs=0.05)
    assert found.wall_db == pytest.approx(6.0, abs=0.3)
    assert found.floor_db == pytest.approx(10.0, abs=0.5)
    assert found.offsets == pytest.approx(HEARS, abs=1)
    assert found.ref_powers == pytest.approx({"tv": -50.0, "relay": -60.0, "phone": -57.0}, abs=1)
    assert found.rms < 0.5
    assert len(found.left_over) == 36
    noisy = wall_model(_walled(noise=3.0), offsets={}, typical=-57.0)
    assert noisy.wall_db == pytest.approx(6.0, abs=1.5)
    assert 1.5 < noisy.rms < 4.5
    # At a place it was not fitted to the model is further off than at its own: of 36 readings, a level for
    # each device and proxy (one of them spoken for) and the two losses are used up, and the rest is to spare.
    spare = 36 - (3 + len(HEARS) - 1 + 2)
    assert noisy.unseen_rms == pytest.approx(noisy.rms * math.sqrt(36 / spare))
    assert noisy.unseen_rms > noisy.rms
    assert replace(noisy, left_over=noisy.left_over[:7]).unseen_rms == math.inf  # nothing to spare: no saying


def test_a_wall_model_stays_within_what_walls_can_be():
    # Readings that get louder behind walls: no wall does that, so walls are taken to cost nothing.
    odd = wall_model(_walled(wall_db=-5.0), offsets={}, typical=-57.0)
    assert odd.wall_db == 0.0
    thick = wall_model(_walled(wall_db=20.0, floor_db=40.0), offsets={}, typical=-57.0)
    assert (thick.wall_db, thick.floor_db) == (12.0, 25.0)
    # With no wall and no story between anything, there is nothing to tell their loss from: what homes usually have.
    open_plan = [Observation(o.device, o.proxy, o.meters, o.rssi, o.count) for o in _house(rate=2.2)]
    found = wall_model(open_plan * 3, offsets={}, typical=-55.0)
    assert (found.wall_db, found.floor_db) == (4.0, 8.0)


def test_a_wall_model_needs_enough_known_places():
    assert wall_model([], offsets={}, typical=-55.0) is None
    assert wall_model(_house()[:6], offsets={}, typical=-55.0) is None
