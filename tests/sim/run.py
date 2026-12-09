"""
Score the map maths on simulated houses.

    .venv/bin/python -m tests.sim.run              # every arm, the full run (a few minutes)
    .venv/bin/python -m tests.sim.run --quick      # a short run, to see that it works
    .venv/bin/python -m tests.sim.run --arm baseline

For each arm (a set of the map maths switched on) and each kind of home (3 proxies, 6 proxies)
it places devices that lie still and devices that are walked about, and reports

* **median** and **90th-percentile** distance between where a device is and where it is put;
* **inside**: how often the device really is within the error radius the fix reports;
* **room**: how often the fix is in the room the device is in.

Devices are a phone whose strength was calibrated, phones that were not (louder or quieter, one
going into a pocket halfway), and tags that advertise every 2 s and are quiet. Fixes are scored
from 25 s after a device appears.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import statistics
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field

from .pipeline import (
    ARMS,
    ORACLE,
    PHONE,
    Arm,
    Bermuda,
    Sender,
    Settings,
    calibrate,
    known_places,
    play,
    simulated_time,
)
from .world import TYPICAL_POWER, House, make_house, random_place, walk

WARM_UP = 25.0


@dataclass
class Score:
    """How one arm did in one kind of home, for devices that were still or walking."""

    errors: list[float] = field(default_factory=list)
    inside: list[bool] = field(default_factory=list)
    room: list[bool] = field(default_factory=list)
    two_places: list[bool] = field(default_factory=list)
    who: list[str] = field(default_factory=list)  # which device each fix was of
    unplaced: int = 0

    def add(self, other: Score) -> None:
        self.errors += other.errors
        self.inside += other.inside
        self.room += other.room
        self.two_places += other.two_places
        self.who += other.who
        self.unplaced += other.unplaced

    def summary(self) -> dict[str, float]:
        if not self.errors:
            return {"median": math.nan, "p90": math.nan, "inside": math.nan, "room": math.nan, "fixes": 0}
        ordered = sorted(self.errors)
        return {
            "median": round(statistics.median(ordered), 2),
            "p90": round(ordered[int(0.9 * (len(ordered) - 1))], 2),
            "inside": round(100 * sum(self.inside) / len(self.inside), 1),
            "room": round(100 * sum(self.room) / len(self.room), 1),
            "two_places": round(100 * sum(self.two_places) / len(self.two_places), 1),
            "fixes": len(ordered),
        }


def _senders(house: House, rng: random.Random, *, walking: bool, seconds: float) -> list[Sender]:
    """One batch of devices: the calibrated phone, other phones, and tags."""
    kinds = [
        (PHONE, None, 0.5),
        ("c0:00:00:00:00:02", TYPICAL_POWER + rng.gauss(0, 4), 0.5),
        ("d0:00:00:00:00:01", TYPICAL_POWER - 6 + rng.gauss(0, 2), 2.0),
        ("d0:00:00:00:00:02", TYPICAL_POWER - 6 + rng.gauss(0, 2), 2.0),
    ]
    senders = []
    for address, power, interval in kinds:
        if walking:
            level = rng.randrange(len(house.storeys))
            path = walk(house, rng, level, seconds)

            def where(t: float, path=path, level=level) -> tuple[float, float, int]:
                return (*path[min(int(t / 0.25), len(path) - 1)], level)

        else:
            place = random_place(house, rng)

            def where(_t: float, place=place) -> tuple[float, float, int]:
                return place

        # The uncalibrated phone goes into a pocket for the middle third of a walk.
        pocket = walking and address.endswith(":02") and address.startswith("c0")
        senders.append(
            Sender(
                address,
                power if power is not None else house_phone_power(house),
                interval,
                where,
                still=not walking,
                muffled=(lambda t, s=seconds: 6.0 if s / 3 < t < 2 * s / 3 else 0.0) if pocket else (lambda _t: 0.0),
                phase=rng.uniform(0, interval),
            )
        )
    return senders


_PHONE_POWER: dict[tuple[int, int], float] = {}


def house_phone_power(house: House) -> float:
    """The calibrated phone's real strength in this house (settled when its spots were made)."""
    return _PHONE_POWER[(house.seed, len(house.proxies))]


