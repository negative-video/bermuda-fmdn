"""
The map, mixed into the coordinator: where the proxies are, and where each tracked device is.

Each update cycle this

1. **collects proxy-to-proxy distances** from whatever Bluetooth devices happen to be right
   beside a proxy (see ``map_layout``), saved across restarts;
2. now and then **redraws the plan** of the proxies from those distances, then moves it onto
   any pins the user set;
3. **locates every tracked device** on that plan from the distances the proxies measure to it
   (see ``position``), with an error radius.

A floor plan image can be put behind the picture (see ``map_background``).

**Floors.** Positions are worked out on one plan for the whole house: a proxy on another floor
still helps, with the height between the floors taken out of its distance. What differs per floor
is the *picture*: ``map_snapshot(floor_id)`` is one floor's map, holding only the devices whose
room is on that floor and that floor's own plan image, with the proxies on other floors marked so
they can be drawn faintly. The whole-house map (no ``floor_id``) keeps drawing everything.

**Rooms.** On a scanned plan a device is drawn inside the room Bermuda has it in (``map_dot``):
the map and the area sensor never disagree about the room.

**A scanned floor plan.** Instead of (or as well as) a picture, a floor's map can be drawn on the
walls and rooms read from a room-scanning app's export (see ``map_walls``). One file holds every
floor; each of its floors is paired with a Home Assistant floor, by its room names unless the user
says otherwise.

**Proxies that hear nothing.** A placed proxy that is listening and does not hear a device also
says where it is not (``_map_silent``, see ``position.Silent``). How much that is worth rests on
how often each proxy hears each tracked device (``reception``), which the ``reception`` action
also reports, with how each proxy does against the best of them.

Nothing here changes a device's Area: the room logic stays in charge of rooms, and the map is an
extra. Until the proxies have heard enough to be placed (or been pinned), devices simply have
no position.
"""

from __future__ import annotations

import logging
import math
from functools import partial
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, Any, cast

import voluptuous as vol
from bluetooth_data_tools import monotonic_time_coarse
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import (
    CONF_ATTENUATION,
    CONF_MAP_BACKGROUND,
    CONF_MAP_FLOOR_BACKGROUNDS,
    CONF_MAP_FLOOR_HEIGHT,
    CONF_MAP_MIRROR,
    CONF_MAP_PINS,
    CONF_MAP_PLACED,
    CONF_MAP_WALLS,
    CONF_REF_POWER,
    CONF_RSSI_OFFSETS,
    DEFAULT_ATTENUATION,
    DEFAULT_MAP_FLOOR_HEIGHT,
    DEFAULT_REF_POWER,
    DOMAIN,
)
from .coordinator_map_known import PIN_MOVED_METERS, BermudaMapKnownMixin
from .map_background import Background, BackgroundError, background_setting, load_background
from .map_layout import MIN_SEPARATION, PairDistances, apply_pins, lay_out
from .map_walls import ScannedFloor, WallsError, check_size, load_walls, match_floor, matched_rooms, parse_fml, plain
from .position import SILENT_SURE, Fix, PositionTracker, Reading, Silent, reading_sigma
from .position_grid import FloorGrids, Placed, floor_grids
from .reception import BETWEEN_GAPS, ReceptionLog
from .rssi_window import STEADY_DB, scatter_db, steady_db
from .util import rssi_to_meters

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse
    from homeassistant.helpers.area_registry import AreaEntry, AreaRegistry
    from homeassistant.helpers.floor_registry import FloorEntry, FloorRegistry

    from . import BermudaConfigEntry
    from .bermuda_advert import BermudaAdvert
    from .bermuda_device import BermudaDevice

_LOGGER = logging.getLogger(__name__)

MAP_STORAGE_KEY = "bermuda_map"
MAP_STORAGE_VERSION = 1
MAP_SAVE_DELAY = 120.0  # seconds: new samples trickle in constantly, so writes are batched
FRESH_SECONDS = 15.0  # a proxy's reading older than this says nothing about where the device is now
BESIDE_METERS = 1.5  # a device this close to a proxy stands in for the proxy itself
SAMPLE_EVERY = 10.0  # seconds between the first samples from one device beside one proxy...
SAMPLE_SLOWEST = 3600.0  # ...doubling each time up to this, so a device that never moves cannot drown out the rest
PLAN_EVERY = 30.0  # seconds between redrawing the proxies' plan
MIN_FLOOR_HEIGHT, MAX_FLOOR_HEIGHT = 2.0, 6.0  # meters from one floor to the next: what a setting may say
UPLOADED = "uploaded:"  # how a scan's saved path starts when the file was uploaded (Bermuda keeps its own copy)
UPLOAD_FILE = "bermuda.scanned_floor_plan.fml"  # that copy, in Home Assistant's .storage folder
LOCATE_EVERY = 2.0  # seconds between two fixes of the same device
STAY_SECONDS = 60.0  # a device that has kept to one place this long is lying there, not passing through
LOCATE_BUDGET = 0.03  # seconds a cycle may spend on fixes; devices left over go first next cycle
# A proxy that has reported nothing at all, of any device, for this long may be offline or not
# scanning: its silence says nothing. Shorter than a reading lasts (FRESH_SECONDS): a proxy must be
# seen to listen now for what it does not hear to count.
LISTENING_SECONDS = 10.0
AROUND_SECONDS = 30.0  # a proxy heard from within this long was there when a spot was made (see ``map_listening``)
SILENT_LEAST = 0.2  # a proxy this unsure it would have heard the device is left out of the fix
FLOOR_EVERY = 60.0  # seconds between working out the weakest signal each proxy still reports
FLOOR_DBM = -95.0  # that weakest signal, until a proxy has reported enough to show its own
FLOOR_MIN_ADVERTS = 10  # devices a proxy must be hearing before its own weakest signal is believed
FLOOR_LOWEST, FLOOR_HIGHEST = -100.0, -85.0  # dBm: what a proxy's weakest signal may come out as
REACH_MIN, REACH_MAX = 1.0, 40.0  # meters: what a proxy's reach for a device may come out as
RECEPTION_TRIM_EVERY = 60.0  # seconds between clearing old hearings out of the reception log
GRID_EVERY = 30.0  # seconds between looking whether the scanned floors' grids still match the plan and the pins
MODEL_EVERY = 600.0  # seconds between working the wall model out again from the known places
GRID_STEP = 0.25  # meters: a proxy that moved on the plan by less than this keeps its floor's grid
PINS_ENOUGH = 3  # with this many proxies pinned, devices are placed from the pinned ones alone


def proxy_reading(
    advert: BermudaAdvert,
    place: tuple[float, float],
    rise: float,
    now: float,
    *,
    other_floor: bool,
    louder_db: float = 0.0,
    steady: float = STEADY_DB,
    between: float = 0.0,
) -> Reading:
    """
    One proxy's reading of a device, as the position solver wants it.

    The distance is the one its level over the last seconds stands for (``BermudaAdvert.level_distance``).
    How far off that distance may be goes with it: a proxy that heard the device once, or last
    heard it longer ago than it usually goes between two hearings of it, counts for less than one
    that has just heard it many times (``rssi_window.scatter_db``, ``position.reading_sigma``).

    An advert with a distance and no readings to take a level from (one that was given its distance
    some other way) goes by that distance, with the scatter a reading has when nothing is known of it.

    ``louder_db``: how much louder the device is at 1 m than the setting in use says, where the
    map knows better (its wall model has its own figure for a device at a known place).
    ``steady``: how far off a level stays in this home however long a proxy listens, where the
    wall model has measured that (``rssi_window.steady_db``).
    ``between``: how long this proxy may go without hearing the device and still be between two
    hearings of it (``between_hearings``). A reading is as new as that proxy's readings of the
    device get until then, and its age is counted from there.
    """
    proxy = advert.scanner_address
    louder = 10 ** (louder_db / (10 * cast("float", advert.conf_attenuation))) if louder_db else 1.0
    measured = advert.level_distance(now)
    if measured is None:
        meters = cast("float", advert.rssi_distance) * louder
        return Reading(place[0], place[1], meters, rise, other_floor, proxy=proxy)
    meters, level = measured
    age = max(level.age - between, 0.0)
    sigma = reading_sigma(scatter_db(level, steady), cast("float", advert.conf_attenuation), age, meters)
    return Reading(place[0], place[1], meters * louder, rise, other_floor, sigma, proxy)


def between_hearings(usual_gap: float, stayed: float) -> float:
    """
    How long a proxy may go without hearing a device and still be between two hearings of it.

    ``usual_gap``: the seconds it usually goes (``ReceptionLog.usual_gap``). ``stayed``: how long
    the device has kept to where it is (``PositionTracker.stayed``).

    An old reading counts for less because the device may have moved on since. One that has
    lain where it is for STAY_SECONDS is not on its way anywhere, and if each proxy hears it less
    often than the map places it (every LOCATE_EVERY seconds) there is no newer reading to be
    had: a proxy's reading is then as new as they get for BETWEEN_GAPS of the gaps it has to
    spare. A thermometer that each proxy hears every ten seconds or so had every reading taken
    for stale, the one from the proxy half a meter away most of all, and was drawn 3 m off (a
    real house, 2026-12-08).
    """
    return BETWEEN_GAPS * max(usual_gap - LOCATE_EVERY, 0.0) if stayed >= STAY_SECONDS else 0.0


