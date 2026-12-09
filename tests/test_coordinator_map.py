"""Tests for the map wired into the coordinator: collecting distances, the plan, positions, actions, picture."""

from __future__ import annotations

import json
import math
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import voluptuous as vol
from bluetooth_data_tools import monotonic_time_coarse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr

from custom_components.bermuda.bermuda_device import BermudaDevice
from custom_components.bermuda.const import (
    CONF_ATTENUATION,
    CONF_MAP_BACKGROUND,
    CONF_MAP_FLOOR_BACKGROUNDS,
    CONF_MAP_FLOOR_HEIGHT,
    CONF_MAP_MIRROR,
    CONF_MAP_PINS,
    CONF_MAP_PLACED,
    CONF_MAP_WALLS,
    DOMAIN,
)
from custom_components.bermuda import coordinator_map
from custom_components.bermuda.rssi_window import STEADY_DB, steady_db
from custom_components.bermuda.coordinator_map import (
    GRID_EVERY,
    MODEL_EVERY,
    BESIDE_METERS,
    FLOOR_DBM,
    FLOOR_HIGHEST,
    FRESH_SECONDS,
    LISTENING_SECONDS,
    LOCATE_EVERY,
    REACH_MAX,
    STAY_SECONDS,
    between_hearings,
    SAMPLE_EVERY,
    SAMPLE_SLOWEST,
    UPLOAD_FILE,
)
from custom_components.bermuda.image import REDRAW_EVERY, _moved
from custom_components.bermuda.map_background import BackgroundError
from custom_components.bermuda.map_layout import MIN_SAMPLES
from custom_components.bermuda.position import RATIO_SIGMA, PositionTracker
from custom_components.bermuda.reception import BETWEEN_GAPS
from custom_components.bermuda.map_walls import MAX_BYTES
from custom_components.bermuda.position import SILENT_SURE
from tests.test_map_background import png
from custom_components.bermuda.map_walls import parse_fml, solid_walls, walls_between
from custom_components.bermuda.position_grid import Grid
from tests.test_map_walls import _corners, fml_house, fml_text

A, B, C, D = "11:11:11:11:11:11", "22:22:22:22:22:22", "33:33:33:33:33:33", "44:44:44:44:44:44"
MAP_ENTITY = "image.bermuda_global_map"
DOWN_ENTITY = "image.bermuda_global_map_downstairs"
UP_ENTITY = "image.bermuda_global_map_upstairs"


def _ad(rssi: int = -60) -> MagicMock:
    ad = MagicMock()
    ad.rssi = rssi
    ad.tx_power = None
    ad.local_name = None
    ad.manufacturer_data = {}
    ad.service_data = {}
    ad.service_uuids = []
    return ad


def _proxy(coordinator, address: str, name: str, level: int | None = None) -> BermudaDevice:
    proxy = BermudaDevice(address, coordinator)
    proxy.name_by_user = proxy.name = name
    proxy.area_id = name.lower()
    proxy.area_name = name
    proxy.floor_level = level
    proxy._is_scanner = True
    coordinator.devices[proxy.address] = proxy
    coordinator.scanner_list_add(proxy)
    return proxy


def _device(coordinator, address: str, name: str, *, tracked: bool = True) -> BermudaDevice:
    device = BermudaDevice(address, coordinator)
    device.name_by_user = device.name = name
    device.create_sensor = tracked
    coordinator.devices[device.address] = device
    return device


def _floor(hass, name: str, level: int | None) -> fr.FloorEntry:
    return fr.async_get(hass).async_create(name, level=level)


def _put_on(device: BermudaDevice, floor: fr.FloorEntry) -> None:
    """Put a proxy or a device on a floor, as its room would."""
    device.floor = floor
    device.floor_id = floor.floor_id
    device.floor_name = floor.name
    device.floor_level = floor.level


def _hear(device: BermudaDevice, proxy: BermudaDevice, meters: float, stamp: float) -> None:
    """Make ``proxy`` measure ``device`` at ``meters``, heard at ``stamp``."""
    advert = device.get_scanner(proxy.address)
    if advert is None:
        device.process_advertisement(proxy, _ad())
        advert = device.get_scanner(proxy.address)
    advert.rssi_distance = meters
    advert.stamp = stamp
    # The distance is given here outright: no readings for the map to take a level (and a distance) from.
    advert.window_stamp.clear()
    advert.window_rssi.clear()


@pytest.fixture
async def coordinator(hass, setup_bermuda_entry):
    coordinator = setup_bermuda_entry.runtime_data.coordinator
    await hass.async_block_till_done()
    assert coordinator._map_loaded
    return coordinator


def _walk_between(coordinator, proxies, meters, start=1000.0):
    """A phone set down beside each proxy in turn, long enough for every pair to be believed."""
    phone = _device(coordinator, "aa:00:00:00:00:01", "Phone", tracked=False)
    now = start
    for beside in proxies:
        for _ in range(MIN_SAMPLES):
            now += 3 * SAMPLE_SLOWEST  # long enough apart that each visit counts as new
            for other in proxies:
                _hear(phone, other, 0.4 if other is beside else meters[frozenset((beside.address, other.address))], now)
            assert coordinator._map_collect(now)
    return now


async def test_distances_come_from_devices_beside_a_proxy(coordinator):
    a, b = _proxy(coordinator, A, "Kitchen"), _proxy(coordinator, B, "Lounge")
    phone = _device(coordinator, "aa:00:00:00:00:01", "Phone", tracked=False)

    _hear(phone, a, BESIDE_METERS + 1.0, 100.0)
    _hear(phone, b, 5.0, 100.0)
    assert not coordinator._map_collect(100.0)  # not beside either proxy: says nothing about them

    _hear(phone, a, 0.5, 200.0)
    _hear(phone, b, 5.0, 200.0)
    assert coordinator._map_collect(200.0)
    assert coordinator.map_pairs.count(A, B) == 1
    assert not coordinator._map_collect(201.0)  # too soon after the last sample
    assert not coordinator._map_collect(200.0 + FRESH_SECONDS + SAMPLE_EVERY)  # readings gone stale

    # A device that stays put is sampled less and less often, so it cannot drown out the others.
    taken = []
    for second in range(210, 400):
        _hear(phone, a, 0.5, float(second))
        _hear(phone, b, 5.0, float(second))
        if coordinator._map_collect(float(second)):
            taken.append(second)
    assert taken == [210, 230, 270, 350]
    assert coordinator._map_sampled[phone.address, A][1] == 16 * SAMPLE_EVERY

    lonely = _device(coordinator, "aa:00:00:00:00:02", "Lonely", tracked=False)
    _hear(lonely, a, 0.3, 300.0)
    assert not coordinator._map_collect(300.0)  # heard by one proxy only: no pair to measure


async def test_a_proxy_that_transmits_is_measured_directly(coordinator):
    a, b = _proxy(coordinator, A, "Kitchen"), _proxy(coordinator, B, "Lounge")
    _hear(a, b, 6.5, 100.0)  # the lounge proxy hears the kitchen proxy itself
    assert coordinator._map_collect(100.0)
    assert coordinator.map_pairs.samples == {f"{A}|{B}": [6.5]}


async def test_old_sample_times_are_forgotten(coordinator):
    coordinator._map_sampled = {(f"dev{i}", A): (0.0, SAMPLE_EVERY) for i in range(2001)}
    coordinator._map_collect(10_000.0)
    assert coordinator._map_sampled == {}


async def test_plan_positions_and_snapshot(hass, coordinator):
    a, b, c = _proxy(coordinator, A, "Kitchen"), _proxy(coordinator, B, "Lounge"), _proxy(coordinator, C, "Study")
    meters = {frozenset((A, B)): 4.0, frozenset((A, C)): 3.0, frozenset((B, C)): 5.0}
    now = _walk_between(coordinator, [a, b, c], meters)

    coordinator._map_draw_plan()
    plan = coordinator.map_plan
    assert plan[A] == (0.0, 0.0)
    assert plan[B] == pytest.approx((4.0, 0.0), abs=0.05)
    assert plan[C] == pytest.approx((0.0, 3.0), abs=0.05)

    keys = _device(coordinator, "ec:00:00:00:00:01", "Keys")
    keys.area_name = "Kitchen"
    for proxy in (a, b, c):
        _hear(keys, proxy, math.hypot(plan[proxy.address][0] - 1.0, plan[proxy.address][1] - 1.0), now)
    coordinator._map_locate(now)
    fix = coordinator.map_fixes[keys.address]
    assert math.hypot(fix.x - 1.0, fix.y - 1.0) < 0.5
    assert fix.proxies == 3
    assert "aa:00:00:00:00:01" not in coordinator.map_fixes  # the phone is not a tracked device
    # "Where is" says the same position.
    assert coordinator._device_location(keys)["position"] == {
        "x": round(fix.x, 2),
        "y": round(fix.y, 2),
        "error": round(fix.error, 2),
    }
    assert "position" not in coordinator._device_location(a)

    snapshot = coordinator.map_snapshot()
    assert [proxy["area"] for proxy in snapshot["proxies"]] == ["Kitchen", "Lounge", "Study"]
    assert snapshot["devices"][0]["name"] == "Keys"
    assert snapshot["devices"][0]["slot"] == 0
    assert {pair["meters"] for pair in snapshot["pairs"]} == {3.0, 4.0, 5.0}
    assert coordinator.map_diagnostics() == {
        "proxies_placed": 3,
        "proxies_pinned": 0,
        "pairs_measured": 3,
        "devices_located": 1,
        "background": False,
        "background_problem": None,
        "floors": 0,
        "floor_backgrounds": 0,
        "floor_background_problems": [],
        "floor_height": 2.8,
        "walls_floors": 0,
        "walls_problem": None,
        "grid_squares": {},
        "wall_model": None,
    }

    response = await hass.services.async_call(DOMAIN, "map", {}, blocking=True, return_response=True)
    assert response == snapshot

    del coordinator.devices[keys.address]  # a located device that has since been pruned is left off
    assert coordinator.map_snapshot()["devices"] == []