def score_batch(
    house: House, settings: Settings, arm: Arm, rng: random.Random, *, walking: bool, seconds: float
) -> Score:
    score = Score()
    with simulated_time() as clock:
        bermuda = Bermuda(house, settings, arm, clock)
        senders = _senders(house, rng, walking=walking, seconds=seconds)
        for sender in senders:
            bermuda.device(sender.address)

        def each_cycle(elapsed: float) -> None:
            for sender in senders:
                x, y, level = sender.where(elapsed)
                due = clock.now - bermuda.located.get(sender.address, -math.inf) >= 2.0
                fix = bermuda.locate(sender.address, level)
                if not due or elapsed < WARM_UP:
                    continue
                if fix is None:
                    score.unplaced += 1
                    continue
                error = math.hypot(fix.x - x, fix.y - y)
                score.errors.append(error)
                score.inside.append(error <= fix.error)
                storey = house.storey(level)
                score.room.append(storey.room_of(fix.x, fix.y) == storey.room_of(x, y))
                score.two_places.append(fix.ambiguous)
                score.who.append(sender.address)

        play(house, bermuda, senders, seconds, rng, each_cycle)
    return score


def score_house(proxies: int, seed: int, arm: Arm, *, quick: bool) -> dict[str, Score]:
    """One house: calibrate it from known places, then score still and walking devices."""
    house = make_house(proxies, seed)
    rng = random.Random(f"known-{seed}-{proxies}")
    known = known_places(house, rng, fixed=4, spots=8)
    _PHONE_POWER[(house.seed, len(house.proxies))] = next(k.power for k in known if k.address == PHONE)
    settings = calibrate(house, known, arm, random.Random(f"calibrate-{seed}-{proxies}"))
    scores = {"still": Score(), "walking": Score()}
    rng = random.Random(f"devices-{seed}-{proxies}")
    for _ in range(3 if quick else 12):
        scores["still"].add(score_batch(house, settings, arm, rng, walking=False, seconds=90.0))
    for _ in range(1 if quick else 4):
        scores["walking"].add(score_batch(house, settings, arm, rng, walking=True, seconds=120 if quick else 240.0))
    return scores


def _job(job: tuple[int, int, Arm, bool]) -> dict[str, Score]:
    proxies, seed, arm, quick = job
    return score_house(proxies, seed, arm, quick=quick)


def score_arm(arm: Arm, seeds: int, *, quick: bool = False, workers: int = 1) -> dict[str, dict[str, float]]:
    """An arm's scores over several houses of each kind: {"3 still": {...}, "3 walking": ..., "6 still": ...}."""
    jobs = [(proxies, seed, arm, quick) for proxies in (3, 6) for seed in range(seeds)]
    if workers > 1:
        with ProcessPoolExecutor(workers) as pool:
            done = list(pool.map(_job, jobs))
    else:
        done = [_job(job) for job in jobs]
    results = {}
    for proxies in (3, 6):
        for motion in ("still", "walking"):
            total = Score()
            for job, scores in zip(jobs, done, strict=True):
                if job[0] == proxies:
                    total.add(scores[motion])
            results[f"{proxies} {motion}"] = total.summary()
    return results


def table(results: dict[str, dict[str, dict[str, float]]]) -> str:
    """The scores as a Markdown table: one row per arm, one group of columns per kind of home."""
    columns = list(next(iter(results.values())))
    lines = [
        "| arm | " + " | ".join(f"{c}: median / p90 m, inside %, room %" for c in columns) + " |",
        "|---|" + "---|" * len(columns),
    ]
    for arm, by_column in results.items():
        cells = [
            f"{s['median']:.2f} / {s['p90']:.2f}, {s['inside']:.0f}, {s['room']:.0f}"
            for s in (by_column[c] for c in columns)
        ]
        lines.append(f"| {arm} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--quick", action="store_true", help="a short run")
    parser.add_argument("--seeds", type=int, default=4, help="houses of each kind (default 4)")
    parser.add_argument("--arm", action="append", help="only this arm (may be given more than once)")
    parser.add_argument("--json", help="also write the scores to this file")
    parser.add_argument("--workers", type=int, default=os.cpu_count() or 1, help="processes to run houses in")
    args = parser.parse_args()
    results = {}
    for arm in [*ARMS, ORACLE]:
        if (args.arm and arm.name not in args.arm) or (arm is ORACLE and not args.arm):
            continue
        started = time.perf_counter()
        results[arm.name] = score_arm(arm, 1 if args.quick else args.seeds, quick=args.quick, workers=args.workers)
        print(f"{arm.name}: {time.perf_counter() - started:.0f} s", flush=True)  # noqa: T201
    print(table(results))  # noqa: T201
    if args.json:
        with open(args.json, "w", encoding="utf-8") as file:  # noqa: PTH123
            json.dump(results, file, indent=2)


if __name__ == "__main__":
    main()
