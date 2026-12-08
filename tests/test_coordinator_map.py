"""Tests for the map wired into the coordinator: collecting distances, the plan, positions, actions, picture."""

from __future__ import annotations

import math
from unittest.mock import MagicMock

import pytest
from bluetooth_data_tools import monotonic_time_coarse
from homeassistant.exceptions import ServiceValidationError

from custom_components.bermuda.bermuda_device import BermudaDevice
from custom_components.bermuda.const import CONF_MAP_BACKGROUND, CONF_MAP_MIRROR, CONF_MAP_PINS, DOMAIN
from custom_components.bermuda import coordinator_map
from custom_components.bermuda.coordinator_map import (
    BESIDE_METRES,
    FRESH_SECONDS,
    LOCATE_EVERY,
    SAMPLE_EVERY,
    SAMPLE_SLOWEST,
)
from custom_components.bermuda.image import REDRAW_EVERY, _moved
from custom_components.bermuda.map_background import BackgroundError
from custom_components.bermuda.map_layout import MIN_SAMPLES
from tests.test_map_background import png

A, B, C = "11:11:11:11:11:11", "22:22:22:22:22:22", "33:33:33:33:33:33"
MAP_ENTITY = "image.bermuda_global_map"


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


def _hear(device: BermudaDevice, proxy: BermudaDevice, metres: float, stamp: float) -> None:
    """Make ``proxy`` measure ``device`` at ``metres``, heard at ``stamp``."""
    advert = device.get_scanner(proxy.address)
    if advert is None:
        device.process_advertisement(proxy, _ad())
        advert = device.get_scanner(proxy.address)
    advert.rssi_distance = metres
    advert.stamp = stamp


@pytest.fixture
async def coordinator(hass, setup_bermuda_entry):
    coordinator = setup_bermuda_entry.runtime_data.coordinator
    await hass.async_block_till_done()
    assert coordinator._map_loaded
    return coordinator


def _walk_between(coordinator, proxies, metres, start=1000.0):
    """A phone set down beside each proxy in turn, long enough for every pair to be believed."""
    phone = _device(coordinator, "aa:00:00:00:00:01", "Phone", tracked=False)
    now = start
    for beside in proxies:
        for _ in range(MIN_SAMPLES):
            now += 3 * SAMPLE_SLOWEST  # long enough apart that each visit counts as new
            for other in proxies:
                _hear(phone, other, 0.4 if other is beside else metres[frozenset((beside.address, other.address))], now)
            assert coordinator._map_collect(now)
    return now


async def test_distances_come_from_devices_beside_a_proxy(coordinator):
    a, b = _proxy(coordinator, A, "Kitchen"), _proxy(coordinator, B, "Lounge")
    phone = _device(coordinator, "aa:00:00:00:00:01", "Phone", tracked=False)

    _hear(phone, a, BESIDE_METRES + 1.0, 100.0)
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
    metres = {frozenset((A, B)): 4.0, frozenset((A, C)): 3.0, frozenset((B, C)): 5.0}
    now = _walk_between(coordinator, [a, b, c], metres)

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
    assert {pair["metres"] for pair in snapshot["pairs"]} == {3.0, 4.0, 5.0}
    assert coordinator.map_diagnostics() == {
        "proxies_placed": 3,
        "proxies_pinned": 0,
        "pairs_measured": 3,
        "devices_located": 1,
        "background": False,
        "background_problem": None,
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
    assert coordinator._map_pair_metres(a, b) is None
    now = _walk_between(coordinator, [a, b], {frozenset((A, B)): 5.0})
    assert coordinator._map_pair_metres(a, b) == pytest.approx(math.sqrt(5.0**2 - 2.8**2))

    coordinator._map_draw_plan()
    keys = _device(coordinator, "ec:00:00:00:00:01", "Keys")
    keys.floor_level = 0
    _hear(keys, a, 1.0, now)
    _hear(keys, b, 4.0, now)
    coordinator._map_locate(now)
    fix = coordinator.map_fixes[keys.address]
    assert math.hypot(fix.x - coordinator.map_plan[A][0], fix.y - coordinator.map_plan[A][1]) < 1.5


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

    coordinator._map_ready = False  # an uninitialised coordinator stays inert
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
    assert await call("unpin_proxy", {"proxy": "Lounge"}) == {"removed": 0, "pins": 1}
    assert await call("unpin_proxy", {}) == {"removed": 1, "pins": 0}
    assert entry.options[CONF_MAP_PINS] == {}

    assert await call("flip_map", {}) == {"mirror": True}
    assert entry.options[CONF_MAP_MIRROR] is True
    assert await call("flip_map", {"mirror": False}) == {"mirror": False}

    assert await call("reset_map", {"proxy": "Kitchen"}) == {"forgotten": 1}
    assert entry.runtime_data.coordinator.map_pairs.samples == {}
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
