"""Load application settings without copying credentials."""

import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from dotenv import dotenv_values


@dataclass
class Settings:
    workspace: Path
    state_dir: Path
    model: str = "gpt-6.1-sol"
    api_key: str = field(default="", repr=False)
    organization: str | None = None
    base_url: str = "https://api.openai.com/v1"
    context_tokens: int = 24000
    output_tokens: int = 4096
    agent_budget: Decimal = Decimal("2")
    swarm_budget: Decimal = Decimal("10")
    max_agents: int = 8
    max_calls: int = 80
    allow_shell: bool = False
    web_dist: Path = Path("web/dist")

    @classmethod
    def load(cls, root: Path | None = None) -> "Settings":
        root = (root or Path.cwd()).resolve()
        config = {**dotenv_values(root / ".env"), **os.environ}
        credentials: dict[str, str | None] = {}
        source = config.get("CLM_ENV_FILE")
        if source:
            path = Path(source).expanduser()
            if not path.is_absolute():
                path = root / path
            if not path.is_file():
                raise ValueError(f"Credential file is not readable: {path}")
            credentials = dict(dotenv_values(path))

        def value(name: str, default: str) -> str:
            return str(config.get(name) or default)

        settings = cls(
            workspace=(root / value("CLM_WORKSPACE", "workspace")).resolve(),
            state_dir=(root / value("CLM_STATE_DIR", ".clm")).resolve(),
            model=value("CLM_MODEL", "gpt-6.1-sol"),
            api_key=str(credentials.get("OPENAI_API_KEY") or config.get("OPENAI_API_KEY") or ""),
            organization=credentials.get("OPENAI_ORG_ID") or config.get("OPENAI_ORG_ID"),
            base_url=value("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            context_tokens=int(value("CLM_CONTEXT_TOKENS", "24000")),
            output_tokens=int(value("CLM_OUTPUT_TOKENS", "4096")),
            agent_budget=Decimal(value("CLM_AGENT_BUDGET_USD", "2")),
            swarm_budget=Decimal(value("CLM_SWARM_BUDGET_USD", "10")),
            max_agents=int(value("CLM_MAX_AGENTS", "8")),
            max_calls=int(value("CLM_MAX_CALLS", "80")),
            allow_shell=value("CLM_ALLOW_SHELL", "false").lower() == "true",
            web_dist=root / "web" / "dist",
        )
        if settings.context_tokens < 2048 or not 256 <= settings.output_tokens:
            raise ValueError(
                "The context budget must be at least 2048. Output must be at least 256."
            )
        if settings.output_tokens >= settings.context_tokens:
            raise ValueError("Output reserve must be smaller than the context budget.")
        if settings.agent_budget <= 0 or settings.swarm_budget <= 0:
            raise ValueError("Cost budgets must be positive.")
        if not 1 <= settings.max_agents <= 32:
            raise ValueError("The agent limit must be between 1 and 32.")
        return settings
