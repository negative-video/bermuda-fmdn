"""
How often each proxy hears each tracked device.

A Bluetooth proxy does not hear every advert. One on Wi-Fi has a single radio for both and
listens only while Wi-Fi is not using it. A phone advertises many times a second, so a proxy
that catches a fifth of its adverts still hears it every second or so. A Google Find Hub tag
advertises once every two seconds: the same proxy then hears it about once every ten seconds,
and its readings arrive too sparsely to place it.

So this keeps, for each tracked device and proxy, when the proxy heard it lately, and works out
only what the hearings themselves show:

* the **gap**: the average time between one hearing and the next. Gaps of a minute or more are
  left out: the device was away or out of range, which says nothing about the proxy.
* how a **proxy** does **against the best**: for each device that is loud at it, the shortest gap
  any proxy has of that device over its own gap; the proxy's figure is the middle one. 1 means it
  hears such devices as often as whichever proxy hears each of them most often, 0.3 a third as
  often. Loud, so that a low figure is not just a weak signal. A device only one proxy hears
  shows nothing and is left out.

What is not worked out: how often a device really advertises, and so what share of its adverts
a proxy hears. 0.6.8 did both, taking the shortest gap between two hearings as the advert
interval, and neither held up. The shortest gap is not the interval (a device may send two
different adverts close together, and Bermuda looks only once a cycle): for one thermometer it
read 1.7 s, then 1.1 s. And proxies on one Wi-Fi access point were seen to hear the same adverts
of a device and miss the same ones (2026-12-08, four proxies), which a share cannot tell from a
proxy that listens too little. Comparing proxies with each other needs neither.

The gaps also say what a proxy's silence is worth (:meth:`ReceptionLog.chance_heard`): a proxy
that would hear a tag every ten seconds may well have missed it for a quarter of a minute. Only
a proxy that is listening can be silent, so the log also keeps when each proxy last reported
anything at all, of any device (:meth:`ReceptionLog.reported`): one that was away (restarting,
off the network) says nothing of the time it was away, and one that shows nothing yet of how
well it hears says nothing at all.

Pure math: nothing here touches Home Assistant.
"""

from __future__ import annotations

import math
from collections import Counter, deque
from dataclasses import dataclass, field
from itertools import pairwise
from statistics import fmean, median
from typing import Any

WINDOW = 900.0  # seconds of hearings kept
KEEP = 400  # hearings kept per device and proxy (a phone is heard once a cycle: about 7 minutes' worth)
LONG_GAP = 60.0  # a gap this long means the device was away or out of range, not that adverts were missed
MIN_GAPS = 5  # gaps needed before an average gap is trusted
STRONG_DBM = -80.0  # a device at least this loud at a proxy should be heard about as often as anywhere
BETWEEN_GAPS = 3.0  # a proxy that heard a device within this many of its usual gaps is between two hearings, not silent
SUMMARY_EVERY = 30.0  # seconds a worked-out summary is reused for: the gaps change slowly, the fixes ask often
OUTAGE = 30.0  # a proxy that reported nothing at all for longer than this was away, not hearing nothing


@dataclass
class Link:
    """One proxy's recent hearings of one device."""

    stamps: deque[float] = field(default_factory=lambda: deque(maxlen=KEEP))
    levels: deque[float] = field(default_factory=lambda: deque(maxlen=KEEP))  # dBm, as reported

    def gaps(self) -> list[float]:
        """Seconds between one hearing and the next, leaving out the ones where the device was away."""
        return [b - a for a, b in pairwise(self.stamps) if b - a < LONG_GAP]

    def level(self) -> float | None:
        """The middle signal strength (dBm) of the hearings."""
        levels = [lv for lv in self.levels if math.isfinite(lv)]
        return median(levels) if levels else None


