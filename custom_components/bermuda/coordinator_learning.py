"""
Confidence-triggered room learning, mixed into the coordinator.

Each update cycle, for every tracked device, this scores how well its room is
being recognized (see ``room_learning``). Devices recognized well are left
alone. When a device's confidence stays poor for a while, a Repairs prompt asks
the user whether to train a room; training captures per-scanner RSSI while a device
sits in a room the user names. Trained rooms belong to the whole house: every tracked
device's live readings are compared with them (ignoring how loud the device is, see
``room_learning.match_rooms``), and together with every proxy's raw loudness they
feed a per-device room filter (``room_filter``) whose room replaces the distance pick.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import median_high
from typing import TYPE_CHECKING, cast

import voluptuous as vol
from bluetooth_data_tools import monotonic_time_coarse
from homeassistant.const import STATE_OFF
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify

from .const import (
    _LOGGER,
    CONF_LEARNING_ENABLED,
    CONF_LEARNING_SUSTAINED,
    CONF_LEARNING_THRESHOLD,
    CONF_MAP_HEARING,
    CONF_PRESENCE_IGNORE,
    CONF_ROOM_DOORS,
    CONF_ROOM_GATES,
    CONF_RSSI_OFFSETS,
    DEFAULT_LEARNING_ENABLED,
    DEFAULT_LEARNING_SUSTAINED,
    DEFAULT_LEARNING_THRESHOLD,
    DOMAIN,
    LEARN_INTERVAL,
    LEARN_MAX_SECONDS,
    LEARN_MIN_SAMPLES,
    LEARN_PROMPT_QUIET,
    LEARN_RECOVERY_BONUS,
    LEARN_SAMPLES,
    REPAIR_TRAIN_PREFIX,
)
from .device_kind import device_kind, ha_device_name
from .room_filter import GATE_SECONDS, LEVEL_MIN, RoomFilter, doors_by_room, room_evidence
from .room_learning import (
    ConfidenceResult,
    ConfidenceTracker,
    LevelStore,
    ProfileStore,
    RoomProfile,
    device_live_rssi,
    match_rooms,
)
from .room_presence import RoomPresence

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from typing import Any

    from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse
    from homeassistant.helpers.area_registry import AreaRegistry

    from . import BermudaConfigEntry
    from .bermuda_device import BermudaDevice


# Usual loudness (room_filter) is saved at most this often (s), a little after being scheduled (s).
LEVELS_SAVE_EVERY = 600.0
LEVELS_SAVE_DELAY = 30.0


@dataclass
class _TrainingRun:
    """One in-progress training session for a device."""

    area_id: str
    started: float
    profile: RoomProfile
    last_sample: float
    last_stamp: float = 0.0
    replace: bool = False  # forget the room's other spots when this one is saved
    label: str = ""


class BermudaLearningMixin:
    """Score room recognition, prompt for training when it is poor, and apply trained rooms."""

    # Class-level default so a coordinator that skipped __init__ (as some tests build) stays inert.
    _learning_ready: bool = False

    if TYPE_CHECKING:
        # Provided by BermudaDataUpdateCoordinator / BermudaMicrolocationMixin.
        hass: HomeAssistant
        ar: AreaRegistry
        options: dict[str, Any]
        devices: dict[str, BermudaDevice]
        _scanners: set[BermudaDevice]

        def resolve_area_name(self, area_id: str) -> str | None:
            """Declared for mypy; implemented by BermudaDataUpdateCoordinator."""
            ...

        def _require_device(self, value: str) -> BermudaDevice:
            """Declared for mypy; implemented by BermudaMicrolocationMixin."""
            ...

        def _resolve_area_id(self, value: str | None) -> str | None:
            """Declared for mypy; implemented by BermudaMicrolocationMixin."""
            ...

    def _learning_init(self, hass: HomeAssistant, entry: BermudaConfigEntry) -> None:
        """Set up the profile store (loaded in the background), bookkeeping and services."""
        self.room_profiles = ProfileStore(hass)
        self.room_levels = LevelStore(hass)
        self._levels_saved_at = -math.inf
        self._confidence: dict[str, ConfidenceTracker] = {}
        self._low_since: dict[str, float] = {}
        self._room_filters: dict[str, RoomFilter] = {}
        self._room_presence = RoomPresence()
        self._empty_areas: set[str] = set()
        self._train_prompts: set[str] = set()  # device keys with an open "train it?" prompt
        # device key -> monotonic time before which it is not prompted (it is training, or was just trained)
        self._prompt_quiet_until: dict[str, float] = {}
        self._training: dict[str, _TrainingRun] = {}
        self.last_training: dict[str, dict[str, Any]] = {}  # training device address -> how its last run ended
        entry.async_create_background_task(
            hass, self.room_profiles.async_load(), "Load Bermuda room profiles", eager_start=True
        )
        entry.async_create_background_task(
            hass, self.room_levels.async_load(), "Load Bermuda usual loudness", eager_start=True
        )
        self._register_learning_services(hass, entry)
        self._learning_ready = True

    # --- options ------------------------------------------------------------

    @property
    def learning_enabled(self) -> bool:
        """Whether confidence monitoring, prompts and trained-room matching are on."""
        return bool(self.options.get(CONF_LEARNING_ENABLED, DEFAULT_LEARNING_ENABLED))

    def _learning_threshold(self) -> float:
        return float(self.options.get(CONF_LEARNING_THRESHOLD, DEFAULT_LEARNING_THRESHOLD))

    def _learning_sustained(self) -> float:
        return float(self.options.get(CONF_LEARNING_SUSTAINED, DEFAULT_LEARNING_SUSTAINED))

    # --- per-cycle ----------------------------------------------------------

    def _refresh_learning(self) -> None:
        """Run after area selection each cycle: monitor, train, and apply trained rooms."""
        if not self._learning_ready or not self.room_profiles.loaded or not self.learning_enabled:
            return
        now = monotonic_time_coarse()
        threshold = self._learning_threshold()
        self._empty_areas = self._room_presence.empty_areas(
            self.hass, now, ignore=set(self.options.get(CONF_PRESENCE_IGNORE, []))
        )
        rooms = self.room_profiles.rooms()
        # The same for every device this cycle: where each proxy is, and which rooms have doors between them.
        scanner_areas = {s.address: s.area_id for s in self._scanners if s.area_id}
        doors = doors_by_room(self.options.get(CONF_ROOM_DOORS, []))
        # Proxies calibrated from known places on the map: their corrections count for the rooms too.
        offsets = self.options.get(CONF_RSSI_OFFSETS) or {}
        hearing = {a: float(offsets[a]) for a in self.options.get(CONF_MAP_HEARING) or () if a in offsets}
        for device in self.devices.values():
            if not device.create_sensor or device.is_scanner:
                continue
            key = device.address
            live = device_live_rssi(device)
            self._learning_advance_training(device, live, now)

            # Confidence is judged on the plain distance pick: when that keeps flapping, training helps.
            tracker = self._confidence.setdefault(key, ConfidenceTracker())
            tracker.add(now, device.area_id, device.floor_id, self._learning_margin(device))
            result = tracker.result(now)

            # Every proxy's reading and the trained rooms together decide the room shown, over time.
            self._apply_room_filter(device, live, rooms, now, scanner_areas, doors, hearing)
            self._monitor_confidence(device, result, threshold, now)

    @staticmethod
    def _learning_margin(device: BermudaDevice) -> float | None:
        """How much farther the nearest scanner in a *different* area is, as a fraction of the winner's distance."""
        heard = sorted(
            (a.rssi_distance, a.area_id) for a in device.adverts.values() if a.rssi_distance is not None and a.area_id
        )
        if not heard:
            return None
        best_distance, best_area = heard[0]
        for distance, area_id in heard[1:]:
            if area_id != best_area:
                return (distance - best_distance) / max(best_distance, 0.1)
        return None

    # --- prompting ----------------------------------------------------------

    def _monitor_confidence(
        self, device: BermudaDevice, result: ConfidenceResult, threshold: float, now: float
    ) -> None:
        """Raise a "train it?" prompt once confidence has been poor long enough; withdraw it on recovery."""
        key = device.address
        untrained = [a for a in result.top_areas if a not in self.room_profiles.rooms()]
        if key in self._training or now < self._prompt_quiet_until.get(key, 0.0):
            # Training right now, or the user has just acted on it: asking again would restart the run
            # (or nag), and the readings during a run say nothing about how well rooms are recognized.
            self._low_since.pop(key, None)
            return
        if result.top_areas and not untrained:
            # Every room it flaps between is already trained house-wide: nothing left to offer.
            self._low_since.pop(key, None)
            self._withdraw_train_prompt(key)
        elif result.score < threshold:
            since = self._low_since.setdefault(key, now)
            if now - since >= self._learning_sustained() and key not in self._train_prompts:
                self._raise_train_prompt(device, result)
        else:
            self._low_since.pop(key, None)
            if result.score >= threshold + LEARN_RECOVERY_BONUS:
                self._withdraw_train_prompt(key)

    def _raise_train_prompt(self, device: BermudaDevice, result: ConfidenceResult) -> None:
        """Create the Repairs issue (a dismissed issue stays dismissed, so this can't nag)."""
        names = [self.resolve_area_name(a) or a for a in result.top_areas if a not in self.room_profiles.rooms()]
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{REPAIR_TRAIN_PREFIX}{slugify(device.address)}",
            is_fixable=True,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="room_confidence_low",
            translation_placeholders={
                "device": ha_device_name(self.hass, device),
                "kind": device_kind(device),
                "areas": " and ".join(names) if names else "several rooms",
            },
            data={"device_key": device.address},
        )
        self._train_prompts.add(device.address)
        _LOGGER.debug("Room confidence for %s is poor (%s); offered training", device.name, result)

    def _withdraw_train_prompt(self, key: str, *, force: bool = False) -> None:
        """
        Remove a device's prompt if one is open.

        A prompt the user dismissed is left in the issue registry (marked dismissed) so that it
        stays dismissed if confidence drops again; ``force`` (the user acted on the device) deletes it.
        """
        if key not in self._train_prompts:
            return
        self._train_prompts.discard(key)
        issue_id = f"{REPAIR_TRAIN_PREFIX}{slugify(key)}"
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, issue_id)
        if force or issue is None or issue.dismissed_version is None:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    # --- applying trained rooms ---------------------------------------------

    def _apply_room_filter(
        self,
        device: BermudaDevice,
        live: Mapping[str, float],
        rooms: Mapping[str, Sequence[RoomProfile]],
        now: float,
        proxy_areas: Mapping[str, str],
        doors: Mapping[str, set[str]],
        hearing: Mapping[str, float] | None = None,
    ) -> None:
        """
        Decide the room from every proxy at once, with evidence built up over time (see room_filter).

        Replaces the distance-picked room when the filter believes a different one. Quiet tags reach
        every proxy weakly and their distances all come out "about 2 m", so the nearest-proxy pick
        flips every few seconds; the filter does not. ``proxy_areas`` (proxy address -> its room) and
        ``doors`` are the same for every device, so the caller works them out once per cycle.
        """
        room_filter = self._room_filters.get(device.address)
        if room_filter is None:
            room_filter = self._room_filters[device.address] = RoomFilter()
            room_filter.hours = self._saved_hours(device.address)
        elif not room_filter.hours and not room_filter.levels and device.address in self.room_levels.saved:
            # Created before the saved levels had loaded: pick them up now.
            room_filter.hours = self._saved_hours(device.address)
        # The belief is kept while the device is unheard: when it is heard again the evidence moves
        # it on within seconds, instead of falling back to the jumpy distance pick while it restarts.
        readings = room_filter.remember(live, now)
        if not readings:
            return
        scanner_areas = {
            **proxy_areas,
            **{a.scanner_address: a.area_id for a in device.adverts.values() if a.area_id},
        }
        candidates = set(scanner_areas.values()) | set(rooms)
        pattern = dict(match_rooms(readings, rooms).scores) if rooms else {}
        evidence = room_evidence(
            readings,
            scanner_areas,
            pattern,
            candidates,
            self._empty_areas,
            doors=doors,
            usual=room_filter.usual_levels(),
            hearing=hearing,
        )
        closed = self._closed_gates(now - room_filter.last_update if room_filter.last_update is not None else 0.0)
        shown = room_filter.update(evidence, doors, now, closed)
        room_filter.learn_level(readings, now, dt_util.utcnow().timestamp())
        if self.room_levels.loaded and now - self._levels_saved_at >= LEVELS_SAVE_EVERY:
            self._levels_saved_at = now
            self.room_levels.schedule_save(self._levels_snapshot, LEVELS_SAVE_DELAY)
        if shown is None or shown == device.area_id:
            return
        in_room = [a.rssi_distance for a in device.adverts.values() if a.area_id == shown and a.rssi_distance]
        distance = min(in_room) if in_room else (device.area_distance or 0.0)
        _LOGGER.debug("Room filter moved %s %s -> %s", device.name, device.area_name, shown)
        device.apply_area_override(shown, distance)

    def _saved_hours(self, address: str) -> dict[str, list[list[float]]]:
        """A device's saved hourly medians, copied so the filter can change its own without touching the store's."""
        return {room: [list(hour) for hour in hours] for room, hours in self.room_levels.saved.get(address, {}).items()}

    def _levels_snapshot(self) -> dict[str, Any]:
        """What to save: every device's hourly medians, plus the current hour so far if it counts."""
        devices: dict[str, dict[str, list[list[float]]]] = {}
        for address, room_filter in self._room_filters.items():
            rooms = {r: [list(h) for h in hs] for r, hs in room_filter.hours.items()}
            for room, vals in room_filter.levels.items():
                if len(vals) >= LEVEL_MIN and room in room_filter.level_since:
                    rooms.setdefault(room, []).append(
                        [room_filter.level_since[room], median_high(vals), float(len(vals))]
                    )
            if rooms:
                devices[address] = rooms
        return {"devices": devices}

    def _forget_levels(self, area_id: str | None) -> None:
        """Retrained or reset rooms start their usual loudness again (saved copy included)."""
        for room_filter in self._room_filters.values():
            room_filter.forget_levels(area_id)
        for rooms in self.room_levels.saved.values():
            if area_id is None:
                rooms.clear()
            else:
                rooms.pop(area_id, None)
        if self.room_levels.loaded:
            self.room_levels.schedule_save(self._levels_snapshot, LEVELS_SAVE_DELAY)

    def _closed_gates(self, gap: float) -> set[str]:
        """
        Gated rooms that cannot be entered now: their door sensor is shut and was last open before
        this device's previous update (``gap`` seconds ago) minus GATE_SECONDS. A sensor that is
        missing, unavailable or unknown never closes its room.
        """
        closed: set[str] = set()
        wall = dt_util.utcnow()
        for area_id, entity_id in (self.options.get(CONF_ROOM_GATES) or {}).items():
            state = self.hass.states.get(entity_id) if entity_id else None
            if state is None or state.state != STATE_OFF:
                continue
            shut_for = (wall - state.last_changed).total_seconds()
            if shut_for > gap + GATE_SECONDS:
                closed.add(area_id)
        return closed

    # --- training -----------------------------------------------------------

    def start_training(
        self, device: BermudaDevice, area_id: str, *, replace: bool = False, label: str = ""
    ) -> dict[str, Any]:
        """
        Begin capturing a training run: the device must stay in ``area_id`` until it completes.

        Samples are taken every LEARN_INTERVAL seconds from fresh adverts, up to
        LEARN_SAMPLES or LEARN_MAX_SECONDS. The result is a new *spot* in that room, shared by
        every tracked device. ``label`` names the spot (training the same label again retrains that spot);
        ``replace`` forgets the room's earlier spots first.
        """
        if self.ar.async_get_area(area_id) is None:
            msg = f"No Home Assistant area with id '{area_id}'."
            raise ServiceValidationError(msg)
        if not device.create_sensor or device.is_scanner:
            msg = f"{device.name} isn't a tracked device, so it can't be trained."
            raise ServiceValidationError(msg)
        now = monotonic_time_coarse()
        self.last_training.pop(device.address, None)
        self._training[device.address] = _TrainingRun(
            area_id,
            now,
            RoomProfile(area_id, label.strip()),
            last_sample=now - LEARN_INTERVAL,
            replace=replace,
            label=label.strip(),
        )
        self._prompt_quiet_until[device.address] = now + LEARN_MAX_SECONDS + LEARN_PROMPT_QUIET
        self._withdraw_train_prompt(device.address, force=True)
        return self.training_status(device.address)

    def training_status(self, address: str) -> dict[str, Any]:
        """Describe a device's training state, for service responses and diagnostics."""
        run = self._training.get(address)
        return {
            "device_address": address,
            "training": run is not None,
            "area_id": run.area_id if run else None,
            "samples": run.profile.samples if run else 0,
            "samples_wanted": LEARN_SAMPLES,
            "last_result": self.last_training.get(address),
            "trained_rooms": sorted(self.room_profiles.rooms()),
            "trained_spots": self.room_profiles.labels(),
        }

    def _learning_advance_training(self, device: BermudaDevice, live: Mapping[str, float], now: float) -> None:
        """Take a sample if one is due, and finish the run when it has enough or has run out of time."""
        run = self._training.get(device.address)
        if run is None:
            return
        if live and now - run.last_sample >= LEARN_INTERVAL:
            freshest = max((a.stamp or 0.0) for a in device.adverts.values() if a.rssi_distance is not None)
            # Only proxies that heard a genuinely new advert since the last sample: a proxy that has not
            # heard the device for a while still has a reading, and adding that same number over and over
            # made the spot look certain of a level it never measured (zero spread, 12 dB off later).
            fresh = {a.scanner_address for a in device.adverts.values() if (a.stamp or 0.0) > run.last_stamp}
            sample = {s: r for s, r in live.items() if s in fresh}
            if freshest > run.last_stamp and sample:
                run.profile.add_sample(sample)
                run.last_sample, run.last_stamp = now, freshest
        if run.profile.samples >= LEARN_SAMPLES or now - run.started > LEARN_MAX_SECONDS:
            self._finish_training(device, run)

    def _finish_training(self, device: BermudaDevice, run: _TrainingRun) -> None:
        """Keep the run if it gathered enough samples, otherwise discard it."""
        del self._training[device.address]
        self._prompt_quiet_until[device.address] = monotonic_time_coarse() + LEARN_PROMPT_QUIET
        self.last_training[device.address] = {
            "area_id": run.area_id,
            "samples": run.profile.samples,
            "kept": run.profile.samples >= LEARN_MIN_SAMPLES,
            "label": run.label,
        }
        if run.profile.samples < LEARN_MIN_SAMPLES:
            _LOGGER.warning(
                "Training %s for %s gathered only %d samples; discarded. Keep it in the room and try again.",
                device.name,
                self.resolve_area_name(run.area_id) or run.area_id,
                run.profile.samples,
            )
            return
        dropped = self.room_profiles.add_spot(run.profile, replace=run.replace)
        self._forget_levels(run.area_id)
        self.last_training[device.address]["label"] = run.profile.label
        if dropped:
            self.last_training[device.address]["dropped"] = dropped
            _LOGGER.warning(
                "%s already had the maximum number of spots, so the oldest (%s) was dropped",
                self.resolve_area_name(run.area_id) or run.area_id,
                dropped,
            )
        self._confidence.clear()
        self._low_since.clear()
        _LOGGER.info(
            "Trained a spot in %s using %s from %d samples",
            self.resolve_area_name(run.area_id) or run.area_id,
            device.name,
            run.profile.samples,
        )

    def reset_learning(self, area_id: str | None = None, label: str | None = None) -> bool:
        """Forget one spot (``area_id`` + ``label``), one room, or every room. Returns whether anything was trained."""
        if area_id is None:
            self._training.clear()
            self.last_training.clear()
        self._confidence.clear()
        self._low_since.clear()
        for key in list(self._train_prompts):
            self._withdraw_train_prompt(key, force=True)
        self._forget_levels(area_id)
        return self.room_profiles.forget(area_id, label)

    def forget_scanner(self, address: str) -> bool:
        """
        A proxy was moved: forget what the trained rooms heard through it, and a training that is running too.

        The rooms stay trained by their other proxies. Teaching a spot again adds this proxy from
        where it is now. Returns whether any trained spot had heard through it.
        """
        for run in self._training.values():
            run.profile.forget_scanner(address)
        return self.room_profiles.forget_scanner(address)

    def learning_diagnostics(self) -> dict[str, Any]:
        """Learning state for the diagnostics download."""
        return {
            "enabled": self.learning_enabled,
            "trained_rooms": len(self.room_profiles.rooms()),
            "trained_spots": sum(len(spots) for spots in self.room_profiles.rooms().values()),
            "open_prompts": len(self._train_prompts),
            "training": len(self._training),
        }

    # --- services -----------------------------------------------------------

    def _register_learning_services(self, hass: HomeAssistant, entry: BermudaConfigEntry) -> None:
        """Register learn_room / reset_learning (the same actions the Calibrate screen and Repairs flow use)."""
        text = cv.string
        services = [
            (
                "learn_room",
                self.service_learn_room,
                vol.Schema(
                    {
                        vol.Required("device"): text,
                        vol.Required("area"): text,
                        vol.Optional("label"): text,
                        vol.Optional("replace"): cv.boolean,
                    }
                ),
            ),
            (
                "reset_learning",
                self.service_reset_learning,
                vol.Schema({vol.Optional("area"): text, vol.Optional("label"): text}),
            ),
        ]
        for name, handler, schema in services:
            hass.services.async_register(DOMAIN, name, handler, schema, SupportsResponse.OPTIONAL)

        def _unregister() -> None:
            for name, _handler, _schema in services:
                hass.services.async_remove(DOMAIN, name)

        entry.async_on_unload(_unregister)

    async def service_learn_room(self, call: ServiceCall) -> ServiceResponse:
        """Start training a spot in the named room using this device (it must stay there for a few minutes)."""
        device = self._require_device(call.data["device"])
        area_id = self._resolve_area_id(call.data["area"])
        if area_id is None:  # pragma: no cover - area is a required, non-empty field
            msg = "Please say which room the device is in."
            raise ServiceValidationError(msg)
        return cast(
            "ServiceResponse",
            self.start_training(
                device, area_id, replace=bool(call.data.get("replace")), label=str(call.data.get("label", ""))
            ),
        )

    async def service_reset_learning(self, call: ServiceCall) -> ServiceResponse:
        """Forget one spot (``area`` + ``label``), one trained room (``area``), or every trained room."""
        area_id = self._resolve_area_id(call.data["area"]) if call.data.get("area") else None
        if call.data.get("area") and area_id is None:
            msg = f"No Home Assistant area matches '{call.data['area']}'."
            raise ServiceValidationError(msg)
        label = str(call.data.get("label", "")).strip() or None
        if label and area_id is None:
            msg = "Say which area the spot is in as well as its label."
            raise ServiceValidationError(msg)
        reset = self.reset_learning(area_id, label)
        return cast("ServiceResponse", {"area_id": area_id, "label": label, "reset": reset})
