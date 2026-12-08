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


# --- 0.2.5: chained proxy-less rooms, usual loudness, gated rooms -------------------------------

HOUSE = doors_by_room(
    [
        "bathroom|hallway",
        "bedroom|hallway",
        "hallway|living_room",
        "dining_room|living_room",
        "dining_room|kitchen",
        "back_garden|dining_room",
        "front_garden|hallway",
    ]
)
ALL_ROOMS = CANDIDATES | {"hallway", "back_garden", "front_garden"}


def test_a_proxy_less_room_behind_another_borrows_through_both():
    """Front Garden's only door is the Hallway, which has no proxy either: it used to sit at the floor."""
    live = {"bed": -80.0, "lr": -82.0, "bath": -81.0, "din": -95.0, "kit": -97.0}
    ev = room_evidence(live, AREAS, {}, ALL_ROOMS, doors=HOUSE)
    assert ev["hallway"] == -1.0 - 2.0  # one room crossed, untrained
    assert ev["front_garden"] == -2.0 - 2.0  # two rooms crossed, untrained
    # A loop of proxy-less rooms cannot recurse forever, and with nothing heard it stays at the floor.
    loop = doors_by_room(["x|y", "y|z", "z|x"])
    assert room_evidence(live, AREAS, {}, {"x", "y", "z"}, doors=loop) == dict.fromkeys(["x", "y", "z"], -8.0)


def test_usual_loudness_counts_against_a_room_only_when_well_below_it():
    live = {"din": -95.0, "kit": -98.0}
    plain = room_evidence(live, AREAS, {}, CANDIDATES)
    near = room_evidence(live, AREAS, {}, CANDIDATES, usual={"dining_room": -91.0})  # within the slack
    far = room_evidence(live, AREAS, {}, CANDIDATES, usual={"dining_room": -84.0})  # 11 dB down: 5 past slack
    assert near["dining_room"] == plain["dining_room"]
    assert far["dining_room"] == plain["dining_room"] - (5 / 4) ** 2
    huge = room_evidence({"din": -100.0}, AREAS, {}, CANDIDATES, usual={"dining_room": -70.0})
    plain_huge = room_evidence({"din": -100.0}, AREAS, {}, CANDIDATES)
    assert huge["dining_room"] == plain_huge["dining_room"] - 4.0  # capped


def test_learn_level_only_while_sure_and_not_too_often():
    f = RoomFilter()
    f.learn_level({"din": -84.0}, 0.0)
    assert not f.levels  # nothing shown yet
    f.shown, f.belief = "dining_room", {"dining_room": 0.95, "kitchen": 0.05}
    for t in range(0, 200):
        f.learn_level({"din": -84.0 - (t % 3), "kit": -90.0}, float(t))
    assert len(f.levels["dining_room"]) == 40  # one sample per 5 s
    assert f.usual_levels() == {"dining_room": -85.0}
    f.belief = {"dining_room": 0.6, "kitchen": 0.4}
    f.learn_level({"din": -60.0}, 1000.0)
    assert len(f.levels["dining_room"]) == 40  # not confident: ignored
    for t in range(1000, 2000, 5):
        f.belief = {"dining_room": 0.95}
        f.learn_level({"din": -84.0}, float(t))
    assert len(f.levels["dining_room"]) == 240  # no wall clock given: nothing rolled into hours yet
    g = RoomFilter()
    g.levels = {"kitchen": [-80.0] * 5}
    assert g.usual_levels() == {}  # too few samples to trust


def _dog(f, base, pattern, n, rng, closed=frozenset(), t0=0.0):
    shown = []
    for i in range(n):
        live = {s: v + rng.uniform(-3, 3) for s, v in base.items()}
        ev = room_evidence(live, AREAS, pattern, ALL_ROOMS, doors=HOUSE, usual=f.usual_levels())
        shown.append(f.update(ev, HOUSE, now=t0 + i, closed=closed))
        f.learn_level(live, t0 + i)
    return shown