async def test_locating_is_spread_over_cycles(coordinator, monkeypatch):
    a, b = _proxy(coordinator, A, "Kitchen"), _proxy(coordinator, B, "Lounge")
    now = _walk_between(coordinator, [a, b], {frozenset((A, B)): 4.0})
    coordinator._map_draw_plan()
    tags = [_device(coordinator, f"ec:00:00:00:00:0{n}", f"Tag {n}") for n in range(1, 4)]
    for tag in tags:
        _hear(tag, a, 1.0, now)
        _hear(tag, b, 3.5, now)

    # A clock that jumps past the budget after every look: one device is located per cycle,
    # the one that has waited longest first.
    clock = iter(range(0, 1000, 10))
    monkeypatch.setattr(coordinator_map, "perf_counter", lambda: float(next(clock)))
    coordinator._map_locate(now)
    assert len(coordinator.map_fixes) == 1
    coordinator._map_locate(now + 0.1)
    coordinator._map_locate(now + 0.2)
    assert set(coordinator.map_fixes) == {tag.address for tag in tags}

    # Nobody is located again until LOCATE_EVERY has passed.
    monkeypatch.setattr(coordinator_map, "perf_counter", lambda: 0.0)
    stamps = dict(coordinator._map_located)
    coordinator._map_locate(now + 0.3)
    assert coordinator._map_located == stamps
    coordinator._map_locate(now + 0.3 + LOCATE_EVERY)
    assert all(stamp > stamps[address] for address, stamp in coordinator._map_located.items())

    # A device that stops being tracked is dropped from the map.
    tags[0].create_sensor = False
    coordinator._map_locate(now + 10.0)
    assert tags[0].address not in coordinator.map_fixes
    assert tags[0].address not in coordinator._map_located


def _row_with_one_aside(coordinator):
    """Kitchen and Lounge in a row, the Study off to one side of it; a tag the first two hear every 2 s."""
    a, b, c = _proxy(coordinator, A, "Kitchen"), _proxy(coordinator, B, "Lounge"), _proxy(coordinator, C, "Study")
    coordinator.map_plan = {A: (0.0, 0.0), B: (4.0, 0.0), C: (2.0, -3.0)}
    tag = _device(coordinator, "ec:00:00:00:00:01", "Tag")
    tag.ref_power = -72.0  # a quiet tag: a proxy stops hearing it within the house
    now = 1000.0
    for _ in range(40):
        now += 2.0
        _hear(tag, a, math.hypot(2.0, 2.0), now)
        _hear(tag, b, math.hypot(2.0, 2.0), now)
        coordinator._reception_note(now)
    for proxy in (a, b, c):
        proxy.last_seen = now
    return (a, b, c), tag, now


def _study_listens(coordinator, kitchen, study, now):
    """The Study hears a beacon as often as the Kitchen does: it is listening, and as well as any."""
    beacon = _device(coordinator, "ec:00:00:00:00:09", "Beacon")
    for step in range(40):
        _hear(beacon, kitchen, 3.0, now - 78.0 + 2.0 * step)
        _hear(beacon, study, 3.0, now - 78.0 + 2.0 * step)
        coordinator._reception_note(now - 78.0 + 2.0 * step)


async def test_a_guessed_place_is_not_used_once_three_proxies_are_pinned(coordinator):
    (a, b, c), tag, now = _row_with_one_aside(coordinator)
    _study_listens(coordinator, a, c, now)
    hall = _proxy(coordinator, D, "Hall")
    plan = {A: (0.0, 0.0), B: (4.0, 0.0), C: (2.0, -3.0), D: (9.0, 5.0)}
    coordinator.map_plan = dict(plan)
    _hear(tag, hall, 7.0, now)

    def used() -> tuple[set[str], set[str]]:
        return (
            {reading.proxy for reading in coordinator._map_readings(tag, now)},
            {silent.proxy for silent in coordinator._map_silent(tag, now)},
        )

    # No pins, or too few to go by: every proxy on the plan is used, wherever the distances put it.
    assert coordinator._map_trusted() == plan
    assert used() == ({A, B, D}, {C})
    coordinator.options[CONF_MAP_PINS] = {A: [0.0, 0.0], B: [4.0, 0.0]}
    assert coordinator._map_trusted() == plan
    assert used() == ({A, B, D}, {C})
    # Three pinned: the Hall's place is only a guess, and neither its reading nor its silence is used.
    coordinator.options[CONF_MAP_PINS] = {A: [0.0, 0.0], B: [4.0, 0.0], C: [2.0, -3.0], "zz": [1.0, 1.0]}
    assert coordinator._map_trusted() == {A: (0.0, 0.0), B: (4.0, 0.0), C: (2.0, -3.0)}
    assert used() == ({A, B}, {C})
    coordinator.options[CONF_MAP_PINS] = {A: [0.0, 0.0], B: [4.0, 0.0], D: [9.0, 5.0]}
    assert used() == ({A, B, D}, set())
    # The picture still shows every proxy where the plan has it.
    assert [proxy["x"] for proxy in coordinator.map_snapshot()["proxies"]] == [0.0, 4.0, 2.0, 9.0]
    assert [proxy["pinned"] for proxy in coordinator.map_snapshot()["proxies"]] == [True, True, False, True]


async def test_a_listening_proxy_that_hears_nothing_says_where_the_device_is_not(coordinator):
    (_a, _b, c), tag, now = _row_with_one_aside(coordinator)

    # The Study has reported nothing at all yet, and shows nothing of how well it hears: no opinion.
    assert coordinator.reception.last_report(C) == -math.inf
    assert coordinator._map_silent(tag, now) == []
    _study_listens(coordinator, _a, c, now)
    assert coordinator.reception.last_report(C) == now

    # The Study hears nothing of a tag the others hear every 2 s: it is as sure as it gets, and
    # its reach is where the tag fades to the weakest signal a proxy reports.
    (silent,) = coordinator._map_silent(tag, now)
    assert (silent.x, silent.y) == (2.0, -3.0)
    assert silent.sure == SILENT_SURE
    assert silent.reach == pytest.approx(10 ** ((-72.0 - FLOOR_DBM) / 30.0))

    # Two proxies in a row cannot tell the sides apart; the silent one on one side settles it.
    coordinator._map_locate(now)
    fix = coordinator.map_fixes[tag.address]
    assert not fix.ambiguous
    assert fix.silent == 1
    assert fix.y > 1.0
    assert coordinator.map_snapshot()["devices"][0]["silent"] == 1

    # A proxy's own correction and the device's own strength move the reach; it is kept within bounds.
    coordinator.options[coordinator_map.CONF_RSSI_OFFSETS] = {C: 10.0}
    tag.ref_power = -65.0
    assert coordinator._map_silent(tag, now)[0].reach == pytest.approx(10 ** ((-65.0 - (FLOOR_DBM + 10.0)) / 30.0))
    tag.ref_power = -20.0
    assert coordinator._map_silent(tag, now)[0].reach == REACH_MAX
    tag.ref_power = 0  # no strength of its own: the usual one
    coordinator.options[coordinator_map.CONF_RSSI_OFFSETS] = {}
    assert coordinator._map_silent(tag, now)[0].reach == pytest.approx(10 ** ((-55.0 - FLOOR_DBM) / 30.0))
    coordinator.options[coordinator_map.CONF_REF_POWER] = None  # nothing to work a reach out from
    assert coordinator._map_silent(tag, now) == []
    coordinator.options[coordinator_map.CONF_REF_POWER] = -55.0

    # Silence that says nothing: a proxy that has reported nothing for a while (it may be offline, or
    # not scanning, however lately the others heard it advertise), one on another floor, one that is
    # not on the plan, and any proxy at all when the device is not heard anywhere.
    assert len(coordinator._map_silent(tag, now + LISTENING_SECONDS)) == 1
    c.last_seen = now + LISTENING_SECONDS + 1
    assert coordinator._map_silent(tag, now + LISTENING_SECONDS + 1) == []
    c.floor_level, tag.floor_level = 1, 0
    assert coordinator._map_silent(tag, now) == []
    c.floor_level = None  # a proxy whose floor is not known, for a device whose floor is: it may be anywhere
    assert coordinator._map_silent(tag, now) == []
    c.floor_level = 0
    assert len(coordinator._map_silent(tag, now)) == 1
    del coordinator.map_plan[C]
    assert coordinator._map_silent(tag, now) == []
    coordinator.map_plan[C] = (2.0, -3.0)
    assert coordinator._map_silent(tag, now + FRESH_SECONDS + 1) == []

    # A device heard too little to know how often it advertises: no proxy's silence counts yet.
    new = _device(coordinator, "ec:00:00:00:00:02", "New")
    _hear(new, _a, 2.0, now)
    coordinator._reception_note(now)
    assert coordinator._map_silent(new, now) == []

    # The Study drops off the network for 40 s while the tag stays where it is. Back (it reports
    # something again, here a device nobody tracks), it has been silent only since its return.
    stray = _device(coordinator, "aa:00:00:00:00:05", "Stray", tracked=False)
    for step in range(1, 21):
        _hear(tag, _a, math.hypot(2.0, 2.0), now + 2.0 * step)
        _hear(tag, _b, math.hypot(2.0, 2.0), now + 2.0 * step)
        coordinator._reception_note(now + 2.0 * step)
    back = now + 40.0
    assert coordinator._map_silent(tag, back) == []
    _hear(stray, c, 4.0, back)
    coordinator._reception_note(back)
    assert coordinator.reception.last_report(C) == back
    assert coordinator._map_silent(tag, back) == []  # it has only just started listening again
    (silent,) = coordinator._map_silent(tag, back + 1.0)
    assert silent.sure == pytest.approx(1 - math.exp(-1.0 / 2.0))  # a second of silence from a tag heard every 2 s


async def test_reception_is_logged_and_reported(hass, coordinator):
    (a, b, c), tag, now = _row_with_one_aside(coordinator)
    # A collar the Lounge hears only every 20 s, the Kitchen every 4 s.
    hub = _device(coordinator, "ec:00:00:00:00:03", "Collar")
    start = now
    for step in range(1, 61):
        now = start + 4.0 * step
        _hear(hub, a, 2.0, now)
        if step % 5 == 0:
            _hear(hub, b, 2.0, now)
        coordinator._reception_note(now)
    assert coordinator.reception.gap(hub.address, A) == pytest.approx(4.0)
    assert coordinator.reception.gap(hub.address, B) == pytest.approx(20.0)

    response = await hass.services.async_call(DOMAIN, "reception", {}, blocking=True, return_response=True)
    assert response == coordinator.reception_snapshot()
    kitchen, lounge, study = response["proxies"]
    assert (kitchen["name"], kitchen["against_best"], kitchen["devices"]) == ("Kitchen", 1.0, 2)
    assert (lounge["name"], lounge["against_best"], lounge["devices"]) == ("Lounge", 0.6, 2)
    assert (study["name"], study["against_best"], study["devices"]) == ("Study", None, 0)
    collar, _tag = response["devices"]
    assert set(collar) == {"address", "name", "proxies"}
    assert [(one["name"], one["gap"]) for one in collar["proxies"]] == [("Kitchen", 4.0), ("Lounge", 20.0)]

    # With only the collar to go by, the Lounge hears a fifth as often as the Kitchen.
    tag.create_sensor = False
    coordinator._reception_trim_next = 0.0
    coordinator._reception_note(now)
    response = coordinator.reception_snapshot()
    assert [one["name"] for one in response["devices"]] == ["Collar"]
    assert (response["proxies"][1]["against_best"], response["proxies"][1]["devices"]) == (0.2, 1)

    # A device pruned since it was last heard is still listed, by its address.
    del coordinator.devices[hub.address]
    assert coordinator.reception_snapshot()["devices"][0]["name"] == hub.address


