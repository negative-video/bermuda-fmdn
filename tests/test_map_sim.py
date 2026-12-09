"""The offline map simulator still runs: a tiny house-worth of it, on Bermuda's real pipeline."""

from __future__ import annotations

import random

from tests.sim.pipeline import ARMS, BASELINE, Settings
from tests.sim.run import _PHONE_POWER, score_batch, table
from tests.sim.world import TYPICAL_POWER, make_house, wall_loss


def test_walls_cost_signal_and_doorways_do_not():
    down = make_house(3, 0).storey(0)
    assert wall_loss(down, 1.0, 1.0, 4.0, 4.0) == (0.0, 0)  # inside the living room
    assert wall_loss(down, 4.0, 4.5, 7.0, 4.5) == (0.0, 0)  # through the doorway into the hall
    loss, walls = wall_loss(down, 4.0, 2.0, 7.0, 2.0)  # through the brick wall into the kitchen
    assert walls == 1
    assert loss > 5.0


def test_every_arm_places_devices_in_a_simulated_house():
    house = make_house(3, 0)
    _PHONE_POWER[(house.seed, len(house.proxies))] = TYPICAL_POWER
    for arm in ARMS:
        score = score_batch(house, Settings(), arm, random.Random(1), walking=False, seconds=40.0)
        summary = score.summary()
        assert summary["fixes"] > 10
        assert 0.0 < summary["median"] < 15.0
    assert BASELINE in ARMS
    assert "baseline" in table({"baseline": {"3 still": summary}})
