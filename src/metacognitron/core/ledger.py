"""Append-only token use and cost records."""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from importlib.resources import files
from pathlib import Path
from threading import RLock
from typing import Any

from .jsonl import LogCorruptionError, append_record, read_records
from .models import ModelReply, Usage
from .provider import OPENROUTER_SEARCH_MAX_CHARACTERS, OPENROUTER_SEARCH_MAX_RESULTS
from .store import RunStore

_MICRO = Decimal("1000000")
_TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_tokens", "output_tokens")
_Scope = tuple[str | None, str | None]
_FileStamp = tuple[int, int, int, int, int]
_RouteReceipts = dict[str | None, dict[tuple[str, str | None], dict[str, Any]]]


@dataclass
class _Totals:
    tokens: dict[str, int] = field(default_factory=lambda: dict.fromkeys(_TOKEN_FIELDS, 0))
    calls: int = 0
    unpriced: int = 0
    cost: Decimal = Decimal("0")

    def add(self, row: dict[str, Any], cost: Decimal | None) -> None:
        self.calls += 1
        for key in _TOKEN_FIELDS:
            self.tokens[key] += row[key] or 0
        if cost is None:
            self.unpriced += 1
        else:
            self.cost += cost


class _ExpenseIndex:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.requests: dict[tuple[str, str], dict[str, Any]] = {}
        self.receipts: dict[tuple[str, bool], _RouteReceipts] = defaultdict(dict)
        self.totals: dict[_Scope, _Totals] = defaultdict(_Totals)

    def add(self, row: dict[str, Any]) -> None:
        agent_id, run_id, request_id = row["agent_id"], row["run_id"], row.get("request_id")
        cost = Decimal(row["cost_usd"]) if row["cost_usd"] is not None else None
        if cost is not None and (not cost.is_finite() or cost < 0):
            raise ValueError("The recorded cost must be a finite, nonnegative number.")
        for scope in ((None, None), (agent_id, None), (None, run_id), (agent_id, run_id)):
            self.totals[scope].add(row, cost)
        if request_id is not None:
            self.requests.setdefault((run_id, request_id), row)
        attempt = row["status"] == "unknown" and "raw_usage" not in row
        route = self.receipts[row["response_id"], attempt].setdefault(row.get("route"), {})
        route.setdefault((run_id, request_id), row)
        self.rows.append(row)