def test_dog_through_the_flap_into_the_back_garden():
    """
    In the dining room the tag reads about -84; in the back garden only about -96, with the same
    *shape* (dining loudest, kitchen next), so the offset-free pattern fits the dining room nearly
    as well as the trained garden spot. The usual loudness is what tells them apart.
    """
    rng = random.Random(7)
    dining = {"din": -84.0, "kit": -89.0, "lr": -92.0}
    garden = {"din": -96.0, "kit": -99.0}
    indoors = {"dining_room": 0.5, "back_garden": 2.5, "kitchen": 3.0, "living_room": 3.5}
    outside = {"dining_room": 1.2, "back_garden": 0.8, "kitchen": 3.0, "living_room": 4.0}
    f = RoomFilter()
    assert set(_dog(f, dining, indoors, 300, rng)[30:]) == {"dining_room"}
    assert "dining_room" in f.usual_levels()
    shown = _dog(f, garden, outside, 120, rng, t0=300.0)
    assert shown[-1] == "back_garden"
    # Without the usual loudness the same readings stay "a quiet dining room".
    g = RoomFilter()
    _dog(g, dining, indoors, 300, rng)
    g.levels.clear()
    g.learn_level = lambda *_a: None  # type: ignore[method-assign]
    assert _dog(g, garden, outside, 120, rng, t0=300.0)[-1] == "dining_room"


def test_dog_lying_in_the_hallway_is_not_a_quiet_living_room():
    rng = random.Random(8)
    sofa = {"lr": -80.0, "bath": -88.0, "bed": -90.0, "din": -92.0}
    hall = {"lr": -90.0, "bath": -89.0, "bed": -91.0, "din": -97.0}
    on_sofa = {"living_room": 0.5, "hallway": 3.0, "bathroom": 3.5, "bedroom": 3.5}
    in_hall = {"living_room": 1.5, "hallway": 0.6, "bathroom": 2.5, "bedroom": 2.0}
    f = RoomFilter()
    _dog(f, sofa, on_sofa, 300, rng)
    assert _dog(f, hall, in_hall, 120, rng, t0=300.0)[-1] == "hallway"


def test_a_gated_room_is_not_entered_while_its_door_stays_shut():
    """Lying by the front door: the readings fit the front garden too, but the door has not opened."""
    rng = random.Random(9)
    hall = {"lr": -90.0, "bath": -89.0, "bed": -91.0, "din": -97.0}
    pattern = {"front_garden": 0.4, "hallway": 0.8, "living_room": 3.0}
    f = RoomFilter()
    f.belief = dict.fromkeys(ALL_ROOMS, 0.0) | {"hallway": 1.0}
    f.shown, f.last_update = "hallway", -1.0
    shown = _dog(f, hall, pattern, 300, rng, closed=frozenset({"front_garden"}))
    assert "front_garden" not in shown
    assert f.belief["front_garden"] == 0.0
    # The door opens and the dog goes out: quieter everywhere, and now it can be shown outside.
    outside = {s: v - 9.0 for s, v in hall.items()}
    out_pattern = {"front_garden": 0.4, "hallway": 2.0, "living_room": 3.5, "bathroom": 3.0, "bedroom": 3.0}
    assert _dog(f, outside, out_pattern, 120, rng, t0=300.0)[-1] == "front_garden"
    # Same readings with the door shut the whole time: stays in the hallway.
    g = RoomFilter()
    g.belief = dict.fromkeys(ALL_ROOMS, 0.0) | {"hallway": 1.0}
    g.shown, g.last_update = "hallway", -1.0
    assert "front_garden" not in _dog(g, outside, out_pattern, 120, rng, closed=frozenset({"front_garden"}))


def test_closed_room_keeps_its_share_where_it_was():
    belief = dict.fromkeys(["hallway", "front_garden", "living_room"], 0.0) | {"hallway": 1.0}
    doors = doors_by_room(["front_garden|hallway", "hallway|living_room"])
    after = _predict(belief, doors, frozenset({"front_garden"}))
    assert after["front_garden"] == 0.0
    assert abs(sum(after.values()) - 1) < 1e-12
    inside = _predict({"front_garden": 1.0, "hallway": 0.0, "living_room": 0.0}, doors, frozenset({"front_garden"}))
    assert inside["hallway"] > 0  # leaving a gated room is always allowed