async def test_a_phone_that_changes_its_address_gives_each_proxy_one_reading(coordinator):
    (a, b, _c), _tag, now = _row_with_one_aside(coordinator)
    phone = _device(coordinator, "ec:00:00:00:00:07", "Phone")
    old = _device(coordinator, "4a:00:00:00:00:01", "Its last address", tracked=False)
    new = _device(coordinator, "4a:00:00:00:00:02", "Its address now", tracked=False)
    # The Kitchen heard the old address 6 s ago and hears the new one now; the Lounge has only heard the old one.
    _hear(old, a, 9.0, now - 6.0)
    _hear(old, b, 3.0, now - 6.0)
    _hear(new, a, 2.0, now)
    for source in (old, new):  # the phone has the adverts of each of its addresses, as a metadevice does
        phone.adverts.update(source.adverts)
    assert len(phone.adverts) == 3

    heard = coordinator._map_heard(phone, now)
    assert [(advert.scanner_address, advert.rssi_distance, advert.stamp) for advert in heard] == [
        (A, 2.0, now),
        (B, 3.0, now - 6.0),
    ]
    readings = coordinator._map_readings(phone, now)
    assert [(reading.proxy, reading.distance) for reading in readings] == [(A, 2.0), (B, 3.0)]
    # Whichever of the two the phone's adverts list first.
    phone.adverts = dict(reversed(phone.adverts.items()))
    assert sorted((advert.scanner_address, advert.rssi_distance) for advert in coordinator._map_heard(phone, now)) == [
        (A, 2.0),
        (B, 3.0),
    ]
    # Too old to be a reading, the newest is not replaced by the one before it.
    assert [advert.scanner_address for advert in coordinator._map_heard(phone, now + FRESH_SECONDS - 1.0)] == [A]

    # Reception takes one hearing a proxy from it, the newest, and not the old address's after it.
    coordinator._reception_note(now)
    assert list(coordinator.reception.links[(phone.address, A)].stamps) == [now]
    assert list(coordinator.reception.links[(phone.address, B)].stamps) == [now - 6.0]


async def test_each_proxys_weakest_signal_is_worked_out_from_what_it_hears(coordinator):
    a, b = _proxy(coordinator, A, "Kitchen"), _proxy(coordinator, B, "Lounge")
    now = 1000.0
    for n in range(20):  # the Kitchen hears twenty devices from -70 down to -89 dBm; the Lounge only three
        other = _device(coordinator, f"aa:00:00:00:01:{n:02x}", f"Other {n}", tracked=False)
        other.process_advertisement(a, _ad(-70 - n))
        other.get_scanner(A).stamp = now
        if n < 3:
            other.process_advertisement(b, _ad(-99))
            other.get_scanner(B).stamp = now
    # A phone the Lounge hears under six addresses, each a device of its own sharing its adverts
    # with the phone: six hearings, not twelve.
    phone = _device(coordinator, "ec:00:00:00:00:07", "Phone")
    for n in range(6):
        source = _device(coordinator, f"4a:00:00:00:02:{n:02x}", f"Address {n}", tracked=False)
        source.process_advertisement(b, _ad(-99))
        source.get_scanner(B).stamp = now
        phone.adverts.update(source.adverts)
    coordinator._map_floors_next = 0.0
    coordinator._reception_note(now)
    assert coordinator._map_floors == {A: -87.0}  # the weakest tenth; too few at the Lounge to say
    for n in range(20):
        coordinator.devices[f"aa:00:00:00:01:{n:02x}"].get_scanner(A).rssi = -40 - n
    coordinator._reception_note(now + 1.0)  # not yet time to look again
    assert coordinator._map_floors == {A: -87.0}
    coordinator._map_floors_next = 0.0
    coordinator._reception_note(now + 2.0)
    assert coordinator._map_floors == {A: FLOOR_HIGHEST}  # never taken to be deaf to anything weaker than this


async def test_pins_move_the_plan_and_bad_pins_are_ignored(coordinator):
    a, b = _proxy(coordinator, A, "Kitchen"), _proxy(coordinator, B, "Lounge")
    _walk_between(coordinator, [a, b], {frozenset((A, B)): 4.0})
    coordinator.options[CONF_MAP_PINS] = {A: [10.0, 10.0], B: [10.0, 18.0], C: [1.0], "zz": "nonsense"}
    assert coordinator.map_pins() == {A: (10.0, 10.0), B: (10.0, 18.0)}
    coordinator._map_draw_plan()
    assert coordinator.map_plan == {A: (10.0, 10.0), B: (10.0, 18.0)}
    assert [proxy["pinned"] for proxy in coordinator.map_snapshot()["proxies"]] == [True, True]


async def test_no_plan_until_something_is_measured(coordinator):
    _proxy(coordinator, A, "Kitchen")
    _proxy(coordinator, B, "Lounge")
    coordinator._map_draw_plan()
    assert coordinator.map_plan == {}
    coordinator._map_locate(100.0)
    assert coordinator.map_fixes == {}


async def test_floors_are_taken_out_of_distances(coordinator):
    a, b = _proxy(coordinator, A, "Kitchen", level=0), _proxy(coordinator, B, "Bedroom", level=1)
    assert coordinator._map_pair_meters(a, b) is None
    now = _walk_between(coordinator, [a, b], {frozenset((A, B)): 5.0})
    assert coordinator._map_pair_meters(a, b) == pytest.approx(math.sqrt(5.0**2 - 2.8**2))

    coordinator._map_draw_plan()
    keys = _device(coordinator, "ec:00:00:00:00:01", "Keys")
    keys.floor_level = 0
    _hear(keys, a, 1.0, now)
    _hear(keys, b, 4.0, now)
    coordinator._map_locate(now)
    fix = coordinator.map_fixes[keys.address]
    assert math.hypot(fix.x - coordinator.map_plan[A][0], fix.y - coordinator.map_plan[A][1]) < 1.5


async def test_each_floor_has_a_map_of_its_own(hass, coordinator, monkeypatch):
    monkeypatch.setattr(coordinator_map, "LOCATE_BUDGET", 60.0)  # every device is located, however slow the machine
    down, up = _floor(hass, "Downstairs", 0), _floor(hass, "Upstairs", 1)
    a, b, c = _proxy(coordinator, A, "Kitchen"), _proxy(coordinator, B, "Lounge"), _proxy(coordinator, C, "Bedroom")
    assert coordinator.map_floors() == []
    _put_on(a, down)
    assert coordinator.map_floors() == [down]
    assert coordinator.map_floors_with_own_map() == []  # one floor: the whole-house map is that floor's map
    _put_on(b, down)
    _put_on(c, up)
    assert coordinator.map_floors_with_own_map() == [down, up]  # lowest first

    coordinator.options[CONF_MAP_PINS] = {A: [0.0, 0.0], B: [5.0, 0.0], C: [2.0, 3.0]}
    coordinator._map_draw_plan()
    keys = _device(coordinator, "ec:00:00:00:00:01", "Keys")
    phone = _device(coordinator, "ec:00:00:00:00:02", "Phone")
    wallet = _device(coordinator, "ec:00:00:00:00:03", "Wallet")  # its room is on no floor
    _put_on(keys, up)
    _put_on(phone, down)
    for device in (keys, phone, wallet):
        for proxy in (a, b, c):
            _hear(device, proxy, 3.0, 1000.0)
    coordinator._map_locate(1000.0)

    whole = coordinator.map_snapshot()
    assert [device["name"] for device in whole["devices"]] == ["Keys", "Phone", "Wallet"]
    assert [device["floor_id"] for device in whole["devices"]] == ["upstairs", "downstairs", None]
    assert all("other_floor" not in proxy for proxy in whole["proxies"])
    assert whole["floor_height"] == 2.8
    assert whole["floors"] == [
        {
            "floor_id": "downstairs",
            "name": "Downstairs",
            "level": 0,
            "background": None,
            "scan_floor": None,
            "rooms": [],
        },
        {"floor_id": "upstairs", "name": "Upstairs", "level": 1, "background": None, "scan_floor": None, "rooms": []},
    ]
    assert coordinator.map_diagnostics()["floors"] == 2

    upstairs = coordinator.map_snapshot("upstairs")
    assert upstairs["floor"] == "Upstairs"
    assert upstairs["floor_id"] == "upstairs"
    assert upstairs["background"] is None
    assert [device["name"] for device in upstairs["devices"]] == ["Keys"]
    # Every proxy is there (the ones downstairs helped to place the keys), marked so they can be drawn faintly.
    assert {proxy["area"]: proxy["other_floor"] for proxy in upstairs["proxies"]} == {
        "Kitchen": True,
        "Lounge": True,
        "Bedroom": False,
    }
    assert [device["name"] for device in coordinator.map_snapshot("downstairs")["devices"]] == ["Phone"]
    assert coordinator.map_snapshot("attic")["floor"] == "attic"  # a floor that has since been deleted


async def test_the_height_between_floors_is_a_setting(hass, setup_bermuda_entry, coordinator):
    entry = setup_bermuda_entry
    assert coordinator.map_floor_height() == 2.8
    for nonsense in ("tall", None, 40, 0.5):
        coordinator.options[CONF_MAP_FLOOR_HEIGHT] = nonsense
        assert coordinator.map_floor_height() == 2.8

    async def call(height):
        return await hass.services.async_call(
            DOMAIN, "set_map_floor_height", {"height": height}, blocking=True, return_response=True
        )

    with pytest.raises(vol.Invalid):
        await call(9)
    assert await call(3.456) == {"floor_height": 3.46}
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.options[CONF_MAP_FLOOR_HEIGHT] == 3.46
    live = entry.runtime_data.coordinator
    assert live.map_floor_height() == 3.46

    a, b = _proxy(live, A, "Kitchen", level=0), _proxy(live, B, "Attic", level=2)
    now = _walk_between(live, [a, b], {frozenset((A, B)): 9.0})
    assert live._map_pair_meters(a, b) == pytest.approx(math.sqrt(9.0**2 - (2 * 3.46) ** 2))
    live._map_draw_plan()
    keys = _device(live, "ec:00:00:00:00:01", "Keys")
    keys.floor_level = 0
    _hear(keys, a, 1.0, now)
    _hear(keys, b, 8.0, now)
    assert sorted(reading.dz for reading in live._map_readings(keys, now)) == [0.0, pytest.approx(6.92)]


