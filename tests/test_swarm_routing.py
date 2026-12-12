import json
from dataclasses import replace
from decimal import Decimal

import httpx
import pytest

from metacognitron.core import ExpenseLedger, ModelReply, RunStore, Usage
from metacognitron.swarm.api import create_app
from metacognitron.swarm.routing import ModelRoutes
from metacognitron.swarm.settings import Settings


@pytest.mark.parametrize(
    ("openai", "google", "router", "target", "route"),
    [
        ("a", "g", "r", "google/gemini-4-hydrogen", "google"),
        ("a", "", "r", "openai/gpt-6.3-astra", "openai"),
        ("", "", "r", "openai/gpt-6.3-astra", "openrouter"),
        ("a", "", "r", "google/gemini-4-hydrogen", "openrouter"),
        ("", "", "r", "openai/gpt-6.2-sol", "openrouter"),
        ("", "g", "", "openai/gpt-6.2-sol", None),
    ],
)
async def test_direct_key_has_priority(tmp_path, openai, google, router, target, route):
    settings = Settings(
        tmp_path, tmp_path / "state", api_key=openai, google_key=google, openrouter_key=router
    )
    routes = ModelRoutes(settings)
    try:
        assert routes.route(target) == route
        assert routes.service_tier_for(target) == ("default" if route == "openai" else None)
        assert routes.policy == "fixed"
    finally:
        await routes.close()


async def test_search_uses_only_supported_fixed_routes(tmp_path):
    from metacognitron.core import ModelRequest, RunLimitError

    routes = ModelRoutes(Settings(tmp_path, tmp_path / "state", openrouter_key="r", google_key="g"))
    try:
        assert routes.search_route("gpt-6.2-sol") == "openrouter"
        assert routes.search_route("gemini-4-hydrogen") is None
        assert routes.search_route("openrouter/auto-code") is None
        request = ModelRequest("", [], [], 128, "openrouter/auto-code", web_search=True)
        with pytest.raises(RunLimitError, match="Hosted web search is unavailable"):
            await routes.dispatch(request, "run", ExpenseLedger(tmp_path / "expenses.jsonl"))
    finally:
        await routes.close()


async def test_auto_code_reports_the_last_reply_model_for_this_run_only(tmp_path):
    model = "google/gemini-4-hydrogen"
    settings = Settings(
        tmp_path,
        tmp_path / "state",
        openrouter_key="key",
        routing_policy="auto-code",
        candidates=(model,),
    )
    swarm = create_app(settings).state.swarm

    def respond(request):
        return httpx.Response(
            200,
            json={
                "model": model,
                "id": "receipt",
                "usage": {"prompt_tokens": 32, "completion_tokens": 4, "cost": 0.00013},
                "choices": [{"message": {"content": "Ready."}, "finish_reason": "stop"}],
            },
        )

    await swarm.provider.client.aclose()
    swarm.provider.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    try:
        agent = swarm.create_agent("Task lead", "Coordinator")
        for task in ("First task", "New assignment"):
            swarm.start_task(agent["id"], task)
            assert swarm.state()["agents"][0]["last_reply_model"] is None
            result = await swarm.jobs[agent["id"]]
            if task == "New assignment":
                assert result.usage.cost_usd is None and result.usage.unpriced_calls == 1
                assert result.mission_usage.cost_usd is None
            else:
                assert result.usage.cost_usd == Decimal("0.00013")
            summary = swarm.state()["agents"][0]
            assert summary["model"] == "openrouter/auto-code"
            assert summary["last_reply_model"] == model
    finally:
        await swarm.provider.close()


async def test_service_dispatches_only_the_configured_model(tmp_path):
    settings = Settings(
        tmp_path, tmp_path / "state", openrouter_key="key", model="google/gemini-4-hydrogen"
    )
    swarm = create_app(settings).state.swarm
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "model": "google/gemini-4-hydrogen",
                "id": "receipt",
                "usage": {"prompt_tokens": 32, "completion_tokens": 4, "cost": 0.00013},
                "choices": [{"message": {"content": "Ready."}, "finish_reason": "stop"}],
            },
        )

    await swarm.provider.client.aclose()
    swarm.provider.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    try:
        agent = swarm.create_agent("Builder", "Builder")
        swarm.start_task(agent["id"], "Reply when ready.")
        await swarm.jobs[agent["id"]]
        assert swarm.get_agent(agent["id"])["status"] == "completed"
        assert len(requests) == 1
        assert requests[0].url.host == "openrouter.ai"
        assert json.loads(requests[0].content)["model"] == settings.model
        (row,) = swarm.ledger.records()
        assert row["kind"] == "completion" and row["route"] == "openrouter"
        assert Decimal(row["cost_usd"]) == Decimal("0.00013")
    finally:
        await swarm.close()


def test_recovery_accounts_for_interrupted_selection(tmp_path):
    store = RunStore(tmp_path / "run")
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    store.append(
        "selection_request",
        {
            "request_id": "run:1:selection",
            "kind": "selection",
            "route": "openrouter",
            "model": "decisions/jev",
        },
    )
    ledger.recover_requests(store, "run", "agent")
    ledger.recover_requests(store, "run", "agent")
    (record,) = ledger.records()
    assert record["kind"] == "selection" and record["route"] == "openrouter"
    assert ledger.summary()["complete_cost_usd"] is None


def test_reported_cost_and_selector_specific_rates(tmp_path):
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    reply = ModelReply(
        "classifier",
        "",
        [],
        Usage(1000, 150),
        [],
        "gpt-6-luna",
        raw_usage={"route": "openai", "kind": "selection", "rate_model": "decisions/gpt-6-luna"},
    )
    assert Decimal(ledger.record("run", "a", reply)["cost_usd"]) == Decimal("0.0001")
    routed = replace(reply, id="routed", raw_usage={"route": "openrouter"})
    assert ledger.record("run", "a", routed)["cost_usd"] is None
    assert ledger.summary()["unpriced_calls"] == 1


def test_settings_read_keys_from_multiple_files_in_order(tmp_path, monkeypatch):
    import os

    first = tmp_path / "direct.env"
    second = tmp_path / "router.env"
    first.write_text("OPENAI_API_KEY=first\n")
    second.write_text("OPENAI_API_KEY=second\nOPENROUTER_API_KEY=routed\n")
    monkeypatch.setenv("METACOGNITRON_ENV_FILE", os.pathsep.join((first.name, second.name)))
    settings = Settings.load(tmp_path)
    assert (settings.api_key, settings.openrouter_key) == ("first", "routed")
