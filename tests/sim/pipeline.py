"""
Bermuda's own pipeline, run on simulated adverts.

Every reading goes through the real ``BermudaAdvert`` (its filters, its distance smoothing), the
readings a fix is made from are put together the way ``coordinator_map`` does it, and the fix comes
from the real ``position`` solver. The settings (fade rate, each proxy's correction, each known
device's strength) come from the real ``map_calibrate.propose``, fed what the proxies heard of
devices at known places, as the map page does it.

Only the Home Assistant objects around the pipeline are stand-ins.
"""

from __future__ import annotations

import importlib
import json
import math
import os
import random
import statistics
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from custom_components.bermuda import bermuda_advert
from custom_components.bermuda.bermuda_advert import BermudaAdvert
from custom_components.bermuda.const import (
    CONF_ATTENUATION,
    CONF_MAX_VELOCITY,
    CONF_REF_POWER,
    CONF_RSSI_OFFSETS,
    CONF_SMOOTHING_SAMPLES,
    DEFAULT_ATTENUATION,
    DEFAULT_MAX_VELOCITY,
    DEFAULT_REF_POWER,
    DEFAULT_SMOOTHING_SAMPLES,
    MOBILITY_MOVING,
    UPDATE_INTERVAL,
)
from custom_components.bermuda.coordinator_map import (
    FLOOR_DBM,
    FRESH_SECONDS,
    LOCATE_EVERY,
    REACH_MAX,
    REACH_MIN,
    SILENT_LEAST,
    proxy_reading,
)
from custom_components.bermuda.map_calibrate import MIN_READINGS, Observation, WallModel, propose, wall_model
from custom_components.bermuda.position import (
    RATIO_SIGMA,
    SCALE_SIGMA,
    SILENT_SURE,
    Fix,
    PositionTracker,
    Reading,
    Silent,
)
from custom_components.bermuda.position_grid import Grid, Known, Placed, floor_grids
from custom_components.bermuda.reception import ReceptionLog
from custom_components.bermuda.rssi_window import steady_db
from custom_components.bermuda.util import rssi_to_metres

from .world import FLOOR_HEIGHT, TYPICAL_POWER, House, Proxy

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

# For trying a constant out: BERMUDA_SIM_TUNE='{"rssi_window.WINDOW_SECONDS": 12}' sets it in every process.
for _name, _value in json.loads(os.environ.get("BERMUDA_SIM_TUNE", "{}")).items():
    _module, _constant = _name.rsplit(".", 1)
    setattr(importlib.import_module(f"custom_components.bermuda.{_module}"), _constant, _value)


@dataclass(frozen=True)
class Arm:
    """Which of the map maths a run uses: each switch is one change, so each can be scored on its own."""

    name: str
    level: bool = False  # distances from each advert's level over the last seconds, not its smoothed distance
    sigma: bool = False  # each reading says how far off it may be
    loudness: bool = False  # a device's loudness is carried from fix to fix
    grid: bool = False  # every place on the scanned floor is weighed, instead of a best point searched for
    walls: bool = False  # ...with the walls on the way counted, by the map's own wall model
    # Not something Bermuda can do: every wall's real loss is known. It shows how much a wall model
    # could give at best, to tell a poor model from a poor use of it.
    oracle: bool = False
    left_over: bool = False  # what the wall model leaves over at the known places is mapped and used too
    # How far off a level stays is what the known places measured, not the guess for any home.
    measured: bool = False
    # A reading's age is counted from when the device was last heard at all, not from now.
    together: bool = False