async def test_a_position_goes_by_each_proxys_level_of_the_device(coordinator):
    kitchen = _proxy(coordinator, A, "Kitchen")
    keys = _device(coordinator, "aa:00:00:00:00:07", "Keys")
    coordinator.map_plan = {A: (2.0, 3.0)}
    now = 4000.0
    _hear(keys, kitchen, 9.0, now)
    advert = keys.get_scanner(A)
    # No readings to take a level from: the distance the advert was given stands.
    (reading,) = coordinator._map_readings(keys, now)
    assert (reading.x, reading.y, reading.distance) == (2.0, 3.0, 9.0)
    # With readings, the distance is the one their level stands for, not the smoothed one.
    advert.window_stamp, advert.window_rssi = [now - 1, now - 2, now - 3], [-70, -64, -66]
    (reading,) = coordinator._map_readings(keys, now)
    assert reading.distance == pytest.approx(advert.level_distance(now)[0])
    assert reading.distance == pytest.approx(10 ** ((-55.0 + 64.0) / 30), rel=0.05)  # the strong reading, not 9 m
    # ...and it says how sure it is: heard three times just now beats heard once a while ago.
    assert reading.sigma != RATIO_SIGMA
    advert.window_stamp, advert.window_rssi = [now - 9], [-64]
    (stale,) = coordinator._map_readings(keys, now)
    assert stale.distance == pytest.approx(reading.distance)
    assert stale.sigma > 1.5 * reading.sigma
    # A device this proxy only hears every ten seconds has no newer reading to give...
    for ago in range(99, 0, -10):
        coordinator.reception.note(keys.address, A, now - ago, -64.0)
    coordinator.reception._kept = None  # the gaps are worked out only every half minute: have them now
    assert coordinator.reception.usual_gap(keys.address, A, now) == pytest.approx(10.0)
    assert coordinator.reception.usual_gap(keys.address, "nobody", now) == 0.0
    (passing,) = coordinator._map_readings(keys, now)
    assert passing.sigma == stale.sigma  # ...which counts once it is known to be lying where it is.
    coordinator._map_trackers[keys.address] = tracker = PositionTracker()
    tracker.place, tracker.place_since = (2.0, 3.0), now - STAY_SECONDS
    (lying,) = coordinator._map_readings(keys, now)
    assert lying.sigma < stale.sigma / 1.5
    # How long a proxy may go: nothing for a device heard as often as it is placed, or one passing through.
    assert between_hearings(10.0, STAY_SECONDS) == BETWEEN_GAPS * (10.0 - LOCATE_EVERY)
    assert between_hearings(LOCATE_EVERY, STAY_SECONDS) == 0.0
    assert between_hearings(1.0, 3600.0) == 0.0
    assert between_hearings(10.0, STAY_SECONDS - 1) == 0.0


async def test_refresh_runs_the_whole_cycle_and_saves(hass, coordinator):
    a, b = _proxy(coordinator, A, "Kitchen"), _proxy(coordinator, B, "Lounge")
    coordinator.options[CONF_MAP_PINS] = {A: [0.0, 0.0], B: [5.0, 0.0]}
    keys = _device(coordinator, "ec:00:00:00:00:01", "Keys")
    now = monotonic_time_coarse()
    _hear(keys, a, 0.5, now)
    _hear(keys, b, 4.5, now)
    coordinator._map_plan_next = 0.0
    coordinator._refresh_map()
    assert coordinator.map_plan == {A: (0.0, 0.0), B: (5.0, 0.0)}
    assert keys.address in coordinator.map_fixes
    assert coordinator.map_pairs.count(A, B) == 1

    coordinator._map_ready = False  # an uninitialized coordinator stays inert
    coordinator.map_fixes = {}
    coordinator._refresh_map()
    assert coordinator.map_fixes == {}


async def test_pin_unpin_flip_and_reset_actions(hass, setup_bermuda_entry, coordinator):
    entry = setup_bermuda_entry
    a, b = _proxy(coordinator, A, "Kitchen"), _proxy(coordinator, B, "Lounge")
    _device(coordinator, "ec:00:00:00:00:01", "Keys")
    _walk_between(coordinator, [a, b], {frozenset((A, B)): 4.0})

    async def call(name, data, live=coordinator):
        if live is not entry.runtime_data.coordinator:  # the entry reloads after each option change
            live = entry.runtime_data.coordinator
            _proxy(live, A, "Kitchen")
            _proxy(live, B, "Lounge")
            _device(live, "ec:00:00:00:00:01", "Keys")
        response = await hass.services.async_call(DOMAIN, name, data, blocking=True, return_response=True)
        await hass.async_block_till_done()
        return response

    with pytest.raises(ServiceValidationError):
        await call("pin_proxy", {"proxy": "Keys", "x": 1, "y": 2})  # not a proxy
    with pytest.raises(ServiceValidationError):
        await call("pin_proxy", {"proxy": "Nobody", "x": 1, "y": 2})

    assert await call("pin_proxy", {"proxy": "Kitchen", "x": 1.234, "y": 2}) == {
        "pinned": "Kitchen",
        "x": 1.23,
        "y": 2.0,
        "pins": 1,
    }
    assert entry.options[CONF_MAP_PINS] == {A: [1.23, 2.0]}
    # The reload kept the distances collected so far.
    assert entry.runtime_data.coordinator.map_pairs.count(A, B) == 2 * MIN_SAMPLES

    await call("pin_proxy", {"proxy": B, "x": 5, "y": 2})
    assert entry.options[CONF_MAP_PINS] == {A: [1.23, 2.0], B: [5.0, 2.0]}

    assert await call("unpin_proxy", {"proxy": "Lounge"}) == {"removed": 1, "pins": 1}
    # A pin taken off is a proxy that may be anywhere now: what it measured from there went with it.
    assert entry.runtime_data.coordinator.map_pairs.samples == {}
    assert await call("unpin_proxy", {"proxy": "Lounge"}) == {"removed": 0, "pins": 1}
    assert await call("unpin_proxy", {}) == {"removed": 1, "pins": 0}
    assert entry.options[CONF_MAP_PINS] == {}

    assert await call("flip_map", {}) == {"mirror": True}
    assert entry.options[CONF_MAP_MIRROR] is True
    assert await call("flip_map", {"mirror": False}) == {"mirror": False}

    assert await call("reset_map", {"proxy": "Kitchen"}) == {"forgotten": 0}
    assert await call("reset_map", {}) == {"forgotten": 0}


@pytest.fixture
def plans(hass, tmp_path):
    """A folder Home Assistant may read, holding a floor plan twice as wide as it is high."""
    folder = tmp_path.resolve()
    (folder / "plan.png").write_bytes(png(40, 20))
    hass.config.allowlist_external_dirs = {str(folder)}
    return folder


async def test_floor_plan_action_saves_shows_and_removes_it(hass, setup_bermuda_entry, coordinator, plans):
    entry = setup_bermuda_entry

    async def call(data):
        response = await hass.services.async_call(
            DOMAIN, "set_map_background", data, blocking=True, return_response=True
        )
        await hass.async_block_till_done(wait_background_tasks=True)  # the image is read in the background
        return response

    with pytest.raises(ServiceValidationError, match="how wide"):
        await call({"path": str(plans / "plan.png")})
    with pytest.raises(ServiceValidationError, match="cannot be read"):
        await call({"path": str(plans / "missing.png"), "width": 10})
    with pytest.raises(ServiceValidationError, match="not allowed to read"):
        await call({"path": "/etc/hosts", "width": 10})
    assert CONF_MAP_BACKGROUND not in entry.options
    assert await call({}) == {"background": None, "removed": False}

    path = str(plans / "plan.png")
    assert await call({"path": f" {path} ", "width": 12.345, "y": 1}) == {
        "background": {"path": path, "width": 12.35, "x": 0.0, "y": 1.0, "height": 6.175}
    }
    assert entry.options[CONF_MAP_BACKGROUND] == {"path": path, "width": 12.35, "x": 0.0, "y": 1.0}

    live = entry.runtime_data.coordinator  # reloaded with the new setting
    assert live is not coordinator
    assert live.map_background.geometry() == {"x": 0.0, "y": 1.0, "width": 12.35, "height": 6.175}
    assert live.map_snapshot()["background"] == live.map_background.geometry()
    assert live.map_diagnostics()["background"] is True
    # The picture shows it at its next redraw, even before any proxy is placed.
    entity = hass.data["image"].get_entity(MAP_ENTITY)
    entity._drawn_stamp -= REDRAW_EVERY + 1
    entity._handle_coordinator_update()
    svg = (await entity.async_image()).decode()
    assert "<image" in svg
    assert "data:image/png;base64," in svg

    assert await call({}) == {"background": None, "removed": True}
    assert entry.runtime_data.coordinator.map_background is None
    assert await call({}) == {"background": None, "removed": False}


async def test_a_saved_floor_plan_that_went_missing_is_reported_not_fatal(hass, setup_bermuda_entry, plans, caplog):
    entry = setup_bermuda_entry
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_MAP_BACKGROUND: {"path": str(plans / "gone.png"), "width": 10}}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    live = entry.runtime_data.coordinator
    assert live._map_loaded
    assert live.map_background is None
    assert "cannot be read" in live.map_background_problem
    assert "floor plan is not shown" in caplog.text
    assert live.map_diagnostics()["background_problem"] == live.map_background_problem


async def test_a_floor_plan_for_one_floor(hass, setup_bermuda_entry, coordinator, plans, caplog):
    entry = setup_bermuda_entry
    _floor(hass, "Upstairs", 1)
    path = str(plans / "plan.png")

    async def call(data):
        response = await hass.services.async_call(
            DOMAIN, "set_map_background", data, blocking=True, return_response=True
        )
        await hass.async_block_till_done(wait_background_tasks=True)
        return response

    with pytest.raises(ServiceValidationError, match=r"'Cellar' is not a floor .*floors: Upstairs"):
        await call({"path": path, "width": 10, "floor": "Cellar"})
    assert await call({"floor": "upstairs"}) == {"background": None, "removed": False, "floor": "Upstairs"}

    setting = {"path": path, "width": 8.0, "x": 2.0, "y": 0.0}
    assert await call({"path": path, "width": 8, "x": 2, "floor": "Upstairs"}) == {
        "background": {**setting, "height": 4.0},
        "floor": "Upstairs",
    }
    assert entry.options[CONF_MAP_FLOOR_BACKGROUNDS] == {"upstairs": setting}
    assert CONF_MAP_BACKGROUND not in entry.options  # the whole-house map's image is a separate setting

    live = entry.runtime_data.coordinator
    geometry = {"x": 2.0, "y": 0.0, "width": 8.0, "height": 4.0}
    assert live.map_background is None
    assert live.map_floor_backgrounds["upstairs"].geometry() == geometry
    assert live.map_snapshot("upstairs")["background"] == geometry
    assert live.map_snapshot()["background"] is None
    assert live.map_snapshot()["floors"] == [
        {
            "floor_id": "upstairs",
            "name": "Upstairs",
            "level": 1,
            "background": geometry,
            "scan_floor": None,
            "rooms": [],
        }
    ]
    assert live.map_diagnostics()["floor_backgrounds"] == 1
    # A floor with a plan of its own has its own map, even in a home with a single floor.
    # (The image is read in the background: the picture shows it at its next redraw.)
    upstairs = hass.data["image"].get_entity(UP_ENTITY)
    upstairs._drawn_stamp -= REDRAW_EVERY + 1
    upstairs._handle_coordinator_update()
    svg = (await upstairs.async_image()).decode()
    assert "data:image/png;base64," in svg
    assert ">Upstairs<" in svg
    assert "<image" not in (await hass.data["image"].get_entity(MAP_ENTITY).async_image()).decode()

    # The file goes missing: said, not fatal.
    (plans / "plan.png").unlink()
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    live = entry.runtime_data.coordinator
    assert live._map_loaded
    assert live.map_floor_backgrounds == {}
    assert "cannot be read" in live.map_floor_background_problems["upstairs"]
    assert "floor 'upstairs' is not shown on its map" in caplog.text
    assert len(live.map_diagnostics()["floor_background_problems"]) == 1

    assert await call({"floor": "upstairs"}) == {"background": None, "removed": True, "floor": "Upstairs"}
    assert entry.options[CONF_MAP_FLOOR_BACKGROUNDS] == {}
    assert entry.runtime_data.coordinator.map_floor_background_problems == {}


