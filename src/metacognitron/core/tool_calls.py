"""Build tool definitions and check the model and host parts of each exchange."""

import json
from importlib.resources import files
from typing import Any

from .models import ModelReply
from .provider import ToolSet


def tool_definitions(
    tools: ToolSet | None, *, request_search: bool = False
) -> list[dict[str, Any]]:
    definitions = [
        {
            "type": "function",
            "name": "read_context",
            "description": (
                "Read the working Markdown and revision. "
                "Both are already included in the current request."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
            "strict": True,
        },
        {
            "type": "function",
            "name": "edit_context",
            "description": (
                "Use the current revision. For full replacement set content and leave "
                "old_text and new_text null. For an exact edit set content to null and "
                "supply old_text and new_text. Set replace_all only for repeated matches."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "content": {"type": ["string", "null"]},
                    "old_text": {"type": ["string", "null"]},
                    "new_text": {"type": ["string", "null"]},
                    "replace_all": {"type": "boolean"},
                    "expected_revision": {"type": "integer", "minimum": 0},
                },
                "required": [
                    "content",
                    "old_text",
                    "new_text",
                    "replace_all",
                    "expected_revision",
                ],
                "additionalProperties": False,
            },
            "strict": True,
        },
        {
            "type": "function",
            "name": "read_artifact",
            "description": "Read a saved tool output by reference and range.",
            "parameters": {
                "type": "object",
                "properties": {
                    "reference": {"type": "string"},
                    "offset": {"type": "integer", "minimum": 0},
                    "limit": {"type": "integer", "minimum": 0, "maximum": 12000},
                },
                "required": ["reference", "offset", "limit"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    ]
    if tools is not None:
        definitions.extend(tools.definitions())
    if request_search:
        definitions.append({
            "type": "function",
            "name": "request_web_search",
            "description": files("metacognitron.core").joinpath(
                "prompts/request-web-search.md"
            ).read_text().strip(),
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "minLength": 1}},
                "required": ["query"],
                "additionalProperties": False,
            },
            "strict": True,
        })
    names = [tool["name"] for tool in definitions]
    if len(names) != len(set(names)):
        raise ValueError("Tool names must be unique across host and context tools.")
    return definitions


def validate_reply_calls(reply: ModelReply) -> None:
    calls = {call.id: call for call in reply.calls}
    if len(calls) != len(reply.calls) or any(
        not call.id or not call.name for call in reply.calls
    ):
        raise ValueError("Tool calls need unique, nonempty IDs and names.")
    native_calls: set[str] = set()
    for item in reply.output:
        if item.get("type") == "function_call_output":
            raise ValueError("A model reply cannot contain a host tool result.")
        if item.get("type") not in {"function_call", "tool_call"}:
            continue
        call_id = item.get("call_id")
        if call_id not in calls or call_id in native_calls:
            raise ValueError("Native tool calls must match the parsed calls exactly once.")
        if item.get("name") != calls[call_id].name:
            raise ValueError("Native and parsed tool names do not match.")
        try:
            arguments = json.loads(item["arguments"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Native tool arguments must be valid JSON.") from exc
        if arguments != calls[call_id].arguments:
            raise ValueError("Native and parsed tool arguments do not match.")
        native_calls.add(call_id)


def validate_tail(tail: list[dict[str, Any]]) -> None:
    calls: set[str] = set()
    results: set[str] = set()
    for item in tail:
        kind = item.get("type")
        call_id = item.get("call_id")
        if kind in {"function_call", "tool_call"}:
            if not call_id or call_id in calls:
                raise ValueError("Tool call IDs in the request tail must be unique.")
            calls.add(str(call_id))
        elif kind == "function_call_output":
            if not call_id or call_id in results:
                raise ValueError("Tool result IDs in the request tail must be unique.")
            if str(call_id) not in calls:
                raise ValueError("A tool result must follow its matching call.")
            results.add(str(call_id))
    if calls != results:
        raise ValueError("Every request-tail tool call must have exactly one result.")
