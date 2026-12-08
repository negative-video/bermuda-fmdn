"""Tests for laying the proxies out from the distances between them (pure maths)."""

from __future__ import annotations

import math
import random

import pytest

from custom_components.bermuda.map_layout import (
    MAX_SAMPLES,
    MIN_SAMPLES,
    PairDistances,
    apply_pins,
    lay_out,
    pair_key,
)

HOUSE = {"A": (0.0, 0.0), "B": (8.0, 0.0), "C": (8.0, 6.0), "D": (0.0, 6.0), "E": (4.0, 3.0)}


def _true_distance(places):
    return lambda a, b: math.dist(places[a], places[b])


def _same_shape(plan, places, tolerance):
    """Every pair of proxies is as far apart on the plan as in the house."""
    names = sorted(plan)
    return all(
        abs(math.dist(plan[a], plan[b]) - math.dist(places[a], places[b])) <= tolerance
        for i, a in enumerate(names)
        for b in names[i + 1 :]
    )


def test_pair_distances_need_enough_samples_and_use_the_median():
    pairs = PairDistances()
    assert pair_key("B", "A") == pair_key("A", "B") == "A|B"
    for _ in range(MIN_SAMPLES - 1):
        pairs.add("A", "B", 4.0)
    assert pairs.distance("A", "B") is None
    pairs.add("B", "A", 4.0)
    pairs.add("A", "B", 40.0)  # one wild reading does not move the median
    assert pairs.distance("B", "A") == 4.0
    assert pairs.count("A", "B") == MIN_SAMPLES + 1
    pairs.add("A", "A", 1.0)
    pairs.add("A", "B", -1.0)
    pairs.add("A", "B", math.inf)
    assert pairs.count("A", "B") == MIN_SAMPLES + 1
    for _ in range(MAX_SAMPLES + 50):
        pairs.add("A", "C", 2.0)
    assert pairs.count("A", "C") == MAX_SAMPLES


def test_pair_distances_save_load_and_forget():
    pairs = PairDistances()
    for _ in range(MIN_SAMPLES):
        pairs.add("A", "B", 3.0)
        pairs.add("B", "C", 5.0)
    again = PairDistances()
    again.load(pairs.to_dict())
    assert again.distance("A", "B") == 3.0
    again.load({"pairs": {"A|B": ["x"], "nokey": [1.0], "A|C": [], "B|C": [5, 5.5]}})
    assert again.samples == {"B|C": [5.0, 5.5]}
    again.load(None)
    assert again.samples == {}
    pairs.forget("A")
    assert pairs.distance("A", "B") is None
    assert pairs.distance("B", "C") == 5.0
    pairs.forget()
    assert pairs.samples == {}


def test_layout_recovers_the_shape_of_the_house():
    plan = lay_out(list(HOUSE), _true_distance(HOUSE))
    assert set(plan) == set(HOUSE)
    assert _same_shape(plan, HOUSE, 0.05)
    # The standard frame: first proxy at the origin, second along +x, third on the +y side.
    assert plan["A"] == (0.0, 0.0)
    assert plan["B"][1] == pytest.approx(0.0, abs=0.01)
    assert plan["B"][0] > 0
    assert plan["C"][1] > 0


def test_layout_is_the_same_each_time_and_survives_noisy_distances():
    rng = random.Random(5)
    noise = {}

    def noisy(a, b):
        key = pair_key(a, b)
        if key not in noise:
            noise[key] = math.dist(HOUSE[a], HOUSE[b]) * math.exp(rng.gauss(0, 0.12))
        return noise[key]

    plan = lay_out(list(HOUSE), noisy)
    assert plan == lay_out(list(reversed(list(HOUSE))), noisy)
    assert _same_shape(plan, HOUSE, 2.0)


def test_layout_bridges_pairs_that_were_never_measured():
    def partial(a, b):
        if pair_key(a, b) == "A|C":  # the two far corners never heard the same device
            return None
        return math.dist(HOUSE[a], HOUSE[b])

    plan = lay_out(list(HOUSE), partial)
    assert _same_shape(plan, HOUSE, 0.3)


