"""
The map page: a page in Home Assistant's sidebar where proxies are dragged onto the floor plan.

The page is one JavaScript file (``frontend/bermuda-map-panel.js``, no build step, no libraries)
that Home Assistant loads as a custom panel and hands its connection. It asks for the map with
``bermuda/map/get`` and saves a drop with ``bermuda/map/place``; the work behind both is the
coordinator's (``map_page`` and ``map_place`` in ``coordinator_map``).
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.components import frontend, panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import callback
from homeassistant.loader import async_get_integration

from .const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .coordinator import BermudaDataUpdateCoordinator

PANEL_URL = "bermuda-map"  # the page's address in Home Assistant: /bermuda-map
PANEL_ELEMENT = "bermuda-map-panel"
PANEL_TITLE = "Bermuda Map"
PANEL_ICON = "mdi:map-marker-radius"
STATIC_URL = "/bermuda_static"
FRONTEND_DIR = Path(__file__).parent / "frontend"
PANEL_FILE = "bermuda-map-panel.js"

_SET_UP = f"{DOMAIN}_map_panel"  # hass.data: the commands and the file's address are registered (once per run)

_PLACE = vol.All([vol.Coerce(float)], vol.Length(min=2, max=2))
_ON_A_FLOOR = vol.ExactSequence([vol.Coerce(float), vol.Coerce(float), vol.Any(None, str)])  # x, y, floor


def _coordinator(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> BermudaDataUpdateCoordinator | None:
    """The running Bermuda, or an error sent to the page when there is none."""
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        coordinator: BermudaDataUpdateCoordinator = entry.runtime_data.coordinator
        return coordinator
    connection.send_error(msg["id"], "not_loaded", "Bermuda is not running.")
    return None


@websocket_api.websocket_command({vol.Required("type"): "bermuda/map/get", vol.Optional("plan", default=True): bool})
@callback
def ws_map_get(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """The map: proxies, located devices and (unless ``plan`` is false) each floor's scanned walls."""
    if (coordinator := _coordinator(hass, connection, msg)) is not None:
        connection.send_result(msg["id"], coordinator.map_page(plan=msg["plan"]))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "bermuda/map/place",
        vol.Optional("pins"): {str: vol.Any(None, _PLACE)},
        vol.Optional("offsets"): {str: _PLACE},
        vol.Optional("devices"): {str: vol.Any(None, _ON_A_FLOOR)},
        vol.Optional("forget"): [str],
    }
)
@websocket_api.require_admin
@callback
def ws_map_place(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """
    Save what was dropped on the page; answers with the new map.

    ``pins``: proxies where they are (nothing: unpin). ``offsets``: scanned floors moved.
    ``devices``: devices that stay where they are (nothing: off the map). ``forget``: spots to forget,
    each with the room spot it taught.
    """
    if (coordinator := _coordinator(hass, connection, msg)) is None:
        return
    try:
        coordinator.map_place(msg.get("pins"), msg.get("offsets"), msg.get("devices"))
    except ValueError as err:
        connection.send_error(msg["id"], "invalid", str(err))
        return
    if msg.get("forget"):
        coordinator.map_forget_spots(msg["forget"])
    connection.send_result(msg["id"], coordinator.map_page())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "bermuda/map/here",
        vol.Optional("device"): str,
        vol.Optional("place"): _ON_A_FLOOR,
        vol.Optional("teach", default=True): bool,
    }
)
@websocket_api.require_admin
@callback
def ws_map_here(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """A device was just put down at ``place``: listen to it there. Without a device: stop listening."""
    if (coordinator := _coordinator(hass, connection, msg)) is None:
        return
    try:
        if "device" in msg and "place" in msg:
            x, y, floor_id = msg["place"]
            coordinator.map_here_start(msg["device"], x, y, floor_id, teach=msg["teach"])
        else:
            coordinator.map_here_stop()
    except ValueError as err:
        connection.send_error(msg["id"], "invalid", str(err))
        return
    connection.send_result(msg["id"], coordinator.map_page(plan=False))


@websocket_api.websocket_command({vol.Required("type"): "bermuda/map/calibration"})
@callback
def ws_map_calibration(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """What the devices at known places say the distance settings should be (nothing: not enough yet)."""
    if (coordinator := _coordinator(hass, connection, msg)) is not None:
        connection.send_result(msg["id"], coordinator.map_calibration())


@websocket_api.websocket_command({vol.Required("type"): "bermuda/map/calibrate"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_map_calibrate(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Save those settings."""
    if (coordinator := _coordinator(hass, connection, msg)) is None:
        return
    try:
        await coordinator.map_calibrate()
    except ValueError as err:
        connection.send_error(msg["id"], "invalid", str(err))
        return
    connection.send_result(msg["id"], None)


def _file_hash() -> str:
    """A short hash of the page's file, so a browser never keeps an old copy after an update. Blocking."""
    try:
        return hashlib.sha256((FRONTEND_DIR / PANEL_FILE).read_bytes()).hexdigest()[:10]
    except OSError:
        return "0"


async def async_setup_map_panel(hass: HomeAssistant) -> None:
    """Put the map page in the sidebar. It stays there over a reload, so a page that is open goes on working."""
    if hass.data.get(_SET_UP) is None:
        websocket_api.async_register_command(hass, ws_map_get)
        websocket_api.async_register_command(hass, ws_map_place)
        websocket_api.async_register_command(hass, ws_map_here)
        websocket_api.async_register_command(hass, ws_map_calibration)
        websocket_api.async_register_command(hass, ws_map_calibrate)
        await hass.http.async_register_static_paths(
            [StaticPathConfig(STATIC_URL, str(FRONTEND_DIR), cache_headers=False)]
        )
        integration = await async_get_integration(hass, DOMAIN)
        digest = await hass.async_add_executor_job(_file_hash)
        hass.data[_SET_UP] = f"{STATIC_URL}/{PANEL_FILE}?v={integration.version}-{digest}"
    if PANEL_URL in hass.data.get(frontend.DATA_PANELS, {}):
        return
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_URL,
        webcomponent_name=PANEL_ELEMENT,
        sidebar_title=PANEL_TITLE,
        sidebar_icon=PANEL_ICON,
        module_url=hass.data[_SET_UP],
        require_admin=False,  # anyone may look; only an administrator's drop is saved (``ws_map_place``)
        config={},
    )


def async_remove_map_panel(hass: HomeAssistant) -> None:
    """Take the map page out of the sidebar (Bermuda was removed or disabled)."""
    if PANEL_URL in hass.data.get(frontend.DATA_PANELS, {}):
        frontend.async_remove_panel(hass, PANEL_URL)
