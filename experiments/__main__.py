"""Entry point for local experiments. Live inference always needs an explicit limit."""

import argparse
import asyncio
import json
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

from metacognitron.core.tokenizer import tokenizer_cached

from .campaign import campaign
from .grading import grade_trial
from .protocol import STUDIES, design, fingerprint, save
from .report import report
from .sandbox import ROOT, image_id, run

PILOT_LIMITS = {"gemini-4-hydrogen": 4, "gpt-6.3-astra": 7, "gpt-6.2-sol": 3}


def pilot_rows(model, seed=None, profiles=None):
    rows = design(seed=seed)
    selected = {t["profile"] for t in rows} if profiles is None else set(profiles)
    if not selected or not selected <= {t["profile"] for t in rows}:
        raise ValueError("Select one or more existing pilot profiles.")
    return [
        dict(t, model=model, dollars=PILOT_LIMITS[model])
        for t in rows if t["profile"] in selected
    ]


async def validate():
    if not tokenizer_cached():
        raise SystemExit("The verified o200k_base cache is missing.")
    image = image_id()
    checks = await run(
        image,
        {},
        "set -eu; test $(id -u) -ne 0; test ! -w /; "
        "test ! -S /var/run/docker.sock; node -v; tsc -v; git --version; rg --version",
    )
    if checks["code"]:
        raise SystemExit(checks["output"])
    print(image, checks["output"])
    for study in STUDIES:
        rows = design(study)
        print(study, len(rows), "missions")
    print("Source", fingerprint())


def require_budget(args, rows):
    total = sum(Decimal(str(t["dollars"])) for t in rows)
    if (
        not args.allow_paid
        or args.max_usd is None
        or not args.max_usd.is_finite()
        or total > args.max_usd
    ):
        raise SystemExit(f"Live calls disabled. Need --allow-paid and --max-usd at least {total}.")
    if args.command == "pilot" and (
        args.study != "main"
        or args.repeats != 1
        or args.confirm
        or not rows
        or rows[0]["model"] not in PILOT_LIMITS
        or rows != pilot_rows(
            rows[0]["model"], rows[0]["fixture"], getattr(args, "profiles", None)
        )
    ):
        raise SystemExit("The pilot must match the bounded profiles on both workloads.")
    if args.command == "run" and not args.confirm:
        raise SystemExit("Use --confirm with at least five held-out blocks.")
    if not args.qualification:
        raise SystemExit("Supply --qualification with the completed offline directory.")
    folder = args.qualification
    manifest = json.loads((folder / "manifest.json").read_text())
    if (
        manifest["mode"] != "offline"
        or manifest["source"] != fingerprint()
        or manifest["image"] != image_id()
        or manifest["study"] != "main"
        or (args.command == "pilot" and manifest["trials"] != rows)
        or not (folder / "complete.json").exists()
        or not (folder / "checks.json").exists()
    ):
        raise SystemExit("Offline qualification is incomplete or out of date.")


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "command", choices=["validate", "plan", "offline", "pilot", "run", "grade", "report"]
    )
    parser.add_argument("directory", nargs="?", type=Path)
    parser.add_argument("--study", choices=STUDIES, default="main")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--pilot-model", choices=PILOT_LIMITS)
    parser.add_argument(
        "--profiles", nargs="+", choices=list("ABCDEFGH"),
        help="Run only these pilot profiles on both workloads. Requires --pilot-model.",
    )
    parser.add_argument("--allow-paid", action="store_true")
    parser.add_argument("--max-usd", type=Decimal)
    parser.add_argument("--qualification", type=Path)
    parser.add_argument("--confirm", action="store_true", help="Reserve held-out fixtures")
    parser.add_argument("--reviews", type=Path)
    args = parser.parse_args()
    if args.profiles and not args.pilot_model:
        parser.error("--profiles requires --pilot-model")
    if args.pilot_model and (
        args.command not in ("plan", "offline", "pilot")
        or args.study != "main"
        or args.repeats != 1
        or args.confirm
    ):
        parser.error("--pilot-model requires a single main pilot block.")
    if args.command == "validate":
        return await validate()
    if args.command in ("grade", "report"):
        root = args.directory
        if root is None:
            parser.error("Supply the campaign directory.")
        if args.command == "grade":
            manifest = json.loads((root / "manifest.json").read_text())
            if manifest["image"] != image_id() or manifest["source"] != fingerprint():
                parser.error("Cannot reproduce the image or grading code.")
            for path in sorted(root.glob("trial-*")):
                if not (path / "outcome.json").exists():
                    continue
                actual = await grade_trial(
                    path, manifest["image"], json.loads((path / "trial.json").read_text())
                )
                if (path / "grade.json").exists():
                    expected = json.loads((path / "grade.json").read_text())
                    if any(actual[k] != expected[k] for k in ("checks", "automated", "accepted")):
                        raise SystemExit(f"Grade mismatch in {path}")
                else:
                    save(path / "grade.json", actual)
        print(report(root, args.reviews))
        return
    rows = (
        pilot_rows(args.pilot_model, args.seed, args.profiles)
        if args.pilot_model
        else design(args.study, args.repeats, args.seed, args.confirm)
    )
    if args.command == "plan":
        print(
            json.dumps(
                dict(
                    missions=len(rows),
                    max_usd=sum(r["dollars"] for r in rows),
                    source=fingerprint(),
                    trials=rows,
                ),
                indent=2,
            )
        )
        return
    if args.command == "offline":
        await validate()
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "tests/test_research.py",
                "experiments/qualification.py",
            ],
            check=True,
            cwd=ROOT.parent,
        )
    else:
        require_budget(args, rows)
    root = await campaign(rows, args.command, args.study)
    if args.command == "offline":
        save(root / "checks.json", dict(protocol="passed", containers="passed"))
    print(report(root))


if __name__ == "__main__":
    asyncio.run(main())