async def test_saved_floor_plans_that_make_no_sense_are_ignored(coordinator):
    coordinator.options[CONF_MAP_FLOOR_BACKGROUNDS] = ["not", "a", "mapping"]
    assert coordinator.map_floor_settings() == {}
    coordinator.options[CONF_MAP_FLOOR_BACKGROUNDS] = {
        "up": {"path": "/local/up.png"},
        "down": {"path": "p", "width": 9},
    }
    assert coordinator.map_floor_settings() == {"down": ("p", 9.0, 0.0, 0.0)}


@pytest.fixture
def home(hass, plans):
    """Home Assistant floors and areas like the made-up house's, and its scan on disk. Returns the scan's path."""
    floors, areas = fr.async_get(hass), ar.async_get(hass)
    main, up = floors.async_create("Main Floor", level=0), floors.async_create("Upstairs", level=1)
    areas.async_create("Kitchen", floor_id=main.floor_id)
    areas.async_create("Lounge", floor_id=main.floor_id)
    areas.async_create("Bedroom", floor_id=up.floor_id)
    (plans / "home.fml").write_text(fml_text())
    return str(plans / "home.fml")


@pytest.fixture
def kept(hass, coordinator, tmp_path, monkeypatch):
    """Where Bermuda keeps an uploaded scan, moved out of the test configuration folder for the test."""
    assert coordinator._map_upload_file() == Path(hass.config.path(".storage", UPLOAD_FILE))
    file = tmp_path / "kept" / UPLOAD_FILE
    monkeypatch.setattr(coordinator_map.BermudaMapMixin, "_map_upload_file", lambda _self: file)
    return file


async def _set_walls(hass, data):
    response = await hass.services.async_call(DOMAIN, "set_map_walls", data, blocking=True, return_response=True)
    await hass.async_block_till_done(wait_background_tasks=True)  # the file is read in the background
    return response


async def test_a_scanned_floor_plan_is_drawn_on_each_floors_map(hass, setup_bermuda_entry, coordinator, plans, home):
    entry = setup_bermuda_entry
    with pytest.raises(ServiceValidationError, match="cannot be read"):
        await _set_walls(hass, {"path": str(plans / "gone.fml")})
    with pytest.raises(ServiceValidationError, match="not allowed to read"):
        await _set_walls(hass, {"path": "/etc/hosts"})
    (plans / "notes.fml").write_text("Scan the hall next")
    with pytest.raises(ServiceValidationError, match="not an FML floor plan"):
        await _set_walls(hass, {"path": str(plans / "notes.fml")})
    assert CONF_MAP_WALLS not in entry.options
    assert await _set_walls(hass, {}) == {"walls": None, "removed": False}

    # Each scanned floor is paired with the floor its rooms are areas of.
    still = {"x": 0.0, "y": 0.0}
    assert await _set_walls(hass, {"path": f" {home} "}) == {
        "walls": {
            "path": home,
            "floors": [
                {
                    "scan_floor": "Ground",
                    "floor": "Main Floor",
                    "floor_id": "main_floor",
                    **still,
                    "rooms": ["Kitchen", "Lounge"],
                    "rooms_as": {},
                    "rooms_not_areas": [],
                },
                {
                    "scan_floor": "First",
                    "floor": "Upstairs",
                    "floor_id": "upstairs",
                    **still,
                    "rooms": ["Bedroom"],
                    "rooms_as": {},
                    "rooms_not_areas": [],
                },
            ],
        }
    }
    assert entry.options[CONF_MAP_WALLS] == {
        "path": home,
        "floors": {"Ground": {"floor": "main_floor", **still}, "First": {"floor": "upstairs", **still}},
        "corner": [-1.0, -2.0],  # where the drawings' (0, 0) is in the file
    }

    live = entry.runtime_data.coordinator
    assert set(live.map_walls) == {"main_floor", "upstairs"}
    assert live.map_snapshot("main_floor")["walls"]["bounds"] == [0.0, 0.0, 10.0, 6.0]
    assert [room["name"] for room in live.map_snapshot("upstairs")["walls"]["rooms"]] == ["Bedroom"]
    assert live.map_snapshot("attic")["walls"] is None
    whole = live.map_snapshot()
    assert "walls" not in whole  # floors lie on top of each other there: their walls would only be a tangle
    assert [(floor["name"], floor["scan_floor"], floor["rooms"]) for floor in whole["floors"]] == [
        ("Main Floor", "Ground", ["Kitchen", "Lounge"]),
        ("Upstairs", "First", ["Bedroom"]),
    ]
    assert live.map_diagnostics()["walls_floors"] == 2
    assert live.map_diagnostics()["walls_problem"] is None

    # A scanned floor has a map of its own before any proxy is known on it, so proxies can be pinned on it.
    # (The file is read after the entities are set up: the floors' maps are added at the next update.)
    live.async_update_listeners()
    await hass.async_block_till_done()
    svg = (await hass.data["image"].get_entity("image.bermuda_global_map_main_floor").async_image()).decode()
    assert 'class="wall"' in svg
    assert 'class="pane"' in svg  # the kitchen window
    assert ">Lounge<" in svg
    assert "pin them where they are on the floor plan" in svg
    assert ">Bedroom<" in (await hass.data["image"].get_entity(UP_ENTITY).async_image()).decode()
    assert 'class="wall"' not in (await hass.data["image"].get_entity(MAP_ENTITY).async_image()).decode()

    assert await _set_walls(hass, {}) == {"walls": None, "removed": True}
    assert entry.runtime_data.coordinator.map_walls == {}
    assert entry.runtime_data.coordinator.map_walls_setting() is None


async def test_devices_on_a_scanned_floor_are_placed_on_its_grid(
    hass, setup_bermuda_entry, coordinator, plans, home, monkeypatch
):
    monkeypatch.setattr(coordinator_map, "LOCATE_BUDGET", 60.0)  # every device is located, however slow the machine
    await _set_walls(hass, {"path": home})
    live = setup_bermuda_entry.runtime_data.coordinator
    main = fr.async_get(hass).async_get_floor("main_floor")
    pins = {A: (1.0, 1.0), B: (9.0, 1.0), C: (8.0, 5.0)}
    proxies = [_proxy(live, A, "Kitchen"), _proxy(live, B, "Lounge"), _proxy(live, C, "Hall")]
    for proxy in proxies:
        _put_on(proxy, main)
    live.options[CONF_MAP_PINS] = {address: list(place) for address, place in pins.items()}
    live._map_draw_plan()

    async def refresh(at: float) -> None:
        live._map_grids_refresh(at)
        live._map_grids_refresh(at)  # asked again at once: nothing more happens
        await hass.async_block_till_done(wait_background_tasks=True)

    # Each scanned floor is cut into squares in the background, once there are proxies to count the walls from.
    now = 5000.0
    live._map_grids_next = 0.0
    await refresh(now)
    assert set(live._map_grids.grids) == {"main_floor", "upstairs"}
    assert live._map_grids.model is None  # nothing has been put down at a known place yet
    squares = live.map_diagnostics()["grid_squares"]
    assert len(squares) == 2
    assert all(count > 100 for count in squares.values())
    assert live.map_diagnostics()["wall_model"] is None

    # A device on such a floor is placed by weighing its squares; one on no floor as before.
    grid = live._map_grids.grids["main_floor"]
    looks = []
    monkeypatch.setattr(grid, "look", lambda *args, **kwargs: looks.append(args) or Grid.look(grid, *args, **kwargs))
    keys, wallet = _device(live, "ec:00:00:00:00:01", "Keys"), _device(live, "ec:00:00:00:00:02", "Wallet")
    for device in (keys, wallet):
        for proxy in proxies:
            _hear(device, proxy, math.hypot(pins[proxy.address][0] - 6.0, pins[proxy.address][1] - 2.0), now)
    live._map_locate(now)
    assert looks == []
    assert math.hypot(live.map_fixes[wallet.address].x - 6.0, live.map_fixes[wallet.address].y - 2.0) < 1.0
    _put_on(keys, main)
    live._map_locate(now + 5)
    assert len(looks) == 1
    assert math.hypot(live.map_fixes[keys.address].x - 6.0, live.map_fixes[keys.address].y - 2.0) < 1.5

    # A phone put down at known places says what the walls between cost, and how loud the phone is.
    phone = _device(live, "aa:00:00:00:00:09", "Phone", tracked=False)
    _put_on(phone, main)
    solid = solid_walls(live.map_walls["main_floor"])
    spots = []
    for number, (x, y) in enumerate([(2, 2), (3, 1), (6, 1), (8, 3), (5, 2), (9, 5), (1, 2.5), (7, 4), (3, 2.5)]):
        heard = {}
        for address, place in pins.items():
            meters = max(math.hypot(x - place[0], y - place[1]), 0.3)
            heard[address] = (-50.0 - 22.0 * math.log10(meters) - 6.0 * walls_between(solid, place, (x, y)), 20)
        spots.append(
            {"id": str(number), "device": phone.address, "x": x, "y": y, "floor_id": "main_floor", "levels": True}
            | {"heard": heard}
        )
    live.map_spots = spots
    shape = live._map_grids.shapes["main_floor"]
    await refresh(now + GRID_EVERY + 1)
    assert live._map_grids.model is None  # nothing changed on the plan: the model is looked at again only now and then
    await refresh(now + MODEL_EVERY + 1)
    model = live._map_grids.model
    assert model.rate == pytest.approx(2.2, abs=0.1)
    assert 4.0 < model.wall_db < 6.5
    assert live._map_grids.shapes["main_floor"] is shape  # the squares stand: only the model is new
    assert live.map_diagnostics()["wall_model"] == {
        "rate": model.rate,
        "wall_db": model.wall_db,
        "floor_db": model.floor_db,
        "rms": model.rms,
        "scatter_db": round(steady_db(model.unseen_rms), 1),
        "proxies": 3,
        "devices": 1,
    }
    louder = live._map_louder(phone)
    assert louder == pytest.approx(model.ref_powers[phone.address] - live._known_ref_power(phone.address))
    assert louder > 2.0  # it was heard at -50 dBm from a meter, louder than devices are taken to be
    assert live._map_louder(keys) == 0.0  # never put down anywhere: as loud as the settings say
    # How far off a level stays is what this home's known places measured, on a floor that has a grid.
    assert live._map_steady(phone) == steady_db(model.unseen_rms) < STEADY_DB
    phone.floor_id = None
    assert live._map_steady(phone) == STEADY_DB
    phone.floor_id = "main_floor"
    _hear(phone, proxies[0], 3.0, now)
    (reading,) = live._map_readings(phone, now)
    assert reading.distance == pytest.approx(3.0 * 10 ** (louder / (10 * phone.get_scanner(A).conf_attenuation)))
    assert reading.proxy == A

    # Other settings: the model is worked out again at once, on the same squares. A pin moved: new squares.
    live.options[CONF_ATTENUATION] = 2.5
    at = now + MODEL_EVERY + GRID_EVERY + 2
    await refresh(at)
    assert live._map_grids.model is not model
    assert live._map_grids.shapes["main_floor"] is shape
    live.options[CONF_MAP_PINS][A] = [1.5, 1.0]
    live._map_draw_plan()
    await refresh(at + GRID_EVERY + 1)
    assert live._map_grids.shapes["main_floor"] is not shape
    # A known place put down outside the scan (a workshop across the yard): new squares, which reach it.
    shape = live._map_grids.shapes["main_floor"]
    live.map_spots = [*spots, {**spots[0], "id": "out", "x": 4.0, "y": -9.0}]
    await refresh(at + 2 * GRID_EVERY + 2)
    assert live._map_grids.shapes["main_floor"] is not shape
    assert live._map_grids.shapes["main_floor"].y0 < -9.0 < shape.y0
    # No scan any more: no grids.
    live.map_walls = {}
    await refresh(at + 3 * GRID_EVERY + 3)
    assert live._map_grids.grids == {}
    assert live._map_louder(phone) == 0.0
    assert live._map_steady(phone) == STEADY_DB


