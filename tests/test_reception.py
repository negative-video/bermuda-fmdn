"""Tests for the reception log: how often each proxy hears each device (pure math, no Home Assistant)."""

from __future__ import annotations

import math

import pytest

from custom_components.bermuda.reception import (
    KEEP,
    BETWEEN_GAPS,
    LONG_GAP,
    MIN_GAPS,
    OUTAGE,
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
    """A tag heard every 2 s by one proxy, every 20 s by another, and every 2 s but faintly by a third."""
    log = ReceptionLog()
    _heard(log, TAG, FULL, 2.0, 600.0)
    _heard(log, TAG, TENTH, 20.0, 600.0)
    _heard(log, TAG, FAR, 2.0, 600.0, level=-92.0)
    _heard(log, PHONE, TENTH, 1.05, 300.0)  # a phone only this proxy hears
    return log


def test_the_gap_between_one_hearing_and_the_next():
    log = _log()
    assert log.gap(TAG, FULL) == pytest.approx(2.0)
    assert log.gap(TAG, TENTH) == pytest.approx(20.0)
    assert log.links[(TAG, FAR)].level() == -92.0
    # Nothing known: a device not heard, a proxy that never heard it, too few hearings.
    assert log.gap("nobody", FULL) is None
    assert log.gap(TAG, "elsewhere") is None
    few = ReceptionLog()
    _heard(few, TAG, FULL, 2.0, 2.0 * (MIN_GAPS - 1))
    assert few.gap(TAG, FULL) is None


def test_time_away_is_not_counted_against_a_proxy():
    log = ReceptionLog()
    _heard(log, TAG, FULL, 2.0, 100.0)
    _heard(log, TAG, FULL, 2.0, 300.0, start=100.0 + LONG_GAP + 30.0)  # out for a walk in between
    assert log.gap(TAG, FULL) == pytest.approx(2.0)


def test_a_proxy_is_set_against_the_best_on_devices_that_are_loud_at_it():
    log = _log()
    assert log.against_best(FULL) == (pytest.approx(1.0), 1)
    assert log.against_best(TENTH) == (pytest.approx(0.1), 1)  # the phone only it hears shows nothing
    assert log.against_best(FAR) == (None, 0)  # only hears the tag faintly: hearing it less would mean nothing
    assert log.against_best("elsewhere") == (None, 0)
    report = log.report(600.0)
    assert report["proxies"] == {
        FULL: {"against_best": 1.0, "devices": 1},
        TENTH: {"against_best": 0.1, "devices": 1},
        FAR: {"against_best": None, "devices": 0},
    }
    assert report["devices"][TAG][TENTH] == {"heard": 31, "gap": 20.0, "level": -60, "quiet": 0.0}
    # How often the device itself advertises is not guessed at: nothing but what was measured.
    assert set(report["devices"][PHONE][TENTH]) == {"heard", "gap", "level", "quiet"}
    # A device heard once: listed, with nothing worked out.
    log.note("new", FULL, 600.0, None)
    assert log.report(601.0)["devices"]["new"] == {FULL: {"heard": 1, "gap": None, "level": None, "quiet": 1.0}}
    # The middle one of several devices: a second tag this proxy hears as often as anyone does.
    _heard(log, "other", TENTH, 4.0, 600.0)
    _heard(log, "other", FULL, 4.0, 600.0)
    _heard(log, "third", TENTH, 4.0, 600.0)
    _heard(log, "third", FULL, 4.0, 600.0)
    assert log.against_best(TENTH) == (pytest.approx(1.0), 3)


def test_two_adverts_close_together_do_not_change_anything_much():
    # What undid 0.6.8: a device that now and then sends two adverts a second apart was taken to
    # advertise every second, and every proxy to be missing most of them.
    log = ReceptionLog()
    for proxy in (FULL, FAR):
        _heard(log, TAG, proxy, 8.0, 600.0)
        log.note(TAG, proxy, 601.0, -60.0)
    assert log.gap(TAG, FULL) == pytest.approx(601.0 / 76)
    assert log.against_best(FULL) == (pytest.approx(1.0), 1)
    assert log.chance_heard(TAG, FAR, 631.0) == pytest.approx(1 - math.exp(-30.0 / (601.0 / 76)))


def test_what_a_proxys_silence_is_worth():
    log = _log()
    # The proxy that hears the tag every 20 s is between two hearings for a good while: no opinion...
    assert log.chance_heard(TAG, TENTH, 615.0) == 0.0
    assert log.chance_heard(TAG, TENTH, 600.0 + BETWEEN_GAPS * 20.0) == 0.0
    # ...and after that it may still well have missed it, hearing it a tenth as often as the best.
    assert log.chance_heard(TAG, TENTH, 665.0) == pytest.approx(1 - math.exp(-65 * 0.1 / 2.0))
    # The one that hears it every 2 s would not have missed it for 15 s, though it may for 5.
    assert log.chance_heard(TAG, FULL, 615.0) > 0.99
    assert log.chance_heard(TAG, FULL, 605.0) == 0.0
    assert log.chance_heard(TAG, FULL, 600.0) == 0.0  # heard this moment
    # A proxy that shows nothing of how well it hears has no opinion: one that has reported nothing
    # at all, one that hears the tag only faintly, one that reports other things and nothing loud
    # that another proxy hears too.
    assert log.chance_heard(TAG, "elsewhere", 630.0) == 0.0
    assert log.chance_heard(TAG, FAR, 630.0) == 0.0
    log.reported("new", 629.0)
    assert log.chance_heard(TAG, "new", 630.0) == 0.0
    # A proxy that never heard the tag and hears as well as any: silent since the tag's present stay began.
    _heard(log, "other", FULL, 2.0, 600.0)  # a second tag, heard by this proxy and one more just as often
    _heard(log, "other", "second", 2.0, 600.0)
    log._kept = None
    assert log.against_best("second") == (pytest.approx(1.0), 1)
    assert log.chance_heard(TAG, "second", 5.0) == pytest.approx(1 - math.exp(-5 / 2.0))
    _heard(log, TAG, FULL, 2.0, 720.0, start=600.0 + LONG_GAP + 30.0)  # away, then back at 690
    assert log.chance_heard(TAG, "second", 700.0) == pytest.approx(1 - math.exp(-10 / 2.0))
    assert log.chance_heard(TAG, TENTH, 700.0) == pytest.approx(1 - math.exp(-10 * 0.1 / 2.0))
    # Nothing to go on: no opinion.
    assert log.chance_heard("nobody", FULL, 600.0) == 0.0
    few = ReceptionLog()
    _heard(few, TAG, FAR, 2.0, 4.0, level=-92.0)
    assert few.chance_heard(TAG, "elsewhere", 600.0) == 0.0  # no proxy has heard enough of it yet


def test_a_proxy_back_from_being_away_has_been_silent_only_since():
    log = _log()
    _heard(log, PHONE, FULL, 1.05, 300.0)
    _heard(log, PHONE, "second", 1.05, 300.0)  # a proxy that hears as well as any, and never hears the tag
    assert log.last_report("second") == pytest.approx(300.0, abs=1.05)
    assert log.last_report("elsewhere") == -math.inf
    # Taken to have listened all along, it has missed the tag for ten minutes.
    assert log.chance_heard(TAG, "second", 600.0) > 0.99
    # It reports again (anything at all, tracked or not) after five minutes of nothing: it was away,
    # and has been silent only since it came back.
    log.reported("second", 590.0)
    assert log.last_report("second") == 590.0
    assert log.chance_heard(TAG, "second", 590.0) == 0.0
    assert log.chance_heard(TAG, "second", 596.0) == pytest.approx(1 - math.exp(-6.0 / 2.0))
    # Reports that keep coming, with pauses shorter than an outage, do not start the count again.
    log.reported("second", 594.0)
    log.reported("second", 594.0 + OUTAGE)
    log.reported("second", 580.0)  # an older report turning up late changes nothing
    assert log.last_report("second") == 594.0 + OUTAGE
    assert log.listening["second"][0] == 590.0
    log.reported("second", 594.0 + 2 * OUTAGE + 1.0)
    assert log.listening["second"][0] == 594.0 + 2 * OUTAGE + 1.0


def test_the_gaps_behind_a_silence_are_not_worked_out_every_time():
    log = _log()
    _heard(log, PHONE, FULL, 1.05, 300.0)
    _heard(log, PHONE, "second", 1.05, 300.0)  # a proxy that hears as well as any, and never hears the tag
    worked_out = []
    summary = log.summary
    log.summary = lambda: worked_out.append(1) or summary()
    first = log.chance_heard(TAG, "second", 4.0)
    _heard(log, TAG, "quick", 1.0, 600.0)  # another proxy turns out to hear the tag twice as often
    assert log.chance_heard(TAG, "second", 4.0) == first
    assert log.chance_heard(TAG, "second", 4.0 + SUMMARY_EVERY - 1.0) > first
    assert len(worked_out) == 1
    assert log.chance_heard(TAG, "second", 4.0 + SUMMARY_EVERY) == pytest.approx(
        1 - math.exp(-(4.0 + SUMMARY_EVERY) / 1.0)
    )
    assert len(worked_out) == 2


def test_old_hearings_and_dropped_devices_are_forgotten():
    log = _log()
    assert len(log.links[(TAG, FULL)].stamps) == 301
    _heard(log, TAG, FULL, 2.0, 2000.0, start=602.0)
    assert len(log.links[(TAG, FULL)].stamps) == KEEP  # never more than this many kept
    log.note(TAG, FULL, 1990.0, -60.0)  # the same or an older hearing again: not counted twice
    assert len(log.links[(TAG, FULL)].stamps) == KEEP
    assert set(log.listening) == {FULL, TENTH, FAR}
    log.trim(2000.0)
    assert log.links[(TAG, FULL)].stamps[0] >= 2000.0 - WINDOW
    assert (TAG, TENTH) not in log.links  # last heard longer ago than the log keeps
    assert set(log.listening) == {FULL}  # ...and so are the proxies that reported nothing since
    log.note(TAG, FULL, 2001.0, -60.0)
    log.trim(2001.0, devices={PHONE})
    assert log.links == {}
    assert log.around == {}
