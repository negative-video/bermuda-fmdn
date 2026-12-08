"""Tests for the map position solver (pure maths, no Home Assistant)."""

from __future__ import annotations

import math
import random

import pytest

from custom_components.bermuda.position import (
    FORGET_SECONDS,
    MAX_ERROR,
    Fix,
    PositionTracker,
    Reading,
    _mirror,
    solve_position,
)

# Four proxies at the corners of an 8 m x 6 m floor.
CORNERS = [(0.0, 0.0), (8.0, 0.0), (8.0, 6.0), (0.0, 6.0)]


def _readings(point, anchors=CORNERS, noise=None, rng=None):
    """Exact (or noisy) distances from each anchor to ``point``."""
    out = []
    for ax, ay in anchors:
        d = math.hypot(point[0] - ax, point[1] - ay)
        if noise:
            d *= math.exp(rng.gauss(0.0, noise))
        out.append(Reading(ax, ay, max(d, 0.05)))
    return out


def test_no_readings_gives_no_position():
    assert solve_position([]) is None
    assert solve_position([Reading(0, 0, 0.0), Reading(1, 1, math.inf)]) is None


@pytest.mark.parametrize("point", [(4.0, 3.0), (1.0, 1.0), (6.5, 2.0), (2.0, 5.0)])
def test_exact_distances_find_the_point(point):
    fix = solve_position(_readings(point))
    assert fix is not None
    assert math.hypot(fix.x - point[0], fix.y - point[1]) < 0.35
    assert fix.proxies == 4
    assert fix.misfit < 0.3
    assert fix.error < 3.0