BASELINE = Arm("baseline")
LEVEL = Arm("1 level", level=True)
SIGMA = Arm("2 sigma", level=True, sigma=True)
LOUDNESS = Arm("3 loudness", level=True, sigma=True, loudness=True)
GRID = Arm("4a grid", level=True, sigma=True, loudness=True, grid=True)
WALLS = Arm("4 walls", level=True, sigma=True, loudness=True, grid=True, walls=True)
LEFT_OVER = Arm("5 left over", level=True, sigma=True, loudness=True, grid=True, walls=True, left_over=True)
MEASURED = Arm(
    "6 measured", level=True, sigma=True, loudness=True, grid=True, walls=True, left_over=True, measured=True
)
TOGETHER = Arm(
    "7 together",
    level=True,
    sigma=True,
    loudness=True,
    grid=True,
    walls=True,
    left_over=True,
    measured=True,
    together=True,
)
# Each adds one change to the one before.
ARMS = [BASELINE, LEVEL, SIGMA, LOUDNESS, GRID, WALLS, LEFT_OVER, MEASURED, TOGETHER]
ORACLE = Arm("oracle walls", level=True, sigma=True, loudness=True, grid=True, walls=True, oracle=True)


@dataclass
class Settings:
    """What Bermuda is set to: the numbers a calibration writes."""

    attenuation: float = float(DEFAULT_ATTENUATION)
    ref_power: float = DEFAULT_REF_POWER
    offsets: dict[str, float] = field(default_factory=dict)  # proxy -> correction, dB
    powers: dict[str, float] = field(default_factory=dict)  # device -> its own strength at 1 m
    walls: WallModel | None = None  # the map's own model, with the walls counted
    known: list[Known] = field(default_factory=list)  # what the settings were worked out from

    def options(self) -> dict:
        return {
            CONF_ATTENUATION: self.attenuation,
            CONF_REF_POWER: self.ref_power,
            CONF_RSSI_OFFSETS: dict(self.offsets),
            CONF_MAX_VELOCITY: DEFAULT_MAX_VELOCITY,
            CONF_SMOOTHING_SAMPLES: DEFAULT_SMOOTHING_SAMPLES,
        }


@dataclass
class Sender:
    """A device that advertises: how loud, how often, and where it is at any moment."""

    address: str
    power: float  # dBm at 1 m, as an ordinary proxy hears it
    interval: float  # seconds between adverts
    where: Callable[[float], tuple[float, float, int]]  # seconds since it appeared -> x, y, floor
    still: bool = True
    muffled: Callable[[float], float] = lambda _t: 0.0  # dB lost at a moment (a phone going into a pocket)
    phase: float = 0.0


class _Packet:
    """What Bermuda is handed for one advert."""

    tx_power = None
    local_name = None
    manufacturer_data: dict = {}
    service_data: dict = {}
    service_uuids: list = []

    def __init__(self, rssi: int) -> None:
        self.rssi = rssi


class _ScannerStub:
    """As much of a proxy's ``BermudaDevice`` as an advert touches."""

    is_remote_scanner = True

    def __init__(self, proxy: Proxy) -> None:
        self.address = proxy.address
        self.name = self.area_name = proxy.name
        self.area_id = proxy.name.lower()
        self.floor_level = proxy.level
        self.last_seen = 0.0
        self.stamps: dict[str, float] = {}

    def async_as_scanner_get_stamp(self, address: str) -> float | None:
        return self.stamps.get(address)


class _DeviceStub:
    """As much of a tracked ``BermudaDevice`` as an advert touches."""

    name_bt_local_name = None
    tracker_type = "simulated"
    create_sensor = False

    def __init__(self, address: str, ref_power: float) -> None:
        self.address = self.name = address
        self.ref_power = ref_power
        self.adverts: dict[str, BermudaAdvert] = {}

    def get_mobility_type(self) -> str:
        return MOBILITY_MOVING

    def process_manufacturer_data(self, _advert: BermudaAdvert) -> None: ...
    def process_service_data(self, _advert: BermudaAdvert) -> None: ...
    def make_name(self) -> None: ...


class _Clock:
    now = 1000.0


@contextmanager
def simulated_time() -> Iterator[_Clock]:
    """Run Bermuda's adverts on the simulation's clock instead of the machine's."""
    clock = _Clock()
    real = bermuda_advert.monotonic_time_coarse
    bermuda_advert.monotonic_time_coarse = lambda: clock.now
    try:
        yield clock
    finally:
        bermuda_advert.monotonic_time_coarse = real