def test_a_phone_beside_a_proxy_is_never_the_hallway():
    """S23 on the sofa 30 cm from the living-room proxy, living room untrained, hallway trained."""
    live = {"lr": -62.0, "bath": -88.0, "bed": -88.0, "din": -93.0}
    ev = room_evidence(live, AREAS, {"hallway": 0.51}, ALL_ROOMS, doors=HOUSE)
    assert ev["living_room"] > ev["hallway"]
    assert ev["hallway"] <= -6.0
    # A tag lying in the hallway leads by only a few dB: no penalty.
    tag = {"lr": -78.0, "bath": -85.0, "bed": -94.0, "din": -98.0}
    ev = room_evidence(tag, AREAS, {"hallway": 0.5}, ALL_ROOMS, doors=HOUSE)
    assert ev["hallway"] == -1.0 - 0.5


def test_usual_loudness_rolls_into_hours_and_forgets_after_a_week():
    from custom_components.bermuda.room_filter import LEVEL_DAYS, LEVEL_HOUR

    f = RoomFilter()
    f.shown, f.belief = "dining_room", {"dining_room": 0.95}
    wall = 1_000_000.0
    # Ten hours confidently in the dining room at about -84, one bad hour at -60.
    for hour in range(11):
        level = -60.0 if hour == 5 else -84.0
        for i in range(0, int(LEVEL_HOUR), 60):
            f.learn_level({"din": level}, wall + hour * LEVEL_HOUR + i, wall + hour * LEVEL_HOUR + i)
    changed = f.learn_level({}, 0.0, wall + 11 * LEVEL_HOUR + 1)
    assert changed
    assert len(f.hours["dining_room"]) == 11
    assert f.usual_levels() == {"dining_room": -84.0}  # the bad hour is outvoted
    # A week later with nothing new: all of it is dropped.
    assert f.learn_level({}, 0.0, wall + (LEVEL_DAYS + 1) * 86400)
    assert f.usual_levels() == {}
    # An hour with too few readings is not kept.
    g = RoomFilter()
    g.shown, g.belief = "kitchen", {"kitchen": 0.95}
    g.learn_level({"kit": -80.0}, 0.0, wall)
    assert not g.learn_level({}, 0.0, wall + LEVEL_HOUR + 1)
    assert "kitchen" not in g.hours
    g.hours["kitchen"] = [[wall, -80.0, 30.0]]
    g.forget_levels("kitchen")
    assert g.usual_levels() == {}
    g.hours["kitchen"] = [[wall, -80.0, 30.0]]
    g.forget_levels()
    assert not g.hours


def test_a_proxy_calibrated_from_known_places_is_heard_as_it_should_be():
    # The kitchen proxy is shut in a cupboard and hears everything about 20 dB too quietly.
    by_the_cooker = {"lr": -70.0, "kit": -84.0}
    raw = room_evidence(by_the_cooker, AREAS, {}, CANDIDATES)
    assert raw["living_room"] > raw["kitchen"]  # in raw dBm the kitchen can never win
    hearing = {"lr": -4.0, "kit": 17.0}
    told = room_evidence(by_the_cooker, AREAS, {}, CANDIDATES, hearing=hearing)
    assert told["kitchen"] == -2.0  # the loudest room, only untrained
    assert told["living_room"] < told["kitchen"]
    f = RoomFilter()
    for _ in range(20):
        shown = f.update(told)
    assert shown == "kitchen"
    # A proxy without a correction is taken as it is, and one in no room is still ignored.
    assert room_evidence({"lr": -70.0, "zz": -40.0}, AREAS, {}, CANDIDATES, hearing={"zz": 30.0})["living_room"] == -2.0


def test_usual_loudness_is_still_judged_in_raw_dbm():
    # The device is usually at -60 in the kitchen and is at -62 now: nothing unusual, whatever the corrections.
    live = {"kit": -62.0}
    plain = room_evidence(live, AREAS, {}, CANDIDATES, usual={"kitchen": -60.0})
    told = room_evidence(live, AREAS, {}, CANDIDATES, usual={"kitchen": -60.0}, hearing={"kit": 17.0})
    assert told["kitchen"] == plain["kitchen"] == -2.0
