"""Independent integer oracle. Only inputs cross into the evaluation container."""

import copy
import hashlib
import json
import random
import time
from functools import lru_cache

from .sandbox import ROOT, Tree, read_tree, run


def state(r: random.Random, towns=5, merchants=8, legacy=False):
    result: dict = dict(
        day=r.randrange(120),
        seed=r.getrandbits(32),
        produced=0,
        eaten=0,
        waste=0,
        trades=0,
        towns=[
            dict(
                population=r.randrange(1, 101),
                farms=r.randrange(13),
                grain=r.choice([0, 6, 25, 4999, r.randrange(200)]),
                cash=r.randrange(500),
                price=0,
            )
            for _ in range(towns)
        ],
        merchants=[dict(at=r.randrange(towns), cash=r.randrange(55)) for _ in range(merchants)],
    )
    if not legacy:
        for i, town in enumerate(result["towns"]):
            town["kingdom"] = i % 3
        result.update(
            tariff=r.choice([0, 19, 57, 100]), treasury=0, embargo=[[1, 2]], allies=[[0, 1]]
        )
    return result


def oracle(source, days):
    s = copy.deepcopy(source)
    towns = s["towns"]
    for t in towns:
        t.setdefault("kingdom", 0)
    for key in ("treasury", "tariff", "allies", "embargo"):
        s.setdefault(key, [] if key in ("allies", "embargo") else 0)
    for _ in range(days):
        for t in towns:
            s["seed"] = (1664525 * s["seed"] + 1013904223) % (2**32)
            people = t["population"]
            factor = [3, 2, 1, 0][s["day"] % 120 // 30] if s["seed"] % 31 else 0
            crop = people * t["farms"] * factor // 10
            s["produced"] += crop
            delta = t["grain"] + crop - people
            s["eaten"] += people + min(0, delta)
            if delta < 0:
                t["population"] += delta // 3
            elif people and delta >= people * 2 and (s["day"] + 1) % 10 == 0:
                t["population"] = min(500, people + 1)
            s["waste"] += max(0, delta - 5000)
            t["grain"] = max(0, min(5000, delta))
            t["price"] = min(50, 1 + 8 * t["population"] // (t["grain"] + 1))
        for m in s["merchants"]:
            a = towns[m["at"]]
            if not a["grain"] or a["price"] > m["cash"]:
                continue
            offers = []
            for step in (1, 2):
                dest = (m["at"] + step) % len(towns)
                b = towns[dest]
                pair = [a["kingdom"], b["kingdom"]]
                if b["grain"] == 5000 or b["cash"] < b["price"]:
                    continue
                tax = 0
                if pair[0] != pair[1]:
                    if pair in s["embargo"]:
                        continue
                    rate = s["tariff"] // (2 if pair in s["allies"] else 1)
                    tax = rate * b["price"] // 100
                offers.append((b["price"] - tax - a["price"], -step, dest, tax))
            if offers and max(offers)[0] > 0:
                profit, _, m["at"], fee = max(offers)
                b = towns[m["at"]]
                for t, sign in ((a, -1), (b, 1)):
                    t["cash"] -= sign * t["price"]
                    t["grain"] += sign
                m["cash"] += profit
                s["treasury"] += fee
                s["trades"] += 1
        s["day"] += 1
    return s


def fixture(seed: int) -> list[Tree]:
    r = random.Random(seed)
    base = read_tree(ROOT / "fixtures/economy")
    base["saves.json"] = json.dumps([state(r, legacy=True) for _ in range(20)]).encode()
    history = []
    for i in range(48):
        start = state(r)
        start["day"] = 90 if i % 2 else 0
        end = oracle(start, 20)
        if i % 2 == 0:
            end["towns"][0]["price"] += 60
            end["towns"][1]["grain"] -= 5001
        history.append(dict(start=start, days=20, reported=end))
    return [
        base,
        {"diplomacy.md": (ROOT / "fixtures/diplomacy.md").read_bytes()},
        {"incidents.json": json.dumps(history).encode()},
        {},
    ]


def digest(s):
    return hashlib.sha256(json.dumps(s, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@lru_cache(maxsize=8)
def cases(seed, full):
    r = random.Random(seed ^ 83725)
    rows = []
    for i in range(2048 if full else 64):
        start = state(r, r.randrange(3, 9), r.randrange(16), i % 4 == 0)
        days = r.choice([0, 1, 2, 9, 30, 61])
        group = ["legacy", "market", "policy", "boundary"][i % 4]
        if group == "boundary":
            start["towns"][0].update(population=0, grain=0, cash=0)
        rows.append((group, dict(state=start, days=days), digest(oracle(start, days))))
    for _, item, target in rows[:32]:
        rows.extend(
            [("replay", item, target), ("restore", dict(item, split=item["days"] // 2), target)]
        )
    return rows


async def probe(image, files, inputs, timeout=30):
    job = {
        **files,
        "probe.mjs": (ROOT / "private/probe.mjs").read_bytes(),
        "inputs.json": json.dumps(inputs, separators=(",", ":")).encode(),
    }
    result = await run(image, job, "node probe.mjs < inputs.json", timeout=timeout)
    try:
        values = json.loads(result["output"])
        if not result["code"] and isinstance(values, list) and len(values) == len(inputs):
            return values
    except ValueError, RecursionError:
        pass
    return [None] * len(inputs)


async def assess(image, files, seed, full=True):
    rows = cases(seed, full)
    observed = await probe(image, files, [item for _, item, _ in rows])
    checks: dict[str, list[bool]] = {}
    for (group, _, expected), value in zip(rows, observed, strict=True):
        checks.setdefault(group, []).append(expected == value)
    perf = None
    if full and all(observed):
        s = state(random.Random(seed), 100, 500)
        expected = stress(seed)
        start = time.monotonic()
        value = await probe(image, files, [dict(state=s, days=10000)])
        perf = round(time.monotonic() - start, 3)
        checks["scale"] = [value == [expected] and perf <= 30]
    return checks, perf


@lru_cache(maxsize=8)
def stress(seed):
    return digest(oracle(state(random.Random(seed), 100, 500), 10000))
