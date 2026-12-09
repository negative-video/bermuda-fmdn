"""
How often each proxy hears each tracked device.

A Bluetooth proxy does not hear every advert. One on Wi-Fi has a single radio for both and
listens only while Wi-Fi is not using it. A phone advertises many times a second, so a proxy
that catches a fifth of its adverts still hears it every second or so. A Google Find Hub tag
advertises once every two seconds: the same proxy then hears it about once every ten seconds,
and its readings arrive too sparsely to place it.

So this keeps, for each tracked device and proxy, when the proxy heard it lately, and works out:

* how often the device advertises (``every``): the shortest gap between two hearings at any
  proxy. Two hearings in a row are one advert apart; a missed advert only ever makes a gap longer.
  Never shorter than the update cycle, which is as often as Bermuda looks.
* what **share** of the device's adverts a proxy hears: the advert interval against the proxy's
  average gap. Gaps of a minute or more are left out: the device was away or out of range, which
  says nothing about the proxy.
* how a **proxy** does overall: its middle share over the devices that are loud at it and
  advertise slowly. Loud, so that a low share is not just a weak signal; slow, because a device
  that advertises many times a cycle is heard every cycle by any proxy and shows nothing.

The same numbers say what a proxy's silence is worth (:meth:`ReceptionLog.chance_heard`): a
proxy that hears a tenth of a tag's adverts may well have missed all of them for half a minute.

What these numbers are not. ``every`` is rough: it is read off the shortest gaps at the
resolution of the update cycle, and one lucky pair of hearings moves it and every share with
it; the average gap is the measurement, the share an estimate from it. And a low share does not
show that the proxy is at fault. Proxies on the same Wi-Fi access point were seen to hear the
same adverts of a device and miss the same ones (2026-12-08, four proxies, one thermometer),
which each proxy's share on its own cannot tell from a proxy that listens too little.

Pure maths: nothing here touches Home Assistant.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from itertools import pairwise
from statistics import fmean, median
from typing import Any

WINDOW = 900.0  # seconds of hearings kept
KEEP = 400  # hearings kept per device and proxy (a phone is heard once a cycle: about 7 minutes' worth)
CYCLE = 1.05  # seconds between Bermuda's looks: a device is never seen to advertise faster than this
LONG_GAP = 60.0  # a gap this long means the device was away or out of range, not that adverts were missed
MIN_GAPS = 5  # gaps needed before a share is worked out
STRONG_DBM = -80.0  # a device at least this loud at a proxy should be heard nearly every time
SLOW_SECONDS = 1.5  # only devices advertising slower than this show how much of the time a proxy listens
PART_TIME = 0.5  # a proxy hearing less than this share of loud, slow devices is listening only part of the time
SUMMARY_EVERY = 30.0  # seconds a worked-out summary is reused for: the shares change slowly, the fixes ask often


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

    every: dict[str, float] = field(default_factory=dict)  # device -> seconds between its adverts
    share: dict[tuple[str, str], float] = field(default_factory=dict)  # (device, proxy) -> share of adverts heard
    best: dict[str, float] = field(default_factory=dict)  # device -> the largest share any proxy has of it
    proxy: dict[str, tuple[float, int]] = field(default_factory=dict)  # proxy -> (its share, devices it rests on)


@dataclass
class ReceptionLog:
    """When each proxy heard each tracked device lately, and what that says about the proxies."""

    links: dict[tuple[str, str], Link] = field(default_factory=dict)  # (device, proxy) -> hearings
    # device -> [when its present stay began, when any proxy last heard it]: a stay ends with LONG_GAP unheard
    around: dict[str, list[float]] = field(default_factory=dict)
    at_most: dict[str, float] = field(default_factory=dict)  # device -> its advert interval is no longer than this
    _kept: tuple[float, Summary] | None = None  # the summary last worked out for chance_heard, and when

    def note(self, device: str, proxy: str, stamp: float, level: float | None, at_most: float | None = None) -> None:
        """
        Take in a proxy's latest hearing of a device (``stamp`` in monotonic seconds).

        The same hearing may be noted every cycle; only a newer one counts. ``at_most`` is for a
        kind of device whose advert interval is known not to be longer than that (a Find Hub tag: 2 s).
        """
        if at_most is not None:
            self.at_most[device] = at_most
        link = self.links.setdefault((device, proxy), Link())
        if link.stamps and stamp <= link.stamps[-1]:
            return
        link.stamps.append(stamp)
        link.levels.append(level if level is not None else -math.inf)
        stay = self.around.setdefault(device, [stamp, stamp])
        if stamp - stay[1] >= LONG_GAP:
            stay[0] = stamp  # back after being away: what a proxy did not hear before then says nothing now
        stay[1] = max(stay[1], stamp)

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
        for store in (self.around, self.at_most):
            for device in list(store):
                if device not in heard:
                    del store[device]
        self._kept = None

    def summary(self) -> Summary:
        """Work everything out from the hearings as they stand."""
        out = Summary()
        gaps = {key: link.gaps() for key, link in self.links.items()}
        for (device, _proxy), some in gaps.items():
            if some:
                out.every[device] = min(out.every.get(device, math.inf), *some)
        for device, shortest in out.every.items():
            out.every[device] = max(min(shortest, self.at_most.get(device, math.inf)), CYCLE)
        by_proxy: dict[str, list[float]] = {}
        for (device, proxy), some in gaps.items():
            by_proxy.setdefault(proxy, [])
            if len(some) < MIN_GAPS:
                continue
            share = out.share[(device, proxy)] = min(out.every[device] / fmean(some), 1.0)
            out.best[device] = max(out.best.get(device, 0.0), share)
            level = self.links[(device, proxy)].level()
            if out.every[device] >= SLOW_SECONDS and level is not None and level >= STRONG_DBM:
                by_proxy[proxy].append(share)
        out.proxy = {proxy: (median(shares), len(shares)) for proxy, shares in by_proxy.items() if shares}
        return out

    def every(self, device: str) -> float | None:
        """Seconds between the device's adverts, as near as the hearings show (None = not heard twice in a row yet)."""
        return self.summary().every.get(device)

    def share(self, device: str, proxy: str) -> float | None:
        """The share of the device's adverts this proxy hears while the device is around (None = too little to say)."""
        return self.summary().share.get((device, proxy))

    def proxy_share(self, proxy: str) -> tuple[float | None, int]:
        """
        How much of the time the proxy listens: its middle share over loud, slowly advertising devices.

        Returns (share, how many devices it rests on); the share is None when there are none.
        """
        return self.summary().proxy.get(proxy, (None, 0))

    def chance_heard(self, device: str, proxy: str, now: float) -> float:
        """
        How likely the proxy would have heard the device by now if the device were well within its reach.

        It rests on how long the proxy has heard nothing of the device during the device's present
        stay, how often the device advertises, and the share of adverts the proxy usually catches
        (failing that, the best share any proxy has of this device). Nothing known yet means no
        opinion: 0. The shares are worked out afresh every SUMMARY_EVERY seconds, not every time.
        """
        if self._kept is None or not 0.0 <= now - self._kept[0] < SUMMARY_EVERY:
            self._kept = (now, self.summary())
        known = self._kept[1]
        every, stay = known.every.get(device), self.around.get(device)
        share = known.proxy[proxy][0] if proxy in known.proxy else known.best.get(device)
        if every is None or share is None or stay is None:
            return 0.0
        link = self.links.get((device, proxy))
        quiet = now - max(stay[0], link.stamps[-1] if link is not None and link.stamps else -math.inf)
        if quiet <= 0:
            return 0.0
        return 1.0 - math.exp(-quiet * share / every)

    def report(self, now: float) -> dict[str, dict[str, Any]]:
        """
        Everything worked out, by address: ``{"proxies": {proxy: {...}}, "devices": {device: {...}}}``.

        A proxy's entry: ``share`` (None when nothing shows it), ``devices`` (how many it rests on),
        ``part_time`` (it hears under PART_TIME of them). A device's entry: ``every`` and, per proxy,
        ``heard`` (hearings kept), ``gap`` (average seconds between them), ``share``, ``level`` (dBm)
        and ``quiet`` (seconds since the last one).
        """
        known = self.summary()
        proxies: dict[str, dict[str, Any]] = {}
        devices: dict[str, dict[str, Any]] = {}
        for device, proxy in sorted(self.links):
            link = self.links[(device, proxy)]
            gaps, level = link.gaps(), link.level()
            share = known.share.get((device, proxy))
            every = known.every.get(device)
            entry = devices.setdefault(device, {"every": round(every, 1) if every is not None else None, "proxies": {}})
            entry["proxies"][proxy] = {
                "heard": len(link.stamps),
                "gap": round(fmean(gaps), 1) if gaps else None,
                "share": round(share, 2) if share is not None else None,
                "level": round(level) if level is not None else None,
                "quiet": round(now - link.stamps[-1], 1),
            }
            overall, count = known.proxy.get(proxy, (None, 0))
            proxies[proxy] = {
                "share": round(overall, 2) if overall is not None else None,
                "devices": count,
                "part_time": overall is not None and overall < PART_TIME,
            }
        return {"proxies": proxies, "devices": devices}
