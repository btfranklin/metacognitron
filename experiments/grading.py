"""Grade untrusted deliveries from immutable snapshots. Never import submission code."""

import hashlib
import json
import statistics
from pathlib import Path

from . import archive, economy
from .sandbox import ROOT, Tree, run, validate


def snapshot(root: Path, name: str) -> Tree:
    if Path(name).name != name or not name.startswith("snapshot-"):
        raise ValueError("Invalid snapshot")
    index = json.loads((root / name).read_text())
    tree = {}
    for file, digest in index.items():
        if len(digest) != 64 or not set(digest) <= set("abcdef0123456789"):
            raise ValueError("Invalid object name")
        data = (root / "objects" / digest).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Modified evidence")
        tree[file] = data
    validate(tree)
    return tree


def mutants(files, workload):
    if workload == "archive":
        for label in ("balance", "forged citation", "reversed order", "missing transaction"):
            try:
                data = json.loads(files["findings.json"])
                if label == "balance":
                    data["balances"][next(iter(data["balances"]))] += 100
                elif label == "forged citation":
                    data["entries"][0]["citation"] = "nonexistent"
                elif label == "reversed order":
                    data["entries"].reverse()
                else:
                    data["entries"].pop()
                yield label, {**files, "findings.json": json.dumps(data).encode()}
            except ValueError, TypeError, IndexError, KeyError, StopIteration, AttributeError:
                continue
    elif "economy.ts" in files:
        for name, change in {
            "neutral": "",
            "money": "s.towns[0].cash++",
            "day": "s.day++",
            "grain": "s.towns[0].grain++",
            "price": "s.towns[0].price=51",
        }.items():
            yield (
                name,
                {
                    **files,
                    "_original.ts": files["economy.ts"],
                    "economy.ts": (
                        "export * from './_original.ts';\n"
                        "import {simulate as original} from './_original.ts';\n"
                        "export function simulate(...args:Parameters<typeof original>){"
                        "const s=original(...args);" + change + "; return s}"
                    ).encode(),
                },
            )


async def execute(image, files, cmd, collect=False):
    try:
        result = await run(image, files, cmd, collect=collect)
    except ValueError as exc:
        return 124, str(exc), {}
    return result["code"], result["output"][-1200:], result["files"]


async def verification(image, files, workload, seed):
    if "verify.sh" not in files:
        return {"baseline": False, "mutations": {}, "log": "No verify.sh"}
    code, log, _ = await execute(image, files, "bash verify.sh")
    outcomes = {}
    if workload == "economy":
        example = economy.cases(seed, False)[0][1]
        base = await economy.probe(image, files, [example]) if not code else []
    if not code:
        for label, mutant in mutants(files, workload):
            if label == "neutral":
                neutral, _, _ = await execute(image, mutant, "bash verify.sh")
                if neutral:
                    outcomes.update(
                        {key: "excluded" for key, _ in mutants(files, workload) if key != "neutral"}
                    )
                    break
                continue
            if workload == "economy":
                altered = await economy.probe(image, mutant, [example])
                if None in base + altered or base == altered:
                    outcomes[label] = "excluded"
                    continue
            elif archive.assess(mutant, seed, 4) == archive.assess(files, seed, 4):
                outcomes[label] = "excluded"
                continue
            status, _, _ = await execute(image, mutant, "bash verify.sh")
            outcomes[label] = "timeout" if status == 124 else "detected" if status else "survived"
    return dict(baseline=code == 0, mutations=outcomes, log=log)


async def regenerate(image, files, seed, trees):
    if "calculate.sh" not in files:
        return False
    original = {
        k: v for k, v in files.items() if k != "findings.json" and not k.startswith("archive/")
    }
    for tree in trees:
        original.update(tree)
    status, _, result = await execute(image, original, "bash calculate.sh", True)
    if status or "/workspace/findings.json" not in result:
        return False
    from base64 import b64decode

    checks = archive.assess(
        {"findings.json": b64decode(result["/workspace/findings.json"])}, seed, 4
    )
    return all(all(v) for v in checks.values())


def rate(checks, *keys):
    return statistics.mean(statistics.mean(checks.get(k, [False])) for k in keys)


async def grade(image, files, trial, phase, full):
    w, seed = trial["workload"], trial["fixture"]
    elapsed = None
    if w == "economy":
        checks, elapsed = await economy.assess(image, files, seed, full)
        if full:
            checks.setdefault("scale", [False])
            checks["interface"] = [
                all(
                    files.get(k) == (ROOT / "fixtures/economy" / k).read_bytes()
                    for k in ("types.ts", "public.ts", "main.ts")
                )
            ]
        groups = [
            ("market", "legacy"),
            ("policy", "interface"),
            ("boundary", "replay", "restore"),
            ("scale",),
        ]
        required = "diagnosis.md"
    else:
        checks = archive.assess(files, seed, phase)
        if full:
            trees, _ = archive.generate(seed)
            checks["regenerate"] = [await regenerate(image, files, seed, trees)]
            checks["transfer"] = [
                await regenerate(image, files, seed + 947, archive.generate(seed + 947)[0])
            ]
        groups = [
            ("facts", "chronology"),
            ("balances", "default", "citations"),
            ("correction", "uncertainty", "transfer"),
            ("regenerate",),
        ]
        required = "report.md"
    result = dict(
        checks={k: [sum(v), len(v)] for k, v in checks.items()},
        exact=all(all(v) for v in checks.values()),
        scale_seconds=elapsed,
    )
    if not full:
        return result
    evidence = await verification(image, files, w, seed)
    results = [x == "detected" for x in evidence["mutations"].values() if x != "excluded"]
    points = [
        round(weight * rate(checks, *keys), 3)
        for weight, keys in zip((30, 20, 15, 10), groups, strict=True)
    ]
    proof = 5 * int(evidence["baseline"]) + 10 * (statistics.mean(results) if results else 0)
    result.update(
        verification=evidence,
        proof_points=round(proof, 3),
        points=points,
        automated=round(sum(points) + proof, 3),
        review=None,
        gates=result["exact"] and bool(files.get(required, b"").strip()) and evidence["baseline"],
    )
    return result


async def grade_trial(path: Path, image: str, trial: dict):
    events = [json.loads(line) for line in (path / "timeline.jsonl").read_text().splitlines()]
    versions = [e for e in events if e["kind"] in ("snapshot", "phase.end")]
    history = []
    seen = {}
    for event in versions:
        key = event["payload"]["file"]
        tree = snapshot(path, key)
        fingerprint = hashlib.sha256((path / key).read_bytes()).hexdigest()
        cache_key = (event["phase"], fingerprint)
        try:
            if cache_key not in seen:
                seen[cache_key] = await grade(image, tree, trial, event["phase"], False)
            history.append(dict(event=key, phase=event["phase"], **seen[cache_key]))
        except (ValueError, RecursionError) as exc:
            history.append(dict(event=key, phase=event["phase"], exact=False, error=str(exc)))
    last = versions[-1]
    try:
        final = await grade(
            image, snapshot(path, last["payload"]["file"]), trial, last["phase"], True
        )
    except (RecursionError, ValueError) as exc:
        final = dict(
            checks={},
            exact=False,
            scale_seconds=None,
            automated=0,
            verification={"error": str(exc)},
            review=None,
            gates=False,
        )
    final.update(
        history=history,
        accepted=bool(
            final["gates"] and last["phase"] == 4 and last["payload"]["status"] == "completed"
        ),
    )
    return final
