"""Room filter: evidence from every proxy, built up over time."""

from __future__ import annotations

import random

from custom_components.bermuda.room_filter import RoomFilter, room_evidence

AREAS = {"lr": "living_room", "bed": "bedroom", "bath": "bathroom", "kit": "kitchen", "din": "dining_room"}
CANDIDATES = set(AREAS.values())


def _run(f, base, n, rng, spread=8.0, pattern=None):
    shown = []
    for _ in range(n):
        live = {s: v + rng.uniform(-spread, spread) for s, v in base.items()}
        shown.append(f.update(room_evidence(live, AREAS, pattern or {}, CANDIDATES)))
    return shown


def test_weak_noisy_tag_on_the_sofa_never_jumps():
    rng = random.Random(1)
    f = RoomFilter()
    sofa = {"lr": -80.0, "bed": -90.0, "bath": -91.0, "din": -92.0, "kit": -96.0}
    shown = _run(f, sofa, 600, rng)
    assert set(shown[10:]) == {"living_room"}


def test_walking_into_another_room_shows_within_seconds():
    rng = random.Random(2)
    f = RoomFilter()
    _run(f, {"lr": -78.0, "bed": -92.0, "bath": -92.0}, 60, rng)
    shown = _run(f, {"lr": -92.0, "bed": -75.0, "bath": -93.0}, 15, rng)
    assert shown[-1] == "bedroom"
    assert shown.index("bedroom") <= 6


def test_trained_pattern_beats_an_untrained_room_that_is_about_as_loud():
    f = RoomFilter()
    live = {"lr": -88.0, "bed": -87.0}
    for _ in range(30):
        shown = f.update(room_evidence(live, AREAS, {"living_room": 0.3, "bathroom": 3.0}, CANDIDATES))
    assert shown == "living_room"


def test_unheard_rooms_and_empty_evidence():
    f = RoomFilter()
    assert f.update({}) is None
    ev = room_evidence({"lr": -80.0, "zz": -60.0}, AREAS, {}, CANDIDATES)
    assert ev["kitchen"] < ev["living_room"]  # an unheard room scores the floor; unknown proxy ignored
    for _ in range(10):
        f.update(ev)
    assert f.shown == "living_room"
    f.reset()
    assert f.shown is None
    assert not f.belief
    assert room_evidence({}, AREAS, {}, {"bedroom"}) == {"bedroom": -8.0}


def test_a_proxy_missing_a_few_adverts_still_counts():
    f = RoomFilter()
    sofa = {"lr": -78.0, "bed": -90.0, "din": -91.0, "bath": -95.0}
    for t in range(30):
        f.update(room_evidence(f.remember(sofa, float(t)), AREAS, {}, CANDIDATES))
    # The living-room proxy hears nothing for 8 s, the far ones keep reading weakly.
    for t in range(30, 38):
        shown = f.update(room_evidence(f.remember({"bed": -97.0, "din": -90.0}, float(t)), AREAS, {}, CANDIDATES))
        assert shown == "living_room"
    # Gone for longer than the memory: the reading is dropped.
    assert "lr" not in f.remember({}, 30 + 25.0)


# --- doors and rooms without a proxy ------------------------------------------------------------

from custom_components.bermuda.room_filter import _predict, doors_by_room  # noqa: E402

DOORS = doors_by_room(
    ["bathroom|hallway", "bedroom|hallway", "hallway|living_room", "dining_room|living_room", "dining_room|kitchen"]
)


def test_doors_by_room_is_symmetric_and_skips_junk():
    doors = doors_by_room(["a|b", "b|c", "bad", "a|a", "|x"])
    assert doors == {"a": {"b"}, "b": {"a", "c"}, "c": {"b"}}


def test_without_doors_a_move_can_land_anywhere_as_before():
    belief = {"a": 0.7, "b": 0.2, "c": 0.1}
    old = {k: 0.95 * v + 0.05 / 3 for k, v in belief.items()}
    new = _predict(belief, None)
    assert all(abs(new[k] - old[k]) < 1e-12 for k in belief)
    assert abs(sum(new.values()) - 1) < 1e-12


def test_moves_go_through_doors_not_walls():
    belief = dict.fromkeys(["bedroom", "hallway", "living_room", "kitchen", "dining_room", "bathroom"], 0.0)
    belief["bedroom"] = 1.0
    after = _predict(belief, DOORS)
    assert after["hallway"] > 10 * after["kitchen"]
    assert after["hallway"] > 10 * after["living_room"]
    assert abs(sum(after.values()) - 1) < 1e-12


def test_an_unheard_gap_spreads_the_belief_through_the_doors():
    rooms = ["bedroom", "hallway", "living_room", "kitchen", "dining_room", "bathroom"]
    f = RoomFilter()
    f.belief = dict.fromkeys(rooms, 0.0) | {"bedroom": 1.0}
    f.shown = "bedroom"
    f.last_update = 100.0
    flat = dict.fromkeys(rooms, 0.0)  # no information this cycle
    f.update(flat, DOORS, now=100.0 + 60)  # heard again after a minute
    assert f.belief["bedroom"] < 0.5
    assert f.belief["hallway"] > f.belief["kitchen"]
    assert f.last_update == 160.0


def test_proxy_less_room_follows_its_loudest_door_neighbour():
    live = {"bed": -80.0, "lr": -82.0, "bath": -81.0, "din": -95.0, "kit": -97.0}
    cands = CANDIDATES | {"hallway"}
    ev = room_evidence(live, AREAS, {"hallway": 0.5}, cands, doors=DOORS)
    assert ev["hallway"] == -1.0 - 0.5  # level with the bedroom, one step behind, plus its fit
    # Without doors it has no way to be heard at all.
    assert room_evidence(live, AREAS, {"hallway": 0.5}, cands)["hallway"] == -6.0 - 0.5


def test_trained_hallway_is_shown_when_standing_in_it():
    rng = random.Random(5)
    f = RoomFilter()
    hall = {"bed": -80.0, "lr": -82.0, "bath": -81.0, "din": -95.0, "kit": -97.0}
    pattern = {"hallway": 0.5, "bedroom": 3.0, "living_room": 3.5}
    shown = []
    for i in range(60):
        live = {s: v + rng.uniform(-4, 4) for s, v in hall.items()}
        ev = room_evidence(live, AREAS, pattern, CANDIDATES | {"hallway"}, doors=DOORS)
        shown.append(f.update(ev, DOORS, now=float(i)))
    assert set(shown[20:]) == {"hallway"}


def test_weak_everywhere_does_not_make_it_the_hallway():
    """Out in the garden: faint at every proxy, loudest at the dining room, pattern fits nothing."""
    rng = random.Random(6)
    f = RoomFilter()
    garden = {"din": -90.0, "kit": -93.0, "lr": -97.0, "bed": -99.0, "bath": -99.0}
    pattern = {"hallway": 4.0, "living_room": 4.0, "dining_room": 1.5}
    shown = []
    for i in range(120):
        live = {s: v + rng.uniform(-4, 4) for s, v in garden.items()}
        ev = room_evidence(live, AREAS, pattern, CANDIDATES | {"hallway"}, doors=DOORS)
        shown.append(f.update(ev, DOORS, now=float(i)))
    assert "hallway" not in shown
