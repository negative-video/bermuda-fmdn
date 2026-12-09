"""
Known places on the map, mixed into the coordinator: devices put down where they really are.

On the map page a tracked device can be dragged onto the plan in two ways:

* **It stays here** (a TV, a relay in a wall box, a base station): its place is a setting, the map
  draws it there, and every reading the proxies take of it from then on is one whose real distance
  is known.
* **It is here now** (a phone set down on a spot): for ``HERE_SECONDS`` the proxies' readings of
  it are collected and kept as a *spot*. If the spot is inside a scanned room that is a Home
  Assistant area, the room learning is started there too, so the room is taught from the same visit.
  The listening then lasts as long as the teaching does (up to ``LEARN_MAX_SECONDS``): one
  countdown, and the phone can be picked up when it ends. A spot also keeps which proxies were
  listening when it was made (``listening``): a proxy added since has said nothing about that
  spot, which is not the same as having listened there and heard nothing, and the page says so.
  Put down again within ``REFRESH_METERS`` of a spot of its own, a device *refreshes* that spot:
  the proxies that hear it now replace their old figures (and a new proxy adds its own), the
  others keep theirs, and the room is taught again under the spot's name, not a second time.

Both feed ``map_calibrate.propose``, which works out the fade rate, each proxy's correction and
each device's own strength from those known distances; ``map_calibrate`` (here) saves them with
the same settings the guided calibration writes. Only pinned proxies count: a proxy Bermuda placed
itself has no known distance to anything.

**What is kept of a reading.** Not the reading itself but the proxy's *level* of the device at that
moment (``rssi_window``): the number a position is worked out from. Settings worked out from levels
are right for levels; worked out from the middle of the raw readings they would leave every
position a few dB out, as a level sits above the middle reading. Spots kept before levels were
(they hold the middle reading) are raised by ``OLD_SPOT_DB``, the usual difference.
"""

from __future__ import annotations

import math
import statistics
import uuid
from collections import deque
from typing import TYPE_CHECKING, Any

from bluetooth_data_tools import monotonic_time_coarse
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .calibration import apply_scanner_offsets
from .const import (
    CONF_ATTENUATION,
    CONF_MAP_HEARING,
    CONF_MAP_PLACED,
    CONF_REF_POWER,
    CONF_RSSI_OFFSETS,
    DEFAULT_ATTENUATION,
    DEFAULT_REF_POWER,
    DOMAIN,
    LEARN_MAX_SECONDS,
)
from .map_calibrate import MIN_READINGS, Observation, Proposal, propose
from .position_grid import Known

if TYPE_CHECKING:
    from collections.abc import Mapping

    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.area_registry import AreaEntry, AreaRegistry
    from homeassistant.helpers.floor_registry import FloorRegistry
    from homeassistant.helpers.storage import Store

    from . import BermudaConfigEntry
    from .bermuda_advert import BermudaAdvert
    from .bermuda_device import BermudaDevice
    from .map_layout import PairDistances
    from .map_walls import ScannedFloor

KNOWN_STORAGE_KEY = "bermuda_map_spots"
KNOWN_STORAGE_VERSION = 1
HERE_SECONDS = 40.0  # how long "it is here now" listens when it teaches no room
HERE_TEACH_GRACE = 20.0  # with a room to teach it listens until that is taught, and no longer than this past its limit
HEARD_WITHIN = 15.0  # a reading older than this was taken before the device was put down
KEEP_READINGS = 90  # readings kept of a fixed device by one proxy: the newest, so a moved proxy is forgotten
MAX_SPOTS = 80  # spots kept; the oldest go first
OLD_SPOT_DB = 3.0  # a level is about this far above the middle reading a spot kept before levels were
FIXED_SAVE_EVERY = 300.0  # seconds: what the fixed devices are heard at is written down this often at most
PIN_MOVED_METERS = 1.0  # a pin dragged further than this is a proxy that was moved: what it heard before is forgotten
REFRESH_METERS = 1.0  # a device put down again this close to a spot of its own refreshes that spot


