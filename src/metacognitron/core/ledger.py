"""Append-only token use and cost records."""

from __future__ import annotations

import csv
import json
from datetime import UTC, datetime
from decimal import Decimal
from importlib.resources import files
from pathlib import Path
from typing import Any

from .jsonl import append_record, read_records
from .models import ModelReply, Usage
from .provider import OPENROUTER_SEARCH_MAX_CHARACTERS, OPENROUTER_SEARCH_MAX_RESULTS
from .store import RunStore

_MICRO = Decimal("1000000")


class ExpenseLedger:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        rate_file = files("metacognitron.core").joinpath("rates.json")
        self.rate_data = json.loads(rate_file.read_text(encoding="utf-8"))

    def records(self) -> list[dict[str, Any]]:
        return read_records(self.path)

    def recover_requests(self, store: RunStore, run_id: str, agent_id: str) -> list[str]:
        """Reconcile saved requests before a restarted process can spend."""
        events = store.events()
        requests = {
            event["payload"]["request_id"]: event["payload"]
            for event in events
            if event["kind"] in {"model_request", "selection_request"}
        }
        replies = {
            event["payload"]["request_id"]: event["payload"]
            for event in events
            if event["kind"] in {"model_reply", "selection_reply"}
        }
        rejected = {
            event["payload"]["request_id"]
            for event in events
            if event["kind"] == "model_request_rejected"
        }
        recorded = {
            row["request_id"]
            for row in self.records()
            if row["run_id"] == run_id and row.get("request_id")
        }
        for request_id, request in requests.items():
            if request_id in recorded or request_id in rejected:
                continue
            if request_id in replies:
                response = replies[request_id]
                self.record(
                    run_id,
                    agent_id,
                    ModelReply(
                        id=response["response_id"],
                        text=response["text"],
                        calls=[],
                        output=response["output"],
                        usage=Usage(**response["usage"]),
                        model=response["model"],
                        status=response["status"],
                        service_tier=response["service_tier"],
                        raw_usage=response.get("raw_usage"),
                    ),
                    request_id,
                )
            else:
                self.record_unknown(
                    run_id,
                    agent_id,
                    request_id,
                    request["model"],
                    "process stopped before usage was saved",
                    request_id,
                    kind=request.get("kind", "completion"),
                    route=request.get("route"),
                )
        return [key for key in requests if key not in replies and key not in rejected]

    def model_rates(self, model: str, on: str | None = None) -> dict[str, str] | None:
        date = on or datetime.now(UTC).date().isoformat()
        promotion = self.rate_data.get("promotions", {}).get(model)
        if promotion and date <= promotion["through"]:
            return promotion["rates"]
        return self.rate_data["models"].get(model)

    def estimate(
        self, model: str, usage: Any, service_tier: str = "default", *, on: str | None = None
    ) -> Decimal | None:
        rates = self.model_rates(model, on)
        if rates is None:
            return None
        if usage.cached_input_tokens + usage.cache_write_tokens > usage.input_tokens:
            return None
        multiplier = self._tier_multiplier(service_tier)
        if multiplier is None:
            return None
        rate = {key: Decimal(value) for key, value in rates.items()}
        if self._long_context(model, usage.input_tokens):
            rate = {
                "input": rate["input"] * 2,
                "cached_input": rate["cached_input"] * 2,
                "cache_write": rate["cache_write"] * 2,
                "output": rate["output"] * Decimal("1.5"),
            }
        rate = {key: value * multiplier for key, value in rate.items()}
        fresh_tokens = usage.input_tokens - usage.cached_input_tokens - usage.cache_write_tokens
        return (
            Decimal(fresh_tokens) * rate["input"]
            + Decimal(usage.cached_input_tokens) * rate["cached_input"]
            + Decimal(usage.cache_write_tokens) * rate["cache_write"]
            + Decimal(usage.output_tokens) * rate["output"]
        ) / _MICRO

    def web_search_reserve(self, route: str, model: str, inputs: int, outputs: int) -> Decimal:
        """Estimate the extra cost of one allowed server search and its model input."""
        if route not in self.rate_data["web_search"]:
            raise ValueError(f"Hosted web search is unavailable on route {route}.")
        name = model.split("/", 1)[-1]
        if route == "openai":
            # The low search setting has no exact token bound. Reserve the search context limit.
            extra_inputs = 128_000
            extra_outputs = 0
        else:
            # OpenRouter can run inference again with the prompt, the call, and the results.
            # A Unicode character can occupy four bytes. Include the result and call framing.
            result_bytes = 4 * OPENROUTER_SEARCH_MAX_RESULTS * OPENROUTER_SEARCH_MAX_CHARACTERS
            extra_inputs = inputs + outputs + result_bytes + 4096
            extra_outputs = outputs
        combined_inputs = inputs + extra_inputs
        # Account for long-context thresholds that the extra results could cross.
        full = self.estimate(name, Usage(combined_inputs, outputs + extra_outputs,
                                         cache_write_tokens=combined_inputs))
        fresh = self.estimate(name, Usage(combined_inputs, outputs + extra_outputs))
        # The ordinary quote already covers the higher of fresh and cache-write input.
        baseline = self.estimate(name, Usage(inputs, outputs))
        write = self.estimate(name, Usage(inputs, outputs, cache_write_tokens=inputs))
        if full is None or fresh is None or baseline is None or write is None:
            raise ValueError(f"No verified search price for model {model}.")
        call_fee = Decimal(self.rate_data["web_search"][route]["per_call_usd"])
        return call_fee + max(full, fresh) - max(baseline, write)

    def record(
        self, run_id: str, agent_id: str, reply: ModelReply, request_id: str | None = None
    ) -> dict[str, Any]:
        for record in self.records():
            if record["response_id"] == reply.id:
                return record
        usage = reply.usage
        raw = reply.raw_usage or {}
        model = raw.get("rate_model", reply.model)
        source = self.rate_data.get("model_sources", {}).get(model, self.rate_data)
        row: dict[str, Any] = {
            "response_id": reply.id,
            "recorded_at": datetime.now(UTC).isoformat(),
            "request_id": request_id,
            "run_id": run_id,
            "agent_id": agent_id,
            "model": reply.model,
            "requested_model": raw.get("requested_model", reply.model),
            "route": raw.get("route"),
            "kind": raw.get("kind", "completion"),
            "service_tier": reply.service_tier,
            "status": reply.status,
            "input_tokens": usage.input_tokens,
            "cached_input_tokens": usage.cached_input_tokens,
            "cache_write_tokens": usage.cache_write_tokens,
            "output_tokens": usage.output_tokens,
            "raw_usage": reply.raw_usage,
            "price_source": source["source"],
            "price_verified_on": source["verified_on"],
            "rates_per_million": None,
            "context_rate": None,
            "cost_usd": None,
            "unpriced_reason": None,
        }
        rate_date = row["recorded_at"][:10]
        rates = self.model_rates(model, rate_date)
        if row["route"] == "openrouter":
            cost = raw.get("cost")
            if isinstance(cost, (str, float, int)) and not isinstance(cost, bool):
                try:
                    charge = Decimal(str(cost))
                except ArithmeticError:
                    charge = Decimal("NaN")
                if charge.is_finite() and charge >= 0:
                    row["cost_usd"] = str(charge)
            row["price_source"] = "OpenRouter usage receipt"
            row["price_verified_on"] = row["recorded_at"][:10]
            if row["cost_usd"] is None:
                row["unpriced_reason"] = "missing or invalid provider charge"
        elif rates is None:
            row["unpriced_reason"] = "unknown model"
        elif usage.cached_input_tokens + usage.cache_write_tokens > usage.input_tokens:
            row["unpriced_reason"] = "input token categories exceed input tokens"
        elif self._tier_multiplier(reply.service_tier) is None:
            row["unpriced_reason"] = "unknown service tier"
        else:
            multiplier = self._tier_multiplier(reply.service_tier)
            assert multiplier is not None
            rate = {key: Decimal(value) for key, value in rates.items()}
            if self._long_context(model, usage.input_tokens):
                rate = {
                    "input": rate["input"] * 2,
                    "cached_input": rate["cached_input"] * 2,
                    "cache_write": rate["cache_write"] * 2,
                    "output": rate["output"] * Decimal("1.5"),
                }
                row["context_rate"] = "long"
            else:
                row["context_rate"] = "short"
            rate = {key: value * multiplier for key, value in rate.items()}
            cost = self.estimate(model, usage, reply.service_tier, on=rate_date)
            if row["route"] == "openai" and "web_search_calls" in raw:
                count = raw["web_search_calls"]
                if type(count) is int and count >= 0:
                    search_rate = self.rate_data["web_search"]["openai"]
                    fee = count * Decimal(search_rate["per_call_usd"])
                    row["web_search_fee_usd"] = str(fee)
                    row["web_search_price_source"] = search_rate["source"]
                    row["web_search_price_verified_on"] = search_rate["verified_on"]
                    if cost is not None:
                        cost += fee
                else:
                    row["unpriced_reason"] = "unknown number of billed web searches"
                    cost = None
            row["rates_per_million"] = {key: str(value) for key, value in rate.items()}
            row["cost_usd"] = (
                str(cost.quantize(Decimal("0.0000000001"))) if cost is not None else None
            )
        append_record(self.path, row)
        return row

    def record_unknown(
        self,
        run_id: str,
        agent_id: str,
        attempt_id: str,
        model: str,
        reason: str,
        request_id: str | None = None,
        *,
        kind: str = "completion",
        route: str | None = None,
    ) -> dict[str, Any]:
        response_id = f"attempt:{attempt_id}"
        for record in self.records():
            if record["response_id"] == response_id:
                return record
        row: dict[str, Any] = {
            "response_id": response_id,
            "recorded_at": datetime.now(UTC).isoformat(),
            "request_id": request_id,
            "run_id": run_id,
            "agent_id": agent_id,
            "model": model,
            "kind": kind,
            "route": route,
            "service_tier": None,
            "status": "unknown",
            "input_tokens": None,
            "cached_input_tokens": None,
            "cache_write_tokens": None,
            "output_tokens": None,
            "price_source": self.rate_data["source"],
            "price_verified_on": self.rate_data["verified_on"],
            "rates_per_million": None,
            "context_rate": None,
            "cost_usd": None,
            "unpriced_reason": f"unknown provider outcome: {reason}",
        }
        append_record(self.path, row)
        return row

    @staticmethod
    def _tier_multiplier(tier: str) -> Decimal | None:
        normalized = tier.lower()
        if normalized in {"", "default", "standard"}:
            return Decimal("1")
        if normalized in {"fast", "priority"}:
            return Decimal("2")
        if normalized in {"flex", "batch"}:
            return Decimal("0.5")
        return None

    def _long_context(self, model: str, input_tokens: int) -> bool:
        return (
            model in self.rate_data["long_context_models"]
            and input_tokens > self.rate_data["long_context_threshold"]
        )

    def summary(self, agent_id: str | None = None, run_id: str | None = None) -> dict[str, Any]:
        rows = [
            row
            for row in self.records()
            if (agent_id is None or row["agent_id"] == agent_id)
            and (run_id is None or row["run_id"] == run_id)
        ]
        known = [Decimal(row["cost_usd"]) for row in rows if row["cost_usd"] is not None]
        unknown = sum(row["cost_usd"] is None for row in rows)
        result: dict[str, Any] = {
            "calls": len(rows),
            "input_tokens": sum(row["input_tokens"] or 0 for row in rows),
            "cached_input_tokens": sum(row["cached_input_tokens"] or 0 for row in rows),
            "cache_write_tokens": sum(row["cache_write_tokens"] or 0 for row in rows),
            "output_tokens": sum(row["output_tokens"] or 0 for row in rows),
            "priced_calls": len(known),
            "unpriced_calls": unknown,
            "total_usd": str(sum(known, Decimal("0"))),
            "complete_cost_usd": None if unknown else str(sum(known, Decimal("0"))),
        }
        if agent_id is not None:
            result["agent_id"] = agent_id
        if run_id is not None:
            result["run_id"] = run_id
        return result

    def export_csv(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        rows = self.records()
        columns = (
            list(dict.fromkeys(key for row in rows for key in row))
            if rows
            else [
                "response_id",
                "recorded_at",
                "request_id",
                "run_id",
                "agent_id",
                "model",
                "service_tier",
                "status",
                "input_tokens",
                "cached_input_tokens",
                "cache_write_tokens",
                "output_tokens",
                "price_source",
                "price_verified_on",
                "rates_per_million",
                "context_rate",
                "cost_usd",
                "unpriced_reason",
            ]
        )
        with target.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=columns)
            writer.writeheader()
            for row in rows:
                writer.writerow(
                    {
                        key: json.dumps(value) if isinstance(value, dict) else value
                        for key, value in row.items()
                    }
                )
        return target
