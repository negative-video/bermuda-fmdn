"""Tests for the Map screens under Configure > Map."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import patch

import pytest
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import floor_registry as fr

from custom_components.bermuda.const import (
    CONF_MAP_BACKGROUND,
    CONF_MAP_FLOOR_BACKGROUNDS,
    CONF_MAP_FLOOR_HEIGHT,
    CONF_MAP_MIRROR,
    CONF_MAP_PINS,
    CONF_MAP_WALLS,
)
from custom_components.bermuda.map_walls import MAX_BYTES
from custom_components.bermuda.options_map import parse_place
from tests.test_coordinator_map import A, B, C, _floor, _proxy, _put_on, _walk_between, kept  # noqa: F401
from tests.test_map_background import png
from tests.test_map_walls import fml_text


@pytest.fixture
async def coordinator(hass, setup_bermuda_entry):
    coordinator = setup_bermuda_entry.runtime_data.coordinator
    await hass.async_block_till_done()
    return coordinator


async def _open_map(hass, entry, step=None):
    flows = hass.config_entries.options
    result = await flows.async_init(entry.entry_id)
    assert "map" in result["menu_options"]
    result = await flows.async_configure(result["flow_id"], user_input={"next_step_id": "map"})
    if step:
        result = await flows.async_configure(result["flow_id"], user_input={"next_step_id": step})
    return flows, result


@pytest.mark.parametrize(
    ("text", "place"),
    [
        ("3.5, 1.2", (3.5, 1.2)),
        ("3.5,1.2", (3.5, 1.2)),
        (" -2  7 ", (-2.0, 7.0)),
        ("4;0.256", (4.0, 0.26)),
        ("3.5", None),
        ("1, 2, 3", None),
        ("kitchen", None),
        ("1,, 2", None),
    ],
)
def test_places_are_two_numbers(text, place):
    assert parse_place(text) == place


async def test_the_map_menu_says_what_the_map_has_to_go_on(hass, setup_bermuda_entry, coordinator):
    _flows, result = await _open_map(hass, setup_bermuda_entry)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == [
        "map_pins",
        "map_walls",
        "map_background",
        "map_floor",
        "map_floor_height",
        "map_reset",
    ]
    status = result["description_placeholders"]["status"]
    assert "- none found yet" in status
    assert "- none yet: they fill in" in status
    assert "**Floor plan**: none" in status
    assert "**Scanned floor plan**: none" in status
    assert "**Floors**" not in status  # nothing is on a floor yet

    a, b = _proxy(coordinator, A, "Kitchen"), _proxy(coordinator, B, "Lounge")
    c = _proxy(coordinator, C, "Kitchen")  # a second proxy by the same name in the same room
    b.area_name = None
    _walk_between(coordinator, [a, b], {frozenset((A, B)): 4.0})
    coordinator.map_pairs.add(A, C, 2.0)
    coordinator.options[CONF_MAP_PINS] = {A: [1.0, 2.5]}
    coordinator._map_draw_plan()
    _flows, result = await _open_map(hass, setup_bermuda_entry)
    status = result["description_placeholders"]["status"]
    assert "- Kitchen (Kitchen): 1, 2.5 (pinned)" in status
    assert f"- Kitchen (Kitchen) {c.address}: not placed yet" in status
    assert "- Lounge: 5, 2.5 (placed by Bermuda)" in status
    assert "- Kitchen to Lounge: 4.0 m (16 samples)" in status
    assert "- Kitchen to Kitchen: still measuring (1 samples)" in status


async def test_pin_proxies_from_the_screen(hass, setup_bermuda_entry, coordinator):
    entry = setup_bermuda_entry
    flows, result = await _open_map(hass, entry, "map_pins")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_proxies"

    _proxy(coordinator, A, "Kitchen")
    _proxy(coordinator, B, "Lounge")
    gone = "99:99:99:99:99:99"  # pinned earlier, unplugged today
    coordinator.options[CONF_MAP_PINS] = {A: [1.0, 2.5], gone: [9.0, 9.0]}
    flows, result = await _open_map(hass, entry, "map_pins")
    assert result["step_id"] == "map_pins"
    fields = {str(key): key for key in result["data_schema"].schema}
    assert list(fields) == ["Kitchen (Kitchen)", "Lounge (Lounge)", "mirror"]
    assert fields["Kitchen (Kitchen)"].description == {"suggested_value": "1, 2.5"}
    assert fields["Lounge (Lounge)"].description == {"suggested_value": None}

    result = await flows.async_configure(
        result["flow_id"], user_input={"Kitchen (Kitchen)": "0, 0", "Lounge (Lounge)": "over there", "mirror": True}
    )
    assert result["errors"] == {"base": "map_pin_format"}
    fields = {str(key): key for key in result["data_schema"].schema}
    assert fields["Lounge (Lounge)"].description == {"suggested_value": "over there"}  # what was typed is kept

    result = await flows.async_configure(
        result["flow_id"], user_input={"Kitchen (Kitchen)": "", "Lounge (Lounge)": "4.5 1", "mirror": True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_MAP_PINS] == {gone: [9.0, 9.0], B: [4.5, 1.0]}  # the emptied box unpinned Kitchen
    assert entry.options[CONF_MAP_MIRROR] is True


async def test_floor_plan_from_the_screen(hass, setup_bermuda_entry, coordinator, tmp_path):
    entry = setup_bermuda_entry
    folder = tmp_path.resolve()
    (folder / "plan.png").write_bytes(png(40, 20))
    hass.config.allowlist_external_dirs = {str(folder)}
    path = str(folder / "plan.png")

    flows, result = await _open_map(hass, entry, "map_background")
    assert result["step_id"] == "map_background"
    result = await flows.async_configure(result["flow_id"], user_input={"path": path, "x": 0, "y": 0})
    assert result["errors"] == {"base": "map_background_width"}
    result = await flows.async_configure(
        result["flow_id"], user_input={"path": str(folder / "nope.png"), "width": 10, "x": 0, "y": 0}
    )
    assert result["errors"] == {"base": "map_background_bad"}
    assert "cannot be read" in result["description_placeholders"]["problem"]

    result = await flows.async_configure(result["flow_id"], user_input={"path": path, "width": 10, "x": 1, "y": 0})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_MAP_BACKGROUND] == {"path": path, "width": 10.0, "x": 1.0, "y": 0.0}
    await hass.async_block_till_done(wait_background_tasks=True)

    # Opened again, the screen shows the saved setting; emptying the image removes it.
    flows, result = await _open_map(hass, entry)
    assert f"**Floor plan**: `{path}`, 10 m wide" in result["description_placeholders"]["status"]
    result = await flows.async_configure(result["flow_id"], user_input={"next_step_id": "map_background"})
    fields = {str(key): key for key in result["data_schema"].schema}
    assert fields["path"].description == {"suggested_value": path}
    assert fields["x"].default() == 1.0
    result = await flows.async_configure(result["flow_id"], user_input={"x": 0, "y": 0})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_MAP_BACKGROUND not in entry.options


async def test_a_floor_plan_that_cannot_be_shown_is_explained_on_the_menu(hass, setup_bermuda_entry, tmp_path):
    entry = setup_bermuda_entry
    hass.config.allowlist_external_dirs = {str(tmp_path.resolve())}
    path = str(tmp_path.resolve() / "gone.png")
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_MAP_BACKGROUND: {"path": path, "width": 10}}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    _flows, result = await _open_map(hass, entry)
    status = result["description_placeholders"]["status"]
    assert f"`{path}` is not shown." in status
    assert "cannot be read" in status


async def test_measure_again_from_the_screen(hass, setup_bermuda_entry, coordinator):
    entry = setup_bermuda_entry
    a, b, c = _proxy(coordinator, A, "Kitchen"), _proxy(coordinator, B, "Lounge"), _proxy(coordinator, C, "Study")
    _walk_between(coordinator, [a, b, c], {frozenset((A, B)): 4.0, frozenset((A, C)): 3.0, frozenset((B, C)): 5.0})
    assert len(coordinator.map_pairs.samples) == 3

    flows, result = await _open_map(hass, entry, "map_reset")
    assert result["step_id"] == "map_reset"
    result = await flows.async_configure(result["flow_id"], user_input={"proxy": C})
    assert result["type"] is FlowResultType.MENU  # back at the main menu
    assert list(coordinator.map_pairs.samples) == [f"{A}|{B}"]

    result = await flows.async_configure(result["flow_id"], user_input={"next_step_id": "map"})
    result = await flows.async_configure(result["flow_id"], user_input={"next_step_id": "map_reset"})
    result = await flows.async_configure(result["flow_id"], user_input={"proxy": "all"})
    assert coordinator.map_pairs.samples == {}


async def test_a_floor_plan_for_one_floor_from_the_screen(hass, setup_bermuda_entry, coordinator, tmp_path):
    entry = setup_bermuda_entry
    _flows, result = await _open_map(hass, entry, "map_floor")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_floors"

    _floor(hass, "Upstairs", 1)
    _floor(hass, "Downstairs", 0)
    folder = tmp_path.resolve()
    (folder / "up.png").write_bytes(png(40, 20))
    hass.config.allowlist_external_dirs = {str(folder)}
    path = str(folder / "up.png")

    flows, result = await _open_map(hass, entry, "map_floor")
    assert result["step_id"] == "map_floor"
    (floor_field,) = result["data_schema"].schema
    assert floor_field.default() == "downstairs"  # lowest first
    result = await flows.async_configure(result["flow_id"], user_input={"floor": "upstairs"})
    assert result["step_id"] == "map_floor_background"
    assert result["description_placeholders"]["floor"] == "Upstairs"
    result = await flows.async_configure(result["flow_id"], user_input={"path": path, "x": 0, "y": 0})
    assert result["errors"] == {"base": "map_background_width"}
    assert result["step_id"] == "map_floor_background"
    result = await flows.async_configure(
        result["flow_id"], user_input={"path": str(folder / "nope.png"), "width": 8, "x": 0, "y": 0}
    )
    assert result["errors"] == {"base": "map_background_bad"}
    result = await flows.async_configure(result["flow_id"], user_input={"path": path, "width": 8, "x": 2, "y": 0})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_MAP_FLOOR_BACKGROUNDS] == {"upstairs": {"path": path, "width": 8.0, "x": 2.0, "y": 0.0}}
    assert CONF_MAP_BACKGROUND not in entry.options
    await hass.async_block_till_done(wait_background_tasks=True)

    # The menu lists the floor with its plan; the floor picker says which floors have one.
    flows, result = await _open_map(hass, entry)
    status = result["description_placeholders"]["status"]
    assert "**Floors** (2.8 m from one to the next)" in status
    assert f"- Upstairs (level 1): `{path}`, 8 m wide" in status
    assert "Downstairs" not in status  # no proxy on it and no plan: nothing to say
    result = await flows.async_configure(result["flow_id"], user_input={"next_step_id": "map_floor"})
    (selector,) = result["data_schema"].schema.values()
    assert [option["label"] for option in selector.config["options"]] == ["Downstairs", f"Upstairs ({path})"]
    result = await flows.async_configure(result["flow_id"], user_input={"floor": "upstairs"})
    fields = {str(key): key for key in result["data_schema"].schema}
    assert fields["path"].description == {"suggested_value": path}
    assert fields["x"].default() == 2.0
    # Emptying the image removes that floor's plan.
    result = await flows.async_configure(result["flow_id"], user_input={"x": 0, "y": 0})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_MAP_FLOOR_BACKGROUNDS] == {}


async def test_the_menu_says_what_each_floor_has(hass, setup_bermuda_entry, tmp_path):
    entry = setup_bermuda_entry
    down, up = _floor(hass, "Downstairs", 0), _floor(hass, "Upstairs", None)
    hass.config.allowlist_external_dirs = {str(tmp_path.resolve())}
    path = str(tmp_path.resolve() / "gone.png")
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_MAP_FLOOR_BACKGROUNDS: {"upstairs": {"path": path, "width": 10}}}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator = entry.runtime_data.coordinator
    _put_on(_proxy(coordinator, A, "Kitchen"), down)
    _put_on(_proxy(coordinator, B, "Bedroom"), up)

    _flows, result = await _open_map(hass, entry)
    status = result["description_placeholders"]["status"]
    assert "- Downstairs (level 0): no floor plan of its own" in status
    assert f"- Upstairs (no level set in Home Assistant): `{path}` is not shown." in status
    assert "cannot be read" in status
    assert "Give every floor a level" in status


async def test_height_between_floors_from_the_screen(hass, setup_bermuda_entry, coordinator):
    entry = setup_bermuda_entry
    flows, result = await _open_map(hass, entry, "map_floor_height")
    assert result["step_id"] == "map_floor_height"
    (height,) = result["data_schema"].schema
    assert height.default() == 2.8
    result = await flows.async_configure(result["flow_id"], user_input={"height": 3.1})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_MAP_FLOOR_HEIGHT] == 3.1
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.runtime_data.coordinator.map_floor_height() == 3.1


async def test_scanned_floor_plan_from_the_screen(hass, setup_bermuda_entry, coordinator, tmp_path):
    entry = setup_bermuda_entry
    folder = tmp_path.resolve()
    (folder / "home.fml").write_text(fml_text())
    hass.config.allowlist_external_dirs = {str(folder)}
    path = str(folder / "home.fml")

    flows, result = await _open_map(hass, entry, "map_walls")
    assert result["step_id"] == "map_walls"
    result = await flows.async_configure(result["flow_id"], user_input={"path": str(folder / "gone.fml")})
    assert result["errors"] == {"base": "map_walls_bad"}
    assert "cannot be read" in result["description_placeholders"]["problem"]
    _upload, field = result["data_schema"].schema
    assert field.description == {"suggested_value": str(folder / "gone.fml")}  # what was typed is still there
    result = await flows.async_configure(result["flow_id"], user_input={"path": path})
    assert result["type"] is FlowResultType.ABORT  # there is no floor to draw it on
    assert result["reason"] == "no_floors"

    floors, areas = fr.async_get(hass), ar.async_get(hass)
    main, up = floors.async_create("Main Floor", level=0), floors.async_create("Upstairs", level=1)
    areas.async_create("Kitchen", floor_id=main.floor_id)
    areas.async_create("Bedroom", floor_id=up.floor_id)

    flows, result = await _open_map(hass, entry, "map_walls")
    result = await flows.async_configure(result["flow_id"], user_input={"path": path})
    assert result["step_id"] == "map_walls_floors"
    found = result["description_placeholders"]["found"]
    assert "- **Ground**: rooms that are areas of yours: Kitchen; other rooms: Lounge" in found
    assert "- **First**: rooms that are areas of yours: Bedroom" in found
    fields = {str(key): key for key in result["data_schema"].schema}
    assert fields["Ground"].default() == "main_floor"  # paired by their rooms
    assert fields["First"].default() == "upstairs"
    assert fields["First: move by x, y"].description == {"suggested_value": "0, 0"}

    result = await flows.async_configure(result["flow_id"], user_input={"Ground": "upstairs", "First": "upstairs"})
    assert result["errors"] == {"base": "map_walls_same_floor"}
    result = await flows.async_configure(
        result["flow_id"],
        user_input={"Ground": "leave_out", "First": "upstairs", "First: move by x, y": "sideways"},
    )
    assert result["errors"] == {"base": "map_pin_format"}
    fields = {str(key): key for key in result["data_schema"].schema}
    assert fields["Ground"].default() == "leave_out"  # what was picked is still there
    assert fields["First: move by x, y"].description == {"suggested_value": "sideways"}
    result = await flows.async_configure(
        result["flow_id"],
        user_input={"Ground": "leave_out", "First": "upstairs", "First: move by x, y": "1.5, -2"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_MAP_WALLS] == {
        "path": path,
        "floors": {"Ground": {"floor": None, "x": 0.0, "y": 0.0}, "First": {"floor": "upstairs", "x": 1.5, "y": -2.0}},
        "corner": [-1.0, -2.0],
    }
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.runtime_data.coordinator.map_walls["upstairs"].bounds() == (1.5, -2.0, 5.5, 1.0)

    # Which area a room was said to be (with the action) is shown, and stays when the screen saves the same file.
    said = {"Ground": {"Lounge": "kitchen", "Hall": "kitchen"}, "First": {"Bedroom": "kitchen"}}
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_MAP_WALLS: {**entry.options[CONF_MAP_WALLS], "rooms": said}}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    flows, result = await _open_map(hass, entry, "map_walls")
    result = await flows.async_configure(result["flow_id"], user_input={"path": path})
    found = result["description_placeholders"]["found"]
    assert "- **Ground**: rooms that are areas of yours: Kitchen, Lounge (your Kitchen)" in found
    assert "- **First**: rooms that are areas of yours: Bedroom (your Kitchen)" in found
    result = await flows.async_configure(
        result["flow_id"],
        user_input={"Ground": "leave_out", "First": "upstairs", "First: move by x, y": "1.5, -2"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    kept = {"Ground": {"Lounge": "kitchen"}, "First": {"Bedroom": "kitchen"}}  # the scan has no "Hall"
    assert entry.options[CONF_MAP_WALLS]["rooms"] == kept
    assert entry.options[CONF_MAP_WALLS]["corner"] == [-1.0, -2.0]
    await hass.async_block_till_done(wait_background_tasks=True)

    # The menu says what is drawn; the screens open on what was saved.
    flows, result = await _open_map(hass, entry)
    status = result["description_placeholders"]["status"]
    assert (
        f"**Scanned floor plan**: `{path}`, 1 of its 2 floors drawn "
        "(Ground left out: no floor of your home was matched to it)"
    ) in status
    assert "- Upstairs (level 1): scanned as 'First', 1 room" in status
    result = await flows.async_configure(result["flow_id"], user_input={"next_step_id": "map_walls"})
    _upload, field = result["data_schema"].schema
    assert field.description == {"suggested_value": path}
    result = await flows.async_configure(result["flow_id"], user_input={"path": path})
    fields = {str(key): key for key in result["data_schema"].schema}
    assert fields["First"].default() == "upstairs"
    assert fields["First: move by x, y"].description == {"suggested_value": "1.5, -2"}
    assert fields["Ground"].default() == "main_floor"  # a floor that was left out is paired afresh

    # Emptying the box removes the scanned plan.
    flows, result = await _open_map(hass, entry, "map_walls")
    result = await flows.async_configure(result["flow_id"], user_input={})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_MAP_WALLS not in entry.options


async def test_a_scanned_floor_plan_uploaded_on_the_screen(hass, setup_bermuda_entry, coordinator, tmp_path, kept):
    entry = setup_bermuda_entry
    floors, areas = fr.async_get(hass), ar.async_get(hass)
    main, up = floors.async_create("Main Floor", level=0), floors.async_create("Upstairs", level=1)
    areas.async_create("Kitchen", floor_id=main.floor_id)
    areas.async_create("Bedroom", floor_id=up.floor_id)
    sent = tmp_path / "My house.fml"
    file_id = "0123456789abcdef0123456789abcdef"

    @contextmanager
    def uploaded(_hass, given):
        assert given == file_id
        yield sent

    with patch("custom_components.bermuda.options_map.process_uploaded_file", uploaded):
        # A file that is no floor plan is refused, and nothing is kept.
        sent.write_text("Scan the hall next")
        flows, result = await _open_map(hass, entry, "map_walls")
        result = await flows.async_configure(result["flow_id"], user_input={"upload": file_id})
        assert result["errors"] == {"base": "map_walls_bad"}
        assert "not an FML floor plan" in result["description_placeholders"]["problem"]
        sent.write_bytes(b" " * (MAX_BYTES + 1))
        result = await flows.async_configure(result["flow_id"], user_input={"upload": file_id})
        assert "far more than a floor plan export" in result["description_placeholders"]["problem"]

        # A floor plan goes on to the floors; it is only kept once those are settled.
        sent.write_text(fml_text())
        result = await flows.async_configure(result["flow_id"], user_input={"upload": file_id})
        assert result["step_id"] == "map_walls_floors"
        assert not kept.exists()
        result = await flows.async_configure(
            result["flow_id"], user_input={"Ground": "main_floor", "First": "upstairs"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_MAP_WALLS]["path"] == "uploaded:My house.fml"
    assert kept.read_text() == fml_text()
    await hass.async_block_till_done(wait_background_tasks=True)
    live = entry.runtime_data.coordinator
    assert set(live.map_walls) == {"main_floor", "upstairs"}
    assert kept.exists()

    # The screen opens on the kept copy: sending it as it is leads to the floors again.
    flows, result = await _open_map(hass, entry, "map_walls")
    _upload, field = result["data_schema"].schema
    assert field.description == {"suggested_value": "uploaded:My house.fml"}
    result = await flows.async_configure(result["flow_id"], user_input={"path": "uploaded:My house.fml"})
    assert result["step_id"] == "map_walls_floors"
    result = await flows.async_configure(result["flow_id"], user_input={"Ground": "main_floor", "First": "leave_out"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    assert set(entry.runtime_data.coordinator.map_walls) == {"main_floor"}
    assert kept.exists()

    # Removing the scanned plan removes the copy.
    flows, result = await _open_map(hass, entry, "map_walls")
    result = await flows.async_configure(result["flow_id"], user_input={})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not kept.exists()


async def test_a_scanned_plan_that_cannot_be_shown_is_explained_on_the_menu(hass, setup_bermuda_entry, tmp_path):
    entry = setup_bermuda_entry
    hass.config.allowlist_external_dirs = {str(tmp_path.resolve())}
    path = str(tmp_path.resolve() / "gone.fml")
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_MAP_WALLS: {"path": path}})
    await hass.async_block_till_done(wait_background_tasks=True)
    _flows, result = await _open_map(hass, entry)
    status = result["description_placeholders"]["status"]
    assert f"**Scanned floor plan**: `{path}` is not shown." in status
    assert "cannot be read" in status