def newest_by_proxy(device: BermudaDevice) -> dict[str, BermudaAdvert]:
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


class BermudaMapKnownMixin:
    """Devices at known places: where they are, what the proxies hear of them, and what that says."""

    if TYPE_CHECKING:
        # Provided by BermudaDataUpdateCoordinator and BermudaMapMixin.
        hass: HomeAssistant
        ar: AreaRegistry
        fr: FloorRegistry
        options: dict[str, Any]
        devices: dict[str, BermudaDevice]
        config_entry: BermudaConfigEntry
        map_walls: dict[str, ScannedFloor]
        _scanners: set[BermudaDevice]
        _training: dict[str, Any]
        last_training: dict[str, dict[str, Any]]
        _map_grids_next: float
        _map_model_next: float
        map_pairs: PairDistances

        def map_pins(self) -> dict[str, tuple[float, float]]: ...  # noqa: D102
        def map_listening(self, now: float) -> set[str]: ...  # noqa: D102
        def map_floor_height(self) -> float: ...  # noqa: D102
        def map_room_area(self, floor_id: str, room: str) -> AreaEntry | None: ...  # noqa: D102
        def start_training(  # noqa: D102
            self, device: BermudaDevice, area_id: str, *, replace: bool = False, label: str = ""
        ) -> dict[str, Any]: ...
        def training_status(self, address: str) -> dict[str, Any]: ...  # noqa: D102
        def reset_learning(self, area_id: str | None = None, label: str | None = None) -> bool: ...  # noqa: D102
        def _update_options(self, **changes: Any) -> None: ...

    def _known_init(self, hass: HomeAssistant) -> None:
        from homeassistant.helpers.storage import Store  # noqa: PLC0415 (lazy, like the other stores)

        self.map_spots: list[dict[str, Any]] = []  # where "it is here now" was done, and what was heard there
        self.map_here: dict[str, Any] | None = None  # the "it is here now" that is listening
        self.map_here_done: dict[str, Any] | None = None  # how the last one ended
        self._known_heard: dict[tuple[str, str], deque[float]] = {}  # (fixed device, proxy) -> raw readings
        self._known_stamp: dict[tuple[str, str], float] = {}  # (device, proxy) -> the newest advert taken
        self._known_since: dict[str, float] = {}  # fixed device -> when it was put where it is (this run)
        self._known_fixed_saved = 0.0  # when the fixed devices' readings were last written down
        self._known_store: Store[dict[str, Any]] = Store(hass, KNOWN_STORAGE_VERSION, KNOWN_STORAGE_KEY)

    async def _known_load(self) -> None:
        saved = await self._known_store.async_load()
        spots = saved.get("spots") if isinstance(saved, dict) else None
        self.map_spots = [spot for spot in spots or [] if isinstance(spot, dict) and "heard" in spot]
        # What the proxies heard of the fixed devices before Bermuda was started again: a device that
        # stays where it is was heard from that same place then. Without it every restart (and every
        # setting saved) left the map with the spots alone until the readings had been collected again.
        placed = self.map_placed()
        for entry in (saved.get("fixed") if isinstance(saved, dict) else None) or []:
            try:
                device, proxy, levels = str(entry[0]), str(entry[1]), [float(level) for level in entry[2]]
            except IndexError, TypeError, ValueError:
                continue
            if device in placed and levels and (device, proxy) not in self._known_heard:
                self._known_heard[(device, proxy)] = deque(levels, maxlen=KEEP_READINGS)

    def _known_data(self) -> dict[str, Any]:
        fixed = [
            [device, proxy, [round(level, 1) for level in levels]]
            for (device, proxy), levels in self._known_heard.items()
        ]
        return {"spots": self.map_spots, "fixed": fixed}

    async def _known_save(self) -> None:
        await self._known_store.async_save(self._known_data())

    # --- where things are -----------------------------------------------------

    def map_placed(self) -> dict[str, tuple[float, float, str | None]]:
        """Devices that stay where they are (address -> x, y in meters and the floor they are on)."""
        placed: dict[str, tuple[float, float, str | None]] = {}
        for address, place in (self.options.get(CONF_MAP_PLACED) or {}).items():
            try:
                floor = place[2] if len(place) > 2 else None
                placed[str(address)] = (float(place[0]), float(place[1]), str(floor) if floor else None)
            except IndexError, TypeError, ValueError:
                continue
        return placed

    def _known_device(self, address: str) -> BermudaDevice:
        device = self.devices.get(address)
        if device is None or not device.create_sensor or device.is_scanner:
            msg = f"'{address}' is not a device Bermuda tracks."
            raise ValueError(msg)
        return device

    def _known_floor(self, floor_id: str | None) -> str | None:
        if floor_id is not None and self.fr.async_get_floor(floor_id) is None:
            msg = f"There is no floor '{floor_id}'."
            raise ValueError(msg)
        return floor_id

    def _known_placed_changes(self, devices: Mapping[str, list[Any] | None]) -> dict[str, list[Any]]:
        """The fixed devices' setting after putting some down (a place) or taking them off (None)."""
        placed: dict[str, list[Any]] = {address: list(place) for address, place in self.map_placed().items()}
        for address, place in devices.items():
            self._known_device(address)
            if place is None:
                placed.pop(address, None)
            else:
                placed[address] = [round(float(place[0]), 3), round(float(place[1]), 3), self._known_floor(place[2])]
            # What was heard of it belongs to where it was.
            for key in [key for key in self._known_heard if key[0] == address]:
                del self._known_heard[key]
            self._known_since[address] = monotonic_time_coarse()
        return placed

    def _known_floor_moved(
        self, floor_id: str, dx: float, dy: float, placed: dict[str, list[Any]], *, no_floor_too: bool = False
    ) -> None:
        """
        A scanned floor was moved: what was put down on its drawing goes with it.

        ``no_floor_too``: and what was put down on no floor at all (it goes with the lowest floor).
        """
        with_it = (floor_id, None) if no_floor_too else (floor_id,)
        for place in placed.values():
            if (place[2] if len(place) > 2 else None) in with_it:
                place[0], place[1] = round(place[0] + dx, 3), round(place[1] + dy, 3)
        for spot in self.map_spots:
            if spot.get("floor_id") in with_it:
                spot["x"], spot["y"] = round(spot["x"] + dx, 3), round(spot["y"] + dy, 3)
        self._known_store.async_delay_save(self._known_data, 1.0)

    def _known_forget_proxy(self, address: str) -> None:
        """
        A proxy is no longer where it was: forget what it heard of the known places from there.

        Its figure goes out of every spot, and a spot that nothing else heard goes altogether. What
        it heard of the fixed devices, and of a device that is being listened to now, is collected
        again from where it is.
        """
        spots = []
        for spot in self.map_spots:
            listened = self._known_listened(spot)
            if address not in listened and address not in spot["heard"]:
                spots.append(spot)
                continue
            heard = {proxy: figure for proxy, figure in spot["heard"].items() if proxy != address}
            if heard:  # nor was it listening there, as far as its new place goes
                spots.append({**spot, "heard": heard, "listening": sorted(listened - {address})})
        self.map_spots = spots
        for kept in (self._known_heard, self._known_stamp):
            for key in [key for key in kept if key[1] == address]:
                del kept[key]
        if self.map_here is not None:
            self.map_here["heard"].pop(address, None)
        self._known_store.async_delay_save(self._known_data, 1.0)

    # --- it is here now ---------------------------------------------------------

    def _known_spot_near(self, address: str, x: float, y: float, floor_id: str | None) -> dict[str, Any] | None:
        """The spot of its own a device is put down on again: its nearest on that floor within ``REFRESH_METERS``."""
        near = [
            (math.hypot(spot["x"] - x, spot["y"] - y), number)
            for number, spot in enumerate(self.map_spots)
            if spot["device"] == address and spot.get("floor_id") == floor_id
        ]
        apart, number = min(near, default=(math.inf, 0))
        return self.map_spots[number] if apart <= REFRESH_METERS else None

    def map_here_start(self, address: str, x: float, y: float, floor_id: str | None, *, teach: bool = True) -> None:
        """
        Start listening to a device that was just put down at a spot; with ``teach``, teach its room too.

        On a spot of its own (``_known_spot_near``) the listening refreshes that spot, and the room
        is taught under the name the spot taught it by before: ``start_training`` then teaches that
        room spot again, where a new name would add a second one beside it.
        """
        device = self._known_device(address)
        if address in self.map_placed():
            msg = f"{device.name} has a fixed place on the map. Take it off that place first."
            raise ValueError(msg)
        floor_id = self._known_floor(floor_id)
        drawn = self.map_walls.get(floor_id) if floor_id else None
        room = drawn.room_at(x, y) if drawn is not None else None
        area = self.map_room_area(floor_id, room.name) if floor_id and room else None
        self.map_here_stop()
        again = self._known_spot_near(address, x, y, floor_id)
        taught = None  # the room spot this visit teaches: its area and its name
        if teach and area is not None:
            same_room = again is not None and again.get("area_id") == area.id
            taught = [area.id, (again.get("label") if again and same_room else None) or f"Map {x:.1f}, {y:.1f}"]
            self.start_training(device, taught[0], label=taught[1])
        now = monotonic_time_coarse()
        teaching = taught is not None
        self.map_here = {
            "device": address,
            "name": device.name,
            "x": round(x, 3),
            "y": round(y, 3),
            "floor_id": floor_id,
            "started": now,
            "until": now + (LEARN_MAX_SECONDS + HERE_TEACH_GRACE if teaching else HERE_SECONDS),
            "heard": {},
            "room": area.name if area is not None else None,
            "teaching": teaching,
            "refresh": again is not None,
            "spot": again["id"] if again is not None else None,  # the spot it refreshes
            "taught": taught,
        }
        self.map_here_done = None
        # Only what the proxies hear from now on was heard at this spot.
        for advert in device.adverts.values():
            self._known_stamp[(address, advert.scanner_address)] = advert.stamp or 0.0

    def map_here_stop(self) -> None:
        """
        Stop the "it is here now" that is listening.

        The room it was teaching is given up. The spot is kept all the same once it was listened to
        for as long as a spot alone takes: stopping a five-minute teaching halfway loses no spot.
        """
        run = self.map_here
        if run is None:
            return
        if run["teaching"] and self._training.pop(run["device"], None) is not None:
            run["taught"] = None
        now = monotonic_time_coarse()
        if now - run["started"] >= HERE_SECONDS:
            self._known_finish_here(now)
        else:
            self.map_here = None

    def _known_here_over(self, run: dict[str, Any], now: float) -> bool:
        """Whether the listening is done: its time is up, or the room it also teaches has been taught."""
        if now >= run["until"]:
            return True
        taught = run["teaching"] and run["device"] not in self._training
        return bool(taught and now - run["started"] >= HERE_SECONDS)

    @staticmethod
    def _known_listened(spot: Mapping[str, Any]) -> set[str]:
        """The proxies that were listening when a spot was made; for one kept before that was: those that heard it."""
        return set(spot["listening"] if "listening" in spot else spot["heard"])

    def _known_finish_here(self, now: float) -> None:
        """
        The listening is over: keep the spot if a proxy heard enough of the device.

        A spot that taught its room keeps which room spot that was (``area_id`` and ``label``), so
        that it can teach that one again. A listening that refreshes a spot (``map_here_start``)
        leaves that spot with its id, at the new place and time: each proxy that heard the device
        now replaces its old figure, the others keep theirs, and the proxies that were listening
        either time were listening.
        """
        run, self.map_here = self.map_here, None
        assert run is not None  # noqa: S101
        heard = {
            proxy: [round(statistics.median(readings), 1), len(readings)]
            for proxy, readings in run["heard"].items()
            if len(readings) >= MIN_READINGS
        }
        old = next((spot for spot in self.map_spots if heard and spot["id"] == run["spot"]), None)
        done = {key: run[key] for key in ("device", "name", "x", "y", "floor_id", "room", "teaching")}
        done.update(kept=bool(heard), proxies=len(heard), refresh=old is not None)
        if heard:
            spot = {key: run[key] for key in ("device", "name", "x", "y", "floor_id")}
            spot.update(
                id=uuid.uuid4().hex[:8],
                at=dt_util.utcnow().isoformat(timespec="seconds"),
                heard=heard,
                levels=True,
                listening=sorted({*self.map_listening(now), *heard}),
            )
            # The room spot it taught, unless that teaching was given up or heard too little to be kept.
            if run["taught"] and self.last_training.get(run["device"], {}).get("kept", True):
                spot.update(area_id=run["taught"][0], label=run["taught"][1])
            if old is not None:
                spot = self._known_refreshed(old, spot)
            self.map_spots = [*(kept for kept in self.map_spots if kept is not old), spot][-MAX_SPOTS:]
            if old is not None and old.get("area_id") != spot.get("area_id"):
                self._known_forget_taught(old)  # it teaches another room now, and no longer the one it was in
            self._known_store.async_delay_save(self._known_data, 1.0)
            self._map_grids_next = self._map_model_next = 0.0  # the wall model goes by the known places as they are
        self.map_here_done = done

    def _known_refreshed(self, old: Mapping[str, Any], new: Mapping[str, Any]) -> dict[str, Any]:
        """A spot the device was put down on again: the new one, with what only the old one has."""
        # What the old spot holds is put as levels, as the new figures are.
        raise_by = 0.0 if old.get("levels") else OLD_SPOT_DB
        before = {proxy: [round(float(rssi) + raise_by, 1), count] for proxy, (rssi, count) in old["heard"].items()}
        return {
            **old,  # the room spot it taught stays the one it teaches, if this visit taught none
            **new,
            "id": old["id"],
            "heard": {**before, **new["heard"]},
            "listening": sorted(self._known_listened(old) | set(new["listening"])),
        }

    def _known_forget_taught(self, spot: Mapping[str, Any]) -> None:
        """Forget the room spot that a spot taught and no longer does, unless another spot taught that same one."""
        taught = (spot.get("area_id"), spot.get("label"))
        if all(taught) and not any((other.get("area_id"), other.get("label")) == taught for other in self.map_spots):
            self.reset_learning(*taught)

    def map_forget_spots(self, ids: list[str]) -> None:
        """
        Forget spots (by their id), and with each the room spot it taught.

        A spot kept before spots said what they taught is only taken off the map: its room spot,
        if it taught one, is forgotten with ``bermuda.reset_learning``.
        """
        gone = [spot for spot in self.map_spots if spot["id"] in ids]
        self.map_spots = [spot for spot in self.map_spots if spot["id"] not in ids]
        for spot in gone:
            self._known_forget_taught(spot)
        self._known_store.async_delay_save(self._known_data, 1.0)
        self._map_grids_next = self._map_model_next = 0.0  # the wall model goes by the known places that are left

    # --- what the proxies hear ----------------------------------------------------

    def _known_sample(self, now: float) -> None:
        """Each cycle: take the new readings of the fixed devices and of the device that is "here now"."""
        proxies = {scanner.address for scanner in self._scanners}
        placed = self.map_placed()
        here = self.map_here
        for address in {*placed, *([here["device"]] if here else [])}:
            device = self.devices.get(address)
            # (One reading from each proxy: a phone that changed its address is heard under two for a while.)
            for advert in newest_by_proxy(device).values() if device is not None else ():
                key = (address, advert.scanner_address)
                stamp = advert.stamp or 0.0
                if (
                    advert.scanner_address not in proxies
                    or advert.rssi is None
                    or stamp <= self._known_stamp.get(key, 0.0)
                    or now - stamp > HEARD_WITHIN
                ):
                    continue
                self._known_stamp[key] = stamp
                # The proxy's level now, from what it heard since the device was put there.
                since = self._known_since.get(address) if address in placed else here["started"]  # type: ignore[index]
                level = advert.level(now, since)
                heard = level.rssi if level is not None else float(advert.rssi)
                if address in placed:
                    self._known_heard.setdefault(key, deque(maxlen=KEEP_READINGS)).append(heard)
                    if now - self._known_fixed_saved >= FIXED_SAVE_EVERY:
                        # (A delayed save put off again at every reading would never be written.)
                        self._known_fixed_saved = now
                        self._known_store.async_delay_save(self._known_data, 1.0)
                else:
                    here["heard"].setdefault(advert.scanner_address, []).append(heard)  # type: ignore[index]
        if here is not None and self._known_here_over(here, now):
            self._known_finish_here(now)

    def map_known(self) -> list[Known]:
        """Every (device at a known place, pinned proxy) pair heard often enough: the distance, the level, the place."""
        pins = self.map_pins()
        proxies = {scanner.address: scanner for scanner in self._scanners if scanner.address in pins}
        height = self.map_floor_height()

        def meters(x: float, y: float, floor_id: str | None, proxy: BermudaDevice) -> float:
            floor = self.fr.async_get_floor(floor_id) if floor_id else None
            level = floor.level if floor is not None else None
            apart = level is not None and proxy.floor_level is not None
            rise = height * abs(level - proxy.floor_level) if apart else 0.0  # type: ignore[operator]
            px, py = pins[proxy.address]
            return math.sqrt((x - px) ** 2 + (y - py) ** 2 + rise**2)

        seen = []
        for address, (x, y, floor_id) in self.map_placed().items():
            for proxy in proxies.values():
                readings = self._known_heard.get((address, proxy.address), ())
                if len(readings) >= MIN_READINGS:
                    distance = meters(x, y, floor_id, proxy)
                    heard = Observation(address, proxy.address, distance, statistics.median(readings), len(readings))
                    seen.append(Known(heard, x, y, floor_id))
        for spot in self.map_spots:
            raise_by = 0.0 if spot.get("levels") else OLD_SPOT_DB
            for proxy_address, (rssi, count) in spot["heard"].items():
                if (pinned := proxies.get(proxy_address)) is not None:
                    distance = meters(spot["x"], spot["y"], spot.get("floor_id"), pinned)
                    heard = Observation(spot["device"], proxy_address, distance, float(rssi) + raise_by, int(count))
                    seen.append(Known(heard, spot["x"], spot["y"], spot.get("floor_id")))
        return seen

    def map_observations(self) -> list[Observation]:
        """What ``map_known`` has, as the calibration wants it."""
        return [one.seen for one in self.map_known()]

    # --- what that says -------------------------------------------------------------

    def _known_ref_power(self, address: str) -> float:
        """The strength at 1 m Bermuda uses for a device now: its own if it has one, else the shared setting."""
        device = self.devices.get(address)
        if device is not None and device.ref_power:
            return float(device.ref_power)
        return float(self.options.get(CONF_REF_POWER, DEFAULT_REF_POWER))

    def _known_proposal(self) -> Proposal | None:
        observations = self.map_observations()
        return propose(
            observations,
            attenuation=float(self.options.get(CONF_ATTENUATION, DEFAULT_ATTENUATION)),
            offsets=dict(self.options.get(CONF_RSSI_OFFSETS) or {}),
            ref_powers={seen.device: self._known_ref_power(seen.device) for seen in observations},
            typical=float(self.options.get(CONF_REF_POWER, DEFAULT_REF_POWER)),
            # Proxies corrected from known places before: a new proxy is fitted around them, not they around it.
            settled=tuple(self.options.get(CONF_MAP_HEARING) or ()),
        )

    def _known_name(self, address: str) -> str:
        device = self.devices.get(address)
        if device is not None:
            return str(device.area_name or device.name) if device.is_scanner else str(device.name)
        return next((str(spot["name"]) for spot in self.map_spots if spot["device"] == address), address)

    def map_calibration(self) -> dict[str, Any] | None:
        """What the known places ask the distance settings to be, set beside what they are; None: nothing yet."""
        proposal = self._known_proposal()
        if proposal is None:
            return None
        offsets = self.options.get(CONF_RSSI_OFFSETS) or {}
        return {
            "attenuation": {
                "now": float(self.options.get(CONF_ATTENUATION, DEFAULT_ATTENUATION)),
                "then": proposal.attenuation,
                "fitted": proposal.attenuation_fitted,
            },
            "proxies": [
                {"address": a, "name": self._known_name(a), "now": float(offsets.get(a, 0.0)), "then": then}
                for a, then in proposal.offsets.items()
            ],
            # Proxies heard at too few known places to be corrected: they need more.
            "thin": [self._known_name(a) for a in proposal.thin],
            "devices": [
                {"address": a, "name": self._known_name(a), "now": self._known_ref_power(a), "then": then}
                for a, then in proposal.ref_powers.items()
            ],
            "spread": proposal.rms,
            "meters_off_before": proposal.meters_off_before,
            "meters_off_after": proposal.meters_off_after,
            "rows": [
                {**row, "device": self._known_name(str(row["device"])), "proxy": self._known_name(str(row["proxy"]))}
                for row in proposal.rows
            ],
        }

    async def map_calibrate(self) -> None:
        """
        Save what ``map_calibration`` proposes: the same settings the guided calibration writes.

        Each device's strength goes through its own *Calibration Ref Power* number, so it is kept
        over restarts. Saving the rest starts Bermuda again, as changing those settings always does.
        """
        proposal = self._known_proposal()
        if proposal is None:
            msg = "There is nothing to calibrate from yet: pin a proxy and put a device down at a known place."
            raise ValueError(msg)
        registry = er.async_get(self.hass)
        for address, power in proposal.ref_powers.items():
            device = self.devices.get(address)
            if device is None or power == self._known_ref_power(address):
                continue
            entity_id = registry.async_get_entity_id("number", DOMAIN, f"{device.unique_id}_ref_power")
            if entity_id is not None and self.hass.states.get(entity_id) is not None:
                await self.hass.services.async_call(
                    "number", "set_value", {"entity_id": entity_id, "value": power}, blocking=True
                )
            else:
                device.set_ref_power(power)
        now = self.options.get(CONF_RSSI_OFFSETS) or {}
        changed = {proxy: offset for proxy, offset in proposal.offsets.items() if offset != now.get(proxy, 0.0)}
        # The distances between proxies were worked out with the settings as they were: those of a proxy
        # whose correction changes (all of them, with another fade rate) are measured again.
        if proposal.attenuation != float(self.options.get(CONF_ATTENUATION, DEFAULT_ATTENUATION)):
            self.map_pairs.forget()
        for proxy in changed:
            self.map_pairs.forget(proxy)
        if changed:
            apply_scanner_offsets(self.hass, self.config_entry, changed)
        changes: dict[str, Any] = {}
        # These proxies' corrections now come from real distances: the room estimate may rely on them.
        # (Not one heard at too few known places: its correction is the one it had.)
        measured = set(proposal.offsets).difference(proposal.thin)
        hearing = sorted({*(self.options.get(CONF_MAP_HEARING) or ()), *measured})
        if hearing != list(self.options.get(CONF_MAP_HEARING) or ()):
            changes[CONF_MAP_HEARING] = hearing
        if proposal.attenuation != float(self.options.get(CONF_ATTENUATION, DEFAULT_ATTENUATION)):
            changes[CONF_ATTENUATION] = proposal.attenuation
        if changes:
            self._update_options(**changes)

    def map_corrected(self) -> set[str]:
        """
        The proxies whose hearing has a correction.

        ``map_calibrate`` notes every proxy it worked a correction out for (``CONF_MAP_HEARING``),
        the one whose correction came out as nothing included: that one is corrected too. A proxy
        the guided calibration measured has an offset that is not zero.
        """
        offsets = self.options.get(CONF_RSSI_OFFSETS) or {}
        measured = (address for address, offset in offsets.items() if offset)
        return {*(self.options.get(CONF_MAP_HEARING) or ()), *measured}

    # --- for the page and the picture -------------------------------------------------

    def _known_on_snapshot(self, devices: list[dict[str, Any]], floor_id: str | None) -> list[dict[str, Any]]:
        """
        Put the fixed devices where they are on a map snapshot.

        A fixed device is drawn at its place, on its place's floor; where Bermuda worked it out to
        be is kept beside it (``estimate``), which shows how far off the map is there.
        """
        placed = self.map_placed()
        if not placed:
            return devices
        listed = {device["address"]: device for device in devices}
        for address, (x, y, on_floor) in placed.items():
            device = self.devices.get(address)
            if device is None:
                continue
            entry = listed.pop(address, None)
            floor = on_floor or device.floor_id
            if floor_id is not None and floor != floor_id:
                continue
            if entry is None:  # not located (or located on another floor's map): it is still where it is
                fix = self.map_fixes.get(address)  # type: ignore[attr-defined]
                entry = {
                    "address": address,
                    "name": device.name,
                    "area": device.area_name,
                    "slot": self._map_slots.setdefault(address, len(self._map_slots)),  # type: ignore[attr-defined]
                    "proxies": fix.proxies if fix else 0,
                    "misfit": fix.misfit if fix else None,
                    "either_side": False,
                    **({"x": round(fix.x, 2), "y": round(fix.y, 2), "error": round(fix.error, 2)} if fix else {}),
                }
            floor_entry = self.fr.async_get_floor(floor) if floor else None
            estimate = {key: entry[key] for key in ("x", "y", "error")} if "x" in entry else None
            entry.update(
                x=x,
                y=y,
                error=0.0,
                either_side=False,
                placed=True,
                estimate=estimate,
                floor_id=floor,
                floor=floor_entry.name if floor_entry is not None else device.floor_name,
            )
            listed[address] = entry
        kept = [
            device for device in devices if device["address"] in listed and not listed[device["address"]].get("placed")
        ]
        return sorted([*kept, *(d for d in listed.values() if d.get("placed"))], key=lambda d: d["address"])

    def _known_page(self) -> dict[str, Any]:
        """What the map page shows of all this."""
        now = monotonic_time_coarse()
        placed = self.map_placed()
        pins = self.map_pins()
        pinned = {scanner.address for scanner in self._scanners if scanner.address in pins}

        def run(state: dict[str, Any] | None, **more: Any) -> dict[str, Any] | None:
            if state is None:
                return None
            hidden = ("heard", "started", "until", "spot", "taught")
            shown = {key: value for key, value in state.items() if key not in hidden}
            status = self.training_status(state["device"]) if state["teaching"] else None
            if status is not None:
                keys = ("training", "samples", "samples_wanted", "last_result")
                shown["training"] = {key: status[key] for key in keys}
            return {**shown, **more}

        here = self.map_here
        # One countdown: with a room to teach, to the latest the teaching can end (it may end sooner).
        lasts = LEARN_MAX_SECONDS if here and here["teaching"] else HERE_SECONDS
        return {
            "tracked": sorted(
                (
                    {
                        "address": device.address,
                        "name": device.name,
                        "area": device.area_name,
                        "floor_id": device.floor_id,
                        "placed": device.address in placed,
                    }
                    for device in self.devices.values()
                    if device.create_sensor and not device.is_scanner
                ),
                key=lambda device: str(device["name"]).casefold(),
            ),
            "spots": [
                {
                    **{key: spot.get(key) for key in ("id", "device", "name", "x", "y", "floor_id", "at")},
                    "proxies": len(spot["heard"]),
                    # Of the proxies pinned now: how many heard it, and which were not listening then.
                    "counted": len(pinned.intersection(spot["heard"])),
                    "of": len(pinned),
                    "missing": sorted(self._known_name(proxy) for proxy in pinned - self._known_listened(spot)),
                }
                for spot in self.map_spots
            ],
            "here": run(
                here,
                seconds_left=max(0, round(here["started"] + lasts - now)) if here else 0,
                seconds=lasts,
                proxies=len(here["heard"]) if here else 0,
            ),
            "here_done": run(self.map_here_done),
            "here_seconds": round(HERE_SECONDS),
            "here_teach_seconds": round(LEARN_MAX_SECONDS),
            "here_refresh_meters": REFRESH_METERS,
            "readings": len(self.map_observations()),
        }
