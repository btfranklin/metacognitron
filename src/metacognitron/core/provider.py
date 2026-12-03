"""Provider boundary for model completion calls."""

from typing import Any, Protocol

from .models import ModelReply, ModelRequest

# These bounds apply to both the search request and its expense reservation.
OPENROUTER_SEARCH_MAX_RESULTS = 5
OPENROUTER_SEARCH_MAX_CHARACTERS = 2000


class ToolRejectedError(RuntimeError):
    """A task tool rejected an action before it could have an external effect."""


class ProviderError(RuntimeError):
    """A provider failure with no response usage data and unknown billing."""

    def __init__(self, message: str, attempt_id: str):
        super().__init__(message)
        self.attempt_id = attempt_id


class Provider(Protocol):
    async def complete(self, request: ModelRequest) -> ModelReply: ...


class ToolSet(Protocol):
    """Functions that the host application makes available to one agent."""

    def definitions(self) -> list[dict[str, Any]]:
        """Return function schemas with unique names."""
        ...

    async def execute(self, name: str, arguments: dict[str, Any], call_id: str) -> object:
        """Validate the arguments and permissions before performing the action."""
        ...
