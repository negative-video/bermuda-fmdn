"""Tests for devices at known places on the map: fixed devices, "it is here now", and what they calibrate."""

from __future__ import annotations

import math
from collections import deque
from unittest.mock import patch

from unittest.mock import patch

import pytest
from bluetooth_data_tools import monotonic_time_coarse
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr
from pytest_homeassistant_custom_component.common import async_mock_service

from custom_components.bermuda import coordinator_map_known as known
from custom_components.bermuda.const import (
    CONF_ATTENUATION,
    CONF_MAP_HEARING,
    CONF_MAP_PINS,
    CONF_MAP_PLACED,
    CONF_RSSI_OFFSET,
    CONF_RSSI_OFFSETS,
    CONF_SCANNER,
    DOMAIN,
    LEARN_MAX_SECONDS,
    LEARN_MIN_SAMPLES,
    SUBENTRY_TYPE_CALIBRATION,
)
from custom_components.bermuda.coordinator_map import AROUND_SECONDS
from custom_components.bermuda.coordinator_map_known import (
    FIXED_SAVE_EVERY,
    HEARD_WITHIN,
    HERE_SECONDS,
    HERE_TEACH_GRACE,
    KEEP_READINGS,
    MAX_SPOTS,
    OLD_SPOT_DB,
    PIN_MOVED_METERS,
    REFRESH_METERS,
)
from custom_components.bermuda.map_calibrate import MIN_READINGS
from custom_components.bermuda.position import Fix
from custom_components.bermuda.room_learning import RoomProfile
from tests.test_coordinator_map import A, B, C, _device, _hear, _proxy, _put_on, _set_walls, coordinator, home, plans  # noqa: F401

PHONE, TV, RELAY = "aa:00:00:00:00:01", "aa:00:00:00:00:02", "aa:00:00:00:00:03"


def _reads(device, proxy, rssi: float, stamp: float) -> None:
    """Make ``proxy`` hear ``device`` at ``rssi``, at ``stamp``."""
    _hear(device, proxy, 3.0, stamp)
    device.get_scanner(proxy.address).rssi = rssi


async def _house(hass, entry, scan):
    """The made-up house's scan, a pinned proxy in the kitchen and one in the bedroom upstairs, one not pinned."""
    await _set_walls(hass, {"path": scan})
    live = entry.runtime_data.coordinator
    floors = fr.async_get(hass)
    kitchen, bedroom, lounge = _proxy(live, A, "Kitchen"), _proxy(live, B, "Bedroom"), _proxy(live, C, "Lounge")
    _put_on(kitchen, floors.async_get_floor("main_floor"))
    _put_on(bedroom, floors.async_get_floor("upstairs"))
    _put_on(lounge, floors.async_get_floor("main_floor"))
    live.map_place(pins={A: [1.0, 1.0], B: [3.0, 1.0]})
    return live, kitchen, bedroom, lounge