@dataclass
class Summary:
    """What the hearings add up to at one moment (see the module's notes for what each means)."""

    gap: dict[tuple[str, str], float] = field(default_factory=dict)  # (device, proxy) -> seconds between hearings
    best: dict[str, float] = field(default_factory=dict)  # device -> the shortest such gap at any proxy
    proxy: dict[str, tuple[float, int]] = field(default_factory=dict)  # proxy -> (against the best, devices behind it)


@dataclass
class ReceptionLog:
    """When each proxy heard each tracked device lately, and how the proxies compare."""

    links: dict[tuple[str, str], Link] = field(default_factory=dict)  # (device, proxy) -> hearings
    # device -> [when its present stay began, when any proxy last heard it]: a stay ends with LONG_GAP unheard
    around: dict[str, list[float]] = field(default_factory=dict)
    # proxy -> [when it came back from being away, when it last reported anything at all]
    listening: dict[str, list[float]] = field(default_factory=dict)
    _kept: tuple[float, Summary] | None = None  # the summary last worked out for chance_heard, and when

    def note(self, device: str, proxy: str, stamp: float, level: float | None) -> None:
        """
        Take in a proxy's latest hearing of a device (``stamp`` in monotonic seconds).

        The same hearing may be noted every cycle; only a newer one counts.
        """
        link = self.links.setdefault((device, proxy), Link())
        if link.stamps and stamp <= link.stamps[-1]:
            return
        link.stamps.append(stamp)
        link.levels.append(level if level is not None else -math.inf)
        stay = self.around.setdefault(device, [stamp, stamp])
        if stamp - stay[1] >= LONG_GAP:
            stay[0] = stamp  # back after being away: what a proxy did not hear before then says nothing now
        stay[1] = max(stay[1], stamp)
        self.reported(proxy, stamp)

    def reported(self, proxy: str, stamp: float) -> None:
        """
        Take in that a proxy reported something at ``stamp`` (monotonic seconds): any device at all, tracked or not.

        Call it with the proxy's newest report every cycle. After more than OUTAGE with nothing
        from it the proxy was away, and what it did not hear until now says nothing.
        """
        seen = self.listening.setdefault(proxy, [stamp, stamp])
        if stamp - seen[1] > OUTAGE:
            seen[0] = stamp
        seen[1] = max(seen[1], stamp)

    def last_report(self, proxy: str) -> float:
        """When the proxy last reported anything at all (never: minus infinity)."""
        seen = self.listening.get(proxy)
        return seen[1] if seen is not None else -math.inf

    def trim(self, now: float, devices: set[str] | None = None) -> None:
        """Drop hearings older than WINDOW, and everything about devices not in ``devices`` (if given)."""
        for key in list(self.links):
            link = self.links[key]
            while link.stamps and now - link.stamps[0] > WINDOW:
                link.stamps.popleft()
                link.levels.popleft()
            if not link.stamps or (devices is not None and key[0] not in devices):
                del self.links[key]
        heard = {device for device, _proxy in self.links}
        for device in list(self.around):
            if device not in heard:
                del self.around[device]
        for proxy in [proxy for proxy, seen in self.listening.items() if now - seen[1] > WINDOW]:
            del self.listening[proxy]
        self._kept = None

    def summary(self) -> Summary:
        """Work everything out from the hearings as they stand."""
        out = Summary()
        for key, link in self.links.items():
            gaps = link.gaps()
            if len(gaps) >= MIN_GAPS:
                out.gap[key] = fmean(gaps)
        for (device, _proxy), gap in out.gap.items():
            out.best[device] = min(out.best.get(device, math.inf), gap)
        heard_by = Counter(device for device, _proxy in out.gap)
        against: dict[str, list[float]] = {}
        for (device, proxy), gap in out.gap.items():
            level = self.links[(device, proxy)].level()
            if heard_by[device] > 1 and level is not None and level >= STRONG_DBM:
                against.setdefault(proxy, []).append(out.best[device] / gap)
        out.proxy = {proxy: (median(some), len(some)) for proxy, some in against.items()}
        return out

    def gap(self, device: str, proxy: str) -> float | None:
        """The average seconds between this proxy's hearings of the device (None = too few to say)."""
        return self.summary().gap.get((device, proxy))

    def against_best(self, proxy: str) -> tuple[float | None, int]:
        """
        How often the proxy hears devices that are loud at it, against the proxy that hears each most often.

        Returns (1 for as often, less for less often, None when nothing shows it; how many devices it rests on).
        """
        return self.summary().proxy.get(proxy, (None, 0))

    def _summary_kept(self, now: float) -> Summary:
        """The summary, worked out again every SUMMARY_EVERY seconds and not every time."""
        if self._kept is None or not 0.0 <= now - self._kept[0] < SUMMARY_EVERY:
            self._kept = (now, self.summary())
        return self._kept[1]

    def usual_gap(self, device: str, proxy: str, now: float) -> float:
        """The usual seconds between this proxy's hearings of the device, as last worked out (0: too few to say)."""
        return self._summary_kept(now).gap.get((device, proxy), 0.0)

    def chance_heard(self, device: str, proxy: str, now: float) -> float:
        """
        How likely the proxy would have heard the device by now if the device were well within its reach.

        It rests on how long the proxy has heard nothing of the device during the device's present
        stay, how often the proxy that hears the device most often hears it, and how this proxy does
        against the best in general. No proxy with enough hearings of the device yet means no
        opinion: 0. So does a proxy that shows nothing yet of how it does against the best (new, or
        one that hears nothing loud that another proxy hears too): taking it to hear as well as the
        best made the silence of a proxy that hears next to nothing count in full. The gaps are
        worked out again every SUMMARY_EVERY seconds, not every time.

        A proxy that was away (see :meth:`reported`) has been silent only since it came back, and
        one that never reported anything has no opinion.

        A proxy that heard the device not long ago by its own measure (within BETWEEN_GAPS of its
        usual gaps) has no opinion either. It is between two hearings: a thermometer every proxy
        hears about every ten seconds goes unheard for a quarter of a minute all the time, and
        its last reading, loud and from half a meter away, says more than the pause after it.
        """
        known = self._summary_kept(now)
        best, stay, back = known.best.get(device), self.around.get(device), self.listening.get(proxy)
        if best is None or stay is None or back is None or proxy not in known.proxy:
            return 0.0
        against = known.proxy[proxy][0]
        link = self.links.get((device, proxy))
        last = link.stamps[-1] if link is not None and link.stamps else -math.inf
        quiet = now - max(stay[0], last, back[0])
        own = known.gap.get((device, proxy))
        if quiet <= 0 or (own is not None and now - last <= BETWEEN_GAPS * own):
            return 0.0
        return 1.0 - math.exp(-quiet * against / best)

    def report(self, now: float) -> dict[str, dict[str, Any]]:
        """
        Everything worked out, by address: ``{"proxies": {proxy: {...}}, "devices": {device: {proxy: {...}}}}``.

        A proxy's entry: ``against_best`` (None when nothing shows it) and ``devices`` (how many it
        rests on). A device's entry, per proxy: ``heard`` (hearings kept, never more than KEEP),
        ``gap`` (average seconds between them), ``level`` (dBm) and ``quiet`` (seconds since the last one).
        """
        known = self.summary()
        proxies: dict[str, dict[str, Any]] = {}
        devices: dict[str, dict[str, Any]] = {}
        for device, proxy in sorted(self.links):
            link = self.links[(device, proxy)]
            gaps, level = link.gaps(), link.level()
            devices.setdefault(device, {})[proxy] = {
                "heard": len(link.stamps),
                "gap": round(fmean(gaps), 1) if gaps else None,
                "level": round(level) if level is not None else None,
                "quiet": round(now - link.stamps[-1], 1),
            }
            against, count = known.proxy.get(proxy, (None, 0))
            proxies[proxy] = {"against_best": round(against, 2) if against is not None else None, "devices": count}
        return {"proxies": proxies, "devices": devices}
