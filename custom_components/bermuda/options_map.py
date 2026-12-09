"""
The map's settings as screens in the options flow (Configure, Map).

Everything here can also be done with the ``bermuda.*`` map actions; these screens are the same
things without writing YAML:

* **Pin proxies**: type where each proxy really is (``x, y`` in meters, read off the meter marks
  on the map picture) and the plan is moved, turned and scaled to match.
* **Floor plan**: an image to draw the map on, and how wide it is in real life: one for the
  whole-house map, and one for each floor's own map.
* **Scanned floor plan**: the walls and rooms from a room-scanning app's export (an FML file),
  drawn on each floor's map, and which Home Assistant floor each scanned floor is.
* **Height between floors**: what is taken out of a distance measured from one floor to another.
* **Measure again**: forget the proxy-to-proxy distances after a proxy was moved.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, cast

import voluptuous as vol
from homeassistant.components.file_upload import process_uploaded_file
from homeassistant.config_entries import OptionsFlow
from homeassistant.helpers.selector import (
    BooleanSelector,
    FileSelector,
    FileSelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    TextSelector,
)

from .const import (
    CONF_MAP_BACKGROUND,
    CONF_MAP_FLOOR_BACKGROUNDS,
    CONF_MAP_FLOOR_HEIGHT,
    CONF_MAP_MIRROR,
    CONF_MAP_PINS,
    CONF_MAP_WALLS,
)
from .coordinator_map import MAX_FLOOR_HEIGHT, MIN_FLOOR_HEIGHT
from .map_background import MAX_WIDTH_METERS, MIN_WIDTH_METERS, BackgroundError, background_setting
from .map_walls import ScannedFloor, WallsError, check_size

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigFlowResult

    from .bermuda_device import BermudaDevice
    from .coordinator import BermudaDataUpdateCoordinator

EVERY_PROXY = "all"
LEAVE_OUT = "leave_out"  # a scanned floor that is no floor of the home (or not wanted on the map)
MOVE_BY = ": move by x, y"  # after a scanned floor's name: the box that shifts it
_PLACE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*[,;\s]\s*(-?\d+(?:\.\d+)?)\s*$")


def parse_place(text: str) -> tuple[float, float] | None:
    """``"3.2, 4"`` (or ``3.2 4``) as a pair of meters; None when it is not two numbers."""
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

    _map_floor_id: str | None = None  # the floor picked on the "one floor's plan" screen
    _map_walls_path: str = ""  # the scanned plan just read on its screen, to be paired with floors on the next
    _map_walls_scan: tuple[ScannedFloor, ...] = ()
    _map_walls_upload: bytes | None = None  # the file itself, when it was uploaded: kept once the floors are settled

    @property
    def _map_coordinator(self) -> BermudaDataUpdateCoordinator:
        return cast("BermudaDataUpdateCoordinator", self.config_entry.runtime_data.coordinator)

    def _map_proxies(self) -> list[tuple[str, BermudaDevice]]:
        """Every proxy with the label it is shown under, in label order."""
        labeled: dict[str, BermudaDevice] = {}
        for proxy in sorted(self._map_coordinator.get_scanners, key=lambda p: p.address):
            label = f"{proxy.area_name} ({proxy.name})" if proxy.area_name else str(proxy.name)
            if label in labeled:  # two proxies with one name in one room: tell them apart by address
                label = f"{label} {proxy.address}"
            labeled[label] = proxy
        return sorted(labeled.items(), key=lambda item: item[0].casefold())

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
            measured = f"{pair['meters']:.1f} m" if pair["meters"] is not None else "still measuring"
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
        scan = coordinator.map_walls_setting()
        if scan is None:
            plan = "none"
        elif coordinator.map_walls_problem:
            plan = f"`{scan[0]}` is not shown. {coordinator.map_walls_problem}"
        else:
            used = {floor.name for floor in coordinator.map_walls.values()}
            unused = [floor.name for floor in coordinator.map_walls_scan if floor.name not in used]
            plan = f"`{scan[0]}`, {len(used)} of its {len(coordinator.map_walls_scan)} floors drawn"
            if unused:
                plan += f" ({', '.join(unused)} left out: no floor of your home was matched to it)"
        lines.append(f"\n**Scanned floor plan**: {plan}")
        floors = coordinator.map_floors()
        if floors:
            floor_plans = coordinator.map_floor_settings()
            lines.append(f"\n**Floors** ({coordinator.map_floor_height():g} m from one to the next)")
            for floor in floors:
                level = f"level {floor.level}" if floor.level is not None else "no level set in Home Assistant"
                drawn = coordinator.map_walls.get(floor.floor_id)
                if drawn is not None and floor.floor_id not in floor_plans:
                    plan = f"scanned as '{drawn.name}', {len(drawn.rooms)} room{'s' if len(drawn.rooms) != 1 else ''}"
                elif floor.floor_id not in floor_plans:
                    plan = "no floor plan of its own"
                elif floor.floor_id in coordinator.map_floor_background_problems:
                    problem = coordinator.map_floor_background_problems[floor.floor_id]
                    plan = f"`{floor_plans[floor.floor_id][0]}` is not shown. {problem}"
                else:
                    plan = f"`{floor_plans[floor.floor_id][0]}`, {floor_plans[floor.floor_id][1]:g} m wide"
                lines.append(f"- {floor.name} ({level}): {plan}")
            if len(floors) > 1 and any(floor.level is None for floor in floors):
                lines.append(
                    "\nGive every floor a level (Settings, Areas, edit the floor): without one Bermuda "
                    "cannot tell how far apart two floors are."
                )
        return "\n".join(lines)

    async def async_step_map(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Map menu."""
        return self.async_show_menu(
            step_id="map",
            menu_options=["map_pins", "map_walls", "map_background", "map_floor", "map_floor_height", "map_reset"],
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
                coordinator.map_pins_given(new)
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
        """The whole-house map's floor plan image and its real-life width; an empty path removes it."""
        return await self._map_background_form("map_background", user_input, None)

    async def async_step_map_floor(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick the floor whose own plan image is to be set."""
        coordinator = self._map_coordinator
        floors = sorted(
            coordinator.fr.async_list_floors(),
            key=lambda floor: (floor.level is None, floor.level or 0, floor.name.casefold()),
        )
        if not floors:
            return self.async_abort(reason="no_floors")
        if user_input is not None:
            self._map_floor_id = user_input["floor"]
            return await self.async_step_map_floor_background()
        floor_plans = coordinator.map_floor_settings()
        options = [
            SelectOptionDict(
                value=floor.floor_id,
                label=f"{floor.name} ({floor_plans[floor.floor_id][0]})"
                if floor.floor_id in floor_plans
                else floor.name,
            )
            for floor in floors
        ]
        return self.async_show_form(
            step_id="map_floor",
            data_schema=vol.Schema(
                {vol.Required("floor", default=floors[0].floor_id): self._list_selector(options, multiple=False)}
            ),
        )

    async def async_step_map_floor_background(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """One floor's own plan image, shown on that floor's map."""
        return await self._map_background_form("map_floor_background", user_input, self._map_floor_id)

    async def _map_background_form(
        self, step_id: str, user_input: dict[str, Any] | None, floor_id: str | None
    ) -> ConfigFlowResult:
        """A floor plan image and its real-life width, for the whole house or one floor; an empty path removes it."""
        coordinator = self._map_coordinator
        floor_plans = dict(self.options.get(CONF_MAP_FLOOR_BACKGROUNDS) or {})
        errors: dict[str, str] = {}
        problem = ""
        if user_input is not None:
            path = str(user_input.get("path") or "").strip()
            if not path:
                if floor_id is None:
                    self.options.pop(CONF_MAP_BACKGROUND, None)
                else:
                    floor_plans.pop(floor_id, None)
                    self.options[CONF_MAP_FLOOR_BACKGROUNDS] = floor_plans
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
                    setting = {"path": path, "width": width, "x": x, "y": y}
                    if floor_id is None:
                        self.options[CONF_MAP_BACKGROUND] = setting
                    else:
                        self.options[CONF_MAP_FLOOR_BACKGROUNDS] = floor_plans | {floor_id: setting}
                    return await self._update_options()
        saved = background_setting(
            self.options.get(CONF_MAP_BACKGROUND) if floor_id is None else floor_plans.get(floor_id)
        )
        shown = user_input or (dict(zip(("path", "width", "x", "y"), saved, strict=True)) if saved else {})

        def meters(lowest: float, highest: float) -> NumberSelector:
            return NumberSelector(
                NumberSelectorConfig(
                    min=lowest, max=highest, step="any", mode=NumberSelectorMode.BOX, unit_of_measurement="m"
                )
            )

        floor = coordinator.fr.async_get_floor(floor_id) if floor_id else None
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(
                {
                    vol.Optional("path", description={"suggested_value": shown.get("path")}): TextSelector(),
                    vol.Optional("width", description={"suggested_value": shown.get("width")}): meters(
                        MIN_WIDTH_METERS, MAX_WIDTH_METERS
                    ),
                    vol.Optional("x", default=shown.get("x") or 0.0): meters(-MAX_WIDTH_METERS, MAX_WIDTH_METERS),
                    vol.Optional("y", default=shown.get("y") or 0.0): meters(-MAX_WIDTH_METERS, MAX_WIDTH_METERS),
                }
            ),
            description_placeholders={"problem": problem, "floor": floor.name if floor else ""},
            errors=errors or None,
        )

    # --- scanned floor plan -------------------------------------------------

    def _map_read_upload(self, file_id: str) -> tuple[str, bytes]:
        """The name and content of a file just uploaded in the dialog. Blocking: run it in the executor."""
        with process_uploaded_file(self.hass, file_id) as file:
            check_size(file.name, file.stat().st_size)
            return file.name, file.read_bytes()

    async def async_step_map_walls(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The scanned floor plan (an FML file), uploaded or named by its path; neither removes it."""
        coordinator = self._map_coordinator
        errors: dict[str, str] = {}
        problem = ""
        if user_input is not None:
            path = str(user_input.get("path") or "").strip()
            upload = user_input.get("upload")
            if not path and not upload:
                self.options.pop(CONF_MAP_WALLS, None)
                return await self._update_options()
            content: bytes | None = None
            try:
                if upload:
                    name, sent = await self.hass.async_add_executor_job(self._map_read_upload, upload)
                    path, scan = coordinator.map_walls_upload(name, sent)
                    content = sent
                else:
                    scan = await self.hass.async_add_executor_job(
                        coordinator._map_read_walls,  # noqa: SLF001 (the same check the action makes)
                        path,
                    )
            except WallsError as err:
                errors["base"], problem = "map_walls_bad", str(err)
            else:
                self._map_walls_path, self._map_walls_scan, self._map_walls_upload = path, tuple(scan), content
                return await self.async_step_map_walls_floors()
        saved = coordinator.map_walls_setting()
        shown = (user_input or {}).get("path") or (saved[0] if saved else None)
        return self.async_show_form(
            step_id="map_walls",
            data_schema=vol.Schema(
                {
                    vol.Optional("upload"): FileSelector(FileSelectorConfig(accept=".fml,application/json")),
                    vol.Optional("path", description={"suggested_value": shown}): TextSelector(),
                }
            ),
            description_placeholders={"problem": problem},
            errors=errors or None,
        )

    async def async_step_map_walls_floors(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Which floor of the home each scanned floor is, and how far to move it."""
        coordinator = self._map_coordinator
        path, scan = self._map_walls_path, list(self._map_walls_scan)
        floors = sorted(
            coordinator.fr.async_list_floors(),
            key=lambda floor: (floor.level is None, floor.level or 0, floor.name.casefold()),
        )
        if not floors:
            return self.async_abort(reason="no_floors")
        # The same file read again (after scanning more rooms, say) starts from what was settled before.
        saved = coordinator.map_walls_setting()
        same = saved is not None and saved[0] == path
        chosen = {name: value for name, value in saved[1].items() if value[0]} if saved and same else {}
        assigned = coordinator.map_walls_assign(scan, chosen)
        # Which area a room was said to be (the action's ``rooms``) stays too, for the rooms the scan still has.
        rooms = {
            floor.name: {
                room: area
                for room, area in coordinator.map_walls_rooms().get(floor.name, {}).items()
                if same and any(one.name == room for one in floor.rooms)
            }
            for floor in scan
        }
        rooms = {floor: said for floor, said in rooms.items() if said}
        errors: dict[str, str] = {}
        if user_input is not None:
            new: dict[str, dict[str, Any]] = {}
            for floor in scan:
                floor_id = user_input.get(floor.name) or LEAVE_OUT
                place = parse_place(str(user_input.get(f"{floor.name}{MOVE_BY}") or "0, 0"))
                if place is None:
                    errors["base"] = "map_pin_format"
                    break
                if floor_id != LEAVE_OUT and any(other["floor"] == floor_id for other in new.values()):
                    errors["base"] = "map_walls_same_floor"
                    break
                new[floor.name] = {"floor": None if floor_id == LEAVE_OUT else floor_id, "x": place[0], "y": place[1]}
            if not errors:
                if self._map_walls_upload is not None:
                    await self.hass.async_add_executor_job(
                        coordinator._map_keep_upload,  # noqa: SLF001 (as the action does)
                        self._map_walls_upload,
                    )
                corner = coordinator.map_walls_kept_corner(path, scan)
                saved = coordinator.map_walls_setting()
                if saved is not None and saved[0] == path:
                    # The same scan with a floor moved: its pins, fixed devices and spots go with it.
                    given = {name: (floor["floor"], floor["x"], floor["y"]) for name, floor in new.items()}
                    self.options.update(coordinator.map_floors_given(given))
                self.options[CONF_MAP_WALLS] = {"path": path, "floors": new, "corner": corner} | (
                    {"rooms": rooms} if rooms else {}
                )
                return await self._update_options()
        options = [SelectOptionDict(value=floor.floor_id, label=floor.name) for floor in floors]
        options.append(SelectOptionDict(value=LEAVE_OUT, label="Leave this floor out"))
        schema: dict[Any, Any] = {}
        found = []
        for floor, report in zip(scan, coordinator.map_walls_report(scan, assigned, rooms), strict=True):
            floor_id, x, y = assigned[floor.name]
            picked = (user_input or {}).get(floor.name) or floor_id or LEAVE_OUT
            moved = (user_input or {}).get(f"{floor.name}{MOVE_BY}") or f"{x:g}, {y:g}"
            schema[vol.Required(floor.name, default=picked)] = self._list_selector(options, multiple=False)
            schema[vol.Optional(f"{floor.name}{MOVE_BY}", description={"suggested_value": moved})] = TextSelector()
            are = [*report["rooms"], *(f"{room} (your {area})" for room, area in report["rooms_as"].items())]
            line = f"- **{floor.name}**: rooms that are areas of yours: {', '.join(are) or 'none'}"
            if report["rooms_not_areas"]:
                line += f"; other rooms: {', '.join(report['rooms_not_areas'])}"
            found.append(line)
        return self.async_show_form(
            step_id="map_walls_floors",
            data_schema=vol.Schema(schema),
            description_placeholders={"found": "\n".join(found)},
            errors=errors or None,
        )

    # --- height between floors ----------------------------------------------

    async def async_step_map_floor_height(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """How far one floor is above the next."""
        if user_input is not None:
            self.options[CONF_MAP_FLOOR_HEIGHT] = round(float(user_input["height"]), 2)
            return await self._update_options()
        return self.async_show_form(
            step_id="map_floor_height",
            data_schema=vol.Schema(
                {
                    vol.Required("height", default=self._map_coordinator.map_floor_height()): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_FLOOR_HEIGHT,
                            max=MAX_FLOOR_HEIGHT,
                            step=0.05,
                            mode=NumberSelectorMode.BOX,
                            unit_of_measurement="m",
                        )
                    )
                }
            ),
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