class Bermuda:
    """One house's worth of Bermuda: adverts in, positions out."""

    def __init__(self, house: House, settings: Settings, arm: Arm, clock: _Clock) -> None:
        self.house = house
        self.settings = settings
        self.arm = arm
        self.clock = clock
        self.options = settings.options()
        self.scanners = {proxy.address: _ScannerStub(proxy) for proxy in house.proxies}
        self.devices: dict[str, _DeviceStub] = {}
        self.trackers: dict[str, PositionTracker] = {}
        self.located: dict[str, float] = {}
        self.reception = ReceptionLog()

    def device(self, address: str) -> _DeviceStub:
        if address not in self.devices:
            self.devices[address] = _DeviceStub(address, self.settings.powers.get(address, 0))
            self.trackers[address] = PositionTracker()
        return self.devices[address]

    def heard(self, address: str, proxy: str, stamp: float, rssi: int) -> None:
        """A proxy took a reading of a device: what ``process_advertisement`` does with it."""
        device, scanner = self.device(address), self.scanners[proxy]
        scanner.stamps[address] = stamp
        if proxy in device.adverts:
            device.adverts[proxy].update_advertisement(_Packet(rssi), scanner)
        else:
            device.adverts[proxy] = BermudaAdvert(device, _Packet(rssi), self.options, scanner)

    def end_cycle(self) -> None:
        """The end of an update cycle: every advert works out its distance."""
        for device in self.devices.values():
            for proxy, advert in device.adverts.items():
                advert.calculate_data()
                if advert.stamp:
                    self.reception.note(device.address, proxy, advert.stamp, advert.rssi)

    def louder_db(self, address: str) -> float:
        """How much louder the map's wall model has a device than the setting in use, when this arm uses one."""
        model = self.settings.walls
        if not self.arm.walls or model is None or address not in model.ref_powers:
            return 0.0
        return model.ref_powers[address] - (self.devices[address].ref_power or self.settings.ref_power)

    def steady(self) -> float:
        """What a place does to a level in this home, as ``coordinator_map._map_steady`` has it."""
        model = self.settings.walls
        return steady_db(model.unseen_rms if self.arm.measured and model is not None else None)

    def quiet(self, address: str) -> float:
        """How long ago any proxy last heard a device, as ``coordinator_map._map_quiet`` has it, when this arm uses it."""
        now = self.clock.now
        if not self.arm.together:
            return 0.0
        fresh = [
            now - (advert.stamp or 0.0)
            for advert in self.devices[address].adverts.values()
            if advert.rssi_distance and now - (advert.stamp or 0.0) <= FRESH_SECONDS
        ]
        return min(fresh, default=0.0)

    def readings(self, address: str, level: int) -> list[Reading]:
        """What the proxies measure to a device, as ``coordinator_map._map_readings`` puts it together."""
        now = self.clock.now
        readings = []
        quiet = self.quiet(address)
        for proxy in self.house.proxies:
            advert = self.devices[address].adverts.get(proxy.address)
            if advert is None or not advert.rssi_distance or now - (advert.stamp or 0.0) > FRESH_SECONDS:
                continue
            other_floor = proxy.level != level
            rise = FLOOR_HEIGHT * abs(proxy.level - level) if other_floor else 0.0
            if self.arm.level:
                reading = proxy_reading(
                    advert,
                    (proxy.x, proxy.y),
                    rise,
                    now,
                    other_floor=other_floor,
                    louder_db=self.louder_db(address),
                    steady=self.steady(),
                    quiet=quiet,
                )
                readings.append(reading if self.arm.sigma else replace(reading, sigma=RATIO_SIGMA))
            else:
                readings.append(Reading(proxy.x, proxy.y, advert.rssi_distance, rise, other_floor, proxy=proxy.address))
        return readings

    def silent(self, address: str, level: int, heard: set[str]) -> list[Silent]:
        """The proxies that listen and do not hear a device, as ``coordinator_map._map_silent`` puts them together."""
        now = self.clock.now
        silent = []
        for proxy in self.house.proxies:
            if proxy.address in heard or proxy.level != level or not heard:
                continue
            sure = min(self.reception.chance_heard(address, proxy.address, now), SILENT_SURE)
            if sure < SILENT_LEAST:
                continue
            power = (self.devices[address].ref_power or self.settings.ref_power) + self.louder_db(address)
            offset = self.settings.offsets.get(proxy.address, 0.0)
            reach = rssi_to_metres(FLOOR_DBM + offset, power, self.settings.attenuation)
            silent.append(Silent(proxy.x, proxy.y, min(max(reach, REACH_MIN), REACH_MAX), sure, proxy=proxy.address))
        return silent

    def locate(self, address: str, level: int) -> Fix | None:
        """The device's position if it is due a new one (as ``_map_locate`` paces it), else the last."""
        now = self.clock.now
        tracker = self.trackers[address]
        if now - self.located.get(address, -math.inf) >= LOCATE_EVERY:
            self.located[address] = now
            if not self.arm.loudness:  # as it was: each fix works the loudness out afresh
                tracker.loudness, tracker.loudness_sigma, tracker.elsewhere = 0.0, SCALE_SIGMA, (0.0, SCALE_SIGMA)
            # Built when the first position is asked for: while calibrating there are no settings to build from yet.
            grid = _grids(self.house, self.settings, self.arm).get(level) if self.arm.grid else None
            readings = self.readings(address, level)
            silent = self.silent(address, level, {reading.proxy for reading in readings})
            tracker.update(readings, now, silent, grid, self.quiet(address))
        return tracker.fix