def test_noisy_distances_stay_within_the_reported_error_most_of_the_time():
    rng = random.Random(7)
    inside = 0
    errors = []
    trials = 300
    for _ in range(trials):
        point = (rng.uniform(1, 7), rng.uniform(1, 5))
        fix = solve_position(_readings(point, noise=0.4, rng=rng))
        off = math.hypot(fix.x - point[0], fix.y - point[1])
        errors.append(off)
        inside += off <= 2 * fix.error
    # Typical indoor noise (a factor of ~1.5 either way per proxy): a couple of metres off, and
    # the reported radius is honest about it.
    assert sorted(errors)[trials // 2] < 2.0
    assert inside / trials > 0.85


def test_a_single_proxy_puts_the_device_at_the_proxy_with_a_wide_error():
    fix = solve_position([Reading(3.0, 2.0, 4.0)])
    assert (round(fix.x, 2), round(fix.y, 2)) == (3.0, 2.0)
    assert fix.error >= 2.0
    assert fix.proxies == 1


def test_two_proxies_put_it_between_them_and_admit_they_cannot_tell_the_side():
    two = [Reading(0.0, 0.0, 3.0), Reading(6.0, 0.0, 3.0)]
    fix = solve_position(two)
    assert fix.y == pytest.approx(0.0, abs=1e-6)  # no reason to pick either side of the line
    assert 2.0 < fix.x < 4.0
    four = solve_position(_readings((3.0, 0.0)))
    assert fix.error > four.error  # two proxies know less than four


def test_a_prior_keeps_a_two_proxy_fix_on_the_side_it_was_on():
    # The device is really at (3, 2): both proxies read sqrt(13).
    two = [Reading(0.0, 0.0, math.sqrt(13)), Reading(6.0, 0.0, math.sqrt(13))]
    above = solve_position(two, prior=(3.0, 1.5, 1.0))
    below = solve_position(two, prior=(3.0, -1.5, 1.0))
    assert above.y > 1.0
    assert below.y < -1.0
    assert above.x == pytest.approx(3.0, abs=0.2)


def test_proxies_in_a_row_cannot_tell_the_side_and_say_so():
    # Three proxies along a hallway; the device is really 3 m off to one side of it.
    row = [(0.0, 0.0), (5.0, 0.0), (10.0, 0.0)]
    truth = (4.0, 3.0)
    fix = solve_position(_readings(truth, anchors=row))
    assert fix.x == pytest.approx(4.0, abs=0.3)
    assert fix.y == pytest.approx(0.0, abs=0.05)  # on the line: neither side is preferred
    assert math.hypot(fix.x - truth[0], fix.y - truth[1]) <= fix.error  # ...and the radius reaches both


def test_proxies_in_a_row_with_a_prior_stay_on_the_known_side():
    row = [(0.0, 0.0), (5.0, 0.0), (10.0, 0.0)]
    above = solve_position(_readings((4.0, 3.0), anchors=row), prior=(4.0, 2.5, 1.0))
    below = solve_position(_readings((4.0, 3.0), anchors=row), prior=(4.0, -2.5, 1.0))
    assert above.y == pytest.approx(3.0, abs=0.4)
    assert below.y == pytest.approx(-3.0, abs=0.4)
    assert above.error < solve_position(_readings((4.0, 3.0), anchors=row)).error


def test_a_poor_starting_point_does_not_trap_the_fit():
    # A stale prior far from the truth, but loose: the readings should win from any start.
    fix = solve_position(_readings((7.0, 5.0)), prior=(-20.0, -20.0, 40.0))
    assert math.hypot(fix.x - 7.0, fix.y - 5.0) < 0.3


def test_a_thin_triangle_stays_honest_about_its_error():
    rng = random.Random(11)
    thin = [(0.0, 0.0), (6.0, 0.4), (12.0, 0.0)]
    trials, inside = 200, 0
    for _ in range(trials):
        truth = (rng.uniform(0.0, 12.0), rng.uniform(-4.0, 4.0))
        fix = solve_position(_readings(truth, anchors=thin, noise=0.3, rng=rng))
        inside += math.hypot(fix.x - truth[0], fix.y - truth[1]) <= fix.error
    assert inside / trials > 0.75


def test_the_mirror_image_is_taken_across_the_line_of_proxies():
    row = [Reading(0.0, 0.0, 1.0), Reading(4.0, 0.0, 1.0), Reading(8.0, 0.0, 1.0)]
    assert _mirror(row, 3.0, 2.0) == pytest.approx((3.0, -2.0))
    slanted = [Reading(0.0, 0.0, 1.0), Reading(3.0, 3.0, 1.0)]
    assert _mirror(slanted, 3.0, 0.0) == pytest.approx((0.0, 3.0))
    # One proxy (or several stacked) cannot tell any direction: straight across it.
    assert _mirror([Reading(2.0, 2.0, 1.0)], 3.0, 2.5) == pytest.approx((1.0, 1.5))


def test_near_proxies_count_for_more_than_far_ones():
    # A proxy 1 m away says 1 m; a far one is wrong by a factor of two. The near one must win.
    readings = [Reading(0.0, 0.0, 1.0), Reading(10.0, 0.0, 18.0), Reading(0.0, 10.0, 9.5), Reading(10.0, 10.0, 13.0)]
    fix = solve_position(readings)
    assert math.hypot(fix.x, fix.y) < 2.5


def test_contradictory_readings_widen_the_error():
    agree = solve_position(_readings((4.0, 3.0)))
    clash = solve_position([Reading(0, 0, 0.5), Reading(8, 0, 0.5), Reading(8, 6, 0.5), Reading(0, 6, 0.5)])
    assert clash.misfit > 2.0
    assert clash.error > agree.error


def test_a_proxy_on_another_floor_is_measured_through_the_height_difference():
    # Directly above the device, 2.8 m up, reading 2.8 m: it should hold the fix under itself.
    readings = [Reading(4.0, 3.0, 2.8, dz=2.8, other_floor=True), Reading(0.0, 0.0, 5.0), Reading(8.0, 0.0, 5.0)]
    fix = solve_position(readings)
    assert math.hypot(fix.x - 4.0, fix.y - 3.0) < 1.0


def test_the_error_is_capped():
    fix = solve_position([Reading(0.0, 0.0, 500.0)])
    assert fix.error <= MAX_ERROR


def test_tracker_steadies_a_jittery_device():
    rng = random.Random(3)
    point = (5.0, 2.0)
    raw, tracked = [], []
    tracker = PositionTracker()
    for second in range(120):
        readings = _readings(point, noise=0.4, rng=rng)
        one_off = solve_position(readings)
        fix = tracker.update(readings, float(second))
        if second >= 20:
            raw.append(math.hypot(one_off.x - point[0], one_off.y - point[1]))
            tracked.append(math.hypot(fix.x - point[0], fix.y - point[1]))
    assert sum(tracked) / len(tracked) < sum(raw) / len(raw)
    assert sum(tracked) / len(tracked) < 1.2


def test_tracker_follows_a_walk_across_the_floor():
    rng = random.Random(11)
    tracker = PositionTracker()
    fix = None
    for second in range(60):
        point = (1.0 + 0.1 * second, 3.0)  # a slow walk from x=1 to x=7
        fix = tracker.update(_readings(point, noise=0.25, rng=rng), float(second))
    assert abs(fix.x - 6.9) < 1.5
    assert abs(fix.y - 3.0) < 1.5


def test_tracker_does_not_drift_to_one_side_of_a_row_of_proxies():
    # Three proxies in a row, a device sitting 3 m off to one side, ordinary noise. The readings
    # can never say which side, so the position has to stay on the row with a radius reaching
    # both, however long it is watched (it used to wander off to one side by chance and stay).
    rng = random.Random(5)
    row = [(0.0, 0.0), (5.0, 0.0), (10.0, 0.0)]
    truth = (4.0, 3.0)
    tracker = PositionTracker()
    inside = 0
    for second in range(120):
        fix = tracker.update(_readings(truth, anchors=row, noise=0.15, rng=rng), float(second))
        assert fix.ambiguous
        assert abs(fix.y) < 0.5
        inside += math.hypot(fix.x - truth[0], fix.y - truth[1]) <= fix.error
    assert inside > 100


def test_tracker_holds_its_place_when_only_one_proxy_hears_for_a_moment():
    # On a row of proxies (so the side is never known), the two far proxies go quiet for a few
    # seconds. The device was at x = 4 a moment ago: it has not jumped to the proxy at x = 10.
    row = [(0.0, 0.0), (5.0, 0.0), (10.0, 0.0)]
    truth = (4.0, 2.0)
    tracker = PositionTracker()
    for second in range(20):
        tracker.update(_readings(truth, anchors=row), float(second))
    for second in range(20, 26):
        fix = tracker.update(_readings(truth, anchors=row[2:]), float(second))
        assert fix.x == pytest.approx(4.0, abs=1.0)
        assert abs(fix.y) < 0.5
        assert fix.error < 6.0  # wider, as one proxy knows little, but not "anywhere around that proxy"


def test_tracker_keeps_a_side_it_learned_from_better_placed_proxies():
    row = [(0.0, 0.0), (5.0, 0.0), (10.0, 0.0)]
    truth = (4.0, 3.0)
    tracker = PositionTracker()
    # A proxy off the row hears it too at first: the side is known...
    first = tracker.update(_readings(truth, anchors=[*row, (5.0, 6.0)]), 0.0)
    assert not first.ambiguous
    assert first.y == pytest.approx(3.0, abs=0.3)
    # ...and is kept when only the row hears it afterwards.
    for second in range(1, 30):
        fix = tracker.update(_readings(truth, anchors=row), float(second))
    assert not fix.ambiguous
    assert fix.y == pytest.approx(3.0, abs=0.5)


def test_fixes_say_whether_two_places_fit():
    assert solve_position(_readings((4.0, 3.0), anchors=[(0.0, 0.0), (5.0, 0.0), (10.0, 0.0)])).ambiguous
    assert solve_position([Reading(3.0, 2.0, 4.0)]).ambiguous
    assert not solve_position(_readings((4.0, 3.0))).ambiguous


def test_a_vague_earlier_position_does_not_settle_the_side():
    two = [Reading(0.0, 0.0, math.sqrt(13)), Reading(6.0, 0.0, math.sqrt(13))]  # really at (3, 2) or (3, -2)
    vague = solve_position(two, prior=(3.0, 1.5, 6.0))  # "somewhere within 6 m of (3, 1.5)"
    assert vague.ambiguous
    assert vague.y == pytest.approx(0.0, abs=0.3)
    firm = solve_position(two, prior=(3.0, 1.5, 2.0))
    assert not firm.ambiguous
    assert firm.y > 1.0


def test_readings_overrule_a_guessed_side():
    # The earlier fix was between (4, -3) and (4, 3). Now a proxy off the row hears the device as
    # well, and only (4, 3) fits.
    anchors = [(0.0, 0.0), (5.0, 0.0), (10.0, 0.0), (5.0, 6.0)]
    fix = solve_position(_readings((4.0, 3.0), anchors=anchors), prior=(4.0, -3.0, 1.5), other=(4.0, 3.0))
    assert not fix.ambiguous
    assert (fix.x, fix.y) == pytest.approx((4.0, 3.0), abs=0.4)


def test_tracker_keeps_then_forgets_an_unheard_device():
    tracker = PositionTracker()
    first = tracker.update(_readings((4.0, 3.0)), 0.0)
    assert isinstance(first, Fix)
    assert tracker.update([], 30.0) == first  # unheard for a while: last known position stands
    assert tracker.update([], FORGET_SECONDS + 1.0) is None
    tracker.update(_readings((4.0, 3.0)), 200.0)
    tracker.reset()
    assert tracker.fix is None
    assert tracker.update([], 201.0) is None