async def test_a_fixed_device_is_placed_on_the_floor_it_was_put_on(
    hass, setup_bermuda_entry, coordinator, plans, home, monkeypatch
):
    monkeypatch.setattr(coordinator_map, "LOCATE_BUDGET", 60.0)
    await _set_walls(hass, {"path": home})
    live = setup_bermuda_entry.runtime_data.coordinator
    main, up = (fr.async_get(hass).async_get_floor(floor) for floor in ("main_floor", "upstairs"))
    pins = {A: (1.0, 1.0), B: (9.0, 1.0), C: (8.0, 5.0), D: (3.0, 4.0)}
    kitchen, lounge = _proxy(live, A, "Kitchen"), _proxy(live, B, "Lounge")
    bedroom, landing = _proxy(live, C, "Bedroom"), _proxy(live, D, "Landing")
    for proxy, floor in ((kitchen, main), (lounge, main), (bedroom, up), (landing, up)):
        _put_on(proxy, floor)
    live.options[CONF_MAP_PINS] = {address: list(place) for address, place in pins.items()}
    live._map_draw_plan()
    now = 5000.0
    live._map_grids_next = 0.0
    live._map_grids_refresh(now)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert set(live._map_grids.grids) == {"main_floor", "upstairs"}
    looks = []
    for floor_id, grid in live._map_grids.grids.items():
        monkeypatch.setattr(
            grid,
            "look",
            lambda *args, floor_id=floor_id, grid=grid, **kwargs: (
                looks.append(floor_id) or Grid.look(grid, *args, **kwargs)
            ),
        )
    # Every proxy listens, and would have heard the lamp by now.
    monkeypatch.setattr(live.reception, "last_report", lambda _proxy: now)
    monkeypatch.setattr(live.reception, "chance_heard", lambda *_args: 0.9)

    # A lamp upstairs that the Kitchen below hears best: its room, and so its floor, is the Kitchen's.
    lamp = _device(live, "ec:00:00:00:00:05", "Lamp")
    _put_on(lamp, main)
    _hear(lamp, kitchen, 2.5, now)
    _hear(lamp, bedroom, 4.0, now)

    def weighed() -> tuple[list[tuple[str, bool]], list[str], list[str]]:
        looks.clear()
        live._map_located = {}
        live._map_locate(now)
        return (
            [(reading.proxy, reading.other_floor) for reading in live._map_readings(lamp, now)],
            [silent.proxy for silent in live._map_silent(lamp, now)],
            list(looks),
        )

    assert live._map_device_floor(lamp) == ("main_floor", 0)
    assert weighed() == ([(A, False), (C, True)], [B], ["main_floor"])
    # Put on the plan upstairs, it is upstairs: on that floor's squares, with the proxies there on its own floor.
    live.options[CONF_MAP_PLACED] = {lamp.address: [3.0, 2.0, "upstairs"]}
    assert live._map_device_floor(lamp) == ("upstairs", 1)
    assert weighed() == ([(A, True), (C, False)], [D], ["upstairs"])
    rise = live.map_floor_height()
    assert [reading.dz for reading in live._map_readings(lamp, now)] == [rise, 0.0]
    # What the home's known places say holds for it too, though its room is on no floor at all.
    live._map_grids.model = SimpleNamespace(unseen_rms=2.0, ref_powers={lamp.address: -50.0})
    lamp.floor_id = lamp.floor_level = None
    assert live._map_steady(lamp) == steady_db(2.0)
    assert live._map_louder(lamp) == -50.0 - live._known_ref_power(lamp.address)
    assert weighed()[2] == ["upstairs"]
    # Put down without a floor, or on one that is gone since: the floor of its room, as for any device.
    _put_on(lamp, main)
    lamp.floor_level = 0
    for placed in ([3.0, 2.0], [3.0, 2.0, "attic"]):
        live.options[CONF_MAP_PLACED] = {lamp.address: placed}
        assert live._map_device_floor(lamp) == ("main_floor", 0)
    lamp.floor_id = lamp.floor_level = None
    assert live._map_steady(lamp) == STEADY_DB
    assert live._map_louder(lamp) == 0.0
    assert weighed()[2] == []


async def test_scanned_floors_can_be_paired_and_moved_by_hand(hass, setup_bermuda_entry, coordinator, plans, home):
    entry = setup_bermuda_entry
    fr.async_get(hass).async_create("Attic", level=2)

    def placed(response):
        return [(floor["scan_floor"], floor["floor"], floor["x"], floor["y"]) for floor in response["walls"]["floors"]]

    with pytest.raises(ServiceValidationError, match=r"no floor called 'Cellar' \(its floors: Ground, First\)"):
        await _set_walls(hass, {"path": home, "floors": {"Cellar": "Upstairs"}})
    with pytest.raises(ServiceValidationError, match="'Basement' is not a floor"):
        await _set_walls(hass, {"path": home, "floors": {"ground": "Basement"}})
    with pytest.raises(ServiceValidationError, match="no floor called 'Second'"):
        await _set_walls(hass, {"path": home, "offsets": {"Second": [1, 1]}})
    with pytest.raises(vol.Invalid):
        await _set_walls(hass, {"path": home, "offsets": {"First": [1]}})

    response = await _set_walls(
        hass, {"path": home, "floors": {"first": "Attic", "GROUND": None}, "offsets": {"First": [1.234, -2]}}
    )
    assert placed(response) == [("Ground", None, 0.0, 0.0), ("First", "Attic", 1.23, -2.0)]
    live = entry.runtime_data.coordinator
    assert set(live.map_walls) == {"attic"}
    assert live.map_walls["attic"].bounds() == (1.23, -2.0, 5.23, 1.0)
    assert [floor.name for floor in live.map_walls_scan] == ["Ground", "First"]

    # The same file again (more rooms scanned, say): what was settled stays; a floor left out is paired again.
    assert placed(await _set_walls(hass, {"path": home})) == [
        ("Ground", "Main Floor", 0.0, 0.0),
        ("First", "Attic", 1.23, -2.0),
    ]
    # Another file starts from nothing.
    (plans / "again.fml").write_text(fml_text())
    assert placed(await _set_walls(hass, {"path": str(plans / "again.fml")})) == [
        ("Ground", "Main Floor", 0.0, 0.0),
        ("First", "Upstairs", 0.0, 0.0),
    ]


async def test_a_floor_moved_from_an_action_takes_along_what_was_put_down_on_it(
    hass, setup_bermuda_entry, coordinator, plans, home
):
    """Moving a scanned floor by an action or the settings screen is a drag on the page by another road."""
    entry = setup_bermuda_entry
    await _set_walls(hass, {"path": home})

    def proxies(live):
        down, up, patio = _proxy(live, A, "Kitchen", 0), _proxy(live, B, "Bedroom", 1), _proxy(live, C, "Patio")
        down.floor_id, up.floor_id = "main_floor", "upstairs"
        return live

    live = proxies(entry.runtime_data.coordinator)
    live.map_place(pins={A: [1.0, 1.0], B: [2.0, 2.0], C: [-3.0, 1.0]})
    live.map_spots = [
        {
            "id": "s1",
            "device": "x",
            "name": "Phone",
            "x": 3.0,
            "y": 1.0,
            "floor_id": "main_floor",
            "heard": {A: [-60, 9]},
        },
        {
            "id": "s2",
            "device": "x",
            "name": "Phone",
            "x": 3.0,
            "y": 1.0,
            "floor_id": "upstairs",
            "heard": {B: [-60, 9]},
        },
        {"id": "s3", "device": "x", "name": "Phone", "x": -3.0, "y": 2.0, "floor_id": None, "heard": {C: [-60, 9]}},
    ]

    # The lowest floor moves: its proxy, its spot, and what is on no floor (the patio was pinned against it).
    assert live.map_floors_given({"Ground": ("main_floor", 1.0, -0.5), "First": ("upstairs", 0.0, 0.0)}) == {
        CONF_MAP_PINS: {A: [2.0, 0.5], B: [2.0, 2.0], C: [-2.0, 0.5]}
    }
    assert [(spot["x"], spot["y"]) for spot in live.map_spots] == [(4.0, 0.5), (3.0, 1.0), (-2.0, 1.5)]
    # Upstairs moves: only what is upstairs. A floor that is where it was moves nothing.
    assert live.map_floors_given({"Ground": ("main_floor", 0.0, 0.0), "First": ("upstairs", 4.0, 4.0)}) == {
        CONF_MAP_PINS: {A: [1.0, 1.0], B: [6.0, 6.0], C: [-3.0, 1.0]}
    }
    assert live.map_floors_given({"Ground": ("main_floor", 0.0, 0.0), "First": (None, 9.0, 9.0)}) == {}

    # The action itself saves the pins with the floor, and a proxy that is unplugged just now is not left behind.
    live.map_spots = []
    live._scanners.clear()  # nothing reports: the proxies are known all the same
    await _set_walls(hass, {"path": home, "offsets": {"Ground": [1, 0]}})
    assert entry.options[CONF_MAP_PINS] == {A: [2.0, 1.0], B: [2.0, 2.0], C: [-2.0, 1.0]}


