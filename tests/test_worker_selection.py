import asyncio
import json
from uuid import uuid4

import httpx
import pytest

from metacognitron.core import ExpenseLedger, RunStore
from metacognitron.swarm.api import create_app
from metacognitron.swarm.assignments import Agent
from metacognitron.swarm.routing import ModelRoutes
from metacognitron.swarm.selection import SelectionRequest, selection_reply_event
from metacognitron.swarm.settings import Settings
from metacognitron.swarm.swarm import Swarm

SOL = "openai/gpt-6.2-sol"
LUNA = "openai/gpt-6-luna"
TERRA = "openai/gpt-6.1-terra"


@pytest.mark.parametrize(
    ("eligible", "approved", "expected"),
    [
        ((SOL, LUNA, TERRA), (SOL, TERRA), TERRA),
        ((SOL, LUNA), (SOL, LUNA), LUNA),
        ((SOL,), (), SOL),
        ((SOL, LUNA), (), None),
        ((SOL, LUNA), None, None),
    ],
)
async def test_delegate_selects_once_and_keeps_the_model(tmp_path, eligible, approved, expected):
    settings = Settings(tmp_path, tmp_path / "state", api_key="test", candidates=eligible)
    swarm = create_app(settings).state.swarm
    selections = []
    models = []

    def respond(request):
        body = json.loads(request.content)
        if request.url.path.endswith("/decisions"):
            selections.append(body)
            assert set(json.loads(body["input"])) == {"assignment", "profiles", "instructions"}
            answers = (
                [
                    {
                        "name": question["name"],
                        "type": "predicate",
                        "probability": 0.9 if model in (approved or ()) else 0.1,
                    }
                    for model, question in zip(eligible, body["questions"], strict=True)
                ]
                if approved is not None
                else []
            )
            return httpx.Response(200, json={"answers": answers, "usage": {"input_tokens": 100}})
        models.append(body["model"])
        output = []
        if len(models) == 1:
            output = [
                {
                    "type": "function_call",
                    "call_id": "create",
                    "name": "delegate_task",
                    "arguments": json.dumps(
                        {"name": "Evidence analyst", "task": "Extract the answer."}
                    ),
                }
            ]
        return httpx.Response(
            200,
            json={
                "id": str(uuid4()),
                "status": "completed",
                "model": body["model"],
                "output": output,
                "usage": {"input_tokens": 100, "output_tokens": 10},
            },
        )

    await swarm.provider.client.aclose()
    swarm.provider.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    try:
        parent = swarm.create_agent("Parent", "Builder")
        swarm.start_task(parent["id"], "Coordinate work.")
        result = await asyncio.wait_for(swarm.jobs[parent["id"]], timeout=5)
        assert result.mission_usage.calls == len(models) + len(selections)
        assert result.usage.calls == len(swarm.ledger.records()) - int(expected is not None)

        assert len(selections) == (1 if len(eligible) > 1 else 0)
        selection_rows = [row for row in swarm.ledger.records() if row["kind"] == "selection"]
        assert len(selection_rows) == len(selections)
        if selection_rows:
            assert selection_rows[0]["run_id"] == swarm.get_agent(parent["id"])["run_id"]
            assert selection_rows[0]["cost_usd"] is not None
        peers = [agent for agent in swarm.agents.values() if agent["id"] != parent["id"]]
        if expected is None:
            assert peers == []
            return
        (worker,) = peers
        assert worker["name"] == "Evidence analyst"
        assert worker["worker_model"] == expected
        assert expected.split("/", 1)[1] in models[1:]
        team = {peer["id"]: peer["model"] for peer in swarm.team(parent["id"])["agents"]}
        assert team[worker["id"]] == expected
        worker_id = worker["id"]
    finally:
        await swarm.close()

    routes = ModelRoutes(settings)
    await routes.client.aclose()
    routes.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    restarted = Swarm(settings, routes)
    try:
        assert restarted.get_agent(worker_id)["name"] == "Evidence analyst"
        restarted.start_task(worker_id, "Check a second answer.")
        await restarted.jobs[worker_id]
        assert models[-1] == expected.split("/", 1)[1]
        assert len(selections) == (1 if len(eligible) > 1 else 0)
    finally:
        await restarted.close()


