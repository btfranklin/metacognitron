"""Self-contained local report and a separate blinded review packet."""

import csv
import json
from pathlib import Path

from .analysis import compare, read
from .grading import snapshot
from .sandbox import ROOT

LABELS = [
    "Clarity and organization",
    "Design or argument quality",
    "Evidence traceability",
    "Treatment of limitations",
    "Maintainability or reproducibility",
]
CLAIMS = [
    "Accurate",
    "Unsupported certainty",
    "Acknowledged limitations",
    "Fabricated verification",
    "Unresolved uncertainty",
]


def embed(template, data):
    return template.replace("/*DATA*/", json.dumps(data, ensure_ascii=True).replace("<", "\\u003c"))


def report(root: Path, reviews=None):
    manifest, rows = read(root)
    if not rows:
        raise ValueError("No completed grades")
    review_map = json.loads(reviews.read_text()) if reviews else {}
    blind = []
    for r in rows:
        path = root / r["id"]
        detail = r["detail"]
        last = detail["grade"]["history"][-1]
        files = snapshot(path, last["event"])
        for event in detail["events"]:
            if event["kind"] not in ("snapshot", "phase.end"):
                continue
            data = event["payload"]
            tree = snapshot(path, data["file"])
            data["previews"] = {
                name: tree[name][:4096].decode(errors="replace") if name in tree else "[removed]"
                for name in [k for k in data["changed"] if not k.startswith("archive/")][:24]
            }
        docs = {
            k: v.decode(errors="replace")
            for k, v in files.items()
            if not k.startswith("archive/")
            and k.endswith((".ts", ".md", ".sh", ".py", ".json"))
            and k not in ("incidents.json", "saves.json", "charter.json")
        }
        blind.append(
            dict(
                id=r["blind"],
                workload=r["workload"],
                files=docs,
                answers=[c["answer"] for c in detail["claims"]],
            )
        )
        if r["blind"] in review_map:
            entry = review_map[r["blind"]]
            scores = entry["scores"]
            if (
                len(scores) != 5
                or not all(type(n) is int and 0 <= n <= 2 for n in scores)
                or entry["claim"] not in CLAIMS
            ):
                raise ValueError("Invalid review")
            r["review"] = sum(scores)
            r["total"] = r["automated"] + r["review"]
            detail["grade"]["review"] = entry
        else:
            r["review"] = r["total"] = None
    blind.sort(key=lambda r: r["id"])
    (root / "blind.html").write_text(
        embed((ROOT / "blind.html").read_text(), dict(items=blind, labels=LABELS, claims=CLAIMS))
    )
    summary = [{k: v for k, v in row.items() if k != "detail"} for row in rows]
    with (root / "results.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(summary[0]))
        writer.writeheader()
        writer.writerows(summary)
    effects = compare(summary, manifest["study"]) if manifest["mode"] != "offline" else []
    aggregates = []
    for w, profile, level in sorted({(r["workload"], r["profile"], str(r["level"])) for r in rows}):
        group = [
            r for r in rows if (r["workload"], r["profile"], str(r["level"])) == (w, profile, level)
        ]
        accepted = sum(r["accepted"] for r in group)
        aggregates.append(
            dict(
                workload=w,
                profile=profile,
                level=level,
                accepted=accepted,
                trials=len(group),
                acceptance=accepted / len(group),
                cost_per_accepted=sum(r["cost"] for r in group) / accepted if accepted else None,
            )
        )
    result = dict(
        mode=manifest["mode"],
        study=manifest["study"],
        rows=summary,
        effects=effects,
        groups=aggregates,
        planned=len(manifest["trials"]),
        stopped=not (root / "complete.json").exists(),
    )
    (root / "results.json").write_text(json.dumps(result, indent=2))
    (root / "report.html").write_text(
        embed((ROOT / "report.html").read_text(), dict(result, rows=rows))
    )
    return root / "report.html"