class ExpenseLedger:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        rate_file = files("metacognitron.core").joinpath("rates.json")
        self.rate_data = json.loads(rate_file.read_text(encoding="utf-8"))
        self._lock = RLock()
        self._stamp: _FileStamp | None = None
        self._index = _ExpenseIndex()

    def _log_stamp(self) -> _FileStamp | None:
        try:
            stat = self.path.stat()
        except FileNotFoundError:
            return None
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

    def _refresh(self) -> None:
        stamp = self._log_stamp()
        if stamp == self._stamp:
            return
        index = _ExpenseIndex()
        for row in read_records(self.path):
            try:
                index.add(row)
            except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
                raise LogCorruptionError(
                    f"Invalid expense in {self.path}: {exc} "
                    "The file was kept unchanged. Inspect it before continuing."
                ) from exc
        self._index = index
        self._stamp = stamp

    def _append(self, row: dict[str, Any]) -> dict[str, Any]:
        # Keep the cached row in the same form as the saved JSON.
        encoded = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
        expected_size = (self._stamp[2] if self._stamp else 0) + len(encoded.encode()) + 1
        cached = json.loads(encoded)
        append_record(self.path, row)
        stamp = self._log_stamp()
        if (
            stamp is not None
            and stamp[2] == expected_size
            and (self._stamp is None or stamp[:2] == self._stamp[:2])
        ):
            self._index.add(cached)
            self._stamp = stamp
        else:
            self._refresh()
        return row

    def records(self) -> list[dict[str, Any]]:
        with self._lock:
            self._refresh()
            return deepcopy(self._index.rows)

    def recent_records(self, limit: int) -> list[dict[str, Any]]:
        """Return up to the given number of recent expenses in saved order."""
        if limit < 0:
            raise ValueError("The record limit must be nonnegative.")
        if limit == 0:
            return []
        with self._lock:
            self._refresh()
            return deepcopy(self._index.rows[-limit:])

    def record_for_request(self, run_id: str, request_id: str) -> dict[str, Any] | None:
        """Look up the first saved expense for the request in this run."""
        with self._lock:
            self._refresh()
            return deepcopy(self._index.requests.get((run_id, request_id)))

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
        with self._lock:
            self._refresh()
            for request_id, request in requests.items():
                if (run_id, request_id) in self._index.requests or request_id in rejected:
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

    def input_reserve(
        self, model: str, inputs: int, outputs: int, *, service_tier: str = "default"
    ) -> Decimal | None:
        """Reserve the higher charge for fresh input or a cache write, plus output."""
        name = model.split("/", 1)[-1]
        fresh = self.estimate(name, Usage(inputs, outputs), service_tier=service_tier)
        write = self.estimate(
            name, Usage(inputs, outputs, cache_write_tokens=inputs), service_tier=service_tier
        )
        return None if fresh is None or write is None else max(fresh, write)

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
        full = self.input_reserve(name, combined_inputs, outputs + extra_outputs)
        baseline = self.input_reserve(name, inputs, outputs)
        if full is None or baseline is None:
            raise ValueError(f"No verified search price for model {model}.")
        call_fee = Decimal(self.rate_data["web_search"][route]["per_call_usd"])
        return call_fee + full - baseline

    def record(
        self, run_id: str, agent_id: str, reply: ModelReply, request_id: str | None = None
    ) -> dict[str, Any]:
        with self._lock:
            self._refresh()
            route = (reply.raw_usage or {}).get("route")
            routes = self._index.receipts.get((reply.id, False), {})
            receipts = routes.get(route, {})
            request = (run_id, request_id)
            existing = receipts.get(request)
            if existing is not None:
                return deepcopy(existing)
            # Older receipts can omit the provider. Reuse only a unique request match.
            possible = routes.values() if route is None else (routes.get(None, {}),)
            matches = [rows[request] for rows in possible if request in rows]
            if len(matches) == 1:
                return deepcopy(matches[0])
            row = self._reply_record(run_id, agent_id, reply, request_id)
            if receipts:
                row["unpriced_reason"] = "provider response ID already used by another request"
            elif any(possible):
                row["unpriced_reason"] = "provider route is ambiguous for this response ID"
            else:
                self._price_reply(row, reply)
            return self._append(row)

    def _reply_record(
        self, run_id: str, agent_id: str, reply: ModelReply, request_id: str | None
    ) -> dict[str, Any]:
        usage = reply.usage
        raw = reply.raw_usage or {}
        model = raw.get("rate_model", reply.model)
        source = self.rate_data.get("model_sources", {}).get(model, self.rate_data)
        return {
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

    def _price_reply(self, row: dict[str, Any], reply: ModelReply) -> None:
        usage = reply.usage
        raw = reply.raw_usage or {}
        model = raw.get("rate_model", reply.model)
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
        with self._lock:
            self._refresh()
            routes = self._index.receipts.get((response_id, True), {})
            existing = routes.get(route, {}).get((run_id, request_id))
            if existing is not None:
                return deepcopy(existing)
            return self._append(row)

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
        with self._lock:
            self._refresh()
            totals = self._index.totals.get((agent_id, run_id)) or _Totals()
            result: dict[str, Any] = {
                "calls": totals.calls,
                **totals.tokens,
                "priced_calls": totals.calls - totals.unpriced,
                "unpriced_calls": totals.unpriced,
                "total_usd": str(totals.cost),
                "complete_cost_usd": None if totals.unpriced else str(totals.cost),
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