def _newest_by_proxy(device: BermudaDevice) -> dict[str, BermudaAdvert]:
    """
    Each proxy's newest advert of a device.

    A device that changes its address (a phone, a tag that rotates) has an advert per address and
    proxy. One proxy's two are the same transmitter heard twice, and count as one.
    """
    newest: dict[str, BermudaAdvert] = {}
    for advert in device.adverts.values():
        other = newest.get(advert.scanner_address)
        if other is None or (advert.stamp or 0.0) > (other.stamp or 0.0):
            newest[advert.scanner_address] = advert
    return newest


class BermudaMapMixin(BermudaMapKnownMixin):
    """Lay the proxies out on a plan and put the tracked devices on it."""

    # Class-level default so a coordinator that skipped __init__ (as some tests build) stays inert.
    _map_ready: bool = False

    if TYPE_CHECKING:
        # Provided by BermudaDataUpdateCoordinator.
        hass: HomeAssistant
        ar: AreaRegistry
        fr: FloorRegistry
        options: dict[str, Any]
        devices: dict[str, BermudaDevice]
        _scanners: set[BermudaDevice]

        config_entry: BermudaConfigEntry

        def _require_device(self, value: str) -> BermudaDevice: ...
        def _update_options(self, **changes: Any) -> None: ...
        def async_update_listeners(self) -> None: ...  # noqa: D102
        def forget_scanner(self, address: str) -> bool: ...  # noqa: D102

    def _map_init(self, hass: HomeAssistant, entry: BermudaConfigEntry) -> None:
        """Set up the store (loaded in the background), bookkeeping and the ``map`` service."""
        from homeassistant.helpers.storage import Store  # noqa: PLC0415 (lazy, like the other stores)

        self.map_pairs = PairDistances()
        self.map_plan: dict[str, tuple[float, float]] = {}  # proxy address -> (x, y) in meters
        self.map_fixes: dict[str, Fix] = {}  # tracked device address -> where it is
        self.map_background: Background | None = None  # the floor plan image, once read
        self.map_background_problem: str | None = None  # why the saved image could not be used
        self.map_floor_backgrounds: dict[str, Background] = {}  # floor id -> that floor's own plan image
        self.map_floor_background_problems: dict[str, str] = {}  # floor id -> why its image could not be used
        self.map_walls: dict[str, ScannedFloor] = {}  # floor id -> that floor's scanned walls and rooms, in place
        self.map_walls_scan: list[ScannedFloor] = []  # every floor of the scan file, as read
        self.map_walls_problem: str | None = None  # why the saved scan could not be used
        self.map_walls_offsets: dict[str, tuple[float, float]] = {}  # floor id -> how far its scan is moved
        self.map_live_saves = 0  # settings saved by the map page that are applied already: no reload for those
        self._map_started = f"{monotonic_time_coarse():.3f}"
        self._map_moves = 0  # times a scanned floor was moved on the map page since this start
        self._map_store: Store[dict[str, Any]] = Store(hass, MAP_STORAGE_VERSION, MAP_STORAGE_KEY)
        self._map_loaded = False
        self._map_trackers: dict[str, PositionTracker] = {}
        # (device, proxy it is beside) -> (last sample time, wait before its next one)
        self._map_sampled: dict[tuple[str, str], tuple[float, float]] = {}
        self._map_plan_next = 0.0
        self._map_located: dict[str, float] = {}  # device address -> when its position was last worked out
        self._map_slots: dict[str, int] = {}  # device address -> its color on the picture, kept while running
        self.reception = ReceptionLog()  # how often each proxy hears each tracked device
        self._reception_trim_next = 0.0
        self._map_floors: dict[str, float] = {}  # proxy address -> the weakest signal (dBm) it still reports
        self._map_floors_next = 0.0
        self._map_grids = FloorGrids()  # each scanned floor cut into squares, for placing devices on it
        self._map_grids_of: tuple[Any, Any] | None = None  # what those were worked out from
        self._map_grids_next = 0.0
        self._map_model_next = 0.0
        self._map_grids_busy = False
        self._known_init(hass)
        entry.async_create_background_task(hass, self._map_load(), "Load Bermuda map", eager_start=True)

        proxy = vol.Required("proxy")
        number = vol.Coerce(float)
        services = [
            ("map", self.service_map, vol.Schema({}), SupportsResponse.ONLY),
            ("reception", self.service_reception, vol.Schema({}), SupportsResponse.ONLY),
            (
                "pin_proxy",
                self.service_pin_proxy,
                vol.Schema({proxy: cv.string, vol.Required("x"): number, vol.Required("y"): number}),
                SupportsResponse.OPTIONAL,
            ),
            (
                "unpin_proxy",
                self.service_unpin_proxy,
                vol.Schema({vol.Optional("proxy"): cv.string}),
                SupportsResponse.OPTIONAL,
            ),
            (
                "flip_map",
                self.service_flip_map,
                vol.Schema({vol.Optional("mirror"): cv.boolean}),
                SupportsResponse.OPTIONAL,
            ),
            (
                "reset_map",
                self.service_reset_map,
                vol.Schema({vol.Optional("proxy"): cv.string}),
                SupportsResponse.OPTIONAL,
            ),
            (
                "set_map_background",
                self.service_set_map_background,
                vol.Schema(
                    {
                        vol.Optional("path"): cv.string,
                        vol.Optional("width"): number,
                        vol.Optional("x", default=0.0): number,
                        vol.Optional("y", default=0.0): number,
                        vol.Optional("floor"): cv.string,
                    }
                ),
                SupportsResponse.OPTIONAL,
            ),
            (
                "set_map_walls",
                self.service_set_map_walls,
                vol.Schema(
                    {
                        vol.Optional("path"): cv.string,
                        vol.Optional("content"): cv.string,
                        vol.Optional("name"): cv.string,
                        vol.Optional("floors"): {cv.string: vol.Any(None, cv.string)},
                        vol.Optional("offsets"): {cv.string: vol.All([number], vol.Length(min=2, max=2))},
                        vol.Optional("rooms"): {cv.string: {cv.string: vol.Any(None, cv.string)}},
                    }
                ),
                SupportsResponse.OPTIONAL,
            ),
            (
                "set_map_floor_height",
                self.service_set_map_floor_height,
                vol.Schema(
                    {vol.Required("height"): vol.All(number, vol.Range(min=MIN_FLOOR_HEIGHT, max=MAX_FLOOR_HEIGHT))}
                ),
                SupportsResponse.OPTIONAL,
            ),
        ]
        for name, handler, schema, response in services:
            hass.services.async_register(DOMAIN, name, handler, schema, response)  # type: ignore[arg-type]

        async def _unload() -> None:
            for name, *_ in services:
                hass.services.async_remove(DOMAIN, name)
            if self._map_loaded:  # a reload must not lose the samples still waiting to be written
                await self._map_store.async_save(self.map_pairs.to_dict())
                await self._known_save()

        entry.async_on_unload(_unload)
        self._map_ready = True

    async def _map_load(self) -> None:
        """Load the saved proxy-to-proxy samples and read the floor plan images."""
        self.map_pairs.load(await self._map_store.async_load())
        await self._known_load()
        self._map_loaded = True
        setting = background_setting(self.options.get(CONF_MAP_BACKGROUND))
        if setting is not None:
            try:
                self.map_background = await self.hass.async_add_executor_job(self._map_read_background, *setting)
            except BackgroundError as err:
                self.map_background_problem = str(err)
                _LOGGER.warning("The map's floor plan is not shown: %s", err)
        for floor_id, floor_setting in self.map_floor_settings().items():
            try:
                self.map_floor_backgrounds[floor_id] = await self.hass.async_add_executor_job(
                    self._map_read_background, *floor_setting
                )
            except BackgroundError as err:
                self.map_floor_background_problems[floor_id] = str(err)
                _LOGGER.warning("The floor plan of floor '%s' is not shown on its map: %s", floor_id, err)
        saved = self.map_walls_setting()
        if saved is not None:
            try:
                scan = await self.hass.async_add_executor_job(self._map_read_walls, saved[0])
                # Drawn from the corner the scan had when it was imported, however it has grown since.
                corner = self.map_walls_corner()
                self.map_walls_scan = [floor.anchored(corner) for floor in scan] if corner else scan
            except WallsError as err:
                self.map_walls_problem = str(err)
                _LOGGER.warning("The scanned floor plan is not shown: %s", err)
            else:
                assigned = self.map_walls_assign(self.map_walls_scan, saved[1])
                for floor in self.map_walls_scan:
                    home_floor, x, y = assigned[floor.name]
                    if home_floor is not None:
                        self.map_walls[home_floor] = floor.moved(x, y)
                        self.map_walls_offsets[home_floor] = (x, y)
        if saved is None or not saved[0].startswith(UPLOADED):
            # Whatever was uploaded before is no longer the plan: do not keep it around.
            await self.hass.async_add_executor_job(partial(self._map_upload_file().unlink, missing_ok=True))

    def _map_file(self, path: str, error: type[ValueError], example: str) -> Path:
        """
        The file a setting names, if Home Assistant may read it (``error`` is raised when it may not).

        ``/local/plan.png`` is the ``www`` folder (the address the file has in a browser); a path
        that does not start with ``/`` is taken from the configuration folder.
        """
        if path.startswith("/local/"):
            file = Path(self.hass.config.path("www", path.removeprefix("/local/")))
        elif path.startswith("/"):
            file = Path(path)
        else:
            file = Path(self.hass.config.path(path))
        if not self.hass.config.is_allowed_path(str(file)):
            msg = (
                f"Home Assistant is not allowed to read '{file}'. Put the file in the 'www' folder of your "
                f"configuration and give it as /local/{example}."
            )
            raise error(msg)
        return file

    def _map_read_background(self, path: str, width: float, x: float, y: float) -> Background:
        """Read the floor plan image a setting names. Blocking: run it in the executor."""
        return load_background(self._map_file(path, BackgroundError, "your-file.png"), width, x, y)

    def _map_read_walls(self, path: str) -> list[ScannedFloor]:
        """Read the scanned floor plan (an FML file) a setting names. Blocking: run it in the executor."""
        if path.startswith(UPLOADED):
            kept = self._map_upload_file()
            if not kept.is_file():
                msg = f"The uploaded floor plan '{path.removeprefix(UPLOADED)}' is no longer stored. Upload it again."
                raise WallsError(msg)
            return load_walls(kept)
        return load_walls(self._map_file(path, WallsError, "your-home.fml"))

    def _map_upload_file(self) -> Path:
        """Where Bermuda keeps the scanned floor plan that was uploaded to it."""
        from homeassistant.helpers.storage import STORAGE_DIR  # noqa: PLC0415 (lazy, like the stores)

        return Path(self.hass.config.path(STORAGE_DIR, UPLOAD_FILE))

    def map_walls_upload(self, name: str, content: str | bytes) -> tuple[str, list[ScannedFloor]]:
        """
        Check an uploaded scan (an FML file's ``content``): the path it is saved under, and its floors.

        Nothing is kept yet: ``_map_keep_upload`` does that, once the import is certain.
        """
        name = Path(name.strip()).name or "floor-plan.fml"
        check_size(name, len(content))
        return f"{UPLOADED}{name}", parse_fml(content)

    def _map_keep_upload(self, content: str | bytes) -> None:
        """Keep an uploaded scan as Bermuda's own copy. Blocking: run it in the executor."""
        kept = self._map_upload_file()
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_bytes(content.encode() if isinstance(content, str) else content)

    # --- floors -------------------------------------------------------------

    def map_floor_height(self) -> float:
        """Meters from one floor to the next (a setting; 2.8 m unless the user said otherwise)."""
        try:
            height = float(self.options.get(CONF_MAP_FLOOR_HEIGHT, DEFAULT_MAP_FLOOR_HEIGHT))
        except TypeError, ValueError:
            return DEFAULT_MAP_FLOOR_HEIGHT
        return height if MIN_FLOOR_HEIGHT <= height <= MAX_FLOOR_HEIGHT else DEFAULT_MAP_FLOOR_HEIGHT

    def map_floor_settings(self) -> dict[str, tuple[str, float, float, float]]:
        """The saved floor plan of each floor that has its own: floor id -> ``(path, width, x, y)``."""
        raw = self.options.get(CONF_MAP_FLOOR_BACKGROUNDS)
        settings = {}
        for floor_id, value in raw.items() if isinstance(raw, dict) else ():
            setting = background_setting(value)
            if setting is not None:
                settings[str(floor_id)] = setting
        return settings

    def map_walls_setting(self) -> tuple[str, dict[str, tuple[str | None, float, float]]] | None:
        """
        The saved scan: its path, and what was settled for each of its floors.

        Per scanned floor (by its name in the file): the Home Assistant floor it is (None: left
        out) and how far it is moved, in meters.
        """
        raw = self.options.get(CONF_MAP_WALLS)
        if not isinstance(raw, dict) or not raw.get("path"):
            return None
        floors: dict[str, tuple[str | None, float, float]] = {}
        saved = raw.get("floors")
        for name, value in saved.items() if isinstance(saved, dict) else ():
            try:
                floors[str(name)] = (value.get("floor") or None, float(value.get("x", 0.0)), float(value.get("y", 0.0)))
            except AttributeError, TypeError, ValueError:
                continue
        return str(raw["path"]), floors

    def map_walls_corner(self) -> tuple[float, float] | None:
        """The place in the scan file's own coordinates that is (0, 0) on the drawings, if that was saved."""
        raw = self.options.get(CONF_MAP_WALLS)
        corner = raw.get("corner") if isinstance(raw, dict) else None
        try:
            x, y = (float(value) for value in corner or ())
        except TypeError, ValueError:
            return None
        return (x, y) if math.isfinite(x) and math.isfinite(y) else None

    def map_walls_kept_corner(self, path: str, scan: list[ScannedFloor]) -> list[float]:
        """
        The corner to save with a scan that is imported: the one it had before, for the same file.

        After more rooms were scanned the file's top-left corner may be another; keeping the first
        one keeps every wall, pin and fixed device where it was. Another file starts from its own.
        """
        saved = self.map_walls_setting()
        corner = self.map_walls_corner() if saved is not None and saved[0] == path else None
        return list(corner or scan[0].corner)

    def map_walls_rooms(self) -> dict[str, dict[str, str]]:
        """
        The scanned rooms that were said to be an area: scanned floor -> room name -> area id.

        Only rooms whose own name is not their area's ("Master Bedroom" for the area "Bedroom") are in here.
        """
        raw = self.options.get(CONF_MAP_WALLS)
        said = raw.get("rooms") if isinstance(raw, dict) else None
        rooms: dict[str, dict[str, str]] = {}
        for floor, by_room in said.items() if isinstance(said, dict) else ():
            if isinstance(by_room, dict):
                rooms[str(floor)] = {str(room): str(area) for room, area in by_room.items() if area}
        return rooms

    def map_room_area(
        self, floor_id: str, room: str, said: dict[str, dict[str, str]] | None = None
    ) -> AreaEntry | None:
        """
        The area a scanned room on a floor's drawing is: the one it was said to be, else the one with its name.

        An area that was deleted since it was said counts for nothing: the room goes by its name again.
        """
        drawn = self.map_walls.get(floor_id)
        rooms = self.map_walls_rooms() if said is None else said
        area_id = rooms.get(drawn.name, {}).get(room) if drawn is not None else None
        return self._map_named_area(room, area_id)

    def map_dot(self, device: BermudaDevice, fix: Fix) -> tuple[float, float, float]:
        """
        Where a device is drawn: where it was worked out to be, kept inside the room Bermuda has it in.

        Which room a device is in is decided from more than its distances (what the rooms were taught,
        which proxy is nearest), and it is what the area sensor says. A position worked out from the
        distances alone can land the other side of a wall from that, or outside the house. Where the
        device's floor has a scanned plan and its room is drawn on it, the position is then moved to
        the nearest place inside that room. Returns x, y and how far outside the room it was (0: it
        was inside, or there is no such room to go by).
        """
        floor_id = device.floor_id
        drawn = self.map_walls.get(floor_id) if floor_id else None
        if floor_id is None or drawn is None or not device.area_id:
            return fix.x, fix.y, 0.0
        said = self.map_walls_rooms()
        rooms = [
            room
            for room in drawn.rooms
            if (area := self.map_room_area(floor_id, room.name, said)) is not None and area.id == device.area_id
        ]
        if not rooms:
            return fix.x, fix.y, 0.0
        x, y = min(
            (room.nearest_inside(fix.x, fix.y) for room in rooms),
            key=lambda place: math.hypot(place[0] - fix.x, place[1] - fix.y),
        )
        return x, y, math.hypot(x - fix.x, y - fix.y)

    def _map_named_area(self, room: str, area_id: str | None) -> AreaEntry | None:
        """The area with that id, else the one called what the room is called."""
        area = self.ar.async_get_area(area_id) if area_id else None
        return area or next((a for a in self.ar.async_list_areas() if plain(a.name) == plain(room)), None)

    def map_walls_assign(
        self, scan: list[ScannedFloor], chosen: dict[str, tuple[str | None, float, float]]
    ) -> dict[str, tuple[str | None, float, float]]:
        """
        For every floor of a scan: the Home Assistant floor it is, and how far it is moved.

        What the user chose stands; a floor nothing was chosen for is paired by its room names (the
        floor most of them are areas of), else by its own name. A Home Assistant floor has one
        drawing: the first scanned floor paired with it keeps it.
        """
        area_floors = {area.name: area.floor_id for area in self.ar.async_list_areas()}
        floor_names = {floor.name: floor.floor_id for floor in self.fr.async_list_floors()}
        assigned: dict[str, tuple[str | None, float, float]] = {}
        taken: set[str] = set()
        for floor in scan:
            if floor.name in chosen:
                floor_id, x, y = chosen[floor.name]
                if floor_id is not None and self.fr.async_get_floor(floor_id) is None:
                    floor_id = None  # that floor has since been deleted from Home Assistant
            else:
                floor_id, x, y = match_floor(floor, area_floors, floor_names), 0.0, 0.0
            if floor_id in taken:
                floor_id = None
            if floor_id is not None:
                taken.add(floor_id)
            assigned[floor.name] = (floor_id, x, y)
        return assigned

    def map_walls_report(
        self,
        scan: list[ScannedFloor],
        assigned: dict[str, tuple[str | None, float, float]],
        said: dict[str, dict[str, str]] | None = None,
    ) -> list[dict[str, Any]]:
        """
        What a scan holds and where it went, floor by floor, for the action's answer and the settings screen.

        ``said`` is which area each room was said to be (scanned floor -> room -> area id): those
        rooms are listed under ``rooms_as`` with their area's name, the others by whether their own
        name is an area's.
        """
        area_names = [area.name for area in self.ar.async_list_areas()]
        report = []
        for floor in scan:
            floor_id, x, y = assigned[floor.name]
            entry = self.fr.async_get_floor(floor_id) if floor_id else None
            rooms_as = {}
            for room, area_id in ((said or {}).get(floor.name) or {}).items():
                area = self.ar.async_get_area(area_id)
                if area is not None:
                    rooms_as[room] = area.name
            areas, others = matched_rooms(floor, area_names)
            report.append(
                {
                    "scan_floor": floor.name,
                    "floor": entry.name if entry else None,
                    "floor_id": floor_id,
                    "x": x,
                    "y": y,
                    "rooms": [room for room in areas if room not in rooms_as],
                    "rooms_as": rooms_as,
                    "rooms_not_areas": [room for room in others if room not in rooms_as],
                }
            )
        return report

    def map_floors(self) -> list[FloorEntry]:
        """The floors that can have a map of their own: a proxy is on them, or they have a floor plan. Lowest first."""
        ids = {scanner.floor_id for scanner in self._scanners if scanner.floor_id} | set(self.map_floor_settings())
        ids |= set(self.map_walls)
        floors = [floor for floor in map(self.fr.async_get_floor, ids) if floor is not None]
        return sorted(floors, key=lambda floor: (floor.level is None, floor.level or 0, floor.name.casefold()))

    def map_floors_with_own_map(self) -> list[FloorEntry]:
        """
        The floors that get a map picture of their own.

        A home with a single floor has the whole-house map already; a second picture of the same
        thing would only be clutter, unless the user gave that floor its own plan image.
        """
        floors = self.map_floors()
        plans = set(self.map_floor_settings()) | set(self.map_walls)
        return [floor for floor in floors if len(floors) > 1 or floor.floor_id in plans]

    # --- per-cycle ----------------------------------------------------------

    def _refresh_map(self) -> None:
        """Run after the room logic each cycle."""
        if not self._map_ready or not self._map_loaded:
            return
        now = monotonic_time_coarse()
        if self._map_collect(now):
            self._map_store.async_delay_save(self.map_pairs.to_dict, MAP_SAVE_DELAY)
        if now >= self._map_plan_next:
            self._map_plan_next = now + PLAN_EVERY
            self._map_draw_plan()
        self._known_sample(now)
        self._reception_note(now)
        self._map_grids_refresh(now)
        self._map_locate(now)

    def _map_heard(self, device: BermudaDevice, now: float) -> list[BermudaAdvert]:
        """
        The device's current readings: one per proxy that heard it lately and gave a distance.

        A phone that changes its address is, for a while, heard by a proxy under the old one and
        the new one: the newer of the two is the proxy's reading, not both.
        """
        proxies = {scanner.address for scanner in self._scanners}
        return [
            advert
            for advert in _newest_by_proxy(device).values()
            if advert.rssi_distance is not None
            and advert.rssi_distance > 0
            and advert.scanner_address in proxies
            and now - (advert.stamp or 0.0) <= FRESH_SECONDS
        ]

    def _map_collect(self, now: float) -> bool:
        """Take proxy-to-proxy samples from devices that are beside a proxy. Returns whether any were added."""
        added = False
        for device in self.devices.values():
            if len(device.adverts) < (1 if device.is_scanner else 2):
                continue
            heard = self._map_heard(device, now)
            if device.is_scanner:
                # A proxy that also transmits is the best case: the others measure it directly.
                beside, others = device.address, [a for a in heard if a.scanner_address != device.address]
            else:
                if len(heard) < 2:
                    continue
                nearest = min(heard, key=lambda advert: cast("float", advert.rssi_distance))
                if cast("float", nearest.rssi_distance) > BESIDE_METERS:
                    continue
                beside, others = nearest.scanner_address, [a for a in heard if a is not nearest]
            key = (device.address, beside)
            last, wait = self._map_sampled.get(key, (-math.inf, SAMPLE_EVERY))
            if not others or now - last < wait:
                continue
            # Back for the first time in a while counts as new; otherwise each sample waits twice as long.
            self._map_sampled[key] = (now, SAMPLE_EVERY if now - last > 2 * wait else min(2 * wait, SAMPLE_SLOWEST))
            for advert in others:
                self.map_pairs.add(beside, advert.scanner_address, cast("float", advert.rssi_distance))
            added = True
        if len(self._map_sampled) > 2000:  # devices with rotating addresses come and go: forget the old ones
            self._map_sampled = {k: v for k, v in self._map_sampled.items() if now - v[0] < 2 * v[1]}
        return added

    def _map_pair_meters(self, a: BermudaDevice, b: BermudaDevice) -> float | None:
        """Two proxies' distance along the floor: the measured one with any height difference taken out."""
        meters = self.map_pairs.distance(a.address, b.address)
        if meters is None:
            return None
        if a.floor_level is not None and b.floor_level is not None and a.floor_level != b.floor_level:
            rise = self.map_floor_height() * abs(a.floor_level - b.floor_level)
            meters = math.sqrt(max(meters**2 - rise**2, MIN_SEPARATION**2))
        return meters

    def map_pins(self) -> dict[str, tuple[float, float]]:
        """Proxies the user gave real coordinates (address -> x, y in meters)."""
        pins: dict[str, tuple[float, float]] = {}
        for address, place in (self.options.get(CONF_MAP_PINS) or {}).items():
            try:
                pins[str(address)] = (float(place[0]), float(place[1]))
            except IndexError, TypeError, ValueError:
                continue
        return pins

    def _map_draw_plan(self) -> None:
        """Lay the proxies out from the distances collected so far, then move the plan onto the pins."""
        by_address = {scanner.address: scanner for scanner in self._scanners}
        plan = lay_out(
            list(by_address),
            lambda a, b: self._map_pair_meters(by_address[a], by_address[b]),
        )
        if len(plan) == 1 and len(by_address) > 1:
            plan = {}  # one proxy "placed" only because nothing is measured yet: no plan to speak of
        pins = {address: place for address, place in self.map_pins().items() if address in by_address}
        self.map_plan = apply_pins(plan, pins, mirror=bool(self.options.get(CONF_MAP_MIRROR, False)))

    def _map_trusted(self) -> dict[str, tuple[float, float]]:
        """
        The proxies a device is placed from, each with its place on the plan.

        A proxy that is not pinned is only where the distances between the proxies make it out to
        be, which can be meters off and wanders as more are collected. With PINS_ENOUGH proxies
        pinned there is no need to lean on such a guess: only the pinned ones give readings and
        count when they hear nothing. With fewer, every proxy on the plan is used, so a home with
        no pins still has a map. (The picture draws them all either way.)
        """
        pins = self.map_pins()
        pinned = {address: place for address, place in self.map_plan.items() if address in pins}
        return pinned if len(pinned) >= PINS_ENOUGH else self.map_plan

    def _map_device_floor(self, device: BermudaDevice) -> tuple[str | None, int | None]:
        """
        The floor a device is on, for the map: its id and its level.

        A device that stays where it is was put on a floor by hand, and that is where it is,
        whatever its room says: the room is only the nearest proxy's, which for a lamp under the
        ceiling may well be the one upstairs. Any other device is on the floor of its room.
        """
        placed = self.map_placed().get(device.address)
        floor = self.fr.async_get_floor(placed[2]) if placed is not None and placed[2] is not None else None
        if floor is None:
            return device.floor_id, device.floor_level
        return floor.floor_id, floor.level

    def _map_readings(self, device: BermudaDevice, now: float) -> list[Reading]:
        """What the proxies a device is placed from (``_map_trusted``) measure to it now, as the solver wants it."""
        readings = []
        places = self._map_trusted()
        floor_height = self.map_floor_height()
        louder = self._map_louder(device)
        steady = self._map_steady(device)
        tracker = self._map_trackers.get(device.address)
        stayed = tracker.stayed(now) if tracker is not None else 0.0
        level = self._map_device_floor(device)[1]
        for advert in self._map_heard(device, now):
            place = places.get(advert.scanner_address)
            if place is None:
                continue
            proxy_level = advert.scanner_device.floor_level
            other_floor = proxy_level is not None and level is not None and proxy_level != level
            rise = floor_height * abs(proxy_level - level) if other_floor else 0.0  # type: ignore[operator]
            readings.append(
                proxy_reading(
                    advert,
                    place,
                    rise,
                    now,
                    other_floor=other_floor,
                    louder_db=louder,
                    steady=steady,
                    between=between_hearings(
                        self.reception.usual_gap(device.address, advert.scanner_address, now), stayed
                    ),
                )
            )
        return readings

    def _map_louder(self, device: BermudaDevice) -> float:
        """
        How many dB louder a device is at 1 m than the setting in use says, by the map's wall model.

        Only for a device on a floor that has a grid, and only when the model has a figure for
        it (it was put down at known places): 0 otherwise.
        """
        model = self._map_grids.model
        if model is None or device.address not in model.ref_powers:
            return 0.0
        if self._map_device_floor(device)[0] not in self._map_grids.grids:
            return 0.0
        return model.ref_powers[device.address] - self._known_ref_power(device.address)

    def _map_steady(self, device: BermudaDevice) -> float:
        """
        How far off a proxy's level of this device stays however long it listens, in dB.

        On a floor with a grid and a wall model: what the known places measured (how far the model
        is off at a place it was not fitted to). Anywhere else the cautious guess for a home nothing
        is known of.
        """
        model = self._map_grids.model
        on_grid = model is not None and self._map_device_floor(device)[0] in self._map_grids.grids
        return steady_db(model.unseen_rms if model is not None and on_grid else None)

    def _map_grids_refresh(self, now: float) -> None:
        """
        Keep a grid of every scanned floor (``position_grid``), for placing the devices on it.

        Cutting a floor into squares and counting the walls from every proxy takes a second or so,
        so it is done in the background, and only when a plan, a proxy's place or the story
        height has changed. The wall model on top of that is quick: it is worked out again when
        the settings change, and every MODEL_EVERY seconds for what the known places have heard since.
        """
        if now < self._map_grids_next or self._map_grids_busy:
            return
        self._map_grids_next = now + GRID_EVERY
        if not self.map_walls or not self.map_plan:
            self._map_grids, self._map_grids_of = FloorGrids(), None
            return
        pins = self.map_pins()

        def on_grid(address: str) -> tuple[float, float]:
            # A pin is where the proxy is: taken as it is (which wall it hangs on is a matter of a hand's
            # width). A guess wanders a little all the time: only a step of GRID_STEP is a new place.
            x, y = self.map_plan[address]
            return (x, y) if address in pins else (round(x / GRID_STEP) * GRID_STEP, round(y / GRID_STEP) * GRID_STEP)

        proxies = sorted(
            (
                Placed(scanner.address, *on_grid(scanner.address), scanner.floor_id, scanner.floor_level)
                for scanner in self._scanners
                if scanner.address in self.map_plan
            ),
            key=lambda proxy: proxy.key,
        )
        height = self.map_floor_height()
        levels = {}
        for floor_id in self.map_walls:
            floor = self.fr.async_get_floor(floor_id)
            levels[floor_id] = floor.level if floor is not None else None
        rate = float(self.options.get(CONF_ATTENUATION, DEFAULT_ATTENUATION))
        offsets = {str(k): float(v) for k, v in (self.options.get(CONF_RSSI_OFFSETS) or {}).items()}
        typical = float(self.options.get(CONF_REF_POWER) or DEFAULT_REF_POWER)
        known = self.map_known()
        # The squares reach every known place (``build_shape``): one put down outside the scan is a new cut.
        reached = set()
        for one in known:
            drawn = self.map_walls.get(one.floor or "")
            if drawn is not None:
                left, top, right, bottom = drawn.bounds()
                if not (left <= one.x <= right and top <= one.y <= bottom):
                    reached.add((one.floor, round(one.x / GRID_STEP), round(one.y / GRID_STEP)))
        reached = sorted(reached)
        cut_from = (dict(self.map_walls), levels, proxies, height, reached)
        of = (cut_from, (rate, offsets, typical))
        same_squares = self._map_grids_of is not None and self._map_grids_of[0] == cut_from
        if same_squares and self._map_grids_of == of and now < self._map_model_next:
            return
        self._map_model_next = now + MODEL_EVERY
        job = partial(
            floor_grids,
            cut_from[0],
            levels,
            proxies,
            known,
            height=height,
            rate=rate,
            offsets=offsets,
            typical=typical,
            shapes=self._map_grids.shapes if same_squares else None,
        )

        async def build() -> None:
            try:
                self._map_grids = await self.hass.async_add_executor_job(job)
                self._map_grids_of = of
            finally:
                self._map_grids_busy = False

        self._map_grids_busy = True
        self.config_entry.async_create_background_task(self.hass, build(), "Bermuda map grids")

    def _reception_note(self, now: float) -> None:
        """
        Log which proxies heard which tracked devices this cycle, and now and then each proxy's weakest signal.

        Also when each proxy last reported anything at all, of any device: that, and not when the
        proxy was last heard advertising by the others (which ``last_seen`` also has), is what
        shows it is listening.
        """
        proxies = {scanner.address for scanner in self._scanners}
        tracked = set()
        newest: dict[str, float] = {}
        for device in self.devices.values():
            follow = device.create_sensor and not device.is_scanner
            if follow:
                tracked.add(device.address)
            for advert in _newest_by_proxy(device).values():
                if advert.scanner_address in proxies and advert.stamp:
                    newest[advert.scanner_address] = max(newest.get(advert.scanner_address, 0.0), advert.stamp)
                    if follow:
                        self.reception.note(device.address, advert.scanner_address, advert.stamp, advert.rssi)
        for proxy, stamp in newest.items():
            self.reception.reported(proxy, stamp)
        if now >= self._reception_trim_next:
            self._reception_trim_next = now + RECEPTION_TRIM_EVERY
            self.reception.trim(now, tracked)
        if now >= self._map_floors_next:
            self._map_floors_next = now + FLOOR_EVERY
            levels: dict[str, list[float]] = {}
            counted: set[int] = set()  # a phone and each of its addresses are devices here, sharing their adverts
            for device in self.devices.values():
                for advert in device.adverts.values():
                    if id(advert) in counted:
                        continue
                    counted.add(id(advert))
                    if advert.rssi is not None and now - (advert.stamp or 0.0) <= FLOOR_EVERY:
                        levels.setdefault(advert.scanner_address, []).append(advert.rssi)
            # The weakest tenth of what a proxy hears right now is about where it stops hearing.
            self._map_floors = {
                proxy: min(max(sorted(heard)[len(heard) // 10], FLOOR_LOWEST), FLOOR_HIGHEST)
                for proxy, heard in levels.items()
                if len(heard) >= FLOOR_MIN_ADVERTS
            }

    def _map_silent(self, device: BermudaDevice, now: float) -> list[Silent]:
        """
        The proxies a device is placed from (``_map_trusted``) that listen and do not hear it, as the solver wants them.

        Left out: a proxy that has reported nothing at all, of any device, in the last
        LISTENING_SECONDS (it may be offline, or advertising without scanning), one on
        another floor (how far it hears through a ceiling is anyone's guess), one whose floor is
        not known when the device's is (it may be upstairs, or in an outbuilding: a puck in a
        workshop pushed a relay in the kitchen 2 m aside), and one that may simply have missed
        the device's adverts so far or is between two hearings (see ``reception``). A proxy's reach for
        the device is the distance at which the device would be as weak as the weakest signal
        that proxy still reports, by the same sum that turns a reading into meters.
        """
        heard = {advert.scanner_address for advert in self._map_heard(device, now)}
        if not heard:
            return []
        ref_power = device.ref_power or self.options.get(CONF_REF_POWER)
        if ref_power is not None:
            ref_power += self._map_louder(device)
        attenuation = self.options.get(CONF_ATTENUATION)
        offsets = self.options.get(CONF_RSSI_OFFSETS) or {}
        silent = []
        places = self._map_trusted()
        level = self._map_device_floor(device)[1]
        for scanner in self._scanners:
            place = places.get(scanner.address)
            if place is None or scanner.address in heard:
                continue
            if now - self.reception.last_report(scanner.address) > LISTENING_SECONDS:
                continue
            if scanner.floor_level != level:
                continue
            sure = min(self.reception.chance_heard(device.address, scanner.address, now), SILENT_SURE)
            if sure < SILENT_LEAST:
                continue
            weakest = self._map_floors.get(scanner.address, FLOOR_DBM) + offsets.get(scanner.address, 0)
            reach = rssi_to_meters(weakest, ref_power, attenuation)
            if reach is None:
                continue
            silent.append(
                Silent(place[0], place[1], min(max(reach, REACH_MIN), REACH_MAX), sure, proxy=scanner.address)
            )
        return silent

    def _map_locate(self, now: float) -> None:
        """
        Work out where each tracked device is on the plan.

        A device is re-fixed every LOCATE_EVERY seconds, longest-waiting first, and a cycle stops
        starting new fixes once LOCATE_BUDGET is spent, so a house full of tracked devices cannot
        slow the update cycle down: the rest simply keep their last position a little longer.
        """
        if not self.map_plan:
            self.map_fixes = {}
            return
        tracked = [d for d in self.devices.values() if d.create_sensor and not d.is_scanner]
        self._map_trackers = {d.address: self._map_trackers.get(d.address) or PositionTracker() for d in tracked}
        self._map_located = {d.address: self._map_located.get(d.address, -math.inf) for d in tracked}
        started = perf_counter()
        for device in sorted(tracked, key=lambda d: self._map_located[d.address]):
            if now - self._map_located[device.address] < LOCATE_EVERY:
                break
            self._map_located[device.address] = now
            floor_id = self._map_device_floor(device)[0]
            self._map_trackers[device.address].update(
                self._map_readings(device, now),
                now,
                self._map_silent(device, now),
                # On a scanned floor every place is weighed, with the walls counted.
                self._map_grids.grids.get(floor_id) if floor_id else None,
            )
            if perf_counter() - started > LOCATE_BUDGET:
                break  # at least one each cycle, however slow the machine
        self.map_fixes = {
            address: tracker.fix for address, tracker in self._map_trackers.items() if tracker.fix is not None
        }

    # --- reading it ---------------------------------------------------------

    def map_snapshot(self, floor_id: str | None = None) -> dict[str, Any]:
        """
        The plan and everything on it, for the map picture, the ``map`` service and diagnostics.

        With a ``floor_id`` it is that floor's own map: only the devices whose room is on that
        floor, that floor's plan image, and every proxy on another floor marked ``other_floor``.
        """
        pins = self.map_pins()
        scanners = sorted(self._scanners, key=lambda scanner: scanner.address)
        proxies = [
            {
                "address": scanner.address,
                "name": scanner.name,
                "area": scanner.area_name,
                "floor": scanner.floor_name,
                "floor_id": scanner.floor_id,
                "x": self.map_plan[scanner.address][0] if scanner.address in self.map_plan else None,
                "y": self.map_plan[scanner.address][1] if scanner.address in self.map_plan else None,
                "pinned": scanner.address in pins,
                **({"other_floor": scanner.floor_id != floor_id} if floor_id is not None else {}),
            }
            for scanner in scanners
        ]
        devices = []
        placed = self.map_placed()
        for address, fix in sorted(self.map_fixes.items()):
            device = self.devices.get(address)
            if device is None or (floor_id is not None and device.floor_id != floor_id):
                continue
            # A fixed device's position is kept as worked out: it shows how far off the map is at its place.
            x, y, outside = (fix.x, fix.y, 0.0) if address in placed else self.map_dot(device, fix)
            devices.append(
                {
                    "address": address,
                    "name": device.name,
                    "area": device.area_name,
                    "floor": device.floor_name,
                    "floor_id": device.floor_id,
                    "x": round(x, 2),
                    "y": round(y, 2),
                    **({"outside": round(outside, 2)} if outside else {}),
                    "error": round(fix.error, 2),
                    "slot": self._map_slots.setdefault(address, len(self._map_slots)),
                    "proxies": fix.proxies,
                    "silent": fix.silent,  # listening proxies that did not hear it, taken into account
                    "misfit": fix.misfit,
                    "either_side": fix.ambiguous,  # two places fit equally well; this one is between them
                }
            )
        pairs = []
        for i, a in enumerate(scanners):
            for b in scanners[i + 1 :]:
                count = self.map_pairs.count(a.address, b.address)
                if count:
                    meters = self._map_pair_meters(a, b)
                    pairs.append(
                        {
                            "a": a.name,
                            "b": b.name,
                            "a_address": a.address,
                            "b_address": b.address,
                            "samples": count,
                            "meters": round(meters, 2) if meters is not None else None,
                        }
                    )
        devices = self._known_on_snapshot(devices, floor_id)
        snapshot: dict[str, Any] = {"proxies": proxies, "devices": devices, "pairs": pairs}
        if floor_id is not None:
            floor = self.fr.async_get_floor(floor_id)
            background = self.map_floor_backgrounds.get(floor_id)
            return snapshot | {
                "floor": floor.name if floor else floor_id,
                "floor_id": floor_id,
                "background": background.geometry() if background else None,
                "walls": self.map_walls[floor_id].drawing() if floor_id in self.map_walls else None,
            }
        return snapshot | {
            "background": self.map_background.geometry() if self.map_background else None,
            "floor_height": self.map_floor_height(),
            "floors": [
                {
                    "floor_id": floor.floor_id,
                    "name": floor.name,
                    "level": floor.level,
                    "background": (
                        self.map_floor_backgrounds[floor.floor_id].geometry()
                        if floor.floor_id in self.map_floor_backgrounds
                        else None
                    ),
                    # The floor of the scanned plan drawn on this floor's map, and the rooms on it.
                    "scan_floor": self.map_walls[floor.floor_id].name if floor.floor_id in self.map_walls else None,
                    "rooms": (
                        [room.name for room in self.map_walls[floor.floor_id].rooms]
                        if floor.floor_id in self.map_walls
                        else []
                    ),
                }
                for floor in self.map_floors()
            ],
        }

    # --- the map page ---------------------------------------------------------

    def map_page(self, *, plan: bool = True) -> dict[str, Any]:
        """
        What the map page draws: every proxy and located device and, with ``plan``, each floor's scanned walls.

        ``revision`` changes whenever the floors or their walls do, which tells a page that left the
        plan out (it asks every few seconds) to fetch it again. Each proxy says whether its hearing
        has a correction yet (``corrected``, see ``map_corrected``).
        """
        snapshot = self.map_snapshot()
        corrected = self.map_corrected()
        page: dict[str, Any] = {
            "revision": f"{self._map_started}:{self._map_moves}",
            "proxies": [{**proxy, "corrected": proxy["address"] in corrected} for proxy in snapshot["proxies"]],
            "devices": snapshot["devices"],
            **self._known_page(),
        }
        if plan:
            page["floors"] = [
                {
                    "floor_id": floor.floor_id,
                    "name": floor.name,
                    "level": floor.level,
                    "walls": self._map_page_walls(floor.floor_id),
                    "offset": list(self.map_walls_offsets.get(floor.floor_id, (0.0, 0.0))),
                }
                for floor in self.map_floors()
            ]
            page["problem"] = self.map_walls_problem
        return page

    def map_listening(self, now: float) -> set[str]:
        """
        The proxies that are listening now: every one that reported anything in the last ``AROUND_SECONDS``.

        When none is known to be reporting (Bermuda has only just started), every proxy.
        """
        alive = {scanner.address for scanner in self._scanners if now - scanner.last_seen <= AROUND_SECONDS}
        return alive or {scanner.address for scanner in self._scanners}

    def _map_page_walls(self, floor_id: str) -> dict[str, Any] | None:
        """A floor's scanned walls for the page, each room with the name of the area it is (``area``; nothing: none)."""
        drawn = self.map_walls.get(floor_id)
        if drawn is None:
            return None
        drawing = drawn.drawing()
        said = self.map_walls_rooms()
        for room in drawing["rooms"]:
            area = self.map_room_area(floor_id, room["name"], said)
            room["area"] = area.name if area is not None else None
        return drawing

    def map_place(
        self,
        pins: dict[str, list[float] | None] | None = None,
        offsets: dict[str, list[float]] | None = None,
        devices: dict[str, list[Any] | None] | None = None,
    ) -> None:
        """
        Pin proxies where they were dragged to (nothing: unpin) and move scanned floors, from the map page.

        ``devices`` puts devices that stay where they are at their place (``[x, y, floor_id]``;
        nothing: off the map again).

        Applied here and now, and saved without the reload other settings take: a drop on the page
        shows at once. A floor that is moved takes along what was put down on its drawing: the pins
        of its own proxies, its fixed devices and its spots. Raises ``ValueError`` for a proxy,
        device or floor that is not there.

        A pin dragged further than ``PIN_MOVED_METERS``, or taken off, is a proxy that is no longer
        where it was: what it heard from there is forgotten (``_map_forget_proxy``). A smaller
        nudge only puts the pin right, a first pin is where the proxy has been all along, and a
        floor that is moved takes its proxies with it: those forget nothing.
        """
        proxies = {scanner.address: scanner for scanner in self._scanners}
        placed = {address: list(place) for address, place in self.map_pins().items()}
        fixed = self._known_placed_changes(devices or {})
        changes: dict[str, Any] = {}
        elsewhere: list[str] = []  # proxies that are no longer where their pin had them
        for floor_id, moved in (offsets or {}).items():
            drawn = self.map_walls.get(floor_id)
            scanned = next((floor for floor in self.map_walls_scan if drawn and floor.name == drawn.name), None)
            setting = self.options.get(CONF_MAP_WALLS)
            if scanned is None or not isinstance(setting, dict):
                msg = f"There is no scanned floor plan on floor '{floor_id}' to move."
                raise ValueError(msg)
            x, y = round(moved[0], 3), round(moved[1], 3)
            was = self.map_walls_offsets.get(floor_id, (0.0, 0.0))
            self._map_floor_takes_along(floor_id, x - was[0], y - was[1], placed, fixed)
            self.map_walls[floor_id] = scanned.moved(x, y)
            self.map_walls_offsets[floor_id] = (x, y)
            floors = {**(setting.get("floors") or {}), scanned.name: {"floor": floor_id, "x": x, "y": y}}
            changes[CONF_MAP_WALLS] = {**setting, "floors": floors}
            self.options[CONF_MAP_WALLS] = changes[CONF_MAP_WALLS]
            self._map_moves += 1
        for address, pin in (pins or {}).items():
            if address not in proxies:
                msg = f"'{address}' is not a Bluetooth proxy Bermuda knows."
                raise ValueError(msg)
            was_at = placed.get(address)
            if pin is None:
                placed.pop(address, None)
            else:
                placed[address] = [round(pin[0], 3), round(pin[1], 3)]
            if was_at is not None and (
                pin is None or math.hypot(pin[0] - was_at[0], pin[1] - was_at[1]) > PIN_MOVED_METERS
            ):
                elsewhere.append(address)
        if placed != {address: list(place) for address, place in self.map_pins().items()}:
            changes[CONF_MAP_PINS] = placed
        if fixed != {address: list(place) for address, place in self.map_placed().items()}:
            changes[CONF_MAP_PLACED] = fixed
        if not changes:
            return
        for address in elsewhere:
            self._map_forget_proxy(address)
        self.options.update(changes)
        # What is saved here is applied already, so ``async_reload_entry`` lets one save pass for each
        # count. Counted before saving: Home Assistant may tell the listener while it is still saving.
        self.map_live_saves += 1
        if not self.hass.config_entries.async_update_entry(
            self.config_entry, options={**self.config_entry.options, **changes}
        ):
            self.map_live_saves -= 1  # nothing was different, so nobody was told
        # Positions worked out on the old plan mean nothing on the new one: start them again.
        self._map_draw_plan()
        self._map_trackers = {}
        self._map_located = {}
        self.map_fixes = {}
        # And the grids and the wall model are worked out from the pins and the known places as they are now.
        self._map_grids_next = self._map_model_next = 0.0
        self.async_update_listeners()

    def _map_ground_floor(self) -> str | None:
        """The scanned floor that what is on no floor goes with: the lowest one (a patio, a workshop, the yard)."""
        levels = {}
        for floor_id in self.map_walls:
            floor = self.fr.async_get_floor(floor_id)
            levels[floor_id] = (floor.level if floor is not None else None) or 0
        return min(levels, key=lambda floor_id: (levels[floor_id], floor_id), default=None)

    def _map_floor_takes_along(
        self, floor_id: str, dx: float, dy: float, pins: dict[str, list[float]], fixed: dict[str, list[Any]]
    ) -> None:
        """
        A scanned floor is moved by ``dx``, ``dy``: what was put down on its drawing goes with it.

        That is the pins of its proxies (in ``pins``, changed in place), its fixed devices (in
        ``fixed``) and its spots. A proxy that is not reporting just now (unplugged, being flashed)
        is still on the floor it was last known on. What is on no floor at all (a proxy on the
        patio) was put down against the lowest floor's drawing, and goes with that one.
        """
        if not dx and not dy:
            return
        no_floor_too = floor_id == self._map_ground_floor()
        for address, place in pins.items():
            proxy = self.devices.get(address)
            on = proxy.floor_id if proxy is not None else None
            if on == floor_id or (on is None and no_floor_too):
                pins[address] = [round(place[0] + dx, 3), round(place[1] + dy, 3)]
        self._known_floor_moved(floor_id, dx, dy, fixed, no_floor_too=no_floor_too)

    def map_floors_given(self, floors: Mapping[str, tuple[str | None, float, float]]) -> dict[str, Any]:
        """
        Scanned floors are about to be saved with these offsets from outside the map page.

        ``floors`` is what is being saved: per scanned floor (by its name in the file) the Home
        Assistant floor and how far it is moved. A floor that stays the same Home Assistant floor
        and is moved further takes its pins, fixed devices and spots along, as a drag on the page
        does. Returns the settings to save with it (the pins and the fixed devices, if they changed).
        """
        pins = {address: list(place) for address, place in self.map_pins().items()}
        fixed = {address: list(place) for address, place in self.map_placed().items()}
        before = ({a: list(p) for a, p in pins.items()}, {a: list(p) for a, p in fixed.items()})
        for floor_id, x, y in floors.values():
            was = self.map_walls_offsets.get(floor_id) if floor_id else None
            if was is not None:
                self._map_floor_takes_along(floor_id, round(x - was[0], 3), round(y - was[1], 3), pins, fixed)
        changes: dict[str, Any] = {}
        if pins != before[0]:
            changes[CONF_MAP_PINS] = pins
        if fixed != before[1]:
            changes[CONF_MAP_PLACED] = fixed
        return changes

    def map_pins_given(self, pins: Mapping[str, Sequence[float]]) -> None:
        """
        Pins are about to be saved from outside the map page (an action, the settings screen).

        A proxy whose pin goes further than ``PIN_MOVED_METERS``, or is taken off, is no longer
        where it was, and forgets what it measured from there, as when its pin is dragged on the page.
        """
        for address, old in self.map_pins().items():
            new = pins.get(address)
            if new is None or math.hypot(new[0] - old[0], new[1] - old[1]) > PIN_MOVED_METERS:
                self._map_forget_proxy(address)

    def _map_forget_proxy(self, address: str) -> None:
        """
        A proxy is no longer where it was: forget everything that was measured from its old place.

        That is what it heard of the known places (``_known_forget_proxy``), its distances to the
        other proxies, and what the trained rooms heard through it. Read against where it is now,
        all of that would quietly be wrong.
        """
        self._known_forget_proxy(address)
        self.map_pairs.forget(address)
        self._map_store.async_delay_save(self.map_pairs.to_dict, MAP_SAVE_DELAY)
        self.forget_scanner(address)

    def map_diagnostics(self) -> dict[str, Any]:
        """Map state for the diagnostics download (no addresses or names)."""
        return {
            "proxies_placed": len(self.map_plan),
            "proxies_pinned": len(self.map_pins()),
            "pairs_measured": len(self.map_pairs.samples),
            "devices_located": len(self.map_fixes),
            "background": self.map_background is not None,
            "background_problem": self.map_background_problem,
            "floors": len(self.map_floors()),
            "floor_backgrounds": len(self.map_floor_backgrounds),
            "floor_background_problems": sorted(self.map_floor_background_problems.values()),
            "floor_height": self.map_floor_height(),
            "walls_floors": len(self.map_walls),
            "walls_problem": self.map_walls_problem,
            "grid_squares": {str(n): len(shape.xs) for n, shape in enumerate(self._map_grids.shapes.values())},
            "wall_model": None
            if (model := self._map_grids.model) is None
            else {
                "rate": model.rate,
                "wall_db": model.wall_db,
                "floor_db": model.floor_db,
                "rms": model.rms,
                "scatter_db": round(steady_db(model.unseen_rms), 1),
                "proxies": len(model.offsets),
                "devices": len(model.ref_powers),
            },
        }

    # --- actions ------------------------------------------------------------

    def _map_proxy(self, value: str) -> BermudaDevice:
        """The proxy an action names (by name, address or device id)."""
        device = self._require_device(value)
        if device not in self._scanners:
            msg = f"'{device.name}' is not a Bluetooth proxy Bermuda knows."
            raise ServiceValidationError(msg)
        return device

    async def service_map(self, call: ServiceCall) -> ServiceResponse:
        """Return the plan: each proxy's place, each tracked device's position, and the distances behind it."""
        return cast("ServiceResponse", self.map_snapshot())

    def reception_snapshot(self) -> dict[str, Any]:
        """
        How often each proxy hears each tracked device, for the ``reception`` action.

        ``proxies``: for each, how often it hears the devices that are loud at it, against the
        proxy that hears each of them most often (``against_best``: 1 is as often; with how many
        such ``devices`` it rests on). ``devices``: for each, what each proxy made of it over the
        last quarter of an hour. Only what was measured: see ``reception`` for what is left out.
        """
        report = self.reception.report(monotonic_time_coarse())

        def named(address: str) -> dict[str, Any]:
            device = self.devices.get(address)
            return {"address": address, "name": device.name if device is not None else address}

        # A proxy that hears no tracked device at all is listed too, with nothing to say about it.
        nothing = {"against_best": None, "devices": 0}
        proxies = [
            {**named(scanner.address), "area": scanner.area_name, **report["proxies"].get(scanner.address, nothing)}
            for scanner in self._scanners
        ]
        devices = [
            {
                **named(address),
                "proxies": sorted(
                    ({**named(proxy), **heard} for proxy, heard in entry.items()),
                    key=lambda one: one["name"],
                ),
            }
            for address, entry in report["devices"].items()
        ]
        return {
            "proxies": sorted(proxies, key=lambda one: one["name"]),
            "devices": sorted(devices, key=lambda one: one["name"]),
        }

    async def service_reception(self, call: ServiceCall) -> ServiceResponse:
        """Return how often each proxy hears each tracked device."""
        return cast("ServiceResponse", self.reception_snapshot())

    async def service_pin_proxy(self, call: ServiceCall) -> ServiceResponse:
        """Give a proxy real coordinates (meters); the plan is moved, turned and scaled to match the pins."""
        proxy = self._map_proxy(call.data["proxy"])
        pins = {address: list(place) for address, place in self.map_pins().items()}
        pins[proxy.address] = [round(call.data["x"], 2), round(call.data["y"], 2)]
        self.map_pins_given(pins)
        self._update_options(**{CONF_MAP_PINS: pins})
        return {"pinned": proxy.name, "x": pins[proxy.address][0], "y": pins[proxy.address][1], "pins": len(pins)}

    async def service_unpin_proxy(self, call: ServiceCall) -> ServiceResponse:
        """Remove one proxy's pin, or every pin when no proxy is named."""
        pins = {address: list(place) for address, place in self.map_pins().items()}
        if "proxy" in call.data:
            removed = int(pins.pop(self._map_proxy(call.data["proxy"]).address, None) is not None)
        else:
            removed = len(pins)
            pins = {}
        if removed:
            self.map_pins_given(pins)
            self._update_options(**{CONF_MAP_PINS: pins})
        return {"removed": removed, "pins": len(pins)}

    async def service_flip_map(self, call: ServiceCall) -> ServiceResponse:
        """Mirror the plan (two pins cannot tell a plan from its mirror image): toggle, or set with ``mirror``."""
        mirror = bool(call.data.get("mirror", not self.options.get(CONF_MAP_MIRROR, False)))
        self._update_options(**{CONF_MAP_MIRROR: mirror})
        return {"mirror": mirror}

    async def service_reset_map(self, call: ServiceCall) -> ServiceResponse:
        """Forget the collected proxy-to-proxy distances: all of them, or one proxy's after it was moved."""
        address = self._map_proxy(call.data["proxy"]).address if "proxy" in call.data else None
        return {"forgotten": await self.map_forget(address)}

    async def map_forget(self, address: str | None) -> int:
        """
        Forget the distances between the proxies, or everything one proxy measured from where it was.

        With a proxy named (it was moved) that is its distances to the others, what it heard at
        the known places and what the trained rooms heard through it, as when its pin is dragged
        away (``_map_forget_proxy``). Returns how many proxy-to-proxy pairs were forgotten.
        """
        before = len(self.map_pairs.samples)
        if address is None:
            self.map_pairs.forget()
        else:
            self._map_forget_proxy(address)
        for tracker in self._map_trackers.values():
            tracker.reset()
        self._map_plan_next = self._map_grids_next = self._map_model_next = 0.0
        await self._map_store.async_save(self.map_pairs.to_dict())
        return before - len(self.map_pairs.samples)

    def _map_floor(self, value: str) -> FloorEntry:
        """The floor an action names (by name or id)."""
        floor = self.fr.async_get_floor(value) or self.fr.async_get_floor_by_name(value)
        if floor is None:
            known = ", ".join(sorted(floor.name for floor in self.fr.async_list_floors())) or "none are set up"
            msg = f"'{value}' is not a floor in Home Assistant (floors: {known})."
            raise ServiceValidationError(msg)
        return floor

    def _map_said_rooms(
        self,
        scan: list[ScannedFloor],
        before: dict[str, dict[str, str]],
        given: dict[str, dict[str, str | None]],
        scanned: Callable[[str], str],
    ) -> dict[str, dict[str, str]]:
        """
        Which area each scanned room is said to be, after an action said so for some of them.

        ``before`` is what was said earlier (scanned floor -> room -> area id) and ``given`` what
        the action says now, by names; ``scanned`` gives a scanned floor's name as the file has it.
        Rooms the scan no longer has are dropped, and so are areas that were deleted since.
        """
        rooms = {floor.name: dict(before.get(floor.name) or {}) for floor in scan}
        names = {floor.name: {plain(room.name): room.name for room in floor.rooms if room.name} for floor in scan}
        for given_floor, areas in given.items():
            floor = scanned(given_floor)
            for given_room, area in areas.items():
                if plain(given_room) not in names[floor]:
                    has = ", ".join(names[floor].values()) or "none"
                    msg = f"The scanned floor '{floor}' has no room called '{given_room}' (its rooms: {has})."
                    raise ServiceValidationError(msg)
                room = names[floor][plain(given_room)]
                if area:
                    rooms[floor][room] = self._map_area(area).id
                else:
                    rooms[floor].pop(room, None)
        kept = {
            floor: {
                room: area
                for room, area in said.items()
                if room in names[floor].values() and self.ar.async_get_area(area) is not None
            }
            for floor, said in rooms.items()
        }
        return {floor: said for floor, said in kept.items() if said}

    def _map_area(self, value: str) -> AreaEntry:
        """The area an action names (by name or id)."""
        area = self.ar.async_get_area(value) or self._map_named_area(value, None)
        if area is None:
            known = ", ".join(sorted(area.name for area in self.ar.async_list_areas())) or "none are set up"
            msg = f"'{value}' is not an area in Home Assistant (areas: {known})."
            raise ServiceValidationError(msg)
        return area

    async def service_set_map_background(self, call: ServiceCall) -> ServiceResponse:
        """
        Put a floor plan image behind the map (``path`` and its ``width`` in meters), or remove it (no path).

        With a ``floor`` the image is that floor's, shown on the floor's own map; without one it is
        the whole-house map's.
        """
        floor = self._map_floor(call.data["floor"]) if call.data.get("floor") else None
        named = {"floor": floor.name} if floor else {}
        floor_plans = dict(self.options.get(CONF_MAP_FLOOR_BACKGROUNDS) or {})
        if "path" not in call.data:
            if floor is not None:
                removed = floor_plans.pop(floor.floor_id, None) is not None
                if removed:
                    self._update_options(**{CONF_MAP_FLOOR_BACKGROUNDS: floor_plans})
            else:
                removed = self.options.get(CONF_MAP_BACKGROUND) is not None
                if removed:
                    self._update_options(**{CONF_MAP_BACKGROUND: None})
            return {"background": None, "removed": removed, **named}
        if "width" not in call.data:
            msg = "Say how wide the floor plan is in real life: 'width', in meters."
            raise ServiceValidationError(msg)
        setting = {
            "path": call.data["path"].strip(),
            "width": round(call.data["width"], 2),
            "x": round(call.data["x"], 2),
            "y": round(call.data["y"], 2),
        }
        try:  # read it now, so a wrong path or an unusable image is reported instead of saved
            background = await self.hass.async_add_executor_job(
                self._map_read_background, setting["path"], setting["width"], setting["x"], setting["y"]
            )
        except BackgroundError as err:
            raise ServiceValidationError(str(err)) from err
        if floor is not None:
            self._update_options(**{CONF_MAP_FLOOR_BACKGROUNDS: floor_plans | {floor.floor_id: setting}})
        else:
            self._update_options(**{CONF_MAP_BACKGROUND: setting})
        return {"background": {**setting, "height": background.height}, **named}

    async def service_set_map_walls(self, call: ServiceCall) -> ServiceResponse:
        """
        Draw each floor's map on a scanned floor plan (an FML file at ``path``), or remove it (no path).

        Each floor of the file is paired with a Home Assistant floor by its room names; ``floors``
        ({scanned floor: Home Assistant floor, or nothing to leave it out}) settles it by hand, and
        ``offsets`` ({scanned floor: [x, y]}) moves a floor that the scan placed apart from the rest.
        ``rooms`` ({scanned floor: {room: area, or nothing}}) says which area a room is when its name
        in the scan is not the area's; nothing lets the room go by its name again.

        ``content`` is the file's text instead of its path, for a file that is not on this machine:
        Bermuda keeps a copy of its own (under ``name``, as far as anyone is told).
        """
        content = call.data.get("content")
        if content is not None and "path" in call.data:
            msg = "Give the floor plan file's path or its content, not both."
            raise ServiceValidationError(msg)
        if content is None and "path" not in call.data:
            removed = self.options.get(CONF_MAP_WALLS) is not None
            if removed:
                self._update_options(**{CONF_MAP_WALLS: None})
            return {"walls": None, "removed": removed}
        try:
            if content is not None:
                path, scan = self.map_walls_upload(call.data.get("name") or "", content)
            else:
                path = call.data["path"].strip()
                scan = await self.hass.async_add_executor_job(self._map_read_walls, path)
        except WallsError as err:
            raise ServiceValidationError(str(err)) from err
        names = {plain(floor.name): floor.name for floor in scan}

        def scanned(given: str) -> str:
            if plain(given) not in names:
                msg = f"The file has no floor called '{given}' (its floors: {', '.join(names.values())})."
                raise ServiceValidationError(msg)
            return names[plain(given)]

        # The same file imported again (after scanning more rooms, say) keeps what was settled before.
        saved = self.map_walls_setting()
        same = saved is not None and saved[0] == path
        chosen = {name: value for name, value in saved[1].items() if value[0]} if saved and same else {}
        rooms = self._map_said_rooms(
            scan, self.map_walls_rooms() if same else {}, call.data.get("rooms") or {}, scanned
        )
        for given, floor in (call.data.get("floors") or {}).items():
            name = scanned(given)
            chosen[name] = (self._map_floor(floor).floor_id if floor else None, *chosen.get(name, (None, 0.0, 0.0))[1:])
        assigned = self.map_walls_assign(scan, chosen)
        for given, (x, y) in (call.data.get("offsets") or {}).items():
            name = scanned(given)
            assigned[name] = (assigned[name][0], round(x, 2), round(y, 2))
        setting = {
            "path": path,
            "floors": {name: {"floor": floor_id, "x": x, "y": y} for name, (floor_id, x, y) in assigned.items()},
            "corner": self.map_walls_kept_corner(path, scan),
        }
        if rooms:
            setting["rooms"] = rooms
        if content is not None:
            await self.hass.async_add_executor_job(self._map_keep_upload, content)
        took_along = self.map_floors_given(assigned) if same else {}
        self._update_options(**{CONF_MAP_WALLS: setting, **took_along})
        report = self.map_walls_report(scan, assigned, rooms)
        return cast("ServiceResponse", {"walls": {"path": path, "floors": report}})

    async def service_set_map_floor_height(self, call: ServiceCall) -> ServiceResponse:
        """Say how far one floor is above the next (meters); it is taken out of distances measured between floors."""
        height = round(call.data["height"], 2)
        self._update_options(**{CONF_MAP_FLOOR_HEIGHT: height})
        return {"floor_height": height}
