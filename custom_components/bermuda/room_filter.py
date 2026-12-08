"""
Room estimate that uses every proxy at once and builds up evidence over time.

Picking "the nearest proxy" each second fails for quiet transmitters such as Find Hub tags on a
dog's collar: they reach every proxy at -80..-100 dBm, readings jump by ~10 dB from one advert to
the next, and per-proxy calibration offsets can shrink a real 15 dB lead to a 2 dB one. So instead,
each update cycle every candidate room gets a score from two kinds of evidence:

* **Loudness** (every room with a proxy): how far that room's loudest proxy is behind the loudest
  proxy overall, in raw dBm. Raw on purpose: the proxies are identical boards, and the offsets
  measured with a phone held by hand turned out to point at the wrong room from the sofa. The one
  exception is a proxy whose correction was worked out from devices at known places on the map
  (``hearing``): that is measured against real distances with several devices, and a proxy shut
  in a cupboard hears everything 20 dB too quietly, so without it its room could never win.
* **Pattern** (trained rooms): how well the whole reading from all proxies fits the room's trained
  spots (:func:`room_learning.match_rooms` scores). Rooms with no training get a fixed penalty, so
  a trained room that fits well beats an untrained one that is merely about as loud.

Those scores feed a simple forward (hidden Markov) filter: a belief per room that carries over from
cycle to cycle, with a small chance each cycle that the device has moved. One noisy second can only
nudge the belief; a room has to keep winning for a few seconds before it is shown, and the shown
room only changes once the new room is clearly believed. A dog walking into another room still
shows up within a few seconds because the evidence there is strong and consistent.

**Doors** (optional, set in Settings): which rooms you can walk straight between. When known, a move
mostly goes to a room through a door (a little still leaks to every room, so a wrong door list cannot
trap a device). This stops impossible jumps (Bedroom straight to Kitchen) and helps with rooms either
side of a wall without a door, where the loudness alone is close.

**Rooms without a proxy** (eg a Hallway) can only be told apart by training. They take their loudness
from their loudest proxy-room neighbour through a door, a little behind it (through a chain of such
rooms if need be: Front Garden -> Hallway -> Living Room), so they only come into play when the device
is loud in a neighbouring room. Then the trained pattern and the usual loudness decide.

**Usual loudness** (learned per device and room): the trained pattern ignores how loud a device is
overall, so a tag in the garden behind the dining room wall looks like a quiet spot in the Dining
Room. While a device is confidently in a room, its loudest reading there is remembered; when it is
now well below that, the room counts against it. That is what lets a garden or the hallway win over
"a quiet corner of the next room". It is a rolling summary: one median per hour spent confidently
in a room, the last 7 days kept, and "usual" is the median of those hours, so one bad hour (eg
while shown in the wrong room) is outvoted. Saved across restarts by the coordinator; retraining
or resetting a room forgets what was learned there.

**Gated rooms** (optional, a door sensor per room without a proxy, eg Front Garden -> front door
contact): the device can only move into the room while that door is open or was open moments ago.
A room reached through a pet flap must not be gated (the dogs come and go on their own).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from statistics import median_high
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

# Loudness: a room whose loudest proxy is this many dB behind the loudest proxy overall scores -1
# (twice as far behind scores -4: squared, so near-ties barely matter and big gaps matter a lot).
LOUDNESS_DB = 5.0
LOUDNESS_FLOOR = -6.0  # cap for rooms far behind, or not heard at all
UNHEARD = LOUDNESS_FLOOR
# Pattern: the trained-room fit score (mean squared z, ~0-1 is a good fit) counts against the room.
# Capped low: past ~4 it just means "does not fit", and a bad fit must not cost a trained room more
# than an untrained room that is clearly quieter.
PATTERN_CAP = 4.0
EMPTY_ROOM_PENALTY = 1.0  # presence sensors say nobody is there: a tie-breaker only, as radars can miss a dog
NO_PROXY_PENALTY = 1.0  # a proxy-less room starts this far behind its loudest door neighbour
# Right next to a proxy: when the loudest proxy beats the next-loudest room by more than LEAD_FREE dB,
# the device is beside it, so a room without a proxy loses (every LEAD_DB beyond costs more, squared,
# down to the floor). A phone 30 cm from the living-room proxy leads by ~26 dB; a tag lying in the
# hallway by 1-7 dB. Without this, a trained hallway beat an untrained living room for that phone.
LEAD_FREE = 12.0
LEAD_DB = 4.0
UNTRAINED_PENALTY = 2.0  # what a room with no trained spots (or too few shared proxies) pays instead

EVIDENCE_WEIGHT = 0.3  # how much one cycle of evidence moves the belief (cycles are ~1 s)
MOVE_CHANCE = 0.05  # per cycle chance the device moved: keeps every room reachable
SHOW_BELIEF = 0.75  # a different room is shown only once believed this strongly
# A proxy often misses a few of a quiet tag's adverts in a row; that is not evidence the tag left.
# Its last reading is kept for this long before the proxy counts as not hearing the tag.
MEMORY_SECONDS = 20.0
# Doors: of the move chance, this share spreads to every room anyway; the rest goes through doors.
LEAK_SHARE = 0.1
# Usual loudness: a room counts against the device once its loudest reading is more than LEVEL_SLACK dB
# below the device's usual loudest there; every LEVEL_DB beyond that costs more (squared, capped).
LEVEL_SLACK = 6.0
LEVEL_DB = 4.0
LEVEL_CAP = 4.0
LEVEL_CONFIDENT = 0.9  # belief needed before a reading teaches the room's usual loudness
LEVEL_EVERY = 5.0  # seconds between remembered samples (consecutive readings are not independent)
LEVEL_HOUR = 3600.0  # readings are summarised into one median per this many seconds (wall clock)
LEVEL_HOUR_MAX = 720  # readings kept for the current hour (one per LEVEL_EVERY)
LEVEL_MIN = 24  # readings an hour needs to count (~2 min), and the minimum before anything is used
LEVEL_DAYS = 7.0  # hourly medians older than this are dropped
GATE_SECONDS = 120.0  # a gated room stays enterable this long after its door sensor closes
CYCLE_SECONDS = 1.05  # the coordinator's update cycle: an unheard gap counts as this many moves
MAX_GAP_CYCLES = 120  # after ~2 min unheard the belief has spread about as far as it will


def doors_by_room(pairs: Iterable[str]) -> dict[str, set[str]]:
    """Turn stored "area_a|area_b" pairs into room -> rooms it has a door to."""
    doors: dict[str, set[str]] = {}
    for pair in pairs:
        a, sep, b = pair.partition("|")
        if sep and a and b and a != b:
            doors.setdefault(a, set()).add(b)
            doors.setdefault(b, set()).add(a)
    return doors


def room_evidence(
    live_rssi: Mapping[str, float],
    scanner_areas: Mapping[str, str],
    pattern_scores: Mapping[str, float],
    candidate_areas: set[str],
    empty_areas: set[str] | None = None,
    *,
    doors: Mapping[str, set[str]] | None = None,
    usual: Mapping[str, float] | None = None,
    hearing: Mapping[str, float] | None = None,
) -> dict[str, float]:
    """
    Log-likelihood style score per room (0 = perfect, more negative = less likely).

    ``live_rssi``: scanner address -> raw RSSI now. ``scanner_areas``: scanner address -> its room.
    ``pattern_scores``: trained room -> fit score (only rooms that could be scored).
    ``empty_areas``: rooms whose presence sensors say nobody is there.
    ``doors``: room -> rooms with a door to it (see :func:`doors_by_room`).
    ``usual``: room -> this device's usual loudest dBm there (see :meth:`RoomFilter.usual_levels`).
    ``hearing``: scanner address -> dB to add to what it hears, for proxies calibrated from known
    places. Only how loud the rooms are against each other uses it: ``usual`` stays in raw dBm.
    """
    loudest_by_area: dict[str, float] = {}
    raw_top: float | None = None
    for scanner, rssi in live_rssi.items():
        area = scanner_areas.get(scanner)
        if area is None:
            continue
        raw_top = rssi if raw_top is None else max(raw_top, rssi)
        heard = rssi + (hearing.get(scanner, 0.0) if hearing else 0.0)
        if heard > loudest_by_area.get(area, -math.inf):
            loudest_by_area[area] = heard
    top = max(loudest_by_area.values(), default=None)

    def loudness(area: str) -> float:
        if top is None or area not in loudest_by_area:
            return UNHEARD
        behind = (top - loudest_by_area[area]) / LOUDNESS_DB
        return max(-(behind**2), LOUDNESS_FLOOR)

    proxy_areas = set(scanner_areas.values())
    by_loudness = sorted(loudest_by_area.values(), reverse=True)
    lead = by_loudness[0] - by_loudness[1] if len(by_loudness) > 1 else 0.0
    beside_proxy = -min(((lead - LEAD_FREE) / LEAD_DB) ** 2, -LOUDNESS_FLOOR) if lead > LEAD_FREE else 0.0

    def borrowed(area: str, seen: frozenset[str]) -> float:
        # No proxy of its own: as loud as its loudest door neighbour, a little behind (per room crossed).
        best = LOUDNESS_FLOOR
        for n in (doors or {}).get(area, ()):
            if n in seen:
                continue
            nl = loudness(n) if n in proxy_areas else borrowed(n, seen | {n})
            best = max(best, nl - NO_PROXY_PENALTY)
        return max(best, LOUDNESS_FLOOR)

    evidence: dict[str, float] = {}
    for area in candidate_areas:
        loud = loudness(area)
        if area not in proxy_areas and doors and doors.get(area):
            loud = borrowed(area, frozenset({area})) + beside_proxy
        if usual and raw_top is not None and area in usual:
            short = usual[area] - raw_top - LEVEL_SLACK
            if short > 0:
                loud -= min((short / LEVEL_DB) ** 2, LEVEL_CAP)
        pattern = -min(pattern_scores[area], PATTERN_CAP) if area in pattern_scores else -UNTRAINED_PENALTY
        empty = -EMPTY_ROOM_PENALTY if empty_areas and area in empty_areas else 0.0
        evidence[area] = loud + pattern + empty
    return evidence


@dataclass
class RoomFilter:
    """Per-device belief over rooms, and the room currently shown."""

    belief: dict[str, float] = field(default_factory=dict)
    shown: str | None = None
    recent: dict[str, tuple[float, float]] = field(default_factory=dict)  # scanner -> (when, rssi)
    last_update: float | None = None  # when evidence was last folded in
    levels: dict[str, list[float]] = field(default_factory=dict)  # room -> this hour's loudest dBm while sure
    level_since: dict[str, float] = field(default_factory=dict)  # room -> wall time this hour's readings began
    hours: dict[str, list[list[float]]] = field(default_factory=dict)  # room -> [[wall time, median, count], ...]
    level_at: float = -math.inf  # when a level sample was last kept

    def usual_levels(self) -> dict[str, float]:
        """
        Room -> this device's usual loudest reading there: the median of its hourly medians (the
        current hour counts once it has LEVEL_MIN readings), once there is anything to go on.
        """
        out: dict[str, float] = {}
        for area in set(self.levels) | set(self.hours):
            medians = [h[1] for h in self.hours.get(area, [])]
            if len(self.levels.get(area, [])) >= LEVEL_MIN:
                medians.append(median_high(self.levels[area]))
            if medians:
                out[area] = median_high(medians)
        return out

    def learn_level(self, readings: Mapping[str, float], now: float, wall: float | None = None) -> bool:
        """
        Remember the loudest reading now if the device is confidently in its shown room.

        ``wall`` (epoch seconds) rolls each hour into the saved hourly medians and drops ones older
        than LEVEL_DAYS. Returns True when the hourly history changed (worth saving).
        """
        changed = False
        if wall is not None:
            changed = self._roll_hours(wall)
        if not readings or self.shown is None or self.belief.get(self.shown, 0.0) < LEVEL_CONFIDENT:
            return changed
        if now - self.level_at < LEVEL_EVERY:
            return changed
        self.level_at = now
        vals = self.levels.setdefault(self.shown, [])
        if not vals and wall is not None:
            self.level_since[self.shown] = wall
        vals.append(max(readings.values()))
        del vals[:-LEVEL_HOUR_MAX]
        return changed

    def _roll_hours(self, wall: float) -> bool:
        changed = False
        for area in list(self.levels):
            since = self.level_since.get(area)
            if since is None:
                self.level_since[area] = wall
            elif wall - since >= LEVEL_HOUR:
                vals = self.levels.pop(area)
                self.level_since.pop(area, None)
                if len(vals) >= LEVEL_MIN:
                    self.hours.setdefault(area, []).append([since, median_high(vals), float(len(vals))])
                    changed = True
        cutoff = wall - LEVEL_DAYS * 86400
        for area in list(self.hours):
            kept = [h for h in self.hours[area] if h[0] >= cutoff]
            if len(kept) != len(self.hours[area]):
                changed = True
            if kept:
                self.hours[area] = kept
            else:
                del self.hours[area]
        return changed

    def forget_levels(self, area: str | None = None) -> None:
        """Forget what was learned about one room (eg it was just retrained), or every room."""
        for store in (self.levels, self.level_since, self.hours):
            if area is None:
                store.clear()
            else:
                store.pop(area, None)

    def remember(self, live_rssi: Mapping[str, float], now: float) -> dict[str, float]:
        """Merge this cycle's readings with each proxy's last reading from the past MEMORY_SECONDS."""
        for scanner, rssi in live_rssi.items():
            self.recent[scanner] = (now, rssi)
        self.recent = {s: (t, r) for s, (t, r) in self.recent.items() if now - t <= MEMORY_SECONDS}
        return {s: r for s, (_t, r) in self.recent.items()}

    def update(
        self,
        evidence: Mapping[str, float],
        doors: Mapping[str, set[str]] | None = None,
        now: float | None = None,
        closed: set[str] | frozenset[str] = frozenset(),
    ) -> str | None:
        """
        Fold one cycle of evidence into the belief and return the room to show (None = no opinion yet).

        ``now`` (monotonic seconds) lets a gap with no evidence (device unheard) count as the cycles
        it lasted, so the belief has spread through the doors by the time the device is heard again.
        ``closed``: gated rooms that cannot be entered right now (their door sensor has been shut a while).
        """
        if not evidence:
            return self.shown
        areas = set(evidence) | set(self.belief)
        n = len(areas)
        if not self.belief:
            prior = dict.fromkeys(areas, 1.0 / n)  # no history (eg after a restart): even gated rooms possible
        else:
            cycles = 1
            if now is not None and self.last_update is not None:
                cycles = min(max(round((now - self.last_update) / CYCLE_SECONDS), 1), MAX_GAP_CYCLES)
            prior = {a: self.belief.get(a, 0.0) for a in areas}
            for _ in range(cycles):
                prior = _predict(prior, doors, closed)
        if now is not None:
            self.last_update = now
        floor = min(evidence.values())
        weighted = {a: prior[a] * math.exp(EVIDENCE_WEIGHT * evidence.get(a, floor)) for a in areas}
        total = sum(weighted.values()) or 1.0
        self.belief = {a: w / total for a, w in weighted.items()}

        best = max(self.belief, key=self.belief.__getitem__)
        if self.shown is None or self.shown not in self.belief:
            # First opinion: show the front-runner once it leads at all clearly.
            if self.belief[best] >= 0.5:
                self.shown = best
        elif best != self.shown and self.belief[best] >= SHOW_BELIEF:
            self.shown = best
        return self.shown

    def reset(self) -> None:
        """Forget the belief (eg after the device has not been heard for a while)."""
        self.belief.clear()
        self.shown = None
        self.recent.clear()
        self.last_update = None


def _predict(
    belief: Mapping[str, float],
    doors: Mapping[str, set[str]] | None,
    closed: set[str] | frozenset[str] = frozenset(),
) -> dict[str, float]:
    """
    One cycle of possible movement: stay put most of the time, otherwise move.

    Without doors a move can land in any room (the original behaviour). With doors, a move from a room
    that has doors mostly goes through them; LEAK_SHARE of it still lands anywhere. Nothing moves into
    a ``closed`` room (a gated room whose door is shut); that share stays where it was.
    """
    areas = list(belief)
    n = len(areas)
    out = {a: (1 - MOVE_CHANCE) * belief[a] for a in areas}
    for a in areas:
        moving = MOVE_CHANCE * belief[a]
        through = [b for b in (doors or {}).get(a, ()) if b in belief]
        if through:
            for b in through:
                share = moving * (1 - LEAK_SHARE) / len(through)
                out[a if b in closed and b != a else b] += share
            moving *= LEAK_SHARE
        for b in areas:
            out[a if b in closed and b != a else b] += moving / n
    return out