_GRIDS: dict[tuple[int, int, str], dict[int, Grid]] = {}


def _grids(house: House, settings: Settings, arm: Arm) -> dict[int, Grid]:
    """A grid for each floor of the house, as ``coordinator_map`` builds them (kept: they are the same every batch)."""
    key = (house.seed, len(house.proxies), arm.name)
    if key not in _GRIDS:
        plans = {str(storey.level): storey.plan for storey in house.storeys}
        proxies = [Placed(proxy.address, proxy.x, proxy.y, str(proxy.level), proxy.level) for proxy in house.proxies]
        built = floor_grids(
            plans,
            {floor: int(floor) for floor in plans},
            proxies,
            settings.known if arm.walls and not arm.oracle else [],
            height=FLOOR_HEIGHT,
            rate=settings.attenuation,
            offsets=settings.offsets,
            typical=settings.ref_power,
            left_over=arm.left_over,
        )
        if arm.oracle:
            model = settings.walls
            for floor, shape in built.shapes.items():
                for proxy in house.proxies:
                    shape.walls[proxy.address] = [
                        house.walls_between(proxy, x, y, int(floor))[0] for x, y in zip(shape.xs, shape.ys, strict=True)
                    ]
                built.grids[floor] = Grid(
                    shape,
                    rate=settings.attenuation,
                    open_rate=model.rate,
                    wall_db=model.wall_db,
                    floor_db=model.floor_db,
                    offsets={p: offset - settings.offsets.get(p, 0.0) for p, offset in model.offsets.items()},
                )
        else:
            settings.walls = built.model
        _GRIDS[key] = {int(floor): grid for floor, grid in built.grids.items()}
    return _GRIDS[key]


def play(
    house: House,
    bermuda: Bermuda,
    senders: list[Sender],
    seconds: float,
    rng: random.Random,
    each_cycle: Callable[[float], None] | None = None,
) -> None:
    """Let the senders advertise for a while, Bermuda taking a reading per proxy and device each cycle."""
    clock = bermuda.clock
    start = clock.now
    sent = {sender.address: 0 for sender in senders}
    while clock.now - start < seconds:
        clock.now += UPDATE_INTERVAL
        elapsed = clock.now - start
        for sender in senders:
            latest: dict[str, tuple[float, int]] = {}
            # Every advert since the last cycle; Bermuda only sees the newest each proxy caught.
            while sender.phase + sent[sender.address] * sender.interval <= elapsed:
                at = sender.phase + sent[sender.address] * sender.interval
                sent[sender.address] += 1
                x, y, level = sender.where(at)
                for proxy in house.proxies:
                    rssi = house.hear(
                        proxy,
                        x,
                        y,
                        level,
                        sender.power,
                        start + at,
                        rng,
                        still=sender.still,
                        extra_db=-sender.muffled(at),
                    )
                    if rssi is not None:
                        latest[proxy.address] = (start + at, rssi)
            for proxy_address, (stamp, rssi) in latest.items():
                bermuda.heard(sender.address, proxy_address, stamp, rssi)
        bermuda.end_cycle()
        if each_cycle is not None:
            each_cycle(elapsed)


