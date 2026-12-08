"""Tests for the reception log: how often each proxy hears each device (pure maths, no Home Assistant)."""

from __future__ import annotations

import math

import pytest

from custom_components.bermuda.reception import (
    CYCLE,
    KEEP,
    LONG_GAP,
    MIN_GAPS,
    SUMMARY_EVERY,
    WINDOW,
    ReceptionLog,
)

TAG, PHONE = "tag", "phone"
FULL, TENTH, FAR = "full", "tenth", "far"


def _heard(log: ReceptionLog, device: str, proxy: str, every: float, until: float, level: float = -60.0, start=0.0):
    """Have ``proxy`` hear ``device`` every ``every`` seconds from ``start`` up to ``until``."""
    stamp = start
    while stamp <= until:
        log.note(device, proxy, stamp, level)
        stamp += every


def _log() -> ReceptionLog:
    """A tag advertising every 2 s: one proxy hears all of it, one a tenth, one all of it but faintly."""
    log = ReceptionLog()
    _heard(log, TAG, FULL, 2.0, 600.0)
    _heard(log, TAG, TENTH, 20.0, 600.0)
    _heard(log, TAG, FAR, 2.0, 600.0, level=-92.0)
    _heard(log, PHONE, TENTH, CYCLE, 300.0)  # a phone: heard every cycle by any proxy
    return log


def test_how_often_a_device_advertises_and_the_share_each_proxy_hears():
    log = _log()
    assert log.every(TAG) == 2.0
    assert log.share(TAG, FULL) == pytest.approx(1.0)
    assert log.share(TAG, TENTH) == pytest.approx(0.1)
    assert log.links[(TAG, FAR)].level() == -92.0
    # Never faster than Bermuda looks.
    assert log.every(PHONE) == pytest.approx(CYCLE)
    assert log.share(PHONE, TENTH) == pytest.approx(1.0)
    # Nothing known: a device not heard, a proxy that never heard it, too few hearings.
    assert log.every("nobody") is None
    assert log.share("nobody", FULL) is None
    assert log.share(TAG, "elsewhere") is None
    few = ReceptionLog()
    _heard(few, TAG, FULL, 2.0, 2.0 * (MIN_GAPS - 1))
    assert few.every(TAG) == 2.0
    assert few.share(TAG, FULL) is None


def test_a_known_kind_of_device_is_not_taken_to_advertise_slower_than_it_does():
    log = ReceptionLog()
    for step in range(20):  # only ever heard every 6 s or more
        log.note(TAG, TENTH, 6.0 * step, -60.0, at_most=2.0)
    assert log.every(TAG) == 2.0
    assert log.share(TAG, TENTH) == pytest.approx(1 / 3)


def test_time_away_is_not_counted_against_a_proxy():
    log = ReceptionLog()
    _heard(log, TAG, FULL, 2.0, 100.0)
    _heard(log, TAG, FULL, 2.0, 300.0, start=100.0 + LONG_GAP + 30.0)  # out for a walk in between
    assert log.share(TAG, FULL) == pytest.approx(1.0)


def test_a_proxy_is_judged_on_loud_slow_devices_only():
    log = _log()
    assert log.proxy_share(FULL) == (pytest.approx(1.0), 1)
    assert log.proxy_share(TENTH) == (pytest.approx(0.1), 1)  # the phone it hears every cycle does not count
    assert log.proxy_share(FAR) == (None, 0)  # only hears the tag faintly: a low share would mean nothing
    assert log.proxy_share("elsewhere") == (None, 0)
    report = log.report(600.0)
    assert report["proxies"][FULL] == {"share": 1.0, "devices": 1, "part_time": False}
    assert report["proxies"][TENTH] == {"share": 0.1, "devices": 1, "part_time": True}
    assert report["proxies"][FAR] == {"share": None, "devices": 0, "part_time": False}
    assert report["devices"][TAG]["every"] == 2.0
    assert report["devices"][TAG]["proxies"][TENTH] == {
        "heard": 31,
        "gap": 20.0,
        "share": 0.1,
        "level": -60,
        "quiet": 0.0,
    }
    # A device heard once: listed, with nothing worked out.
    log.note("new", FULL, 600.0, None)
    assert log.report(601.0)["devices"]["new"] == {
        "every": None,
        "proxies": {FULL: {"heard": 1, "gap": None, "share": None, "level": None, "quiet": 1.0}},
    }


def test_what_a_proxys_silence_is_worth():
    log = _log()
    # The proxy that hears a tenth of the tag's adverts may well have missed them all for 15 s...
    assert log.chance_heard(TAG, TENTH, 615.0) == pytest.approx(1 - math.exp(-15 * 0.1 / 2.0))
    # ...the one that hears them all would not have.
    assert log.chance_heard(TAG, FULL, 615.0) > 0.99
    assert log.chance_heard(TAG, FULL, 600.0) == 0.0  # heard this moment
    # A proxy that never heard the tag, and shows nothing about itself: taken to listen as well as
    # the best proxy does for this tag, silent since the tag's present stay began.
    assert log.chance_heard(TAG, "elsewhere", 630.0) == pytest.approx(1 - math.exp(-630 / 2.0))
    _heard(log, TAG, FULL, 2.0, 720.0, start=600.0 + LONG_GAP + 30.0)  # away, then back at 690
    assert log.chance_heard(TAG, "elsewhere", 700.0) == pytest.approx(1 - math.exp(-10 / 2.0))
    assert log.chance_heard(TAG, TENTH, 700.0) == pytest.approx(1 - math.exp(-10 * 0.1 / 2.0))
    # Nothing to go on: no opinion.
    assert log.chance_heard("nobody", FULL, 600.0) == 0.0
    few = ReceptionLog()
    _heard(few, TAG, FAR, 2.0, 4.0, level=-92.0)
    assert few.chance_heard(TAG, "elsewhere", 600.0) == 0.0  # no proxy has a share of it yet


def test_the_shares_behind_a_silence_are_not_worked_out_every_time():
    log = _log()
    assert log.chance_heard(TAG, TENTH, 615.0) == pytest.approx(1 - math.exp(-15 * 0.1 / 2.0))
    log.at_most[TAG] = 1.6  # the tag turns out to advertise more often: every share of it is smaller
    assert log.chance_heard(TAG, TENTH, 620.0) == pytest.approx(1 - math.exp(-20 * 0.1 / 2.0))
    later = 615.0 + SUMMARY_EVERY
    assert log.chance_heard(TAG, TENTH, later) == pytest.approx(1 - math.exp(-(later - 600.0) * 0.08 / 1.6))


def test_old_hearings_and_dropped_devices_are_forgotten():
    log = _log()
    assert len(log.links[(TAG, FULL)].stamps) == 301
    _heard(log, TAG, FULL, 2.0, 2000.0, start=602.0)
    assert len(log.links[(TAG, FULL)].stamps) == KEEP  # never more than this many kept
    log.note(TAG, FULL, 1990.0, -60.0)  # the same or an older hearing again: not counted twice
    assert len(log.links[(TAG, FULL)].stamps) == KEEP
    log.trim(2000.0)
    assert log.links[(TAG, FULL)].stamps[0] >= 2000.0 - WINDOW
    assert (TAG, TENTH) not in log.links  # last heard longer ago than the log keeps
    log.note(TAG, FULL, 2001.0, -60.0, at_most=2.0)
    log.trim(2001.0, devices={PHONE})
    assert log.links == {}
    assert log.around == {}
    assert log.at_most == {}
