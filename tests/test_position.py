"""Tests for the map position solver (pure math, no Home Assistant)."""

from __future__ import annotations

import math
from dataclasses import replace
import random

import pytest

from custom_components.bermuda import position
from custom_components.bermuda.position import (
    AWAY_SECONDS,
    DRIFT_SPEED,
    FORGET_SECONDS,
    LOUDNESS_SECONDS,
    MAX_ERROR,
    NEW_PLACE_METERS,
    SILENT_MISFIT_FINE,
    SILENT_MISFIT_MOST,
    SILENT_SURE,
    SILENT_TOGETHER,
    RATIO_SIGMA,
    SCALE_SIGMA,
    Fix,
    PositionTracker,
    Reading,
    Silent,
    _mirror,
    _silence,
    _solve,
    reading_sigma,
    silence_share,
    silence_went_too_far,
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
    # Typical indoor noise (a factor of ~1.5 either way per proxy): a couple of meters off, and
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
    # ...and is kept when only the row hears it afterward.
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


def test_tracker_knows_how_long_a_device_has_stayed_where_it_is():
    tracker = PositionTracker()
    assert tracker.stayed(5.0) == 0.0  # no place yet
    for second in range(0, 62, 2):
        tracker.update(_readings((5.0, 2.0)), float(second))
    assert tracker.stayed(60.0) == 60.0
    # Carried across the room: the count starts again there.
    for second in range(62, 80, 2):
        tracker.update(_readings((1.0, 5.0)), float(second))
    assert 0.0 < tracker.stayed(80.0) <= 18.0
    # Gone long enough to be forgotten: so is where it was.
    tracker.update([], 80.0 + FORGET_SECONDS + 1)
    assert tracker.stayed(80.0 + FORGET_SECONDS + 1) == 0.0
    tracker.update(_readings((1.0, 5.0)), 200.0 + FORGET_SECONDS)
    tracker.reset()
    assert tracker.stayed(300.0 + FORGET_SECONDS) == 0.0


def test_a_fix_that_jumps_once_is_not_the_device_having_moved():
    # A device lying still. Every ten seconds one fix puts it across the room, and the next has it back.
    tracker = PositionTracker()
    home, across = (5.0, 2.0), (1.5, 4.5)
    jumps = 0
    for step in range(61):
        now = 2.0 * step
        fix = tracker.update(_readings(across if step % 5 == 4 else home), now)
        if math.hypot(fix.x - home[0], fix.y - home[1]) > NEW_PLACE_METERS:
            jumps += 1
            assert tracker.away_since == now
        else:
            assert tracker.away_since is None
        assert tracker.stayed(now) == now  # it has stayed where it is all along
    assert jumps == 12
    assert math.hypot(tracker.place[0] - home[0], tracker.place[1] - home[1]) < 0.2
    assert tracker.elsewhere == (0.0, SCALE_SIGMA)  # and nothing was learned as if at another place

    # Carried across the room: for AWAY_SECONDS it could still be a jump, then the place follows.
    for second in range(122, 122 + int(AWAY_SECONDS), 2):
        tracker.update(_readings(across), float(second))
        assert tracker.away_since == 122.0
        assert math.hypot(tracker.place[0] - home[0], tracker.place[1] - home[1]) < 0.2
        assert tracker.stayed(float(second)) == float(second)
    tracker.update(_readings(across), 122.0 + AWAY_SECONDS)
    assert tracker.away_since is None
    assert math.hypot(tracker.place[0] - across[0], tracker.place[1] - across[1]) < 0.5
    assert tracker.stayed(122.0 + AWAY_SECONDS + 4.0) == 4.0
    assert tracker.elsewhere[1] < SCALE_SIGMA  # what the first place said of its loudness is now learned

    # Put farther off once, then not heard for a long while: forgotten, with nothing left over.
    tracker.update(_readings(home), 140.0)
    assert tracker.away_since == 140.0
    tracker.update([], 140.0 + FORGET_SECONDS + 1.0)
    assert (tracker.place, tracker.away_since) == (None, None)
    tracker.update(_readings(home), 300.0)
    tracker.update(_readings(across), 302.0)
    tracker.reset()
    assert (tracker.away_since, tracker.left_with) == (None, (0.0, SCALE_SIGMA))


def test_the_circle_is_never_smaller_than_the_readings_alone_justify():
    # A device lying still, one proxy reading it 6 dB low every time (a wall, say): at the usual
    # indoor fade rate that is 1.6 times too far, and every fix is off the same way.
    truth = (5.0, 2.0)
    heard = _readings(truth)
    heard[0] = replace(heard[0], distance=heard[0].distance * 10 ** (6.0 / 30.0))
    single = solve_position(heard)
    off = math.hypot(single.x - truth[0], single.y - truth[1])
    assert 0.7 < off < single.error
    tracker = PositionTracker()
    for step in range(120):
        fix = tracker.update(heard, 2.0 * step)
        assert fix.error >= single.error
    # Fix after fix has narrowed what the next one leans on, and the answer is no nearer the truth for it.
    assert tracker.sure < 0.8 * single.error
    assert tracker.least == single.error == fix.error
    assert math.hypot(fix.x - truth[0], fix.y - truth[1]) == pytest.approx(off, abs=0.1)

    # Better readings a moment ago still count: two of the three proxies miss it for a few seconds,
    # and the circle is not at once all that the one proxy left could say on its own.
    row = [(0.0, 0.0), (5.0, 0.0), (10.0, 0.0)]
    tracker = PositionTracker()
    for second in range(20):
        three = tracker.update(_readings((4.0, 2.0), anchors=row), float(second))
    one = solve_position(_readings((4.0, 2.0), anchors=row[2:]))
    fix = tracker.update(_readings((4.0, 2.0), anchors=row[2:]), 20.0)
    assert three.error <= fix.error < 0.5 * one.error
    assert three.error < tracker.least < three.error + 0.1  # as the three had it, and a second's drift
    # Not heard for long enough to be anywhere: only what the readings say now.
    fix = tracker.update(_readings((4.0, 2.0), anchors=row[2:]), 20.0 + FORGET_SECONDS + 1.0)
    assert fix.error == tracker.least == one.error
    tracker.reset()
    assert (tracker.sure, tracker.least) == (0.0, 0.0)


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


# --- proxies that hear nothing -----------------------------------------------

ROW = [(0.0, 0.0), (4.0, 0.0)]  # two proxies in a row; the device is really at (2, 2)


def test_a_silent_proxy_on_one_side_of_a_row_settles_the_side():
    readings = _readings((2.0, 2.0), ROW)
    assert solve_position(readings).ambiguous
    fix = solve_position(readings, silent=[Silent(2.0, -3.0, reach=4.0)])
    assert not fix.ambiguous
    assert fix.silent == 1
    assert math.hypot(fix.x - 2.0, fix.y - 2.0) < 0.6


def test_a_silent_proxy_out_of_reach_changes_nothing():
    readings = _readings((2.0, 2.0), ROW)
    plain = solve_position(readings)
    far = solve_position(readings, silent=[Silent(30.0, 0.0, reach=4.0)])
    assert far.ambiguous
    assert (far.x, far.y, far.error) == pytest.approx((plain.x, plain.y, plain.error), abs=0.01)


def test_silence_never_overrules_readings():
    # Four proxies agree the device is at (1, 1), right beside a fifth that (wrongly) hears nothing.
    readings = _readings((1.0, 1.0))
    fix = solve_position(readings, silent=[Silent(1.2, 1.0, reach=20.0)])
    assert math.hypot(fix.x - 1.0, fix.y - 1.0) < 0.6
    assert fix.misfit < 0.5  # how well the readings agree is judged on the readings alone


def test_many_silent_proxies_do_not_outvote_the_ones_that_hear(monkeypatch):
    # Three proxies around the device measure it exactly; three more, close by on one side, hear nothing.
    triangle = [(0.0, 0.0), (6.0, 0.0), (3.0, 5.0)]
    truth = (3.0, 2.0)
    readings = _readings(truth, anchors=triangle)
    silent = [Silent(2.0, y, reach=6.0) for y in (1.0, 2.0, 3.0)]
    alone = solve_position(readings)
    fix = solve_position(readings, silent=silent)
    assert fix.silent == 3
    assert math.hypot(fix.x - truth[0], fix.y - truth[1]) < 1.0
    # Each taken at its word and nobody asking the readings afterward, they push it out of the triangle.
    pushed = _solve(readings, None, None, silent)
    assert math.hypot(pushed.x - truth[0], pushed.y - truth[1]) > 2.0
    # However many are silent, together they weigh no more than SILENT_TOGETHER of them would.
    assert [silence_share(count) for count in (0, 1, 2, 4, 8)] == [0.0, 1.0, 1.0, 0.5, 0.25]
    assert all(count * silence_share(count) <= SILENT_TOGETHER for count in range(1, 40))
    # The readings may fit a little worse for it, on top of how they fit alone, and no more.
    assert not silence_went_too_far(SILENT_MISFIT_FINE, 0.0)
    assert silence_went_too_far(SILENT_MISFIT_FINE + 0.01, 0.0)
    assert not silence_went_too_far(0.6, 0.5)
    assert silence_went_too_far(0.7, 0.5)
    # Silence that cannot be had without that is trusted less and tried again; with no tries left
    # the readings' own position stands.
    monkeypatch.setattr(position, "SILENT_TRIES", 1)
    assert solve_position(readings, silent=silent) == alone


def test_silence_that_says_nothing_is_left_out():
    readings = _readings((2.0, 2.0), ROW)
    plain = solve_position(readings)
    for nothing in (Silent(2.0, -3.0, reach=4.0, sure=0.0), Silent(2.0, -3.0, reach=0.0), Silent(2.0, -3.0, math.inf)):
        fix = solve_position(readings, silent=[nothing])
        assert fix.silent == 0
        assert (fix.x, fix.y) == (plain.x, plain.y)
    assert solve_position([], silent=[Silent(0.0, 0.0, reach=5.0)]) is None  # silence alone places nothing


def test_what_silence_costs_is_bounded_and_falls_off_with_distance():
    proxy = Silent(0.0, 0.0, reach=5.0, sure=1.0)  # no proxy is ever taken to be surer than SILENT_SURE
    beside, at_reach, beyond = (_silence(proxy, x, 0.0)[0] for x in (0.0, 5.0, 100.0))
    assert beside == pytest.approx(-2.0 * math.log(1.0 - SILENT_SURE), rel=0.01)
    assert beside > at_reach > beyond
    assert beyond == pytest.approx(0.0, abs=1e-3)


def test_a_silent_proxys_reach_goes_by_the_proxies_that_do_hear_the_device():
    proxy = Silent(6.0, 0.0, reach=6.0)
    hears = [Reading(0.0, 0.0, 3.0), Reading(0.0, 4.0, 5.0, dz=1.0, other_floor=True)]
    measured = [3.0, 5.0]
    # 1.5 m from the first proxy, which measured 3 m: the device is quieter than taken, and the
    # silent proxy loses it sooner, so its silence costs this place less than the bare reach would say.
    bare = _silence(proxy, 1.5, 0.0)[0]
    quiet = _silence(proxy, 1.5, 0.0, hears, measured)[0]
    assert quiet < 0.8 * bare
    # How loud the device is taken to be makes no difference: louder by any factor, the same cost.
    louder = _silence(Silent(6.0, 0.0, reach=12.0), 1.5, 0.0, hears, [6.0, 10.0])[0]
    assert louder == pytest.approx(quiet)
    # The slopes the fit follows are the real ones.
    unsure = Silent(1.0, 2.0, reach=5.0, sure=0.6)
    _cost, pull, sx, sy = _silence(unsure, 3.0, 1.0, hears, measured)
    step = 1e-6
    along_x = (
        _silence(unsure, 3.0 + step, 1.0, hears, measured)[0] - _silence(unsure, 3.0 - step, 1.0, hears, measured)[0]
    ) / (4 * step)
    along_y = (
        _silence(unsure, 3.0, 1.0 + step, hears, measured)[0] - _silence(unsure, 3.0, 1.0 - step, hears, measured)[0]
    ) / (4 * step)
    assert (pull * sx, pull * sy) == pytest.approx((along_x, along_y), rel=1e-4)


def test_silence_counts_for_less_when_the_readings_disagree():
    # Every proxy reads a quiet device 1.6 times too far. The readings then fit two places outside the
    # floor about as well as each other, and nothing well: no time to let a silent proxy pick one of them.
    point = (4.0, 3.0)
    readings = [Reading(r.x, r.y, r.distance * 1.6) for r in _readings(point)]
    plain = solve_position(readings)
    fix = solve_position(readings, silent=[Silent(4.0, 8.0, reach=6.0)])
    assert SILENT_MISFIT_FINE < plain.misfit < SILENT_MISFIT_MOST
    assert fix.ambiguous
    assert math.hypot(fix.x - point[0], fix.y - point[1]) < fix.error
    # Readings that flatly contradict each other: silence is not consulted at all.
    clash = [Reading(0.0, 0.0, 0.5), Reading(8.0, 0.0, 0.5), Reading(8.0, 6.0, 0.5), Reading(0.0, 6.0, 0.5)]
    assert solve_position(clash).misfit > SILENT_MISFIT_MOST
    assert solve_position(clash, silent=[Silent(4.0, 8.0, reach=6.0)]) == solve_position(clash)


def test_tracker_takes_silent_proxies_into_account():
    tracker = PositionTracker()
    silent = [Silent(2.0, -3.0, reach=4.0)]
    for step in range(5):
        fix = tracker.update(_readings((2.0, 2.0), ROW), float(step * 2), silent)
    assert not fix.ambiguous
    assert fix.y > 1.0
    assert fix.silent == 1


def test_a_few_db_are_a_ratio_in_distance():
    # 6.5 dB at the usual indoor fade rate is the scatter a reading has when it says nothing itself.
    assert reading_sigma(6.5, 3.0) == pytest.approx(RATIO_SIGMA, abs=0.002)
    assert (
        reading_sigma(6.5, 2.0) > reading_sigma(6.5, 3.0) > reading_sigma(6.5, 4.0)
    )  # a low fade rate: more meters per dB
    assert reading_sigma(6.5, 0.0) == reading_sigma(6.5, 1.0)  # no fade rate at all is not believed
    # An old reading is out by however far the device has moved since, which matters most close to a proxy.
    fresh = reading_sigma(6.5, 3.0, age=0.0, meters=2.0)
    old_near = reading_sigma(6.5, 3.0, age=6.0, meters=2.0)
    old_far = reading_sigma(6.5, 3.0, age=6.0, meters=12.0)
    assert old_near == pytest.approx(math.hypot(fresh, DRIFT_SPEED * 6.0 / 2.0))
    assert old_near > old_far > fresh
    assert reading_sigma(6.5, 3.0, age=-1.0) == fresh


def test_a_surer_reading_counts_for_more():
    # Two proxies 10 m apart both say 3 m: they cannot both be right.
    even = solve_position([Reading(0.0, 0.0, 3.0), Reading(10.0, 0.0, 3.0)])
    assert even.x == pytest.approx(5.0, abs=0.1)
    left = solve_position([Reading(0.0, 0.0, 3.0, sigma=0.15), Reading(10.0, 0.0, 3.0, sigma=0.9)])
    right = solve_position([Reading(0.0, 0.0, 3.0, sigma=0.9), Reading(10.0, 0.0, 3.0, sigma=0.15)])
    assert left.x < 4.0  # the sure one is believed
    assert right.x > 6.0
    # A proxy on another floor is still trusted less than its own scatter says.
    upstairs = solve_position([Reading(0.0, 0.0, 3.0, sigma=0.3), Reading(10.0, 0.0, 3.0, 0.0, True, 0.3)])
    assert upstairs.x < 4.7
    # The less sure the readings, the wider the error.
    sure = solve_position([Reading(x, y, 4.0, sigma=0.2) for x, y in CORNERS])
    unsure = solve_position([Reading(x, y, 4.0, sigma=0.8) for x, y in CORNERS])
    assert unsure.error > sure.error


def _quiet(point, anchors=CORNERS, factor=1.3):
    """What the proxies measure of a device that is quieter than its settings say: everything too far."""
    return [Reading(r.x, r.y, r.distance * factor) for r in _readings(point, anchors=anchors)]


def test_a_fix_says_how_loud_the_device_seems():
    assert solve_position(_readings((4.0, 3.0))).loudness == pytest.approx(0.0, abs=0.02)
    quiet = solve_position(_quiet((4.0, 3.0)))
    assert 0.1 < quiet.loudness < math.log(1.3)  # quieter than its settings say, held back toward "as they say"
    loud = solve_position(_quiet((4.0, 3.0), factor=0.7))
    assert loud.loudness < -0.1
    # What is known already is taken out first, and fewer than three proxies leave it as it was.
    known = solve_position(_quiet((4.0, 3.0)), loudness=(math.log(1.3), 0.05))
    assert known.loudness == pytest.approx(math.log(1.3), abs=0.03)
    assert math.hypot(known.x - 4.0, known.y - 3.0) < 0.2
    two = _quiet((3.0, 2.0), anchors=[(0.0, 0.0), (6.0, 0.0)])
    assert solve_position(two).loudness == 0.0
    told = solve_position(two, prior=(3.0, 2.0, 3.0), loudness=(math.log(1.3), 0.1))
    untold = solve_position(two, prior=(3.0, 2.0, 3.0))
    assert told.loudness == pytest.approx(math.log(1.3), abs=1e-3)
    assert told.y == pytest.approx(2.0, abs=0.1)  # with the factor out, the two circles meet where it is
    assert untold.y > 2.5  # as measured they meet further out


def test_tracker_learns_a_devices_loudness_and_keeps_it_when_few_proxies_hear():
    truth = (5.0, 2.0)
    tracker = PositionTracker()
    first = tracker.update(_quiet(truth), 0.0).loudness
    for second in range(2, 60, 2):
        fix = tracker.update(_quiet(truth), float(second))
    # Part of the way, as one fix gets, and no further however often the same readings come round:
    # they are not new evidence, and taking them for it made a still device quieter with every fix.
    assert 0.5 * math.log(1.3) < first < math.log(1.3)
    assert first == pytest.approx(solve_position(_quiet(truth)).loudness, abs=1e-3)
    assert tracker.loudness == pytest.approx(first, abs=0.02)
    assert SCALE_SIGMA / 3 < tracker.loudness_sigma < SCALE_SIGMA
    assert math.hypot(fix.x - truth[0], fix.y - truth[1]) < 0.2
    assert tracker.elsewhere == (0.0, SCALE_SIGMA)  # nothing learned anywhere else yet
    # It is carried across the room. The readings there are new evidence, on top of what the first
    # place said: nearer the truth, and surer.
    truth = (2.0, 4.5)
    for second in range(60, 90, 2):
        fix = tracker.update(_quiet(truth), float(second))
    assert tracker.place is not None
    assert math.hypot(tracker.place[0] - 5.0, tracker.place[1] - 2.0) > NEW_PLACE_METERS
    assert tracker.elsewhere[0] == pytest.approx(first, abs=0.03)
    assert tracker.elsewhere[1] < SCALE_SIGMA
    assert first < tracker.loudness < math.log(1.3) + 0.02
    assert tracker.loudness_sigma < tracker.elsewhere[1]
    assert math.hypot(fix.x - truth[0], fix.y - truth[1]) < 0.2
    # Now only two proxies hear it. What was learned of its loudness is still taken out, and two
    # proxies cannot say more about it.
    learned = tracker.loudness * math.exp(-4.0 / LOUDNESS_SECONDS)  # four seconds on, it has faded a touch
    fix = tracker.update(_quiet(truth, anchors=CORNERS[:2]), 92.0)
    assert fix.loudness == pytest.approx(learned, abs=1e-3)
    assert tracker.loudness == pytest.approx(learned, abs=1e-3)
    assert math.hypot(fix.x - truth[0], fix.y - truth[1]) < 0.3

    # Unheard for a long while, what was learned fades: the phone may be out of the pocket by now.
    tracker.update(_readings(truth, anchors=CORNERS[:2]), 92.0 + 4 * LOUDNESS_SECONDS)
    assert abs(tracker.loudness) < 0.05
    assert tracker.loudness_sigma == pytest.approx(SCALE_SIGMA, rel=0.01)
    tracker.loudness = 0.3
    tracker.reset()
    assert (tracker.loudness, tracker.loudness_sigma) == (0.0, SCALE_SIGMA)
    assert (tracker.elsewhere, tracker.place) == ((0.0, SCALE_SIGMA), None)
