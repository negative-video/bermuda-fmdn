"""Tests for the map page: its place in the sidebar, the file behind it, and what it asks and saves."""

from __future__ import annotations

from collections import deque
from http import HTTPStatus

import pytest
from homeassistant.components import frontend
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState

from custom_components.bermuda import map_panel
from custom_components.bermuda.const import CONF_MAP_MIRROR, CONF_MAP_PINS, CONF_MAP_PLACED, CONF_MAP_WALLS
from custom_components.bermuda.map_panel import PANEL_ELEMENT, PANEL_FILE, PANEL_TITLE, PANEL_URL, STATIC_URL
from tests.test_coordinator_map import A, B, _device, _proxy, _put_on, _set_walls, coordinator, home, plans  # noqa: F401
from homeassistant.helpers import floor_registry as fr


def _panels(hass) -> dict:
    return hass.data.get(frontend.DATA_PANELS, {})


async def _scanned_home(hass, entry, scan):
    """The made-up house's scan on the map, a proxy in the kitchen downstairs and one in the bedroom upstairs."""
    await _set_walls(hass, {"path": scan})
    live = entry.runtime_data.coordinator
    floors = fr.async_get(hass)
    kitchen, bedroom = _proxy(live, A, "Kitchen"), _proxy(live, B, "Bedroom")
    _put_on(kitchen, floors.async_get_floor("main_floor"))
    _put_on(bedroom, floors.async_get_floor("upstairs"))
    return live


async def test_the_map_page_is_in_the_sidebar_and_its_file_is_served(hass, setup_bermuda_entry, hass_client):
    panel = _panels(hass)[PANEL_URL]
    assert panel.sidebar_title == PANEL_TITLE
    assert not panel.require_admin  # anyone may look
    custom = panel.config["_panel_custom"]
    assert custom["name"] == PANEL_ELEMENT
    address, version = custom["module_url"].split("?v=")
    assert address == f"{STATIC_URL}/{PANEL_FILE}"
    assert len(version.rsplit("-", 1)[1]) == 10  # the file's hash: an updated file is never an old cached one

    client = await hass_client()
    response = await client.get(custom["module_url"])
    assert response.status == HTTPStatus.OK
    assert f'const TAG = "{PANEL_ELEMENT}"' in await response.text()


async def test_the_page_stays_over_a_reload_and_goes_with_bermuda(hass, setup_bermuda_entry):
    entry = setup_bermuda_entry
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert PANEL_URL in _panels(hass)

    await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    assert PANEL_URL not in _panels(hass)
    await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert PANEL_URL in _panels(hass)

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert PANEL_URL not in _panels(hass)
    map_panel.async_remove_map_panel(hass)  # nothing left to remove: no harm


def test_a_page_file_that_cannot_be_read_still_gets_an_address(tmp_path, monkeypatch):
    assert len(map_panel._file_hash()) == 10
    monkeypatch.setattr(map_panel, "FRONTEND_DIR", tmp_path / "gone")
    assert map_panel._file_hash() == "0"


async def test_the_page_asks_for_the_map(hass, setup_bermuda_entry, coordinator, plans, home, hass_ws_client):  # noqa: F811
    entry = setup_bermuda_entry
    await _scanned_home(hass, entry, home)
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": "bermuda/map/get"})
    answer = await client.receive_json()
    assert answer["success"]
    page = answer["result"]
    assert [(floor["floor_id"], floor["name"], floor["level"], floor["offset"]) for floor in page["floors"]] == [
        ("main_floor", "Main Floor", 0, [0.0, 0.0]),
        ("upstairs", "Upstairs", 1, [0.0, 0.0]),
    ]
    walls = page["floors"][0]["walls"]
    assert walls["name"] == "Ground"
    assert [room["name"] for room in walls["rooms"]] == ["Kitchen", "Lounge"]
    assert walls["walls"]
    assert page["problem"] is None
    assert {proxy["address"]: (proxy["area"], proxy["floor_id"], proxy["pinned"]) for proxy in page["proxies"]} == {
        A: ("Kitchen", "main_floor", False),
        B: ("Bedroom", "upstairs", False),
    }
    assert [proxy["corrected"] for proxy in page["proxies"]] == [False, False]
    assert page["devices"] == []

    # Every few seconds the page asks again without the plan; the revision says whether the plan is still the same.
    await client.send_json_auto_id({"type": "bermuda/map/get", "plan": False})
    again = (await client.receive_json())["result"]
    assert "floors" not in again
    assert "problem" not in again
    assert again["proxies"] == page["proxies"]
    assert again["revision"] == page["revision"]

    # A floor without a scan has no walls to draw.
    fr.async_get(hass).async_create("Attic", level=2)
    _put_on(
        _proxy(entry.runtime_data.coordinator, "44:44:44:44:44:44", "Loft"), fr.async_get(hass).async_get_floor("attic")
    )
    await client.send_json_auto_id({"type": "bermuda/map/get"})
    floors = (await client.receive_json())["result"]["floors"]
    assert [(floor["floor_id"], floor["walls"] is None) for floor in floors][-1] == ("attic", True)