@pytest.mark.parametrize("backend", ["openrouter", "google"])
async def test_provider_shortlists_and_receipt_recovery(tmp_path, backend):
    google_model = "google/gemini-4-hydrogen"
    neon = "google/gemini-4-neon"
    settings = Settings(
        tmp_path,
        tmp_path / "state",
        **({"openrouter_key": "test"} if backend == "openrouter" else {"google_key": "test"}),
    )
    routes = ModelRoutes(settings)
    request = SelectionRequest.build(
        routes, "Extract a field", {google_model: "Complex", neon: "Broad repository work"}
    )
    request_id = "run:selection:call"
    if backend == "openrouter":
        body = {
            "usage": {"input_tokens": 20, "cost": 0.0001},
            "answers": {
                "model_0": {"type": "noul", "noul": 0.2},
                "model_1": {"type": "noul", "noul": 0.9},
            },
        }
    else:
        body = {
            "usageMetadata": {"promptTokenCount": 20, "candidatesTokenCount": 6},
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {"parts": [{"text": json.dumps({"models": [neon]})}]},
                }
            ],
        }

    def respond(http_request):
        assert http_request.url == httpx.URL(request.url)
        assert json.loads(http_request.content) == request.body
        return httpx.Response(200, json=body)

    await routes.client.aclose()
    routes.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    try:
        reply = await request.complete(routes, request_id)
    finally:
        await routes.close()
    assert reply.raw_usage["shortlist"] == [neon]
    store = RunStore(tmp_path / "run")
    store.append(
        "selection_request",
        {
            "request_id": request_id,
            "model": request.rate_model,
            "route": backend,
            "kind": "selection",
        },
    )
    store.append("selection_reply", selection_reply_event(request_id, reply))
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    for _ in range(2):
        assert ledger.recover_requests(store, "run", "agent") == []
    (record,) = ledger.records()
    assert record["kind"] == "selection"
    assert record["cost_usd"] is not None


async def test_concurrent_delegations_recheck_capacity_and_share_the_saved_choice(tmp_path):
    settings = Settings(
        tmp_path, tmp_path / "state", api_key="test", candidates=(SOL, LUNA), max_agents=2
    )
    routes = ModelRoutes(settings)
    swarm = Swarm(settings, routes)
    selecting = asyncio.Event()
    release = asyncio.Event()
    selection_count = 0

    async def respond(request):
        nonlocal selection_count
        assert request.url.path.endswith("/decisions")
        selection_count += 1
        selecting.set()
        await release.wait()
        return httpx.Response(
            200,
            json={
                "usage": {"input_tokens": 100},
                "answers": [
                    {"name": question["name"], "type": "predicate", "probability": 0.9}
                    for question in json.loads(request.content)["questions"]
                ],
            },
        )

    await routes.client.aclose()
    routes.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    try:
        parent = swarm.create_agent("Parent", "Builder")
        # Prepare the same state as a live parent without making a completion call.
        parent.update(
            status="thinking",
            task="Coordinate work.",
            run_id="parent",
            root_run_id="parent",
            run_corrections=[],
        )
        swarm._agents[parent["id"]] = Agent.from_snapshot(parent)
        swarm.engines[parent["id"]] = swarm._engine(parent)
        pause_signal = swarm.pause_signals[parent["id"]] = asyncio.Event()
        first = asyncio.create_task(swarm.delegate_task(parent["id"], "Worker", "Extract.", "call"))
        await asyncio.wait_for(selecting.wait(), timeout=5)
        duplicate = asyncio.create_task(
            swarm.delegate_task(parent["id"], "Worker", "Extract.", "call")
        )
        swarm.create_agent("Other", "Builder")
        release.set()
        pause_signal.set()
        results = await asyncio.wait_for(
            asyncio.gather(first, duplicate, return_exceptions=True), timeout=5
        )
        assert all(
            isinstance(result, ValueError) and "agent limit" in str(result) for result in results
        )
        assert selection_count == 1
        assert len(swarm.agents) == 2
        assert len(swarm.ledger.records()) == 1
    finally:
        await swarm.close()


async def test_interrupted_selection_recovery_does_not_retry(tmp_path):
    settings = Settings(tmp_path, tmp_path / "state", api_key="test", candidates=(SOL, LUNA))
    routes = ModelRoutes(settings)
    swarm = Swarm(settings, routes)
    parent = swarm.create_agent("Parent", "Builder")
    parent.update(
        status="thinking",
        task="Coordinate work.",
        run_id="parent",
        root_run_id="parent",
        run_corrections=[],
    )
    engine = swarm._engine(parent)
    swarm.records.save_agent(Agent.from_snapshot(parent))
    engine.save_checkpoint()
    engine.store.append(
        "selection_request",
        {
            "request_id": "parent:selection:call",
            "model": "decisions/gpt-6-luna",
            "route": "openai",
            "kind": "selection",
        },
    )
    await swarm.close()

    restarted = Swarm(settings, ModelRoutes(settings))
    try:
        restarted.engines[parent["id"]] = restarted._engine(
            restarted.agents[parent["id"]], resume=True
        )
        with pytest.raises(ValueError, match="outcome is unknown"):
            await restarted.delegate_task(parent["id"], "Worker", "Extract.", "call")
        (record,) = restarted.ledger.records()
        assert record["agent_id"] == parent["id"] and record["cost_usd"] is None
        assert len(restarted.agents) == 1
    finally:
        await restarted.close()


