"""
The map's settings as screens in the options flow (Configure, Map).

Everything here can also be done with the ``bermuda.*`` map actions; these screens are the same
things without writing YAML:

* **Pin proxies**: type where each proxy really is (``x, y`` in metres, read off the metre marks
  on the map picture) and the plan is moved, turned and scaled to match.
* **Floor plan**: an image to draw the map on, and how wide it is in real life.
* **Measure again**: forget the proxy-to-proxy distances after a proxy was moved.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, cast

import voluptuous as vol
from homeassistant.config_entries import OptionsFlow
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    TextSelector,
)

from .const import CONF_MAP_BACKGROUND, CONF_MAP_MIRROR, CONF_MAP_PINS
from .map_background import MAX_WIDTH_METRES, MIN_WIDTH_METRES, BackgroundError, background_setting

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigFlowResult

    from .bermuda_device import BermudaDevice
    from .coordinator import BermudaDataUpdateCoordinator

EVERY_PROXY = "all"
_PLACE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*[,;\s]\s*(-?\d+(?:\.\d+)?)\s*$")


def parse_place(text: str) -> tuple[float, float] | None:
    """``"3.2, 4"`` (or ``3.2 4``) as a pair of metres; None when it is not two numbers."""
    match = _PLACE.match(text)
    return (round(float(match[1]), 2), round(float(match[2]), 2)) if match else None


class MapFlowMixin(OptionsFlow):
    """Map steps; the options-flow handler subclasses this and provides the helpers used here."""

    if TYPE_CHECKING:

        @property
        def options(self) -> dict[str, Any]:
            """Provided by the handler (a working copy of the entry's options)."""
            ...

        @staticmethod
        def _list_selector(options: list[SelectOptionDict], *, multiple: bool = True) -> SelectSelector:
            """Provided by the handler."""
            ...

        async def _update_options(self) -> ConfigFlowResult:
            """Provided by the handler (saves ``options`` and closes the flow)."""
            ...

        async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
            """Provided by the handler (the main menu)."""
            ...

    @property
    def _map_coordinator(self) -> BermudaDataUpdateCoordinator:
        return cast("BermudaDataUpdateCoordinator", self.config_entry.runtime_data.coordinator)

    def _map_proxies(self) -> list[tuple[str, BermudaDevice]]:
        """Every proxy with the label it is shown under, in label order."""
        labelled: dict[str, BermudaDevice] = {}
        for proxy in sorted(self._map_coordinator.get_scanners, key=lambda p: p.address):
            label = f"{proxy.area_name} ({proxy.name})" if proxy.area_name else str(proxy.name)
            if label in labelled:  # two proxies with one name in one room: tell them apart by address
                label = f"{label} {proxy.address}"
            labelled[label] = proxy
        return sorted(labelled.items(), key=lambda item: item[0].casefold())

    def _map_status_text(self) -> str:
        """What the map has to go on, for the menu's description."""
        coordinator = self._map_coordinator
        snapshot = coordinator.map_snapshot()
        places = {proxy["address"]: proxy for proxy in snapshot["proxies"]}
        lines = ["**Proxies**"]
        for label, proxy in self._map_proxies():
            place = places.get(proxy.address, {})
            if place.get("x") is None:
                where = "not placed yet"
            else:
                how = "pinned" if place.get("pinned") else "placed by Bermuda"
                where = f"{place['x']:g}, {place['y']:g} ({how})"
            lines.append(f"- {label}: {where}")
        if len(lines) == 1:
            lines.append("- none found yet")
        lines.append("\n**Distances between proxies**")
        for pair in snapshot["pairs"]:
            measured = f"{pair['metres']:.1f} m" if pair["metres"] is not None else "still measuring"
            lines.append(f"- {pair['a']} to {pair['b']}: {measured} ({pair['samples']} samples)")
        if not snapshot["pairs"]:
            lines.append("- none yet: they fill in as Bluetooth devices pass close to each proxy")
        setting = background_setting(self.options.get(CONF_MAP_BACKGROUND))
        if setting is None:
            plan = "none"
        elif coordinator.map_background_problem:
            plan = f"`{setting[0]}` is not shown. {coordinator.map_background_problem}"
        else:
            plan = f"`{setting[0]}`, {setting[1]:g} m wide"
        lines.append(f"\n**Floor plan**: {plan}")
        return "\n".join(lines)

    async def async_step_map(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Map menu."""
        return self.async_show_menu(
            step_id="map",
            menu_options=["map_pins", "map_background", "map_reset"],
            description_placeholders={"status": self._map_status_text()},
        )

    # --- pins ---------------------------------------------------------------

    async def async_step_map_pins(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """One box per proxy: where it really is, or empty to let Bermuda place it."""
        coordinator = self._map_coordinator
        proxies = self._map_proxies()
        if not proxies:
            return self.async_abort(reason="no_proxies")
        pins = coordinator.map_pins()
        errors: dict[str, str] = {}
        if user_input is not None:
            known = {proxy.address for _label, proxy in proxies}
            # A pin for a proxy that is not around just now (unplugged, say) is kept.
            new = {address: list(place) for address, place in pins.items() if address not in known}
            for label, proxy in proxies:
                text = str(user_input.get(label) or "").strip()
                if not text:
                    continue
                place = parse_place(text)
                if place is None:
                    errors["base"] = "map_pin_format"
                    break
                new[proxy.address] = list(place)
            if not errors:
                self.options[CONF_MAP_PINS] = new
                self.options[CONF_MAP_MIRROR] = bool(user_input.get("mirror", False))
                return await self._update_options()
        schema: dict[Any, Any] = {}
        for label, proxy in proxies:
            shown = (user_input or {}).get(label)
            if shown is None and proxy.address in pins:
                shown = f"{pins[proxy.address][0]:g}, {pins[proxy.address][1]:g}"
            schema[vol.Optional(label, description={"suggested_value": shown})] = TextSelector()
        schema[vol.Optional("mirror", default=bool(self.options.get(CONF_MAP_MIRROR, False)))] = BooleanSelector()
        return self.async_show_form(
            step_id="map_pins",
            data_schema=vol.Schema(schema),
            description_placeholders={"status": self._map_status_text()},
            errors=errors or None,
        )

    # --- floor plan ---------------------------------------------------------

    async def async_step_map_background(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The floor plan image and its real-life width; an empty path removes it."""
        coordinator = self._map_coordinator
        errors: dict[str, str] = {}
        problem = ""
        if user_input is not None:
            path = str(user_input.get("path") or "").strip()
            if not path:
                self.options.pop(CONF_MAP_BACKGROUND, None)
                return await self._update_options()
            if user_input.get("width") is None:
                errors["base"] = "map_background_width"
            else:
                width = round(float(user_input["width"]), 2)
                x = round(float(user_input.get("x") or 0.0), 2)
                y = round(float(user_input.get("y") or 0.0), 2)
                try:
                    await self.hass.async_add_executor_job(
                        coordinator._map_read_background,  # noqa: SLF001 (the same check the action makes)
                        path,
                        width,
                        x,
                        y,
                    )
                except BackgroundError as err:
                    errors["base"], problem = "map_background_bad", str(err)
                else:
                    self.options[CONF_MAP_BACKGROUND] = {"path": path, "width": width, "x": x, "y": y}
                    return await self._update_options()
        saved = background_setting(self.options.get(CONF_MAP_BACKGROUND))
        shown = user_input or (dict(zip(("path", "width", "x", "y"), saved, strict=True)) if saved else {})

        def metres(lowest: float, highest: float) -> NumberSelector:
            return NumberSelector(
                NumberSelectorConfig(
                    min=lowest, max=highest, step="any", mode=NumberSelectorMode.BOX, unit_of_measurement="m"
                )
            )

        return self.async_show_form(
            step_id="map_background",
            data_schema=vol.Schema(
                {
                    vol.Optional("path", description={"suggested_value": shown.get("path")}): TextSelector(),
                    vol.Optional("width", description={"suggested_value": shown.get("width")}): metres(
                        MIN_WIDTH_METRES, MAX_WIDTH_METRES
                    ),
                    vol.Optional("x", default=shown.get("x") or 0.0): metres(-MAX_WIDTH_METRES, MAX_WIDTH_METRES),
                    vol.Optional("y", default=shown.get("y") or 0.0): metres(-MAX_WIDTH_METRES, MAX_WIDTH_METRES),
                }
            ),
            description_placeholders={"problem": problem},
            errors=errors or None,
        )

    # --- measure again ------------------------------------------------------

    async def async_step_map_reset(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Forget the collected distances: one proxy's (it was moved) or all of them."""
        if user_input is not None:
            which = user_input.get("proxy") or EVERY_PROXY
            await self._map_coordinator.map_forget(None if which == EVERY_PROXY else which)
            return await self.async_step_init()
        options = [SelectOptionDict(value=EVERY_PROXY, label="Every proxy (start the whole plan again)")]
        options += [SelectOptionDict(value=proxy.address, label=label) for label, proxy in self._map_proxies()]
        return self.async_show_form(
            step_id="map_reset",
            data_schema=vol.Schema(
                {vol.Required("proxy", default=EVERY_PROXY): self._list_selector(options, multiple=False)}
            ),
        )
