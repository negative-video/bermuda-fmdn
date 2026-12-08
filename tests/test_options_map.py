"""Tests for the Map screens under Configure > Map."""

from __future__ import annotations

import pytest
from homeassistant.data_entry_flow import FlowResultType

from custom_components.bermuda.const import CONF_MAP_BACKGROUND, CONF_MAP_MIRROR, CONF_MAP_PINS
from custom_components.bermuda.options_map import parse_place
from tests.test_coordinator_map import A, B, C, _proxy, _walk_between
from tests.test_map_background import png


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
    assert result["menu_options"] == ["map_pins", "map_background", "map_reset"]
    status = result["description_placeholders"]["status"]
    assert "- none found yet" in status
    assert "- none yet: they fill in" in status
    assert "**Floor plan**: none" in status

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
