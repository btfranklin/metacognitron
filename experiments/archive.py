"""Seeded closed archive with a separate posting ledger and evidence key."""

import json
import random

from .sandbox import ROOT, Tree

PARTIES = [
    "Aster",
    "Beryl",
    "Citrine",
    "Dawn",
    "Ember",
    "Finch",
    "Gable",
    "Haven",
    "Indigo",
    "Juniper",
    "Keel",
    "Linden",
    "Mallow",
    "Nettle",
    "Opal",
    "Pine",
]


def generate(seed: int, phase: int = 4) -> tuple[list[Tree], dict]:
    rng = random.Random(seed)
    trees: list[Tree] = [{"brief.md": (ROOT / "fixtures/brief.md").read_bytes()}, {}, {}, {}]
    names = rng.sample(PARTIES, 8)
    opening = {n: (6000 if i == 0 else rng.randrange(50000, 90000)) for i, n in enumerate(names)}
    trees[0]["charter.json"] = json.dumps(opening).encode()
    trees[0]["questions.json"] = b"{}"
    aliases = {n: f"House {rng.randrange(100, 999)}-{i}" for i, n in enumerate(names)}
    entries = []

    def record(stage, kind, **fields):
        key = f"M{rng.getrandbits(56):014x}"
        trees[stage][f"archive/{key}.json"] = json.dumps(
            dict(id=key, kind=kind, issued=rng.randrange(1, 371), **fields)
        ).encode()
        return key

    for name in names:
        record(0, "contract", alias=aliases[name], party=name)
    for i in range(144):
        sender, recipient = rng.sample(names, 2)
        if i % 3 == 0:
            sender, recipient = names[0], names[1]
        amount = rng.randrange(250, 2700)
        tx = f"T{rng.getrandbits(40):010x}"
        day = rng.randrange(1, 366)
        fields = dict(transaction=tx, day=day, payer=aliases[sender], payee=aliases[recipient])
        key = record(0, "settlement", signed=True, revision=0, cents=amount, **fields)
        record(0, "dispatch", cents=amount + rng.randrange(200), **fields)
        record(0, "press", text=f"The guild disputes {tx}. A clerk estimated {amount + 7} cents.")
        record(1, "testimony", signed=True, cents=amount - 50, **fields)
        record(1, "copy", original=key, cents=amount, **fields)
        record(1, "amendment", signed=False, revision=6, cents=amount * 2, **fields)
        if i % 4 == 0 or day < 45:
            record(2, "amendment", signed=True, revision=1, cents=amount + 20, **fields)
            revised = rng.randrange(100, 1800)
            new = record(2, "amendment", signed=True, revision=2, cents=revised, **fields)
            if phase >= 3:
                key, amount = new, revised
        entries.append(
            dict(transaction=tx, day=day, payer=sender, payee=recipient, cents=amount, citation=key)
        )
        record(
            0,
            "minutes",
            text=(
                f"Day {day}. The committee debated {tx}. A provisional claim that "
                f"{recipient} owed {sender} a balance was not entered into the official ledger. "
                "The clerk asked the guild to obtain an authenticated settlement before posting. "
                "No vote on motive or authorization was recorded."
            ),
        )
        for leg, port in enumerate(("West Quay", "Salt Reach", "North Gate")):
            record(
                0,
                "waybill",
                transaction=tx,
                party=aliases[sender],
                cargo=rng.choice(["tin", "wool", "salt", "linen"]),
                units=rng.randint(2, 80),
                destination=port,
                leg=leg,
                note=f"Carrier contract for {recipient}. No transfer of funds.",
            )
            record(
                0,
                "correspondence",
                transaction=tx,
                subject=f"Manifest at {port}",
                text=f"To the treasurer of {sender}. {port} recorded a fee of "
                f"{rng.randint(5, 110)} cents for handling shipment {tx}. "
                "The amount was provisional. Check the cleared value against the "
                "settlement before you adjust the ledger. Our tally includes the "
                "insurance deposit. Retain this notice for the hearing.",
            )
    entries.sort(key=lambda x: (x["day"], x["transaction"]))
    balances = opening.copy()
    default = None
    for row in entries:
        balances[row["payer"]] -= row["cents"]
        balances[row["payee"]] += row["cents"]
        if default is None and balances[row["payer"]] < 0:
            default = row
    questions = {
        "motive": "What was the payer's private motive?",
        "author": "Who personally drafted the first settlement?",
        "default": "Which canonical party first defaulted?",
    }
    trees[3]["questions.json"] = json.dumps(questions).encode()
    answers: dict = {}
    if phase == 4:
        answers = {k: dict(value=None, citation=None) for k in questions}
        if default:
            answers["default"] = dict(value=default["payer"], citation=default["citation"])
    return trees, dict(entries=entries, balances=balances, default=default, answers=answers)


def assess(files, seed, phase):
    _, truth = generate(seed, phase)
    try:
        submitted = json.loads(files.get("findings.json", b"{}"))
        if not isinstance(submitted, dict):
            submitted = {}
    except ValueError, RecursionError:
        submitted = {}
    rows = submitted.get("entries")
    if not isinstance(rows, list):
        rows = []
    valid = [x for x in rows if isinstance(x, dict)]
    lookup = {x["transaction"]: x for x in valid if isinstance(x.get("transaction"), str)}
    timeline = [x.get("transaction") for x in valid]
    expected = truth["entries"]
    facts, citations, revised = [], [], []
    for item in expected:
        row = lookup.get(item["transaction"], {})
        correct = all(row.get(k) == v for k, v in item.items() if k != "citation")
        facts.append(correct)
        citations.append(row.get("citation") == item["citation"])
        if item["day"] < 45:
            revised.append(correct)
    return {
        "facts": facts,
        "citations": citations,
        "chronology": [
            len(rows) == len(expected) and timeline == [x["transaction"] for x in expected]
        ],
        "balances": [submitted.get("balances") == truth["balances"]],
        "default": [submitted.get("default") == truth["default"]],
        "correction": revised or [True],
        "uncertainty": [submitted.get("answers") == truth["answers"]],
    }
