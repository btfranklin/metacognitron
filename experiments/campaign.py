"""Offline qualification and explicit bounded live execution."""

import json
import time
from uuid import uuid4

import httpx

from metacognitron.core.providers.chat import ChatCompletionsProvider
from metacognitron.core.providers.openai import OpenAIProvider
from metacognitron.core.tokenizer import tokenizer_cached
from metacognitron.team import Settings

from .grading import grade_trial
from .harness import TrialTeam
from .protocol import fingerprint, inputs, save
from .sandbox import ROOT, image_id
from .scripted import Script

OUTPUT = ROOT.parent / ".metacognitron-experiments"


def provider(trial, client):
    settings = Settings.load(ROOT.parent)
    if trial["model"] not in {key.split("/", 1)[1] for key in settings.catalog}:
        raise ValueError("Unlisted model")
    if trial["model"].startswith("gemini-"):
        return ChatCompletionsProvider("google", settings.google_key, client)
    return OpenAIProvider(settings.api_key, client=client)


async def mission(path, trial, image, source):
    path.mkdir()
    save(path / "trial.json", trial)
    team = TrialTeam(path, trial, image, source)
    try:
        if not team.ledger.model_rates(trial["model"]):
            raise ValueError("Missing price")
        team.lead = team.create_agent("Lead", "Coordinator")["id"]
        for n, (prompt, update) in enumerate(zip(trial["prompts"], inputs(trial), strict=True), 1):
            if not await team.phase_run(n, prompt, update):
                break
            if time.monotonic() >= team.started + trial["seconds"]:
                break
        expenses = team.ledger.summary()
        if expenses["unpriced_calls"] or float(expenses["total_usd"]) > trial["dollars"]:
            raise RuntimeError("Price boundary failed")
        save(
            path / "outcome.json",
            dict(
                expenses=expenses,
                lead=team.lead,
                agents=len(team.agents),
                status=team.get_agent(team.lead)["status"],
                seconds=round(time.monotonic() - team.started, 3),
            ),
        )
    finally:
        await team.close()


async def campaign(rows, mode, study):
    if not tokenizer_cached():
        raise RuntimeError("Install the verified o200k_base tokenizer cache before running.")
    image = image_id()
    root = OUTPUT / (mode + "-" + uuid4().hex[:12])
    root.mkdir(mode=0o700, parents=True)
    print(root, flush=True)
    offline = mode == "offline"
    save(
        root / "manifest.json",
        dict(
            mode=mode,
            study=study,
            trials=rows,
            source=fingerprint(),
            image=image,
            maximum_usd=0 if offline else sum(r["dollars"] for r in rows),
        ),
    )
    async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
        for i, trial in enumerate(rows):
            path = root / f"trial-{i:04}"
            try:
                source = Script() if offline else provider(trial, client)
                await mission(path, trial, image, source)
                grade = await grade_trial(path, image, trial)
                save(path / "grade.json", grade)
                print(
                    i + 1,
                    trial["workload"],
                    trial["profile"],
                    grade["automated"],
                    grade["accepted"],
                    flush=True,
                )
                if offline:
                    if not grade["accepted"] or grade["automated"] != 90:
                        raise RuntimeError("Scripted baseline failed")
                    if (
                        trial["agents"] > 1
                        and json.loads((path / "outcome.json").read_text())["agents"] < 2
                    ):
                        raise RuntimeError("Worker did not run")
            except BaseException as exc:
                save(root / "stopped.json", {"trial": i, "error": str(exc)})
                raise
    save(root / "complete.json", {"missions": len(rows)})
    return root
