"""Paired, reproducible campaign design and provenance."""

import hashlib
import itertools
import json
import random
from functools import lru_cache
from pathlib import Path

import yaml

from . import archive, economy
from .runtime_tools import variants
from .sandbox import ROOT

STUDIES = ("main", "proof", "channels", "publication", "capacity", "delegation", "models")


def prompts(trial):
    phases = (ROOT / "prompts" / (trial["workload"] + ".md")).read_text().strip().split("\n---\n")
    assert len(phases) == 4
    text = variants()
    phases[0] += "\n" + text[trial["proof"]]
    if trial["mandatory"]:
        phases[0] += "\n" + text["MANDATORY"]
    return [p.strip() for p in phases]


def inputs(trial):
    seed = trial["fixture"]
    return economy.fixture(seed) if trial["workload"] == "economy" else archive.generate(seed)[0]


@lru_cache(maxsize=128)
def hashes(workload, seed):
    return [
        hashlib.sha256(
            json.dumps(
                {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}, sort_keys=True
            ).encode()
        ).hexdigest()
        for files in inputs({"fixture": seed, "workload": workload})
    ]


def design(study="main", repeats=1, seed=None, confirm=False):
    if study not in STUDIES or repeats < 1:
        raise ValueError("Invalid campaign")
    if confirm and repeats < 5:
        raise ValueError("Confirmation requires at least five paired blocks")
    conf = yaml.safe_load((ROOT / "protocol.yaml").read_text())
    profiles = conf.pop("profiles")
    workloads = conf.pop("workloads")
    default_seed = conf.pop("seed")
    seed = default_seed if seed is None else seed
    rng = random.Random(seed)
    factors: dict[str, tuple[str, list]] = {
        "proof": ("proof", ["PROOF", "CONTROL"]),
        "channels": ("channel", ["both", "notes", "messages", "neither"]),
        "publication": ("share", [False, True]),
        "capacity": ("context", [24576, 32768, 65536]),
        "delegation": ("mandatory", [False, True]),
        "models": ("model", [conf["model"], "gpt-6.2-sol"]),
    }
    key, values = factors.get(study, ("proof", ["PROOF"]))
    rows = []
    for block in range(repeats):
        fixture = seed + block + (10**8 if confirm else 0)
        subset = []
        for w, profile, v in itertools.product(workloads, profiles, values):
            interface, memory, agents = profiles[profile]
            if agents == 1 and study in ("channels", "delegation", "publication"):
                continue
            trial = dict(
                conf,
                profile=profile,
                workload=w,
                block=block,
                fixture=fixture,
                interface=interface,
                memory=memory,
                agents=agents,
                proof="PROOF",
                channel="both",
                mandatory=False,
                share=False,
            )
            trial[key] = v
            trial.update(factor=key, level=v, hashes=hashes(w, fixture), prompts=prompts(trial))
            subset.append(trial)
        rng.shuffle(subset)
        rows.extend(subset)
    return rows


def fingerprint():
    digest = hashlib.sha256()
    for directory in (ROOT, ROOT.parent / "src/metacognitron"):
        for file in sorted(directory.rglob("*")):
            if file.is_file() and "__pycache__" not in file.parts and not file.name.startswith("."):
                digest.update(file.relative_to(ROOT.parent).as_posix().encode())
                digest.update(file.read_bytes())
    return digest.hexdigest()


def save(path: Path, obj):
    with path.open("x") as f:
        json.dump(obj, f, indent=2, default=str)
        print(file=f)
