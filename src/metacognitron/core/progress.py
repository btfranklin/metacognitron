"""Recognize repeated evidence without running commands or storing their contents."""

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from .models import ToolCall

_READS = {
    "read_artifact",
    "read_file",
    "list_files",
    "search_files",
    "read_context",
    "read_team",
    "read_shared_context",
    "read_agent_artifact",
    "run_command",
}


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:24]


@dataclass(frozen=True)
class Observation:
    tool: str
    key: str
    result: str
    lines: list[str]

    def matches(self, other: "Observation") -> bool:
        if self.tool != other.tool:
            return False
        if self.key == other.key:
            return self.result == other.result
        if self.tool != "run_command":
            return False
        # A reordered inspection can give substantially the same long output.
        # A common exit status or a few lines of boilerplate are insufficient.
        left, right = set(self.lines), set(other.lines)
        return min(len(left), len(right)) >= 8 and (len(left & right) >= 0.8 * len(left | right))


@dataclass
class ProgressWatch:
    recent: list[Observation] = field(default_factory=list)
    pending: str | None = None
    warned: bool = False

    def reset(self) -> None:
        self.recent.clear()
        self.pending = None
        self.warned = False

    def observe(self, call: ToolCall, result: str) -> None:
        rejected = call.name == "edit_context" and result.startswith("Edit rejected:")
        if not rejected and call.name not in _READS:
            self.reset()
            return

        arguments = call.arguments
        if call.name == "read_artifact":
            # A larger requested limit can still return exactly the same page.
            arguments = {
                "reference": arguments.get("reference"),
                "offset": arguments.get("offset", 0),
            }
        key = _digest(json.dumps(arguments, sort_keys=True))
        lines: list[str] = []
        if call.name == "run_command":
            lines = sorted(
                {
                    _digest(line.strip())
                    for line in result[:12000].splitlines()
                    if len(line.strip()) >= 8
                }
            )[:64]
        item = Observation(call.name, key, _digest(result), lines)
        self.recent.append(item)
        self.recent = self.recent[-6:]
        history = self.recent

        repeated = len(history) >= 3 and all(item.matches(x) for x in history[-3:-1])
        alternating = len(history) == 6 and all(
            history[i].matches(history[i - 2]) for i in range(2, 6)
        )
        # Reading a shell result back through its artifact is still one inspection.
        reread = (
            len(history) >= 3
            and item.tool == "run_command"
            and history[-2].tool == "read_artifact"
            and history[-2].result == history[-3].result
            and item.matches(history[-3])
        )
        repeated_page = (
            item.tool == "read_artifact"
            and len(result) >= 100
            and sum(item.matches(x) for x in history) >= 3
        )
        reason = None
        if rejected and len(history) >= 2 and history[-2].tool == "edit_context":
            reason = "rejected_edits"
        elif repeated or alternating or reread or repeated_page:
            reason = "repeated_inspection"
        self.pending = None if self.warned else reason
        if not reason:
            self.warned = False

    @classmethod
    def restore(cls, state: dict[str, Any]) -> "ProgressWatch":
        return cls(
            [Observation(**item) for item in state.get("recent", [])],
            state.get("pending"),
            state.get("warned", False),
        )