async def test_a_drop_on_the_page_is_saved_without_a_reload(
    hass, setup_bermuda_entry, coordinator, plans, home, hass_ws_client
):  # noqa: F811
    entry = setup_bermuda_entry
    live = await _scanned_home(hass, entry, home)
    client = await hass_ws_client(hass)

    async def place(**what):
        await client.send_json_auto_id({"type": "bermuda/map/place", **what})
        answer = await client.receive_json()
        await hass.async_block_till_done()
        assert entry.runtime_data.coordinator is live  # applied as it is: Bermuda was not started again
        assert live.map_live_saves == 0
        return answer

    def where(page):
        return {proxy["address"]: (proxy["x"], proxy["y"]) for proxy in page["proxies"] if proxy["pinned"]}

    answer = await place(pins={A: [1.5004, 2.25], B: [3, 1]})
    assert answer["success"]
    assert where(answer["result"]) == {A: (1.5, 2.25), B: (3.0, 1.0)}
    assert entry.options[CONF_MAP_PINS] == {A: [1.5, 2.25], B: [3.0, 1.0]}
    first = answer["result"]["revision"]

    # A scanned floor that is moved takes its own proxies' pins along; the other floor's stay.
    was = live.map_walls["main_floor"].bounds()
    answer = await place(offsets={"main_floor": [1, -0.5]})
    page = answer["result"]
    assert where(page) == {A: (2.5, 1.75), B: (3.0, 1.0)}
    assert page["floors"][0]["offset"] == [1.0, -0.5]
    assert page["floors"][0]["walls"]["bounds"] == [was[0] + 1, was[1] - 0.5, was[2] + 1, was[3] - 0.5]
    assert page["revision"] != first  # a page that left the plan out fetches it again
    assert entry.options[CONF_MAP_WALLS]["floors"]["Ground"] == {"floor": "main_floor", "x": 1.0, "y": -0.5}
    assert entry.options[CONF_MAP_WALLS]["floors"]["First"]["floor"] == "upstairs"
    assert entry.options[CONF_MAP_PINS] == {A: [2.5, 1.75], B: [3.0, 1.0]}

    # Moved to where it is already, a pin dropped where it is, nothing at all: nothing to save.
    for same in ({"offsets": {"main_floor": [1, -0.5]}}, {"pins": {A: [2.5, 1.75]}}, {}):
        assert where((await place(**same))["result"]) == {A: (2.5, 1.75), B: (3.0, 1.0)}

    # Back to where the scan had it, and one pin taken off, in one go.
    answer = await place(offsets={"main_floor": [0, 0]}, pins={B: None})
    assert where(answer["result"]) == {A: (1.5, 2.25)}
    assert entry.options[CONF_MAP_PINS] == {A: [1.5, 2.25]}
    assert live.map_walls["main_floor"].bounds() == was

    # What makes no sense is said, and nothing is saved.
    for what, problem in (
        ({"pins": {"55:55:55:55:55:55": [1, 1]}}, "'55:55:55:55:55:55' is not a Bluetooth proxy Bermuda knows."),
        ({"offsets": {"attic": [1, 1]}}, "There is no scanned floor plan on floor 'attic' to move."),
    ):
        answer = await place(**what)
        assert not answer["success"]
        assert answer["error"] == {"code": "invalid", "message": problem}
    await client.send_json_auto_id({"type": "bermuda/map/place", "pins": {A: [1]}})
    assert (await client.receive_json())["error"]["code"] == "invalid_format"
    assert entry.options[CONF_MAP_PINS] == {A: [1.5, 2.25]}

    # Any other setting still starts Bermuda again, with what the page saved.
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_MAP_MIRROR: True})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.runtime_data.coordinator is not live
    assert entry.runtime_data.coordinator.map_pins() == {A: (1.5, 2.25)}


