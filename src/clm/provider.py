"""Provider boundary for model completion calls."""

from typing import Protocol

from .models import ModelReply, ModelRequest


class ToolRejectedError(RuntimeError):
    """A task tool rejected an action before it could have an external effect."""


class ProviderError(RuntimeError):
    """A provider failure with no response usage data and unknown billing."""

    def __init__(self, message: str, attempt_id: str):
        super().__init__(message)
        self.attempt_id = attempt_id


class Provider(Protocol):
    async def complete(self, request: ModelRequest) -> ModelReply: ...