def test_layout_small_and_awkward_cases():
    assert lay_out([], _true_distance(HOUSE)) == {}
    assert lay_out(["A"], _true_distance(HOUSE)) == {"A": (0.0, 0.0)}
    assert lay_out(["A", "B"], _true_distance(HOUSE)) == {"A": (0.0, 0.0), "B": (8.0, 0.0)}
    # Nothing measured at all: only one proxy can be placed.
    assert lay_out(["A", "B"], lambda a, b: None) == {"A": (0.0, 0.0)}
    # A proxy with no distance to the others is left out until it has one.
    lonely = lay_out(["A", "B", "Z"], lambda a, b: None if "Z" in (a, b) else 8.0)
    assert set(lonely) == {"A", "B"}
    # Three proxies in a line stay in a line.
    line = {"A": (0.0, 0.0), "B": (3.0, 0.0), "C": (7.0, 0.0)}
    plan = lay_out(list(line), _true_distance(line))
    assert all(abs(y) < 0.05 for _x, y in plan.values())
    assert plan["C"][0] == pytest.approx(7.0, abs=0.05)
    # Distances that cannot all be true (longer than going round) still give a plan.
    plan = lay_out(["A", "B", "C"], lambda a, b: 20.0 if pair_key(a, b) == "A|C" else 3.0)
    assert set(plan) == {"A", "B", "C"}
    # Two proxies measured as being in the same place are still drawn apart.
    assert lay_out(["A", "B"], lambda a, b: 0.01)["B"][0] >= 0.5


def test_pins_move_turn_scale_and_unmirror_the_plan():
    plan = lay_out(list(HOUSE), _true_distance(HOUSE))
    # One pin: the plan is moved so that proxy sits on its pin.
    moved = apply_pins(plan, {"A": (10.0, 20.0)})
    assert moved["A"] == (10.0, 20.0)
    assert _same_shape(moved, HOUSE, 0.05)
    # Two pins: moved, turned and scaled. Here the house is drawn at half size, turned a quarter turn.
    turned = apply_pins(plan, {"A": (0.0, 0.0), "B": (0.0, 4.0)})
    assert turned["B"] == (0.0, 4.0)
    assert math.dist(turned["A"], turned["D"]) == pytest.approx(3.0, abs=0.05)
    assert apply_pins(plan, {"A": (0.0, 0.0), "B": (0.0, 4.0)}, mirror=True)["D"][0] == pytest.approx(
        -turned["D"][0], abs=0.05
    )
    # Three pins: enough to tell the plan was mirrored, and put it right.
    mirrored_house = {name: (x, -y) for name, (x, y) in HOUSE.items()}
    pinned = apply_pins(plan, {name: mirrored_house[name] for name in ("A", "B", "C")})
    for name, place in mirrored_house.items():
        assert math.dist(pinned[name], place) < 0.1
    # A pinned proxy the plan could not place is simply put on its pin; no pins changes nothing.
    assert apply_pins({"A": (0.0, 0.0)}, {"Z": (5.0, 5.0)}) == {"A": (0.0, 0.0), "Z": (5.0, 5.0)}
    assert apply_pins(plan, {}) == plan
    # Pins that are all on one spot cannot turn or scale anything.
    assert apply_pins({"A": (0.0, 0.0), "B": (0.0, 0.0)}, {"A": (1.0, 1.0), "B": (1.0, 1.0)})["A"] == (1.0, 1.0)


def test_a_plan_never_says_minus_zero():
    # Three proxies that measure as a straight line, the middle one first by address: turning the
    # plan onto the x axis used to leave "-0.0" behind, which showed up as "-0" on the Map screen.
    metres = {frozenset(("a", "b")): 5.3, frozenset(("a", "c")): 5.7, frozenset(("b", "c")): 15.3}
    plan = lay_out(["a", "b", "c"], lambda p, q: metres[frozenset((p, q))])
    pinned = apply_pins(plan, {"a": (0.0, 0.0), "b": (0.0, -5.0)})
    for x, y in [*plan.values(), *pinned.values()]:
        assert "-0.0" not in (repr(x), repr(y))