async def test_only_an_administrator_places_and_only_a_running_bermuda_answers(
    hass,
    setup_bermuda_entry,
    coordinator,
    hass_ws_client,
    hass_read_only_access_token,  # noqa: F811
):
    entry = setup_bermuda_entry
    _proxy(coordinator, A, "Kitchen")
    guest = await hass_ws_client(hass, hass_read_only_access_token)
    await guest.send_json_auto_id({"type": "bermuda/map/get"})
    assert (await guest.receive_json())["success"]  # anyone may look
    await guest.send_json_auto_id({"type": "bermuda/map/place", "pins": {A: [1, 1]}})
    answer = await guest.receive_json()
    assert not answer["success"]
    assert answer["error"]["code"] == "unauthorized"
    assert CONF_MAP_PINS not in entry.options

    assert await hass.config_entries.async_unload(entry.entry_id)
    client = await hass_ws_client(hass)
    for ask in ({"type": "bermuda/map/get"}, {"type": "bermuda/map/place", "pins": {A: [1, 1]}}):
        await client.send_json_auto_id(ask)
        answer = await client.receive_json()
        assert answer["error"] == {"code": "not_loaded", "message": "Bermuda is not running."}


async def test_devices_are_put_down_and_calibrated_from_the_page(
    hass,
    setup_bermuda_entry,
    coordinator,
    plans,
    home,
    hass_ws_client,
    hass_read_only_access_token,  # noqa: F811
):
    entry = setup_bermuda_entry
    live = await _scanned_home(hass, entry, home)
    phone, tv = "aa:00:00:00:00:01", "aa:00:00:00:00:02"
    _device(live, phone, "Phone")
    _device(live, tv, "TV")
    client = await hass_ws_client(hass)

    async def ask(kind, **what):
        await client.send_json_auto_id({"type": f"bermuda/map/{kind}", **what})
        return await client.receive_json()

    # A device that stays: saved like a pin, without starting Bermuda again.
    answer = await ask("place", pins={A: [1, 1]}, devices={tv: [3, 2, "main_floor"]})
    await hass.async_block_till_done()
    assert entry.runtime_data.coordinator is live
    assert entry.options[CONF_MAP_PLACED] == {tv: [3.0, 2.0, "main_floor"]}
    (drawn,) = answer["result"]["devices"]
    assert (drawn["address"], drawn["placed"], drawn["x"], drawn["y"]) == (tv, True, 3.0, 2.0)
    assert [(device["name"], device["placed"]) for device in answer["result"]["tracked"]] == [
        ("Phone", False),
        ("TV", True),
    ]
    assert (await ask("place", devices={"cc:cc:cc:cc:cc:cc": [1, 1, None]}))["error"]["code"] == "invalid"
    assert (await ask("place", devices={tv: [1, 1]}))["error"]["code"] == "invalid_format"

    # A device that is here now: listened to, stopped, and its spot forgotten.
    answer = await ask("here", device=phone, place=[2, 1.5, "main_floor"])
    assert "floors" not in answer["result"]
    assert (answer["result"]["here"]["name"], answer["result"]["here"]["room"]) == ("Phone", "Kitchen")
    assert answer["result"]["here_seconds"] == 40
    assert (await ask("here"))["result"]["here"] is None
    assert (await ask("here", device=tv, place=[2, 1.5, "main_floor"]))["error"] == {
        "code": "invalid",
        "message": "TV has a fixed place on the map. Take it off that place first.",
    }
    await ask("here", device=phone, place=[2, 1.5, "main_floor"], teach=False)
    live.map_here["heard"] = {A: [-60.0] * 6}
    live._known_sample(live.map_here["until"])
    (spot,) = live.map_spots
    answer = await ask("place", forget=[spot["id"]])
    assert answer["result"]["spots"] == []

    # What the known places say, and saving it.
    assert (await ask("calibration"))["result"] is None
    assert (await ask("calibrate"))["error"]["code"] == "invalid"
    live._known_heard[(tv, A)] = deque([-70.0] * 6)
    said = (await ask("calibration"))["result"]
    assert said["attenuation"] == {"now": 3.0, "then": 3.0, "fitted": False}
    assert [(device["name"], device["now"]) for device in said["devices"]] == [("TV", -55.0)]
    assert (await ask("calibrate"))["success"]
    assert live.devices[tv].ref_power == said["devices"][0]["then"]

    # Looking is for everyone; putting down, listening and saving are an administrator's.
    guest = await hass_ws_client(hass, hass_read_only_access_token)
    await guest.send_json_auto_id({"type": "bermuda/map/calibration"})
    assert (await guest.receive_json())["success"]
    for kind in ("here", "calibrate"):
        await guest.send_json_auto_id({"type": f"bermuda/map/{kind}"})
        assert (await guest.receive_json())["error"]["code"] == "unauthorized"

    assert await hass.config_entries.async_unload(entry.entry_id)
    for kind in ("here", "calibration", "calibrate"):
        assert (await ask(kind))["error"]["code"] == "not_loaded"