async def test_a_pin_moved_by_an_action_forgets_what_the_proxy_heard_from_there(hass, setup_bermuda_entry, coordinator):
    entry = setup_bermuda_entry
    a, b = _proxy(coordinator, A, "Kitchen"), _proxy(coordinator, B, "Lounge")
    _walk_between(coordinator, [a, b], {frozenset((A, B)): 4.0})
    coordinator.map_place(pins={A: [1.0, 1.0], B: [5.0, 1.0]})
    spot = {"id": "s1", "device": "x", "name": "Phone", "x": 3.0, "y": 1.0, "floor_id": None}
    coordinator.map_spots = [{**spot, "heard": {A: [-60, 9], B: [-62, 9]}}]

    coordinator.map_pins_given({A: [1.3, 1.0], B: [5.0, 1.0]})  # put right by a hand's width: nothing is forgotten
    assert coordinator.map_spots[0]["heard"] == {A: [-60, 9], B: [-62, 9]}
    assert coordinator.map_pairs.count(A, B)

    await hass.services.async_call(DOMAIN, "pin_proxy", {"proxy": "Kitchen", "x": 4, "y": 6}, blocking=True)
    assert coordinator.map_spots[0]["heard"] == {B: [-62, 9]}
    assert not coordinator.map_pairs.count(A, B)
    await hass.async_block_till_done()
    assert entry.options[CONF_MAP_PINS][A] == [4.0, 6.0]


async def test_a_scan_that_grew_is_still_drawn_where_it_was(hass, setup_bermuda_entry, coordinator, plans, home):
    entry = setup_bermuda_entry
    await _set_walls(hass, {"path": home})
    live = entry.runtime_data.coordinator
    kitchen = live.map_walls["main_floor"].rooms[0].outline
    assert kitchen[0] == (0.0, 0.0)

    # A porch is scanned, up and to the left of everything there was: the file's top-left corner is another now.
    house = fml_house()
    house["floors"][0]["designs"][1]["areas"].append(
        {"name": "Porch", "poly": _corners((-300, -400), (-100, -400), (-100, -200), (-300, -200))}
    )
    Path(home).write_text(json.dumps(house))
    assert parse_fml(json.dumps(house))[0].rooms[0].outline[0] == (2.0, 2.0)  # where the kitchen would be drawn

    # Bermuda starting again (nobody imported anything): every wall is where it was, the porch left of and above zero.
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    live = entry.runtime_data.coordinator
    assert live.map_walls["main_floor"].rooms[0].outline == kitchen
    assert live.map_walls["main_floor"].bounds() == (-2.0, -2.0, 10.0, 6.0)
    assert live.map_walls["upstairs"].rooms[0].outline[0] == (0.0, 0.0)  # every floor alike

    # The same file imported again: the same, and moved floors are moved from there.
    await _set_walls(hass, {"path": home, "offsets": {"Ground": [1, 0]}})
    assert entry.options[CONF_MAP_WALLS]["corner"] == [-1.0, -2.0]
    live = entry.runtime_data.coordinator
    assert live.map_walls["main_floor"].rooms[0].outline[0] == (1.0, 0.0)
    assert [room.name for room in live.map_walls["main_floor"].rooms] == ["Kitchen", "Lounge", "Porch"]
    live.map_place(offsets={"main_floor": [0.0, 0.0]})  # dragged back on the page
    assert live.map_walls["main_floor"].rooms[0].outline == kitchen
    assert entry.options[CONF_MAP_WALLS]["corner"] == [-1.0, -2.0]

    # Another file is drawn from its own corner. A saved corner that makes no sense is passed over.
    (plans / "again.fml").write_text(json.dumps(house))
    await _set_walls(hass, {"path": str(plans / "again.fml")})
    assert entry.options[CONF_MAP_WALLS]["corner"] == [-3.0, -4.0]
    assert entry.runtime_data.coordinator.map_walls["main_floor"].rooms[0].outline[0] == (2.0, 2.0)
    for nonsense in ("far", [1], ["a", "b"], [float("inf"), 0]):
        entry.runtime_data.coordinator.options[CONF_MAP_WALLS] = {"path": home, "corner": nonsense}
        assert entry.runtime_data.coordinator.map_walls_corner() is None


async def test_a_scanned_room_can_be_said_to_be_an_area_of_another_name(
    hass, setup_bermuda_entry, coordinator, plans, home
):
    entry = setup_bermuda_entry
    areas = ar.async_get(hass)
    areas.async_delete(areas.async_get_area_by_name("Lounge").id)  # the scan's "Lounge" is no area of the home's now
    den = areas.async_create("Sitting-Room", floor_id="main_floor")

    def rooms(response):
        return [(f["scan_floor"], f["rooms"], f["rooms_as"], f["rooms_not_areas"]) for f in response["walls"]["floors"]]

    assert rooms(await _set_walls(hass, {"path": home})) == [
        ("Ground", ["Kitchen"], {}, ["Lounge"]),
        ("First", ["Bedroom"], {}, []),
    ]
    live = entry.runtime_data.coordinator
    assert live.map_room_area("main_floor", "Lounge") is None
    assert [room["area"] for room in live.map_page()["floors"][0]["walls"]["rooms"]] == ["Kitchen", None]

    with pytest.raises(ServiceValidationError, match="no floor called 'Cellar'"):
        await _set_walls(hass, {"path": home, "rooms": {"Cellar": {"Lounge": "Sitting-Room"}}})
    with pytest.raises(
        ServiceValidationError, match=r"'Ground' has no room called 'Pantry' \(its rooms: Kitchen, Lounge\)"
    ):
        await _set_walls(hass, {"path": home, "rooms": {"Ground": {"Pantry": "Sitting-Room"}}})
    with pytest.raises(ServiceValidationError, match=r"'Snug' is not an area in Home Assistant \(areas: Bedroom, "):
        await _set_walls(hass, {"path": home, "rooms": {"Ground": {"Lounge": "Snug"}}})
    assert "rooms" not in entry.options[CONF_MAP_WALLS]

    # Names are taken as loosely as everywhere else; the area is kept by its id, so renaming it changes nothing.
    said = await _set_walls(hass, {"path": home, "rooms": {"ground": {"lounge": "sitting room"}}})
    assert rooms(said) == [("Ground", ["Kitchen"], {"Lounge": "Sitting-Room"}, []), ("First", ["Bedroom"], {}, [])]
    assert entry.options[CONF_MAP_WALLS]["rooms"] == {"Ground": {"Lounge": den.id}}
    live = entry.runtime_data.coordinator
    assert live.map_room_area("main_floor", "Lounge").id == den.id
    assert live.map_room_area("main_floor", "Kitchen").name == "Kitchen"
    assert live.map_room_area("attic", "Lounge") is None  # nothing is drawn there, and no area is called that
    drawn = live.map_page()["floors"][0]["walls"]["rooms"]
    assert [(room["name"], room["area"]) for room in drawn] == [("Kitchen", "Kitchen"), ("Lounge", "Sitting-Room")]
    assert [room["area"] for room in live.map_page()["floors"][1]["walls"]["rooms"]] == ["Bedroom"]

    # Moving the floor on the page, or importing the same file again, keeps what was said.
    live.map_place(offsets={"main_floor": [1.0, 0.0]})
    assert entry.options[CONF_MAP_WALLS]["rooms"] == {"Ground": {"Lounge": den.id}}
    assert rooms(await _set_walls(hass, {"path": home}))[0] == ("Ground", ["Kitchen"], {"Lounge": "Sitting-Room"}, [])
    assert entry.options[CONF_MAP_WALLS]["floors"]["Ground"]["x"] == 1.0

    # An area deleted since counts for nothing: the room goes by its own name again.
    areas.async_delete(den.id)
    live = entry.runtime_data.coordinator
    assert live.map_room_area("main_floor", "Lounge") is None
    assert rooms(await _set_walls(hass, {"path": home}))[0] == ("Ground", ["Kitchen"], {}, ["Lounge"])
    assert "rooms" not in entry.options[CONF_MAP_WALLS]
    snug = areas.async_create("Lounge")
    assert entry.runtime_data.coordinator.map_room_area("main_floor", "Lounge").id == snug.id

    # Said of two rooms, then taken back for one; nothing: by its name again.
    await _set_walls(hass, {"path": home, "rooms": {"Ground": {"Lounge": "Bedroom"}, "First": {"Bedroom": "kitchen"}}})
    assert entry.options[CONF_MAP_WALLS]["rooms"] == {"Ground": {"Lounge": "bedroom"}, "First": {"Bedroom": "kitchen"}}
    back = await _set_walls(hass, {"path": home, "rooms": {"Ground": {"Lounge": None, "Kitchen": None}}})
    assert rooms(back) == [("Ground", ["Kitchen", "Lounge"], {}, []), ("First", [], {"Bedroom": "Kitchen"}, [])]
    assert entry.options[CONF_MAP_WALLS]["rooms"] == {"First": {"Bedroom": "kitchen"}}

    # Another file starts from nothing.
    (plans / "again.fml").write_text(fml_text())
    assert rooms(await _set_walls(hass, {"path": str(plans / "again.fml")}))[1] == ("First", ["Bedroom"], {}, [])
    assert "rooms" not in entry.options[CONF_MAP_WALLS]