# --- settings from known places -------------------------------------------------------


@dataclass
class KnownPlace:
    """A device at a known place, for calibrating: a fixed device, or a phone set down on a spot."""

    address: str
    power: float
    interval: float
    x: float
    y: float
    level: int


def known_places(house: House, rng: random.Random, fixed: int, spots: int) -> list[KnownPlace]:
    """Some devices that never move, and one phone set down on several spots."""
    from .world import random_place  # noqa: PLC0415

    known = [
        KnownPlace(f"f0:00:00:00:00:{i:02x}", TYPICAL_POWER + rng.gauss(0, 3), 1.0, *random_place(house, rng))
        for i in range(fixed)
    ]
    phone_power = TYPICAL_POWER + rng.gauss(0, 3)
    known += [KnownPlace(PHONE, phone_power, 0.5, *random_place(house, rng)) for _ in range(spots)]
    return known


PHONE = "c0:00:00:00:00:01"  # the phone that was set down on the spots: its strength is known afterwards


def calibrate(house: House, known: list[KnownPlace], arm: Arm, rng: random.Random, seconds: float = 90.0) -> Settings:
    """
    Listen to each known device where it is, then let ``map_calibrate.propose`` work the settings out.

    As ``coordinator_map_known`` does it: one raw reading per new advert a proxy catches, the
    middle of them kept, a proxy counted only when it caught enough.
    """
    start = Settings()
    observations = []
    known_readings: list[Known] = []
    with simulated_time() as clock:
        for place in known:
            bermuda = Bermuda(house, start, arm, clock)
            sender = Sender(place.address, place.power, place.interval, lambda _t, p=place: (p.x, p.y, p.level))
            taken: dict[str, list[float]] = {}
            stamps: dict[str, float] = {}

            def sample(_elapsed: float, bermuda=bermuda, place=place, taken=taken, stamps=stamps) -> None:
                for proxy, advert in bermuda.devices[place.address].adverts.items():
                    if advert.rssi is not None and (advert.stamp or 0.0) > stamps.get(proxy, 0.0):
                        stamps[proxy] = advert.stamp
                        level = advert.level(clock.now) if arm.level else None
                        taken.setdefault(proxy, []).append(level.rssi if level else float(advert.rssi))

            bermuda.device(place.address)
            play(house, bermuda, [sender], seconds, rng, sample)
            for proxy in house.proxies:
                readings = taken.get(proxy.address, [])
                if len(readings) >= MIN_READINGS:
                    seen = Observation(
                        place.address,
                        proxy.address,
                        house.metres(proxy, place.x, place.y, place.level),
                        statistics.median(readings),
                        len(readings),
                        # Only the oracle knows the walls here; Bermuda counts them when it builds its grids.
                        house.walls_between(proxy, place.x, place.y, place.level)[0] if arm.oracle else 0.0,
                        abs(proxy.level - place.level),
                    )
                    observations.append(seen)
                    known_readings.append(Known(seen, place.x, place.y, str(place.level)))
    proposal = propose(
        observations,
        attenuation=start.attenuation,
        offsets={},
        ref_powers={o.device: start.ref_power for o in observations},
        typical=start.ref_power,
    )
    if proposal is None:
        return start
    return Settings(
        attenuation=proposal.attenuation,
        ref_power=start.ref_power,
        offsets=dict(proposal.offsets),
        powers=dict(proposal.ref_powers),
        walls=wall_model(observations, offsets={}, typical=start.ref_power) if arm.oracle else None,
        known=known_readings,
    )