async def test_a_fixed_device_is_where_it_was_put_and_heard_from_there(
    hass, setup_bermuda_entry, coordinator, plans, home
):  # noqa: F811
    entry = setup_bermuda_entry
    live, kitchen, bedroom, lounge = await _house(hass, entry, home)
    tv = _device(live, TV, "TV")
    _put_on(tv, fr.async_get(hass).async_get_floor("upstairs"))  # the room logic has it upstairs; it is not

    live.map_place(devices={TV: [4.0004, 5, "main_floor"]})
    await hass.async_block_till_done()
    assert entry.runtime_data.coordinator is live  # saved without starting Bermuda again
    assert entry.options[CONF_MAP_PLACED] == {TV: [4.0, 5.0, "main_floor"]}
    assert live.map_placed() == {TV: (4.0, 5.0, "main_floor")}

    # The maps draw it where it is, on the floor it was put on; Bermuda has no position for it yet.
    (drawn,) = live.map_snapshot()["devices"]
    assert (drawn["name"], drawn["x"], drawn["y"], drawn["error"], drawn["placed"]) == ("TV", 4.0, 5.0, 0.0, True)
    assert (drawn["floor_id"], drawn["floor"], drawn["estimate"]) == ("main_floor", "Main Floor", None)
    assert [device["address"] for device in live.map_snapshot("main_floor")["devices"]] == [TV]
    assert live.map_snapshot("upstairs")["devices"] == []
    # Once it has one, that is kept beside the place: how far off the map is there.
    live.map_fixes[TV] = Fix(6.0, 5.5, 1.2, 2, 1.0)
    (drawn,) = live.map_snapshot("main_floor")["devices"]
    assert (drawn["x"], drawn["y"], drawn["estimate"]) == (4.0, 5.0, {"x": 6.0, "y": 5.5, "error": 1.2})
    phone = _device(live, PHONE, "Phone")
    _put_on(phone, fr.async_get(hass).async_get_floor("main_floor"))
    live.map_fixes[PHONE] = Fix(2.0, 2.0, 0.8, 2, 1.0)
    assert [(d["address"], d.get("placed", False)) for d in live.map_snapshot("main_floor")["devices"]] == [
        (PHONE, False),
        (TV, True),
    ]
    assert [d["address"] for d in live.map_snapshot("upstairs")["devices"]] == []
    del live.map_fixes[PHONE]

    # What the proxies hear of it is collected: new adverts only, fresh ones only.
    now = 5000.0
    for i in range(MIN_READINGS - 1):
        _reads(tv, kitchen, -70 - i, now + i)
        _reads(tv, bedroom, -80, now + i)
        _reads(tv, lounge, -60, now + i)
        live._known_sample(now + i)
        live._known_sample(now + i)  # the same advert is not taken twice
    assert live.map_observations() == []  # too few yet
    _reads(tv, kitchen, -74, now + 10)
    _reads(tv, bedroom, -80, now + 10)
    _reads(tv, lounge, -60, now + 10 - HEARD_WITHIN - 1)  # heard too long ago: says nothing about now
    live._known_sample(now + 10)
    seen = {one.proxy: one for one in live.map_observations()}
    assert set(seen) == {A, B}  # the lounge proxy is not pinned: its distance to the TV is not known
    assert (seen[A].device, seen[A].meters, seen[A].rssi, seen[A].count) == (TV, 5.0, -72, MIN_READINGS)
    assert seen[B].meters == pytest.approx(math.sqrt(1 + 16 + 2.8**2))  # one floor up
    assert live.map_page()["readings"] == 2
    page = live.map_page(plan=False)
    assert [(device["name"], device["placed"]) for device in page["tracked"]] == [("Phone", False), ("TV", True)]

    # Moved: what was heard belonged to the old place. Taken off: gone.
    live.map_place(devices={TV: [2, 2, None]})
    assert live.map_observations() == []
    # What is kept from here on is the kitchen proxy's level of it (see ``rssi_window``), from the readings
    # since it was put where it is now: the strong ones count, a dip does not pull the level down.
    advert = tv.get_scanner(A)
    moved = live._known_since[TV]
    stamps, readings = [moved - 1.0], [-40]  # heard where it was before: left out
    for second, rssi in enumerate([-80, -70, -75, -72, -71, -90], start=1):
        _reads(tv, kitchen, rssi, moved + second)
        stamps.insert(0, moved + second)
        readings.insert(0, rssi)
        advert.window_stamp, advert.window_rssi = list(stamps), list(readings)
        live._known_sample(moved + second)
    kept = list(live._known_heard[(TV, A)])
    assert kept[:2] == [-80.0, -70.0]
    assert all(-72.0 < level <= -70.0 for level in kept[1:])
    (seen_again,) = live.map_observations()
    assert seen_again.rssi == pytest.approx(-70.0, abs=0.5)  # the middle reading is -73.5
    assert live.map_placed() == {TV: (2.0, 2.0, None)}

    # A fixed device was heard from that same place before Bermuda was started again: its readings are
    # kept over a restart, so the map does not start with nothing known of it. Written down now and then only.
    with patch.object(live._known_store, "async_delay_save") as save:
        _reads(tv, kitchen, -71, moved + 20)
        advert.window_stamp, advert.window_rssi = [moved + 20, *stamps], [-71, *readings]
        live._known_sample(moved + 20)
        save.assert_not_called()  # it was written down a moment ago
        _reads(tv, kitchen, -71, moved + 20 + FIXED_SAVE_EVERY)
        advert.window_stamp, advert.window_rssi = [moved + 20 + FIXED_SAVE_EVERY], [-71]
        live._known_sample(moved + 20 + FIXED_SAVE_EVERY)
        save.assert_called_once()
    kept = list(live._known_heard[(TV, A)])
    await live._known_save()
    live._known_heard.clear()
    await live._known_load()
    assert list(live._known_heard[(TV, A)]) == [round(level, 1) for level in kept]
    assert live._known_heard[(TV, A)].maxlen == KEEP_READINGS
    # ...but not those of a device that has no fixed place any more, nor anything that makes no sense.
    await live._known_store.async_save(
        {"spots": [], "fixed": [["ec:00:00:00:00:77", A, [-60.0]], [TV, A, "loud"], [TV], [TV, B, []], [TV, A, [-66]]]}
    )
    live._known_heard.clear()
    await live._known_load()
    assert {key: list(levels) for key, levels in live._known_heard.items()} == {(TV, A): [-66.0]}
    live._known_heard[(TV, A)] = deque(kept, maxlen=KEEP_READINGS)
    (drawn,) = live.map_snapshot()["devices"]
    assert drawn["floor_id"] == "upstairs"  # put on no floor: the floor its room is on
    live.map_place(devices={TV: None})
    assert CONF_MAP_PLACED in entry.options and entry.options[CONF_MAP_PLACED] == {}
    assert [device["address"] for device in live.map_snapshot()["devices"]] == []

    # Only tracked devices, on floors that exist.
    _device(live, RELAY, "Relay", tracked=False)
    for what, problem in (
        ({"cc:cc:cc:cc:cc:cc": [1, 1, None]}, "'cc:cc:cc:cc:cc:cc' is not a device Bermuda tracks."),
        ({RELAY: [1, 1, None]}, f"'{RELAY}' is not a device Bermuda tracks."),
        ({A: [1, 1, None]}, f"'{A}' is not a device Bermuda tracks."),
        ({TV: [1, 1, "cellar"]}, "There is no floor 'cellar'."),
    ):
        with pytest.raises(ValueError, match=problem):
            live.map_place(devices=what)
    assert live.map_placed() == {}

    # A saved place that makes no sense, or of a device that is gone, is passed over.
    live.options[CONF_MAP_PLACED] = {TV: ["far", 1], PHONE: [1, 2], "dd:dd:dd:dd:dd:dd": [1, 1, "main_floor"]}
    assert live.map_placed() == {PHONE: (1.0, 2.0, None), "dd:dd:dd:dd:dd:dd": (1.0, 1.0, "main_floor")}
    assert [device["address"] for device in live.map_snapshot()["devices"]] == [PHONE]


async def test_a_device_is_drawn_inside_the_room_bermuda_has_it_in(hass, setup_bermuda_entry, coordinator, plans, home):  # noqa: F811
    entry = setup_bermuda_entry
    live, _kitchen, _bedroom, _lounge = await _house(hass, entry, home)
    areas = {area.name: area for area in ar.async_get(hass).async_list_areas()}
    phone = _device(live, PHONE, "Phone")
    _put_on(phone, fr.async_get(hass).async_get_floor("main_floor"))

    def drawn_at(fix: Fix) -> dict:
        live.map_fixes[PHONE] = fix
        (drawn,) = (d for d in live.map_snapshot("main_floor")["devices"] if d["address"] == PHONE)
        return drawn

    # Bermuda has it in the kitchen (4 x 3 m); its distances alone put it a meter into the lounge next door.
    phone.area_id, phone.area_name = areas["Kitchen"].id, "Kitchen"
    drawn = drawn_at(Fix(5.0, 1.5, 0.8, 2, 1.0))
    assert (drawn["x"], drawn["y"], drawn["outside"], drawn["error"]) == (3.75, 1.5, 1.25, 0.8)
    assert live._device_location(phone)["position"] == {"x": 3.75, "y": 1.5, "error": 0.8}
    # In its room already: as worked out.
    drawn = drawn_at(Fix(2.0, 1.0, 0.8, 2, 1.0))
    assert (drawn["x"], drawn["y"]) == (2.0, 1.0)
    assert "outside" not in drawn
    # A room that was said to be another area counts as that area.
    await _set_walls(hass, {"path": home, "rooms": {"Ground": {"Lounge": "Kitchen"}}})
    live = entry.runtime_data.coordinator
    phone = _device(live, PHONE, "Phone")
    _put_on(phone, fr.async_get(hass).async_get_floor("main_floor"))
    phone.area_id, phone.area_name = areas["Kitchen"].id, "Kitchen"
    drawn = drawn_at(Fix(5.0, 1.5, 0.8, 2, 1.0))  # in the lounge, which is "Kitchen" too now
    assert (drawn["x"], drawn["y"]) == (5.0, 1.5)
    await _set_walls(hass, {"path": home, "rooms": {"Ground": {"Lounge": None}}})
    live = entry.runtime_data.coordinator
    phone = _device(live, PHONE, "Phone")
    _put_on(phone, fr.async_get(hass).async_get_floor("main_floor"))
    # No room, a room that is not on its floor's plan, a floor with no plan: as worked out.
    for area_id in (None, areas["Bedroom"].id):
        phone.area_id = area_id
        drawn = drawn_at(Fix(5.0, 1.5, 0.8, 2, 1.0))
        assert (drawn["x"], drawn["y"]) == (5.0, 1.5)
        assert "outside" not in drawn
    phone.area_id = areas["Kitchen"].id
    phone.floor_id = None
    assert live.map_dot(phone, Fix(5.0, 1.5, 0.8, 2, 1.0)) == (5.0, 1.5, 0.0)
    _put_on(phone, fr.async_get(hass).async_get_floor("main_floor"))

    # A fixed device's position stays as worked out: it shows how far off the map is at its place.
    live.map_place(devices={PHONE: [1.0, 1.0, "main_floor"]})
    drawn = drawn_at(Fix(5.0, 1.5, 0.8, 2, 1.0))
    assert (drawn["x"], drawn["y"], drawn["estimate"]) == (1.0, 1.0, {"x": 5.0, "y": 1.5, "error": 0.8})
    await hass.async_block_till_done()


