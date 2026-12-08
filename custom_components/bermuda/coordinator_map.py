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

Nothing here changes a device's Area: the room logic stays in charge of rooms, and the map is an
extra. Until the proxies have heard enough to be placed (or been pinned), devices simply have
no position.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, Any, cast

import voluptuous as vol
from bluetooth_data_tools import monotonic_time_coarse
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import CONF_MAP_BACKGROUND, CONF_MAP_MIRROR, CONF_MAP_PINS, DOMAIN
from .map_background import Background, BackgroundError, background_setting, load_background
from .map_layout import MIN_SEPARATION, PairDistances, apply_pins, lay_out
from .position import Fix, PositionTracker, Reading

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse

    from . import BermudaConfigEntry
    from .bermuda_advert import BermudaAdvert
    from .bermuda_device import BermudaDevice

_LOGGER = logging.getLogger(__name__)

MAP_STORAGE_KEY = "bermuda_map"
MAP_STORAGE_VERSION = 1
MAP_SAVE_DELAY = 120.0  # seconds: new samples trickle in constantly, so writes are batched
FRESH_SECONDS = 15.0  # a proxy's reading older than this says nothing about where the device is now
BESIDE_METRES = 1.5  # a device this close to a proxy stands in for the proxy itself
SAMPLE_EVERY = 10.0  # seconds between the first samples from one device beside one proxy...
SAMPLE_SLOWEST = 3600.0  # ...doubling each time up to this, so a device that never moves cannot drown out the rest
PLAN_EVERY = 30.0  # seconds between redrawing the proxies' plan
FLOOR_HEIGHT = 2.8  # metres from one floor to the next
LOCATE_EVERY = 2.0  # seconds between two fixes of the same device
LOCATE_BUDGET = 0.03  # seconds a cycle may spend on fixes; devices left over go first next cycle


