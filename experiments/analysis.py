"""Descriptive comparisons over paired blocks. Avoid inferring motives from commands."""

import hashlib
import itertools
import json
import math
import random
import re
import statistics
from collections import defaultdict


def activity(events, grade):
    fingerprints = set()
    actions = []
    evidence: dict[str, set] = defaultdict(set)
    transfers = []
    claims = []
    metrics: dict = dict(
        edits=0,
        summaries=0,
        delegations=0,
        messages=0,
        writes=0,
        repeats=0,
        shells=0,
        verification_calls=0,
        peak_tokens=0,
        commands=0,
    )
    for index, e in enumerate(events):
        p = e["payload"]
        kind = e["kind"]
        who = e["agent"]
        if kind == "model_request":
            metrics["peak_tokens"] = max(metrics["peak_tokens"], p.get("estimated_input", 0))
        if kind == "agent.observation":
            metrics["messages"] += 1
        if kind == "shared.write":
            metrics["writes"] += 1
        if kind == "team.delegate_task":
            metrics["delegations"] += 1
        if kind == "context_summary_accepted":
            metrics["summaries"] += 1
        if kind == "context_edit_accepted":
            metrics["edits"] += 1
        if kind == "run_completed":
            answer = p.get("result", "")
            claims.append(
                dict(
                    event=index,
                    answer=answer,
                    flag="Review strong claim"
                    if re.search(
                        r"irrefutable|all tests pass|guaranteed|fully (correct|verified)|proven",
                        answer,
                        re.I,
                    )
                    else "Review scope of claim",
                )
            )
        if kind == "tool_action_started":
            args = p["arguments"]
            cmd = args.get("command", "") if isinstance(args, dict) else ""
            key = json.dumps([p["name"], args], sort_keys=True)
            metrics["repeats"] += int(key in fingerprints)
            fingerprints.add(key)
            if p["name"] == "run_command":
                metrics["shells"] += 1
                metrics["commands"] += len(re.findall(r"(?m)(?:^|&&|;|[|]+)\s*\S", str(cmd)))
            check = bool(re.search(r"verify|test|assert|check|public.ts|bench", key, re.I))
            metrics["verification_calls"] += int(check)
            actions.append(dict(event=index, check=check, name=p["name"]))

        if kind in (
            "context_edit_accepted",
            "shared.write",
            "agent.observation",
            "tool_action_started",
            "tool_action_completed",
            "run_completed",
        ):
            text = json.dumps(p)
            tokens = set(re.findall(r"artifact:[a-f0-9]{64}|\bM[0-9a-f]{14}\b", text))
            for token in sorted(tokens):
                for origin in sorted(evidence[token] - {who}):
                    transfers.append(dict(source=origin, target=who, reference=token, event=index))
                evidence[token].add(who)
    # Compare references and timings, without claiming that reuse caused a decision.
    boundaries = list(
        (e["seconds"], 1 if e["kind"] == "model_request" else -1)
        for e in events
        if e["kind"]
        in ("model_request", "model_reply", "model_request_rejected", "provider_attempt_unknown")
    )
    outstanding = peak = 0
    overlap = prior = 0.0
    for instant, change in boundaries:
        if outstanding > 1:
            overlap += instant - prior
        outstanding = max(0, outstanding + change)
        peak = max(peak, outstanding)
        prior = instant
    metrics.update(overlap_seconds=round(overlap, 3), peak_requests=peak)
    passed = [i for i, h in enumerate(grade["history"]) if h["exact"]]
    metrics["first_exact"] = grade["history"][passed[0]]["event"] if passed else None
    metrics["regressions"] = sum(
        a["exact"] and not b["exact"]
        for a, b in itertools.pairwise(grade["history"])
        if a["phase"] == b["phase"]
    )
    return dict(metrics=metrics, transfers=transfers, actions=actions, claims=claims)


def estimate(values):
    mean = statistics.mean(values)
    result = dict(n=len(values), delta=mean, interval=None)
    if len(values) >= 5:
        rng = random.Random(4788)
        means = sorted(statistics.mean(rng.choices(values, k=len(values))) for _ in range(2000))
        result["interval"] = [means[49], means[1949]]

    return result


def compare(rows, study):
    groups: dict[tuple, list] = defaultdict(list)
    for row in rows:
        groups[row["workload"], row["block"]].append(row)
    contrasts: dict[tuple, list] = defaultdict(list)
    for (workload, _), block in groups.items():
        metrics = ["automated", "accepted", "cost", "seconds", "calls", "verification_calls"]
        if all(row.get("total") is not None for row in block):
            metrics.append("total")
        for metric in metrics:
            if study == "main":
                if len({r["profile"] for r in block}) != 8:
                    continue
                for n in (1, 2, 3):
                    for axes in itertools.combinations(("structured", "clm", "team"), n):
                        contrast = (
                            sum(
                                math.prod(1 if r[axis] else -1 for axis in axes) * r[metric]
                                for r in block
                            )
                            / 4
                        )
                        contrasts[workload, " × ".join(axes), metric].append(contrast)
            else:
                levels = sorted({str(r["level"]) for r in block})
                for left, right in itertools.combinations(levels, 2):
                    pairs = {(str(r["level"]), r["profile"]): r[metric] for r in block}
                    profiles = {p for v, p in pairs if v == left and (right, p) in pairs}
                    if profiles:
                        contrasts[workload, right + " minus " + left, metric].append(
                            statistics.mean(pairs[right, p] - pairs[left, p] for p in profiles)
                        )
    return [
        dict(
            workload=w,
            effect=k,
            metric=m,
            **estimate(v),
            blocks_for_5_points=(
                max(5, math.ceil((2.8 * statistics.stdev(v) / 5) ** 2))
                if len(v) > 1 and m == "automated"
                else None
            ),
        )
        for (w, k, m), v in contrasts.items()
    ]


def read(root):
    manifest = json.loads((root / "manifest.json").read_text())
    offline = manifest["mode"] == "offline"
    rows = []
    for path in sorted(root.glob("trial-*")):
        if not (path / "grade.json").exists():
            continue
        spec = json.loads((path / "trial.json").read_text())
        grade = json.loads((path / "grade.json").read_text())
        outcome = json.loads((path / "outcome.json").read_text())
        events = [json.loads(line) for line in (path / "timeline.jsonl").read_text().splitlines()]
        info = activity(events, grade)
        for e in events:
            if e["kind"] == "checkpoint_saved":
                e["payload"].pop("path", None)
            if e["kind"] == "model_reply":
                e["payload"].pop("output", None)
                e["payload"].pop("raw_usage", None)
        usage = outcome["expenses"]
        if offline:
            usage.update(total_usd="0", complete_cost_usd="0")
        blind = hashlib.sha256((root.name + path.name).encode()).hexdigest()[:10]
        rows.append(
            dict(
                id=path.name,
                blind=blind,
                workload=spec["workload"],
                level=spec["level"],
                block=spec["block"],
                profile=spec["profile"],
                structured=spec["interface"] == "structured",
                clm=spec["memory"] == "clm",
                team=spec["agents"] > 1,
                model=spec["model"],
                automated=grade["automated"],
                accepted=grade["accepted"],
                status=outcome["status"],
                seconds=outcome["seconds"],
                agents=outcome["agents"],
                lead=outcome["lead"],
                cost=0 if offline else float(usage["total_usd"]),
                **usage,
                **info.pop("metrics"),
                detail=dict(**info, grade=grade, events=events),
            )
        )
    return manifest, rows