async def test_a_device_that_is_here_now_leaves_a_spot_and_teaches_its_room(
    hass, setup_bermuda_entry, coordinator, plans, home
):  # noqa: F811
    entry = setup_bermuda_entry
    live, kitchen, bedroom, _lounge = await _house(hass, entry, home)
    phone = _device(live, PHONE, "Phone")
    start = monotonic_time_coarse()
    _reads(phone, kitchen, -40, start - 5)  # heard before it was put down: not from this spot

    live.map_here_start(PHONE, 2.0004, 1.5, "main_floor")  # in the scanned kitchen, which is an area
    here = live.map_page(plan=False)["here"]
    assert (here["name"], here["x"], here["y"], here["floor_id"], here["room"]) == (
        "Phone",
        2.0,
        1.5,
        "main_floor",
        "Kitchen",
    )
    assert (here["seconds"], here["proxies"], here["teaching"]) == (LEARN_MAX_SECONDS, 0, True)  # as long as teaching
    assert HERE_SECONDS < here["seconds_left"] <= LEARN_MAX_SECONDS
    assert "started" not in here
    assert "until" not in here
    assert here["training"] == {"training": True, "samples": 0, "samples_wanted": 60, "last_result": None}
    status = live.training_status(PHONE)
    assert (status["training"], status["area_id"]) == (True, "kitchen")
    assert live._training[PHONE].label == "Map 2.0, 1.5"

    live._known_sample(start)
    assert live.map_here["heard"] == {}
    for i in range(1, 7):
        _reads(phone, kitchen, -60 - i, start + i)
        if i < 4:
            _reads(phone, bedroom, -75, start + i)  # heard too few times to count
        live._known_sample(start + i)
    assert live.map_page(plan=False)["here"]["proxies"] == 2
    assert live.map_spots == []
    live._known_sample(live.map_here["until"])
    assert live.map_here is None
    (spot,) = live.map_spots
    assert (spot["device"], spot["name"], spot["x"], spot["y"], spot["floor_id"]) == (
        PHONE,
        "Phone",
        2.0,
        1.5,
        "main_floor",
    )
    assert spot["heard"] == {A: [-63.5, 6]}
    page = live.map_page(plan=False)
    assert page["here"] is None
    done = page["here_done"]
    assert (done["kept"], done["proxies"], done["room"], done["training"]["training"]) == (True, 1, "Kitchen", True)
    assert [(s["id"], s["name"], s["proxies"]) for s in page["spots"]] == [(spot["id"], "Phone", 1)]
    (seen,) = live.map_observations()
    assert (seen.device, seen.proxy, seen.rssi, seen.count) == (PHONE, A, -63.5, 6)
    assert seen.meters == pytest.approx(math.hypot(1.0, 0.5), abs=1e-3)
    # The spot says that it holds levels. One kept before levels were holds the middle reading, which is
    # a few dB under the level it would have had: it is raised by that much.
    assert spot["levels"] is True
    live.map_spots = [{key: value for key, value in spot.items() if key != "levels"}]
    assert live.map_observations()[0].rssi == -63.5 + OLD_SPOT_DB
    live.map_spots = [spot]

    # Spots are kept over a restart.
    await live._known_save()
    live.map_spots = []
    await live._known_load()
    assert live.map_spots == [spot]

    # Not heard: nothing kept. Outside every scanned room: no room to teach.
    live._training.pop(PHONE)
    live.map_here_start(PHONE, 30.0, 30.0, "main_floor")
    assert live.map_page(plan=False)["here"]["room"] is None
    assert not live.training_status(PHONE)["training"]
    live._known_sample(live.map_here["until"])
    assert live.map_here_done["kept"] is False
    assert "training" not in live.map_page(plan=False)["here_done"]
    assert len(live.map_spots) == 1

    # Stopped: the room it was teaching is given up too. Without teaching: only the spot.
    live.map_here_start(PHONE, 5.0, 1.0, "main_floor")
    assert live.map_here["room"] == "Lounge"
    assert live.training_status(PHONE)["area_id"] == "lounge"
    live.map_here_stop()
    assert live.map_here is None
    assert not live.training_status(PHONE)["training"]
    live.map_here_start(PHONE, 5.0, 1.0, None, teach=False)
    assert (live.map_here["room"], live.map_here["teaching"]) == (None, False)
    live.map_here_start(PHONE, 5.0, 1.0, "main_floor", teach=False)
    assert (live.map_here["room"], live.map_here["teaching"]) == ("Lounge", False)
    assert not live.training_status(PHONE)["training"]
    live.map_here_stop()
    live.map_here_stop()  # nothing listening: no harm

    # A fixed device is not "here now"; neither is something Bermuda does not track.
    live.map_place(devices={PHONE: [1, 1, "main_floor"]})
    with pytest.raises(ValueError, match="Phone has a fixed place on the map"):
        live.map_here_start(PHONE, 2.0, 1.5, "main_floor")
    with pytest.raises(ValueError, match="not a device Bermuda tracks"):
        live.map_here_start(A, 2.0, 1.5, "main_floor")
    with pytest.raises(ValueError, match="no floor 'cellar'"):
        live.map_here_start(_device(live, TV, "TV").address, 2.0, 1.5, "cellar")

    # A scanned floor that is moved takes its fixed devices and its spots along.
    live.map_place(offsets={"main_floor": [1.0, -0.5]})
    assert live.map_placed() == {PHONE: (2.0, 0.5, "main_floor")}
    assert (live.map_spots[0]["x"], live.map_spots[0]["y"]) == (3.0, 1.0)
    live.map_place(offsets={"upstairs": [4.0, 4.0]})
    assert (live.map_spots[0]["x"], live.map_spots[0]["y"]) == (3.0, 1.0)

    # Forgotten by its id; only so many are kept.
    live.map_forget_spots(["nothing"])
    assert len(live.map_spots) == 1
    live.map_forget_spots([spot["id"]])
    assert live.map_spots == []
    live.map_place(devices={PHONE: None})
    for number in range(MAX_SPOTS + 2):
        live.map_here_start(PHONE, 2.0 * number, 1.5, "main_floor", teach=False)
        live.map_here["heard"] = {A: [-60.0] * MIN_READINGS}
        live._known_sample(live.map_here["until"])
    assert len(live.map_spots) == MAX_SPOTS
    # A saved file that makes no sense is no spots.
    await live._known_store.async_save({"spots": "none"})
    await live._known_load()
    assert live.map_spots == []
    await hass.async_block_till_done()


