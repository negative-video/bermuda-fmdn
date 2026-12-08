"""Image platform for Bermuda: the map as a picture."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from bluetooth_data_tools import monotonic_time_coarse
from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from .entity import BermudaGlobalEntity
from .map_render import render_svg

if TYPE_CHECKING:
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from . import BermudaConfigEntry
    from .coordinator import BermudaDataUpdateCoordinator

PARALLEL_UPDATES = 0

REDRAW_EVERY = 5.0  # seconds: the picture is never redrawn more often than this
REDRAW_METRES = 0.4  # a device has to move this far (or its error change this much) to be worth a redraw


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BermudaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the map picture."""
    async_add_entities([BermudaMapImage(hass, entry.runtime_data.coordinator, entry)])


def _moved(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """Whether the map changed enough since it was last drawn to be drawn again."""
    if any(before.get(key) != after.get(key) for key in ("proxies", "pairs", "background")):
        return True
    was = {device["address"]: device for device in before.get("devices", ())}
    now = {device["address"]: device for device in after.get("devices", ())}
    if was.keys() != now.keys():
        return True
    return any(
        math.hypot(device["x"] - was[address]["x"], device["y"] - was[address]["y"]) >= REDRAW_METRES
        or abs(device["error"] - was[address]["error"]) >= REDRAW_METRES
        or device.get("area") != was[address].get("area")
        or device.get("name") != was[address].get("name")
        for address, device in now.items()
    )


class BermudaMapImage(BermudaGlobalEntity, ImageEntity):
    """
    The map: the proxies on their plan and every tracked device where Bermuda puts it.

    Redrawn only when something on it moved noticeably, so a quiet house writes next to nothing
    to the recorder.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "map"
    _attr_content_type = "image/svg+xml"
    # Positions change all day long; keeping every one would only bloat the recorder database.
    _unrecorded_attributes = frozenset({"proxies", "devices"})

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: BermudaDataUpdateCoordinator,
        config_entry: BermudaConfigEntry,
    ) -> None:
        """Start with whatever the map holds right now."""
        BermudaGlobalEntity.__init__(self, coordinator, config_entry)
        ImageEntity.__init__(self, hass)
        self._drawn: dict[str, Any] = {}
        self._drawn_stamp = -math.inf
        self._svg = b""
        self._redraw(self.coordinator.map_snapshot())

    @property
    def unique_id(self) -> str:
        """One map per Bermuda."""
        return "BERMUDA_GLOBAL_MAP"

    def _redraw(self, snapshot: dict[str, Any]) -> None:
        self._drawn = snapshot
        self._drawn_stamp = monotonic_time_coarse()
        background = self.coordinator.map_background
        self._svg = render_svg(snapshot, background.href if background else None).encode()
        self._attr_image_last_updated = dt_util.utcnow()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Redraw when the map changed enough, and not too often."""
        if monotonic_time_coarse() - self._drawn_stamp < REDRAW_EVERY:
            return
        snapshot = self.coordinator.map_snapshot()
        if _moved(self._drawn, snapshot):
            self._redraw(snapshot)
            self.async_write_ha_state()

    async def async_image(self) -> bytes | None:
        """The map as an SVG document."""
        return self._svg

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Positions as numbers, for cards and templates that want to draw the map their own way."""
        return {
            "proxies": [
                {key: proxy[key] for key in ("name", "area", "floor", "x", "y", "pinned")}
                for proxy in self._drawn.get("proxies", ())
            ],
            "devices": [
                {key: device[key] for key in ("name", "area", "floor", "x", "y", "error")}
                for device in self._drawn.get("devices", ())
            ],
        }