async def test_a_saved_scan_copes_with_what_changed_since(hass, setup_bermuda_entry, plans, home, caplog):
    entry = setup_bermuda_entry

    async def saved(setting):
        hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_MAP_WALLS: setting})
        await hass.async_block_till_done(wait_background_tasks=True)
        return entry.runtime_data.coordinator

    # Two scanned floors said to be one floor: the first keeps it. Settings that make no sense are passed over.
    live = await saved(
        {
            "path": home,
            "floors": {"Ground": {"floor": "upstairs"}, "First": {"floor": "upstairs", "x": "far"}, "Odd": "nonsense"},
        }
    )
    assert {floor_id: floor.name for floor_id, floor in live.map_walls.items()} == {"upstairs": "Ground"}
    # A floor that has since been deleted from Home Assistant: that scanned floor is left out, the other paired.
    live = await saved({"path": home, "floors": {"Ground": {"floor": "cellar", "x": 3}}})
    assert {floor_id: floor.name for floor_id, floor in live.map_walls.items()} == {"upstairs": "First"}
    live = await saved({"path": home, "floors": ["Ground"]})
    assert set(live.map_walls) == {"main_floor", "upstairs"}
    assert live.map_walls_rooms() == {}
    live = await saved({"path": home, "rooms": "nonsense"})
    assert live.map_walls_rooms() == {}
    # A room the scan no longer has, or said to be nothing, is passed over.
    live = await saved({"path": home, "rooms": {"Ground": ["Lounge"], "First": {"Bedroom": None, "Study": "kitchen"}}})
    assert live.map_walls_rooms() == {"First": {"Study": "kitchen"}}
    assert [room["area"] for room in live.map_page()["floors"][1]["walls"]["rooms"]] == ["Bedroom"]
    live = await saved("home.fml")
    assert live.map_walls_setting() is None
    assert live.map_walls == {}

    # The file went missing: said, not fatal.
    live = await saved({"path": str(plans / "gone.fml")})
    assert live._map_loaded
    assert live.map_walls == {}
    assert "cannot be read" in live.map_walls_problem
    assert "scanned floor plan is not shown" in caplog.text
    assert live.map_diagnostics()["walls_problem"] == live.map_walls_problem


async def test_a_scanned_floor_plan_sent_as_its_content(hass, setup_bermuda_entry, coordinator, plans, home, kept):
    entry = setup_bermuda_entry
    with pytest.raises(ServiceValidationError, match="path or its content, not both"):
        await _set_walls(hass, {"path": home, "content": fml_text()})
    with pytest.raises(ServiceValidationError, match="not an FML floor plan"):
        await _set_walls(hass, {"content": "Scan the hall next"})
    with pytest.raises(ServiceValidationError, match="'big.fml' is 5.0 MB"):
        await _set_walls(hass, {"content": " " * (MAX_BYTES + 1), "name": "big.fml"})
    assert not kept.exists()
    assert CONF_MAP_WALLS not in entry.options

    # Bermuda keeps its own copy, and says so in the path. A folder in the name is not taken along.
    response = await _set_walls(
        hass, {"content": fml_text(), "name": " /Users/me/Home scan.fml ", "floors": {"First": None}}
    )
    assert response["walls"]["path"] == "uploaded:Home scan.fml"
    assert [floor["floor"] for floor in response["walls"]["floors"]] == ["Main Floor", None]
    assert kept.read_text() == fml_text()
    live = entry.runtime_data.coordinator
    assert set(live.map_walls) == {"main_floor"}
    assert live.map_walls_problem is None

    # Sent again under the same name (more rooms scanned), what was settled is kept; a name is not needed.
    await _set_walls(hass, {"content": fml_text(), "name": "Home scan.fml", "offsets": {"Ground": [1, 2]}})
    assert entry.options[CONF_MAP_WALLS]["floors"]["Ground"] == {"floor": "main_floor", "x": 1.0, "y": 2.0}
    assert (await _set_walls(hass, {"content": fml_text()}))["walls"]["path"] == "uploaded:floor-plan.fml"

    # The copy went missing: said plainly, and the maps go on without walls.
    kept.unlink()
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    live = entry.runtime_data.coordinator
    assert live.map_walls == {}
    assert live.map_walls_problem == "The uploaded floor plan 'floor-plan.fml' is no longer stored. Upload it again."

    # A file named by its path instead, or no scanned plan at all: the copy is not left behind.
    await _set_walls(hass, {"content": fml_text()})
    assert kept.exists()
    await _set_walls(hass, {"path": home})
    assert not kept.exists()
    await _set_walls(hass, {"content": fml_text()})
    assert await _set_walls(hass, {}) == {"walls": None, "removed": True}
    assert not kept.exists()


async def test_floor_plan_paths(hass, coordinator, plans, monkeypatch):
    monkeypatch.setattr(hass.config, "config_dir", str(plans))
    (plans / "www").mkdir()
    (plans / "www" / "home.png").write_bytes(png(30, 30))
    # /local/ is the www folder, as in a browser; a bare path is taken from the configuration folder.
    assert coordinator._map_read_background("/local/home.png", 9.0, 0.0, 0.0).height == 9.0
    assert coordinator._map_read_background("www/home.png", 9.0, 0.0, 0.0).height == 9.0
    assert coordinator._map_read_background(str(plans / "plan.png"), 9.0, 0.0, 0.0).height == 4.5
    hass.config.allowlist_external_dirs = set()
    with pytest.raises(BackgroundError, match="www"):
        coordinator._map_read_background("/local/home.png", 9.0, 0.0, 0.0)


async def test_the_map_picture_entity(hass, coordinator):
    state = hass.states.get(MAP_ENTITY)
    assert state is not None
    assert state.attributes["proxies"] == []
    entity = hass.data["image"].get_entity(MAP_ENTITY)
    assert entity.content_type == "image/svg+xml"
    assert b"No plan yet" in await entity.async_image()

    a, b = _proxy(coordinator, A, "Kitchen"), _proxy(coordinator, B, "Lounge")
    coordinator.options[CONF_MAP_PINS] = {A: [0.0, 0.0], B: [5.0, 0.0]}
    keys = _device(coordinator, "ec:00:00:00:00:01", "Keys")
    now = monotonic_time_coarse()
    _hear(keys, a, 1.0, now)
    _hear(keys, b, 4.0, now)
    coordinator._map_plan_next = 0.0
    coordinator._refresh_map()

    drawn = entity.image_last_updated
    entity._drawn_stamp = monotonic_time_coarse()  # just drawn: too soon to draw again
    entity._handle_coordinator_update()
    assert entity.image_last_updated == drawn

    entity._drawn_stamp -= REDRAW_EVERY + 1
    entity._handle_coordinator_update()
    assert entity.image_last_updated != drawn
    svg = (await entity.async_image()).decode()
    assert "Keys" in svg
    assert "Kitchen" in svg
    attributes = hass.states.get(MAP_ENTITY).attributes
    assert [proxy["name"] for proxy in attributes["proxies"]] == ["Kitchen", "Lounge"]
    assert attributes["devices"][0]["name"] == "Keys"

    drawn = entity.image_last_updated
    entity._drawn_stamp -= REDRAW_EVERY + 1
    entity._handle_coordinator_update()  # nothing moved: nothing redrawn, nothing written
    assert entity.image_last_updated == drawn


async def test_floor_maps_appear_with_their_proxies_and_go_with_their_floor(hass, setup_bermuda_entry, coordinator):
    entry = setup_bermuda_entry
    down, up = _floor(hass, "Downstairs", 0), _floor(hass, "Upstairs", 1)
    a, b = _proxy(coordinator, A, "Kitchen"), _proxy(coordinator, B, "Bedroom")
    _put_on(a, down)
    coordinator.async_update_listeners()
    await hass.async_block_till_done()
    assert hass.states.get(DOWN_ENTITY) is None  # a single floor: the whole-house map is enough

    _put_on(b, up)
    coordinator.options[CONF_MAP_PINS] = {A: [0.0, 0.0], B: [5.0, 0.0]}
    keys = _device(coordinator, "ec:00:00:00:00:01", "Keys")
    _put_on(keys, up)
    now = monotonic_time_coarse()
    _hear(keys, a, 4.0, now)
    _hear(keys, b, 1.0, now)
    coordinator._map_plan_next = 0.0
    coordinator._refresh_map()
    hass.data["image"].get_entity(MAP_ENTITY)._drawn_stamp -= REDRAW_EVERY + 1
    coordinator.async_update_listeners()
    await hass.async_block_till_done()

    upstairs, downstairs = hass.data["image"].get_entity(UP_ENTITY), hass.data["image"].get_entity(DOWN_ENTITY)
    assert upstairs.unique_id == "BERMUDA_GLOBAL_MAP_FLOOR_upstairs"
    assert hass.states.get(UP_ENTITY).name == "Bermuda Global Map: Upstairs"
    svg = (await upstairs.async_image()).decode()
    assert ">Upstairs<" in svg
    assert "Keys" in svg
    assert "Kitchen (Downstairs)" in svg  # the proxy below, faintly
    svg = (await downstairs.async_image()).decode()
    assert "Keys" not in svg
    assert "Bedroom (Upstairs)" in svg
    attributes = hass.states.get(UP_ENTITY).attributes
    assert attributes["floor"] == "Upstairs"
    assert [device["name"] for device in attributes["devices"]] == ["Keys"]
    assert {proxy["name"]: proxy["other_floor"] for proxy in attributes["proxies"]} == {
        "Kitchen": True,
        "Bedroom": False,
    }
    assert hass.states.get(DOWN_ENTITY).attributes["devices"] == []
    assert "other_floor" not in hass.states.get(MAP_ENTITY).attributes["proxies"][0]

    # The keys are carried downstairs: they change maps at the next redraw.
    _put_on(keys, down)
    for entity in (upstairs, downstairs):
        entity._drawn_stamp -= REDRAW_EVERY + 1
    coordinator.async_update_listeners()
    await hass.async_block_till_done()
    assert hass.states.get(UP_ENTITY).attributes["devices"] == []
    assert [device["name"] for device in hass.states.get(DOWN_ENTITY).attributes["devices"]] == ["Keys"]
    assert len(hass.states.async_entity_ids("image")) == 3  # looked at again every update, added once

    # A floor deleted from Home Assistant takes its map with it.
    fr.async_get(hass).async_delete(up.floor_id)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    registry = er.async_get(hass)
    assert registry.async_get(UP_ENTITY) is None
    assert registry.async_get(DOWN_ENTITY) is not None
    assert registry.async_get(MAP_ENTITY) is not None


def test_what_counts_as_moved():
    device = {"address": "d", "name": "Keys", "area": "Kitchen", "x": 1.0, "y": 1.0, "error": 1.0}
    before = {"proxies": [1], "pairs": [], "devices": [device]}
    assert not _moved(before, {"proxies": [1], "pairs": [], "devices": [dict(device, x=1.2)]})
    assert _moved(before, {"proxies": [1], "pairs": [], "devices": [dict(device, x=1.6)]})
    assert _moved(before, {"proxies": [1], "pairs": [], "devices": [dict(device, error=1.6)]})
    assert _moved(before, {"proxies": [1], "pairs": [], "devices": [dict(device, area="Lounge")]})
    assert _moved(before, {"proxies": [1], "pairs": [], "devices": [dict(device, name="Spare keys")]})
    assert _moved(before, {"proxies": [1], "pairs": [], "devices": []})
    assert _moved(before, {"proxies": [2], "pairs": [], "devices": [device]})
    assert _moved(before | {"floor": "Upstairs"}, {"proxies": [1], "pairs": [], "devices": [device], "floor": "Top"})
    assert _moved(before, {"proxies": [1], "pairs": [], "devices": [device], "walls": {"rooms": []}})