async def test_listening_lasts_as_long_as_the_room_is_being_taught(hass, setup_bermuda_entry, coordinator, plans, home):  # noqa: F811
    entry = setup_bermuda_entry
    live, kitchen, _bedroom, _lounge = await _house(hass, entry, home)
    phone = _device(live, PHONE, "Phone")

    def heard_from(start: float) -> None:
        for i in range(1, MIN_READINGS + 1):
            _reads(phone, kitchen, -60, start + i)
            live._known_sample(start + i)

    # One countdown: the 40 seconds a spot alone takes are over, the teaching is not, so it still listens.
    live.map_here_start(PHONE, 2.0, 1.5, "main_floor")
    start = live.map_here["started"]
    heard_from(start)
    live._known_sample(start + HERE_SECONDS + 1)
    assert live.map_here is not None
    assert live.map_spots == []
    page = live.map_page(plan=False)
    assert (page["here"]["seconds"], page["here_seconds"], page["here_teach_seconds"]) == (LEARN_MAX_SECONDS, 40, 300)
    # The room is taught: that ends the listening, and the spot is kept from the whole stay.
    live._training.pop(PHONE)
    live._known_sample(start + 200)
    assert live.map_here is None
    assert live.map_here_done["kept"] is True
    assert len(live.map_spots) == 1

    # A teaching that ended at once (it cannot, but) still leaves the time a spot takes.
    live.map_here_start(PHONE, 2.0, 1.5, "main_floor")
    start = live.map_here["started"]
    live._training.pop(PHONE)
    live._known_sample(start + HERE_SECONDS - 1)
    assert live.map_here is not None
    live._known_sample(start + HERE_SECONDS)
    assert live.map_here is None

    # A teaching that never ends is not waited for forever.
    live.map_here_start(PHONE, 2.0, 1.5, "main_floor")
    start = live.map_here["started"]
    live._known_sample(start + LEARN_MAX_SECONDS)
    assert live.map_here is not None
    live.map_here["started"] -= LEARN_MAX_SECONDS + 5  # as if that long ago: the countdown stays at nothing
    assert live.map_page(plan=False)["here"]["seconds_left"] == 0
    live._known_sample(start + LEARN_MAX_SECONDS + HERE_TEACH_GRACE)
    assert live.map_here is None

    # Stopped once a spot's worth was heard: the spot is kept, only the room is given up.
    live.map_here_start(PHONE, 2.0, 1.5, "main_floor")
    heard_from(live.map_here["started"] + 20)  # later than anything heard above
    live.map_here["started"] -= HERE_SECONDS
    live.map_here_stop()
    assert live.map_here is None
    assert not live.training_status(PHONE)["training"]
    assert (live.map_here_done["kept"], live.map_here_done["refresh"]) == (True, True)
    assert len(live.map_spots) == 1  # put down where it was before: the same spot
    assert live.map_spots[0]["label"] == "Map 2.0, 1.5"  # what it taught the first time stands

    # Without a room to teach it is the 40 seconds, as the page says.
    live.map_here_start(PHONE, 2.0, 1.5, "main_floor", teach=False)
    here = live.map_page(plan=False)["here"]
    assert here["seconds"] == HERE_SECONDS
    assert 0 < here["seconds_left"] <= HERE_SECONDS
    live._known_sample(live.map_here["started"] + HERE_SECONDS)
    assert live.map_here is None
    await hass.async_block_till_done()


async def test_a_room_said_to_be_an_area_is_taught_as_that_area(hass, setup_bermuda_entry, coordinator, plans, home):  # noqa: F811
    entry = setup_bermuda_entry
    ar.async_get(hass).async_create("Sitting Room", floor_id="main_floor")
    await _set_walls(hass, {"path": home, "rooms": {"Ground": {"Lounge": "Sitting Room"}}})
    live, _kitchen, _bedroom, _lounge = await _house(hass, entry, home)  # the same file again: what was said stays
    _device(live, PHONE, "Phone")

    live.map_here_start(PHONE, 6.0, 1.5, "main_floor")  # in the scanned lounge
    here = live.map_page(plan=False)["here"]
    assert (here["room"], here["teaching"]) == ("Sitting Room", True)
    assert live.training_status(PHONE)["area_id"] == "sitting_room"


def _spot(number: int, heard: dict, **more) -> dict:
    """A spot as "it is here now" keeps one: the phone in the kitchen, heard by these proxies."""
    return {
        "id": f"spot{number}",
        "device": PHONE,
        "name": "Phone",
        "x": 2.0,
        "y": 1.5,
        "floor_id": "main_floor",
        "at": "2026-12-08T12:00:00+00:00",
        "heard": {proxy: [-60.0, 12] for proxy in heard},
        "levels": True,
        **more,
    }


def _taught(live, area: str, label: str, proxies) -> None:
    """A room spot taught through these proxies."""
    profile = RoomProfile(area, label)
    for _ in range(6):
        profile.add_sample(dict.fromkeys(proxies, -60.0))
    live.room_profiles.add_spot(profile)


