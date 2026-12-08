"""
Image platform for Bermuda: the map as a picture.

There is always the whole-house map. A home with more than one floor (or a floor with its own
plan image) also gets one map per floor, added as soon as a proxy on that floor is known: proxies
turn up after this platform is set up, so the set of floors is looked at again on every update.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from bluetooth_data_tools import monotonic_time_coarse
from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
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
MAP_UNIQUE_ID = "BERMUDA_GLOBAL_MAP"
FLOOR_MAP_UNIQUE_ID = "BERMUDA_GLOBAL_MAP_FLOOR_"  # followed by the floor's id


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BermudaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the map picture, and one per floor as floors with a map of their own become known."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities([BermudaMapImage(hass, coordinator, entry)])

    # A floor that was deleted from Home Assistant takes its map with it.
    registry = er.async_get(hass)
    for known in er.async_entries_for_config_entry(registry, entry.entry_id):
        if (
            known.domain == "image"
            and known.unique_id.startswith(FLOOR_MAP_UNIQUE_ID)
            and coordinator.fr.async_get_floor(known.unique_id.removeprefix(FLOOR_MAP_UNIQUE_ID)) is None
        ):
            registry.async_remove(known.entity_id)

    added: set[str] = set()

    @callback
    def add_floor_maps() -> None:
        new = [floor for floor in coordinator.map_floors_with_own_map() if floor.floor_id not in added]
        if new:
            added.update(floor.floor_id for floor in new)
            async_add_entities(BermudaFloorMapImage(hass, coordinator, entry, floor.floor_id) for floor in new)

    add_floor_maps()
    entry.async_on_unload(coordinator.async_add_listener(add_floor_maps))


def _moved(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """Whether the map changed enough since it was last drawn to be drawn again."""
    if any(before.get(key) != after.get(key) for key in ("proxies", "pairs", "background", "walls", "floor")):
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
    _floor_id: str | None = None  # the floor this is the map of; None is the whole house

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
        self._redraw(self.coordinator.map_snapshot(self._floor_id))

    @property
    def unique_id(self) -> str:
        """One whole-house map per Bermuda."""
        return MAP_UNIQUE_ID

    def _redraw(self, snapshot: dict[str, Any]) -> None:
        self._drawn = snapshot
        self._drawn_stamp = monotonic_time_coarse()
        if self._floor_id is None:
            background = self.coordinator.map_background
        else:
            background = self.coordinator.map_floor_backgrounds.get(self._floor_id)
        self._svg = render_svg(snapshot, background.href if background else None).encode()
        self._attr_image_last_updated = dt_util.utcnow()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Redraw when the map changed enough, and not too often."""
        if monotonic_time_coarse() - self._drawn_stamp < REDRAW_EVERY:
            return
        snapshot = self.coordinator.map_snapshot(self._floor_id)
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
                {
                    key: proxy[key]
                    for key in ("name", "area", "floor", "x", "y", "pinned", "other_floor")
                    if key in proxy
                }
                for proxy in self._drawn.get("proxies", ())
            ],
            "devices": [
                {key: device[key] for key in ("name", "area", "floor", "x", "y", "error")}
                for device in self._drawn.get("devices", ())
            ],
        }


class BermudaFloorMapImage(BermudaMapImage):
    """
    One floor's map: that floor's plan image, and only the devices whose room is on that floor.

    Proxies on other floors are still drawn, faintly: they help to place this floor's devices.
    """

    _attr_translation_key = "map_floor"

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: BermudaDataUpdateCoordinator,
        config_entry: BermudaConfigEntry,
        floor_id: str,
    ) -> None:
        """Name the map after its floor."""
        self._floor_id = floor_id
        floor = coordinator.fr.async_get_floor(floor_id)
        self._attr_translation_placeholders = {"floor": floor.name if floor else floor_id}
        super().__init__(hass, coordinator, config_entry)

    @property
    def unique_id(self) -> str:
        """One map per floor."""
        return f"{FLOOR_MAP_UNIQUE_ID}{self._floor_id}"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The floor's positions as numbers, with which floor this is."""
        return {"floor": self._drawn.get("floor"), **super().extra_state_attributes}