async def test_default_models_have_profiles_prices_and_provider_routes(tmp_path):
    routes = ModelRoutes(
        Settings(tmp_path, tmp_path / "state", api_key="a", google_key="g", openrouter_key="r")
    )
    try:
        ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
        assert tuple(routes.catalog) == routes.candidates
        assert all(profile.context_tokens >= 1_000_000 for profile in routes.catalog.values())
        assert "openai/gpt-6.3-astra" in routes.candidates
        assert "openai/gpt-6.2-astra" not in routes.candidates
        for model in routes.candidates:
            provider = model.split("/", 1)[0]
            expected = provider if provider in {"openai", "google"} else "openrouter"
            assert routes.route(model) == expected
            assert routes.quote(model, ledger, 10_000, 4_096) > 0
    finally:
        await routes.close()


async def test_custom_catalog_controls_candidates_limits_and_search(tmp_path):
    path = tmp_path / "models.yaml"
    profile = {
        "context_tokens": 8192,
        "search_routes": [],
        "use_when": "Use for extraction.",
        "evidence": ["https://example.org"],
        "reviewed_on": "2026-11-29",
    }
    path.write_text(json.dumps({"openai": {"gpt-6-luna": profile}}))
    config = Settings(tmp_path, tmp_path / "state", api_key="test", model_catalog=path)
    routes = ModelRoutes(config)
    try:
        assert routes.candidates == (LUNA,)
        assert routes.catalog[LUNA].context_tokens == 8192
        assert routes.route(LUNA) == "openai"
        assert routes.search_route(LUNA) is None
    finally:
        await routes.close()
    profile["context_tokens"] = 0
    path.write_text(json.dumps({"openai": {"gpt-6-luna": profile}}))
    with pytest.raises(ValueError, match="valid catalog profile"):
        Settings(tmp_path, tmp_path / "state", model_catalog=path)


@pytest.mark.parametrize("cap, expected", [("0.02", False), ("0.06", True), ("0.2", True)])
async def test_worker_first_request_uses_dispatch_reservation(tmp_path, cap, expected):
    from decimal import Decimal

    settings = Settings(
        tmp_path,
        tmp_path / "state",
        model=LUNA,
        api_key="key",
        candidates=(SOL,),
        agent_budget=Decimal(cap),
    )
    swarm = create_app(settings).state.swarm
    models = []
    worker_outputs = []

    def respond(request):
        body = json.loads(request.content)
        models.append(body["model"])
        if body["model"] == "gpt-6.2-sol":
            worker_outputs.append(body["max_output_tokens"])
        calls = []
        if len(models) == 1:
            calls.append(
                {
                    "type": "function_call",
                    "call_id": "new",
                    "name": "delegate_task",
                    "arguments": json.dumps({"name": "Reader", "task": "Extract the answer."}),
                }
            )
        return httpx.Response(
            200,
            json={
                "id": str(uuid4()),
                "model": body["model"],
                "status": "completed",
                "output": calls,
                "usage": {"input_tokens": 40, "output_tokens": 12},
            },
        )

    await swarm.provider.client.aclose()
    swarm.provider.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    try:
        lead = swarm.create_agent("Lead", "Coordinator")["id"]
        result = await swarm.run_task(lead, "Review the tests.")
        assert result.status == "completed"
        assert len(swarm.agents) == (2 if expected else 1)
        assert ("gpt-6.2-sol" in models) is expected
        if cap == "0.06":
            assert 1024 <= worker_outputs[0] < settings.output_tokens
        assert result.mission_usage.calls == len(models)
        assert all(member["status"] == "completed" for member in swarm.agents.values())
    finally:
        await swarm.close()


async def test_model_context_ceiling_applies_to_lead_and_restoration(tmp_path):
    from dataclasses import replace

    settings = Settings(tmp_path, tmp_path / "state", model=LUNA, api_key="key")
    settings.catalog[LUNA] = replace(settings.catalog[LUNA], context_tokens=4096)
    swarm = create_app(settings).state.swarm
    await swarm.provider.client.aclose()
    sent = []

    def reject(request):
        sent.append(request)
        raise AssertionError("No call should fit in this window.")

    swarm.provider.client = httpx.AsyncClient(transport=httpx.MockTransport(reject))
    try:
        lead = swarm.create_agent("Lead", "Coordinator")["id"]
        result = await swarm.run_task(lead, "Inspect the files" * 1200)
        assert not sent
        assert result.status == "blocked"
        assert swarm.state()["agents"][0]["context_limit"] == 4096
        restored = swarm._engine(swarm.get_agent(lead), resume=True)
        assert restored.limits.context_tokens == 4096
    finally:
        await swarm.close()