async def test_a_proxy_that_is_moved_forgets_what_it_heard_from_its_old_place(
    hass, setup_bermuda_entry, coordinator, plans, home
):  # noqa: F811
    entry = setup_bermuda_entry
    live, _kitchen, _bedroom, _lounge = await _house(hass, entry, home)  # A at 1, 1 and B at 3, 1; C not pinned
    _device(live, TV, "TV")
    live.map_place(devices={TV: [4.0, 2.0, "main_floor"]})

    def remember() -> None:
        """Everything that is kept of what the three proxies heard and measured."""
        live.map_spots = [_spot(1, [A, B, C]), _spot(2, [A]), _spot(3, [B]), _spot(4, [C])]
        for proxy in (A, B, C):
            live._known_heard[(TV, proxy)] = deque([-70.0] * 8)
            live._known_stamp[(TV, proxy)] = 100.0
        live.map_pairs.samples = {f"{A}|{B}": [2.0], f"{A}|{C}": [5.0], f"{B}|{C}": [4.0]}
        live.room_profiles.forget()
        _taught(live, "kitchen", "Table", [A, B, C])
        _taught(live, "kitchen", "Sink", [A])
        _taught(live, "bedroom", "Bed", [B])
        _taught(live, "lounge", "Sofa", [C])

    def kept() -> tuple:
        return (
            {spot["id"]: sorted(spot["heard"]) for spot in live.map_spots},
            sorted(proxy for _tv, proxy in live._known_heard),
            sorted(proxy for _tv, proxy in live._known_stamp),
            sorted(live.map_pairs.samples),
            {
                f"{area} {spot.label}": sorted(spot.stats)
                for area, spots in live.room_profiles.rooms().items()
                for spot in spots
            },
        )

    remember()
    everything = kept()
    assert everything[0] == {"spot1": [A, B, C], "spot2": [A], "spot3": [B], "spot4": [C]}

    # A nudge puts the pin right: the proxy is where it was. So is one that is pinned for the first time,
    # and one whose whole floor is dragged: its pin goes with the walls.
    live._map_grids_next = live._map_model_next = 999.0
    live.map_place(pins={A: [1.0 + PIN_MOVED_METERS, 1.0]})
    assert kept() == everything
    assert (live._map_grids_next, live._map_model_next) == (0.0, 0.0)  # the grids go by the pins as they are now
    live.map_place(pins={C: [6.0, 1.0]})
    assert kept() == everything
    live.map_place(offsets={"main_floor": [5.0, 3.0]})
    assert live.map_pins() == {A: (7.0, 4.0), B: (3.0, 1.0), C: (11.0, 4.0)}
    assert kept()[1:] == everything[1:]
    assert {spot["id"]: sorted(spot["heard"]) for spot in live.map_spots} == everything[0]
    live.map_place(offsets={"main_floor": [0.0, 0.0]})

    # Dragged further than a nudge, the kitchen proxy is somewhere else: what it heard from where it was is
    # forgotten. A spot and a room spot that nothing else heard go with it.
    _device(live, PHONE, "Phone")
    live.map_here_start(PHONE, 6.0, 1.5, "main_floor")
    live.map_here["heard"] = {A: [-60.0] * 3, C: [-50.0] * 3}
    for proxy in (A, C):
        live._training[PHONE].profile.add_sample({proxy: -60.0})
    live.map_place(pins={A: [2.0, 1.0 + PIN_MOVED_METERS + 0.01]})
    assert kept() == (
        {"spot1": [B, C], "spot3": [B], "spot4": [C]},
        [B, C],
        [B, C],
        [f"{B}|{C}"],
        {"kitchen Table": [B, C], "bedroom Bed": [B], "lounge Sofa": [C]},
    )
    assert sorted(live.map_here["heard"]) == [C]  # nor does the listening that is going on keep it
    assert sorted(live._training[PHONE].profile.stats) == [C]
    live.map_here_stop()
    assert PHONE not in live._training

    # Unpinned: the same. Taking the pin off a proxy that has none changes nothing.
    live.map_place(pins={B: None})
    assert kept() == (
        {"spot1": [C], "spot4": [C]},
        [C],
        [C],
        [],
        {"kitchen Table": [C], "lounge Sofa": [C]},
    )
    live.map_place(pins={B: None})
    assert len(live.map_spots) == 2

    # Spots are saved as they are now.
    await hass.async_block_till_done()
    saved = [spot["id"] for spot in live.map_spots]
    await live._known_save()
    live.map_spots = []
    await live._known_load()
    assert [spot["id"] for spot in live.map_spots] == saved

    # ``bermuda.reset_map`` with a proxy named forgets the same; without one, only the distances between them.
    remember()
    live._map_grids_next = live._map_model_next = 999.0
    assert await hass.services.async_call(
        DOMAIN, "reset_map", {"proxy": "Lounge"}, blocking=True, return_response=True
    ) == {"forgotten": 2}
    assert kept() == (
        {"spot1": [A, B], "spot2": [A], "spot3": [B]},
        [A, B],
        [A, B],
        [f"{A}|{B}"],
        {"kitchen Table": [A, B], "kitchen Sink": [A], "bedroom Bed": [B]},
    )
    assert (live._map_grids_next, live._map_model_next) == (0.0, 0.0)
    remember()
    assert await live.map_forget(None) == 3
    assert kept() == (*everything[:3], [], everything[4])
    await hass.async_block_till_done()


async def test_a_spot_knows_which_proxies_were_listening_when_it_was_made(
    hass, setup_bermuda_entry, coordinator, plans, home
):  # noqa: F811
    entry = setup_bermuda_entry
    live, kitchen, bedroom, lounge = await _house(hass, entry, home)  # A and B are pinned, C is not
    _device(live, PHONE, "Phone")

    def put_down(heard, reporting=(), x=2.0) -> dict:
        """The phone set down somewhere new and heard by these proxies, while those were reporting."""
        live.map_here_start(PHONE, x, 1.5, "main_floor", teach=False)
        over = live.map_here["until"]
        for proxy in (kitchen, bedroom, lounge):
            proxy.last_seen = over if proxy in reporting else over - AROUND_SECONDS - 1
        live.map_here["heard"] = {proxy: [-60.0] * MIN_READINGS for proxy in heard}
        live._known_sample(over)
        return live.map_spots[-1]

    def shown() -> list[tuple]:
        return [(s["proxies"], s["counted"], s["of"], s["missing"]) for s in live.map_page(plan=False)["spots"]]

    # No proxy is known to be reporting (Bermuda has only just started): every one of them counts.
    assert put_down([A])["listening"] == [A, B, C]
    # The bedroom proxy was offline: it has said nothing about this spot, and the page says so.
    assert put_down([A], reporting=[kitchen, lounge], x=4.0)["listening"] == [A, C]
    # A proxy that heard the device was listening, whatever else is known of it.
    assert put_down([B, C], reporting=[kitchen], x=6.0)["listening"] == [A, B, C]
    assert shown() == [(1, 1, 2, []), (1, 1, 2, ["Bedroom"]), (2, 1, 2, [])]
    assert live.map_listening(0.0) == {A, B, C}

    # A spot kept before this was: the proxies that heard it are the ones that were listening.
    live.map_spots = [*live.map_spots, _spot(9, [B, C])]
    assert shown()[-1] == (2, 1, 2, ["Kitchen"])
    # A proxy pinned since counts from then on; a pin of a proxy that is gone does not.
    live.map_place(pins={C: [6.0, 1.0]})
    live.options[CONF_MAP_PINS] = {**live.options[CONF_MAP_PINS], "dd:dd:dd:dd:dd:dd": [1.0, 1.0]}
    assert shown() == [(1, 1, 3, []), (1, 1, 3, ["Bedroom"]), (2, 2, 3, []), (2, 2, 3, ["Kitchen"])]

    # A proxy that is moved has not listened anywhere from where it is now.
    live.map_place(pins={C: [6.0, 3.0]})
    assert [spot["listening"] for spot in live.map_spots] == [[A, B], [A], [A, B], [B]]
    assert shown() == [
        (1, 1, 3, ["Lounge"]),
        (1, 1, 3, ["Bedroom", "Lounge"]),
        (1, 1, 3, ["Lounge"]),
        (1, 1, 3, ["Kitchen", "Lounge"]),
    ]
    await hass.async_block_till_done()