class BermudaMapMixin:
    """Lay the proxies out on a plan and put the tracked devices on it."""

    # Class-level default so a coordinator that skipped __init__ (as some tests build) stays inert.
    _map_ready: bool = False

    if TYPE_CHECKING:
        # Provided by BermudaDataUpdateCoordinator.
        hass: HomeAssistant
        options: dict[str, Any]
        devices: dict[str, BermudaDevice]
        _scanners: set[BermudaDevice]

        def _require_device(self, value: str) -> BermudaDevice: ...
        def _update_options(self, **changes: Any) -> None: ...

    def _map_init(self, hass: HomeAssistant, entry: BermudaConfigEntry) -> None:
        """Set up the store (loaded in the background), bookkeeping and the ``map`` service."""
        from homeassistant.helpers.storage import Store  # noqa: PLC0415 (lazy, like the other stores)

        self.map_pairs = PairDistances()
        self.map_plan: dict[str, tuple[float, float]] = {}  # proxy address -> (x, y) in metres
        self.map_fixes: dict[str, Fix] = {}  # tracked device address -> where it is
        self.map_background: Background | None = None  # the floor plan image, once read
        self.map_background_problem: str | None = None  # why the saved image could not be used
        self._map_store: Store[dict[str, Any]] = Store(hass, MAP_STORAGE_VERSION, MAP_STORAGE_KEY)
        self._map_loaded = False
        self._map_trackers: dict[str, PositionTracker] = {}
        # (device, proxy it is beside) -> (last sample time, wait before its next one)
        self._map_sampled: dict[tuple[str, str], tuple[float, float]] = {}
        self._map_plan_next = 0.0
        self._map_located: dict[str, float] = {}  # device address -> when its position was last worked out
        self._map_slots: dict[str, int] = {}  # device address -> its colour on the picture, kept while running
        entry.async_create_background_task(hass, self._map_load(), "Load Bermuda map", eager_start=True)

        proxy = vol.Required("proxy")
        number = vol.Coerce(float)
        services = [
            ("map", self.service_map, vol.Schema({}), SupportsResponse.ONLY),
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
                    }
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

        entry.async_on_unload(_unload)
        self._map_ready = True

    async def _map_load(self) -> None:
        """Load the saved proxy-to-proxy samples."""
        self.map_pairs.load(await self._map_store.async_load())
        self._map_loaded = True
        setting = background_setting(self.options.get(CONF_MAP_BACKGROUND))
        if setting is not None:
            try:
                self.map_background = await self.hass.async_add_executor_job(self._map_read_background, *setting)
            except BackgroundError as err:
                self.map_background_problem = str(err)
                _LOGGER.warning("The map's floor plan is not shown: %s", err)

    def _map_read_background(self, path: str, width: float, x: float, y: float) -> Background:
        """
        Read the floor plan image a setting names. Blocking: run it in the executor.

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
                f"Home Assistant is not allowed to read '{file}'. Put the image in the 'www' folder of your "
                "configuration and give it as /local/your-file.png."
            )
            raise BackgroundError(msg)
        return load_background(file, width, x, y)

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
        self._map_locate(now)

    def _map_heard(self, device: BermudaDevice, now: float) -> list[BermudaAdvert]:
        """The device's current readings: one per proxy that heard it lately and gave a distance."""
        proxies = {scanner.address for scanner in self._scanners}
        return [
            advert
            for advert in device.adverts.values()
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
                if cast("float", nearest.rssi_distance) > BESIDE_METRES:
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

    def _map_pair_metres(self, a: BermudaDevice, b: BermudaDevice) -> float | None:
        """Two proxies' distance along the floor: the measured one with any height difference taken out."""
        metres = self.map_pairs.distance(a.address, b.address)
        if metres is None:
            return None
        if a.floor_level is not None and b.floor_level is not None and a.floor_level != b.floor_level:
            rise = FLOOR_HEIGHT * abs(a.floor_level - b.floor_level)
            metres = math.sqrt(max(metres**2 - rise**2, MIN_SEPARATION**2))
        return metres

    def map_pins(self) -> dict[str, tuple[float, float]]:
        """Proxies the user gave real coordinates (address -> x, y in metres)."""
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
            lambda a, b: self._map_pair_metres(by_address[a], by_address[b]),
        )
        if len(plan) == 1 and len(by_address) > 1:
            plan = {}  # one proxy "placed" only because nothing is measured yet: no plan to speak of
        pins = {address: place for address, place in self.map_pins().items() if address in by_address}
        self.map_plan = apply_pins(plan, pins, mirror=bool(self.options.get(CONF_MAP_MIRROR, False)))

    def _map_readings(self, device: BermudaDevice, now: float) -> list[Reading]:
        """What the placed proxies currently measure to a device, as the solver wants it."""
        readings = []
        for advert in self._map_heard(device, now):
            place = self.map_plan.get(advert.scanner_address)
            if place is None:
                continue
            proxy_level = advert.scanner_device.floor_level
            other_floor = (
                proxy_level is not None and device.floor_level is not None and proxy_level != device.floor_level
            )
            rise = FLOOR_HEIGHT * abs(proxy_level - device.floor_level) if other_floor else 0.0  # type: ignore[operator]
            readings.append(Reading(place[0], place[1], cast("float", advert.rssi_distance), rise, other_floor))
        return readings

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
            self._map_trackers[device.address].update(self._map_readings(device, now), now)
            if perf_counter() - started > LOCATE_BUDGET:
                break  # at least one each cycle, however slow the machine
        self.map_fixes = {
            address: tracker.fix for address, tracker in self._map_trackers.items() if tracker.fix is not None
        }

    # --- reading it ---------------------------------------------------------

    def map_snapshot(self) -> dict[str, Any]:
        """The plan and everything on it, for the map picture, the ``map`` service and diagnostics."""
        pins = self.map_pins()
        scanners = sorted(self._scanners, key=lambda scanner: scanner.address)
        proxies = [
            {
                "address": scanner.address,
                "name": scanner.name,
                "area": scanner.area_name,
                "floor": scanner.floor_name,
                "x": self.map_plan[scanner.address][0] if scanner.address in self.map_plan else None,
                "y": self.map_plan[scanner.address][1] if scanner.address in self.map_plan else None,
                "pinned": scanner.address in pins,
            }
            for scanner in scanners
        ]
        devices = []
        for address, fix in sorted(self.map_fixes.items()):
            device = self.devices.get(address)
            if device is None:
                continue
            devices.append(
                {
                    "address": address,
                    "name": device.name,
                    "area": device.area_name,
                    "floor": device.floor_name,
                    "x": round(fix.x, 2),
                    "y": round(fix.y, 2),
                    "error": round(fix.error, 2),
                    "slot": self._map_slots.setdefault(address, len(self._map_slots)),
                    "proxies": fix.proxies,
                    "misfit": fix.misfit,
                    "either_side": fix.ambiguous,  # two places fit equally well; this one is between them
                }
            )
        pairs = []
        for i, a in enumerate(scanners):
            for b in scanners[i + 1 :]:
                count = self.map_pairs.count(a.address, b.address)
                if count:
                    metres = self._map_pair_metres(a, b)
                    pairs.append(
                        {
                            "a": a.name,
                            "b": b.name,
                            "a_address": a.address,
                            "b_address": b.address,
                            "samples": count,
                            "metres": round(metres, 2) if metres is not None else None,
                        }
                    )
        return {
            "proxies": proxies,
            "devices": devices,
            "pairs": pairs,
            "background": self.map_background.geometry() if self.map_background else None,
        }

    def map_diagnostics(self) -> dict[str, Any]:
        """Map state for the diagnostics download (no addresses or names)."""
        return {
            "proxies_placed": len(self.map_plan),
            "proxies_pinned": len(self.map_pins()),
            "pairs_measured": len(self.map_pairs.samples),
            "devices_located": len(self.map_fixes),
            "background": self.map_background is not None,
            "background_problem": self.map_background_problem,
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

    async def service_pin_proxy(self, call: ServiceCall) -> ServiceResponse:
        """Give a proxy real coordinates (metres); the plan is moved, turned and scaled to match the pins."""
        proxy = self._map_proxy(call.data["proxy"])
        pins = {address: list(place) for address, place in self.map_pins().items()}
        pins[proxy.address] = [round(call.data["x"], 2), round(call.data["y"], 2)]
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
        """Forget the distances to one proxy, or all of them; returns how many pairs were forgotten."""
        before = len(self.map_pairs.samples)
        self.map_pairs.forget(address)
        for tracker in self._map_trackers.values():
            tracker.reset()
        self._map_plan_next = 0.0
        await self._map_store.async_save(self.map_pairs.to_dict())
        return before - len(self.map_pairs.samples)

    async def service_set_map_background(self, call: ServiceCall) -> ServiceResponse:
        """Put a floor plan image behind the map (``path`` and its ``width`` in metres), or remove it (no path)."""
        if "path" not in call.data:
            removed = self.options.get(CONF_MAP_BACKGROUND) is not None
            if removed:
                self._update_options(**{CONF_MAP_BACKGROUND: None})
            return {"background": None, "removed": removed}
        if "width" not in call.data:
            msg = "Say how wide the floor plan is in real life: 'width', in metres."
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
        self._update_options(**{CONF_MAP_BACKGROUND: setting})
        return {"background": {**setting, "height": background.height}}