async def test_putting_the_phone_down_again_near_a_spot_refreshes_that_spot(
    hass, setup_bermuda_entry, coordinator, plans, home
):  # noqa: F811
    entry = setup_bermuda_entry
    live, kitchen, bedroom, lounge = await _house(hass, entry, home)
    phone = _device(live, PHONE, "Phone")
    _device(live, TV, "TV")

    def listen(heard: dict, *, taught: bool | None = None) -> dict:
        """What the proxies make of the device where it was put down, and how the teaching of its room ends."""
        over = live.map_here["until"]
        for proxy in (kitchen, bedroom, lounge):
            proxy.last_seen = over if proxy.address in heard else 0.0
        live.map_here["heard"] = {proxy: [level] * MIN_READINGS for proxy, level in heard.items()}
        if taught is not None:
            run = live._training[PHONE]
            for _ in range(LEARN_MIN_SAMPLES if taught else 1):
                run.profile.add_sample(heard)
            live._finish_training(phone, run)
        live._known_sample(over)
        return live.map_page(plan=False)["here_done"]

    def rooms() -> dict:
        return {
            f"{area}: {spot.label}": {proxy: stat.mean for proxy, stat in spot.stats.items()}
            for area, spots in live.room_profiles.rooms().items()
            for spot in spots
        }

    # Put down in the kitchen for the first time: a spot, and a room spot taught from it.
    live._map_grids_next = live._map_model_next = 999.0
    live.map_here_start(PHONE, 2.0, 1.5, "main_floor")
    assert live.map_page(plan=False)["here"]["refresh"] is False
    done = listen({A: -60.0, B: -75.0}, taught=True)
    assert (done["kept"], done["refresh"]) == (True, False)
    (first,) = live.map_spots
    assert (first["area_id"], first["label"], first["listening"]) == ("kitchen", "Map 2.0, 1.5", [A, B])
    assert rooms() == {"kitchen: Map 2.0, 1.5": {A: -60.0, B: -75.0}}
    assert (live._map_grids_next, live._map_model_next) == (0.0, 0.0)  # the wall model is fitted again at once
    assert live.map_page(plan=False)["here_refresh_meters"] == REFRESH_METERS

    # Put down again half a meter on: that spot is refreshed. It keeps its id and takes the new place; the
    # proxies that hear it now replace their figures, the bedroom proxy keeps its own, and those that were
    # listening either time were listening. The room is taught again under the spot's name, not a second time.
    live.map_here_start(PHONE, 2.4, 1.9, "main_floor")
    here = live.map_page(plan=False)["here"]
    assert here["refresh"] is True
    assert "spot" not in here
    assert "taught" not in here
    assert live._training[PHONE].label == "Map 2.0, 1.5"
    done = listen({A: -58.0, C: -70.0}, taught=True)
    assert (done["kept"], done["refresh"], done["proxies"]) == (True, True, 2)
    (again,) = live.map_spots
    assert (again["id"], again["x"], again["y"]) == (first["id"], 2.4, 1.9)
    assert again["heard"] == {A: [-58.0, MIN_READINGS], B: [-75.0, MIN_READINGS], C: [-70.0, MIN_READINGS]}
    assert (again["listening"], again["label"]) == ([A, B, C], "Map 2.0, 1.5")
    assert rooms() == {"kitchen: Map 2.0, 1.5": {A: -58.0, C: -70.0}}

    # Without teaching, with a teaching that heard too little, and with one that was given up, the spot is
    # refreshed all the same, and what it taught before stands.
    live.map_here_start(PHONE, 2.4, 1.9, "main_floor", teach=False)
    assert listen({A: -57.0})["refresh"] is True
    live.map_here_start(PHONE, 2.4, 1.9, "main_floor")
    assert listen({A: -56.0}, taught=False)["refresh"] is True
    live.map_here_start(PHONE, 2.4, 1.9, "main_floor")
    live.map_here["heard"] = {A: [-55.0] * MIN_READINGS}
    live.map_here["started"] -= HERE_SECONDS
    live.map_here_stop()
    assert live.map_here_done["refresh"] is True
    (again,) = live.map_spots
    assert (again["id"], again["heard"][A], again["label"]) == (first["id"], [-55.0, MIN_READINGS], "Map 2.0, 1.5")
    assert rooms() == {"kitchen: Map 2.0, 1.5": {A: -58.0, C: -70.0}}
    # Not heard this time: the spot stays as it was.
    live.map_here_start(PHONE, 2.4, 1.9, "main_floor", teach=False)
    done = listen({})
    assert (done["kept"], done["refresh"]) == (False, False)
    assert live.map_spots == [again]

    # Further off than that, on another floor, or another device: a spot of its own.
    for device, place in (
        (PHONE, (2.4 + REFRESH_METERS + 0.1, 1.9, "main_floor")),
        (PHONE, (2.4, 1.9, "upstairs")),
        (TV, (2.4, 1.9, "main_floor")),
    ):
        live.map_here_start(device, *place, teach=False)
        assert live.map_here["refresh"] is False
        assert listen({A: -60.0})["refresh"] is False
    assert [spot["id"] == first["id"] for spot in live.map_spots] == [True, False, False, False]
    # Between two of its spots, the nearer one is refreshed. The newest spot is the last.
    live.map_here_start(PHONE, 2.9, 1.9, "main_floor", teach=False)
    assert listen({A: -50.0})["refresh"] is True
    assert [spot["heard"][A][0] for spot in live.map_spots] == [-60.0, -60.0, -60.0, -50.0]
    assert live.map_spots[-1]["id"] == first["id"]

    # A spot kept before levels were holds middle readings: what it keeps of them is raised to levels.
    live.map_spots = [
        {"id": "old", "device": TV, "name": "TV", "x": 6.0, "y": 1.5, "floor_id": "main_floor", "at": "2026-01-01"}
        | {"heard": {A: [-66.0, 9], B: [-80.0, 7]}}
    ]
    live.map_here_start(TV, 6.2, 1.5, "main_floor", teach=False)
    assert listen({A: -63.0})["refresh"] is True
    (raised,) = live.map_spots
    assert raised["heard"] == {A: [-63.0, MIN_READINGS], B: [-80.0 + OLD_SPOT_DB, 7]}
    assert (raised["levels"], raised["listening"], raised["at"] > "2026-01-01") == (True, [A, B], True)
    assert "label" not in raised

    # Put down again on the other side of a wall, the spot teaches the room it is in now and no longer the
    # one it was in. Another spot that taught the same room spot keeps it.
    live.room_profiles.forget()
    live.map_spots = []
    live.map_here_start(PHONE, 3.6, 1.5, "main_floor")
    listen({A: -60.0, C: -62.0}, taught=True)
    assert rooms() == {"kitchen: Map 3.6, 1.5": {A: -60.0, C: -62.0}}
    live.map_here_start(PHONE, 4.4, 1.5, "main_floor")
    assert (live.map_here["room"], live._training[PHONE].label) == ("Lounge", "Map 4.4, 1.5")
    assert listen({A: -66.0, C: -55.0}, taught=True)["refresh"] is True
    (moved,) = live.map_spots
    assert (moved["area_id"], moved["label"]) == ("lounge", "Map 4.4, 1.5")
    assert rooms() == {"lounge: Map 4.4, 1.5": {A: -66.0, C: -55.0}}
    live.map_spots = [moved, {**moved, "id": "twin", "device": TV}]
    live.map_here_start(PHONE, 3.6, 1.5, "main_floor")
    listen({A: -60.0, C: -62.0}, taught=True)
    assert sorted(rooms()) == ["kitchen: Map 3.6, 1.5", "lounge: Map 4.4, 1.5"]

    # A spot that is forgotten while the device is listened to on it: a new one.
    live.map_here_start(PHONE, 3.6, 1.5, "main_floor", teach=False)
    assert live.map_here["refresh"] is True
    live.map_spots = []
    assert listen({A: -60.0})["refresh"] is False
    assert [spot["id"] == moved["id"] for spot in live.map_spots] == [False]
    await hass.async_block_till_done()


async def test_forgetting_a_spot_also_forgets_what_it_taught(hass, setup_bermuda_entry, coordinator, plans, home):  # noqa: F811
    entry = setup_bermuda_entry
    live, _kitchen, _bedroom, _lounge = await _house(hass, entry, home)
    for area, label in (("kitchen", "Map 2.0, 1.5"), ("kitchen", "Sofa"), ("lounge", "Map 6.0, 1.5")):
        _taught(live, area, label, [A, B])
    live.map_spots = [
        _spot(1, [A], area_id="kitchen", label="Map 2.0, 1.5"),
        _spot(2, [A], area_id="kitchen", label="Map 2.0, 1.5", device=TV),  # taught the same room spot
        _spot(3, [A], area_id="lounge", label="Map 6.0, 1.5"),
        _spot(4, [A]),  # kept before spots said what they taught
        _spot(5, [A], area_id="bedroom", label="Bed"),  # its room spot was forgotten some other way since
    ]

    # The room spot goes with the last spot that taught it, and only that room spot.
    live.map_forget_spots(["spot1"])
    assert live.room_profiles.labels() == {"kitchen": ["Map 2.0, 1.5", "Sofa"], "lounge": ["Map 6.0, 1.5"]}
    live._map_grids_next = live._map_model_next = 999.0
    live.map_forget_spots(["spot2", "spot4", "spot5", "nothing"])
    assert [spot["id"] for spot in live.map_spots] == ["spot3"]
    assert live.room_profiles.labels() == {"kitchen": ["Sofa"], "lounge": ["Map 6.0, 1.5"]}
    assert (live._map_grids_next, live._map_model_next) == (0.0, 0.0)  # the wall model is fitted again at once
    live.map_forget_spots(["spot3"])
    assert live.map_spots == []
    assert live.room_profiles.labels() == {"kitchen": ["Sofa"]}
    await hass.async_block_till_done()


async def test_the_page_says_which_proxies_have_a_correction(hass, setup_bermuda_entry, coordinator, plans, home):  # noqa: F811
    entry = setup_bermuda_entry
    live, _kitchen, _bedroom, _lounge = await _house(hass, entry, home)

    def corrected() -> dict:
        return {proxy["address"]: proxy["corrected"] for proxy in live.map_page(plan=False)["proxies"]}

    assert corrected() == {A: False, B: False, C: False}
    # The guided calibration measured the bedroom proxy; the kitchen one has an entry that corrects nothing.
    live.options[CONF_RSSI_OFFSETS] = {A: 0.0, B: -4.0}
    assert corrected() == {A: False, B: True, C: False}
    # Worked out from known places, a correction that came out as nothing is a correction all the same.
    live.options[CONF_MAP_HEARING] = [A]
    assert corrected() == {A: True, B: True, C: False}
    assert live.map_corrected() == {A, B}
    assert "corrected" not in live.map_snapshot()["proxies"][0]  # the ``map`` action answers as before


def _strength(meters: float, power: float, hears: float, rate: float = 2.5) -> float:
    return power - hears - 10 * rate * math.log10(meters)


async def test_known_places_calibrate_the_distances(hass, setup_bermuda_entry, coordinator, plans, home):  # noqa: F811
    entry = setup_bermuda_entry
    live, _kitchen, _bedroom, _lounge = await _house(hass, entry, home)
    assert live.map_calibration() is None
    with pytest.raises(ValueError, match="nothing to calibrate from yet"):
        await live.map_calibrate()

    # A home that fades at 2.5, where the bedroom proxy hears 6 dB quieter than the kitchen one.
    live.map_place(pins={C: [9.0, 5.0]})
    pins = {A: (1.0, 1.0, 0), B: (3.0, 1.0, 1), C: (9.0, 5.0, 0)}
    hears = {A: 0.0, B: 6.0, C: 0.0}
    tv, relay, phone = _device(live, TV, "TV"), _device(live, RELAY, "Relay"), _device(live, PHONE, "Phone")
    tv.set_ref_power(-50.0)  # it has a strength of its own already
    powers = {TV: -45.0, RELAY: -62.0, PHONE: -57.0}

    def heard(address, x, y):
        return {
            proxy: _strength(
                math.sqrt((x - px) ** 2 + (y - py) ** 2 + (2.8 * level) ** 2), powers[address], hears[proxy]
            )
            for proxy, (px, py, level) in pins.items()
        }

    live.map_place(devices={TV: [8.0, 1.0, "main_floor"], RELAY: [2.0, 2.5, "main_floor"]})
    for address, (x, y, _floor) in live.map_placed().items():
        for proxy, rssi in heard(address, x, y).items():
            live._known_heard[(address, proxy)] = deque([rssi] * 8)
    for number, (x, y) in enumerate(((1.5, 1.2), (6.0, 4.0), (9.5, 0.5), (4.0, 2.0))):
        live.map_spots.append(
            {
                "id": f"spot{number}",
                "device": PHONE,
                "name": "Phone",
                "x": x,
                "y": y,
                "floor_id": "main_floor",
                "at": "2026-12-08T12:00:00+00:00",
                "heard": {proxy: [round(rssi, 1), 12] for proxy, rssi in heard(PHONE, x, y).items()},
            }
        )
    live.map_spots.append({**live.map_spots[-1], "id": "gone", "device": "ee:ee:ee:ee:ee:ee", "name": "Old tag"})
    assert live.map_page(plan=False)["readings"] == 21

    said = live.map_calibration()
    assert said["attenuation"] == {"now": 3.0, "then": pytest.approx(2.5, abs=0.05), "fitted": True}
    by_name = {proxy["name"]: proxy for proxy in said["proxies"]}
    assert set(by_name) == {"Kitchen", "Bedroom", "Lounge"}
    assert by_name["Bedroom"]["then"] - by_name["Kitchen"]["then"] == pytest.approx(6.0, abs=0.3)
    assert all(proxy["now"] == 0.0 for proxy in said["proxies"])
    assert said["thin"] == []  # every proxy was heard at enough known places
    strengths = {device["name"]: (device["now"], device["then"]) for device in said["devices"]}
    assert set(strengths) == {"TV", "Relay", "Phone", "Old tag"}
    assert strengths["TV"][0] == -50.0  # its own
    assert strengths["Relay"][0] == -55.0  # the shared setting
    assert strengths["TV"][1] - strengths["Relay"][1] == pytest.approx(17.0, abs=1.0)
    assert said["meters_off_after"] < 0.4 < said["meters_off_before"]
    assert said["spread"] < 1.0
    assert {row["device"] for row in said["rows"]} == {"TV", "Relay", "Phone", "Old tag"}
    assert {row["proxy"] for row in said["rows"]} == {"Kitchen", "Bedroom", "Lounge"}

    # Saved as the guided calibration saves: the fade rate, a correction per proxy, a strength per device.
    registry = er.async_get(hass)
    number = registry.async_get_or_create("number", DOMAIN, f"{relay.unique_id}_ref_power", config_entry=entry)
    hass.states.async_set(number.entity_id, "-55")
    set_value = async_mock_service(hass, "number", "set_value")
    await live.map_calibrate()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.options[CONF_ATTENUATION] == said["attenuation"]["then"]
    saved = {
        se.data[CONF_SCANNER]: se.data[CONF_RSSI_OFFSET]
        for se in entry.subentries.values()
        if se.subentry_type == SUBENTRY_TYPE_CALIBRATION
    }
    assert saved == {proxy["address"]: proxy["then"] for proxy in said["proxies"]}
    assert tv.ref_power == strengths["TV"][1]
    assert phone.ref_power == strengths["Phone"][1]
    (call,) = set_value
    assert call.data == {"entity_id": number.entity_id, "value": strengths["Relay"][1]}
    again = entry.runtime_data.coordinator  # Bermuda started again with them
    assert again is not live
    # The distances between the proxies were worked out with the old corrections: they are measured again.
    assert again.map_pairs.samples == {}
    assert again.options[CONF_ATTENUATION] == said["attenuation"]["then"]
    assert [spot["id"] for spot in again.map_spots] == ["spot0", "spot1", "spot2", "spot3", "gone"]
    # The proxies corrected from known places are remembered: the room estimate relies on those corrections.
    assert entry.options[CONF_MAP_HEARING] == sorted(proxy["address"] for proxy in said["proxies"])
    assert again.options[CONF_MAP_HEARING] == entry.options[CONF_MAP_HEARING]
    assert again.map_corrected() == {A, B, C}  # and the page no longer says they have no correction


async def test_a_proxy_heard_at_too_few_known_places_is_named_and_not_corrected(
    hass, setup_bermuda_entry, coordinator, plans, home
):  # noqa: F811
    entry = setup_bermuda_entry
    live, _kitchen, _bedroom, _lounge = await _house(hass, entry, home)
    tv = _device(live, TV, "TV")
    _device(live, RELAY, "Relay")
    live.map_place(devices={TV: [8.0, 1.0, "main_floor"], RELAY: [2.0, 2.5, "main_floor"]})
    for address in (TV, RELAY):
        for proxy, rssi in ((A, -70.0), (B, -84.0)):
            live._known_heard[(address, proxy)] = deque([rssi] * 8)
    # Two known places: each device's strength can be worked out, a proxy's correction cannot.
    # (The fit is told which proxies were corrected from known places before: a new one is fitted around them.)
    live.options[CONF_MAP_HEARING] = [C]
    with patch.object(known, "propose", wraps=known.propose) as proposed:
        said = live.map_calibration()
    assert proposed.call_args.kwargs["settled"] == (C,)
    del live.options[CONF_MAP_HEARING]
    assert said["thin"] == ["Kitchen", "Bedroom"]
    assert all(proxy["then"] == proxy["now"] == 0.0 for proxy in said["proxies"])
    strengths = {device["name"]: device["then"] for device in said["devices"]}
    assert strengths["TV"] != -55.0

    await live.map_calibrate()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert tv.ref_power == strengths["TV"]
    # Nothing was measured of how these proxies hear, so the room estimate is not told to rely on them.
    assert not entry.options.get(CONF_MAP_HEARING)
    assert not [se for se in entry.subentries.values() if se.subentry_type == SUBENTRY_TYPE_CALIBRATION]
