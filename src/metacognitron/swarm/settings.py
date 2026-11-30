"""Load application settings without copying credentials."""

import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from dotenv import dotenv_values

DEFAULT_WORKER_MODELS = (
    "openai/gpt-6.2-sol",
    "openai/gpt-6.2-astra",
    "openai/gpt-6.1-terra",
    "openai/gpt-6-luna",
    "google/gemini-4-hydrogen",
    "google/gemini-4-neon",
    "google/gemini-4-argon",
    "google/gemini-4-carbon",
    "anthropic/claude-fable-5.2",
    "anthropic/claude-opus-5.5",
    "anthropic/claude-sonnet-5.5",
    "anthropic/claude-haiku-5.5",
    "mistralai/mistral-large-4-0",
    "moonshotai/kimi-k3.1-pro",
    "z-ai/glm-5.3",
    "deepseek/deepseek-v4.1-flash-1017",
)


@dataclass
class Settings:
    workspace: Path
    state_dir: Path
    model: str = "gpt-6.2-sol"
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

    routing_policy: str = "fixed"
    candidates: tuple[str, ...] = DEFAULT_WORKER_MODELS
    model_catalog: Path | None = None
    google_selector_model: str = "gemini-4-hydrogen"
    auto_code_models: tuple[str, ...] = ()
    google_key: str = field(default="", repr=False)
    openrouter_key: str = field(default="", repr=False)

    @classmethod
    def load(cls, root: Path | None = None) -> "Settings":
        root = (root or Path.cwd()).resolve()
        config = {**dotenv_values(root / ".env"), **os.environ}
        credentials: dict[str, str | None] = {}
        source = config.get("METACOGNITRON_ENV_FILE")
        if source:
            for name in source.split(os.pathsep):
                path = (root / Path(name).expanduser()).resolve()
                if not path.is_file():
                    raise ValueError(f"Credential file is not readable: {path}")
                for key, entry in dotenv_values(path).items():
                    if entry:
                        credentials.setdefault(key, entry)

        def value(name: str, default: str) -> str:
            return str(config.get(name) or default)

        def credential(*names: str) -> str:
            return next(
                (str(v) for name in names if (v := credentials.get(name) or config.get(name))), ""
            )

        settings = cls(
            workspace=(root / value("METACOGNITRON_WORKSPACE", "workspace")).resolve(),
            state_dir=(root / value("METACOGNITRON_STATE_DIR", ".metacognitron")).resolve(),
            model=value("METACOGNITRON_MODEL", "gpt-6.2-sol"),
            api_key=credential("OPENAI_API_KEY"),
            google_key=credential("GEMINI_API_KEY", "GOOGLE_API_KEY"),
            openrouter_key=credential("OPENROUTER_API_KEY"),
            model_catalog=(root / value("METACOGNITRON_MODEL_CATALOG", "")).resolve()
            if config.get("METACOGNITRON_MODEL_CATALOG")
            else None,
            google_selector_model=value("METACOGNITRON_GOOGLE_SELECTOR_MODEL", "gemini-4-hydrogen"),
            auto_code_models=tuple(
                m.strip()
                for m in value("METACOGNITRON_AUTO_CODE_MODELS", "").split(",")
                if m.strip()
            ),
            routing_policy=value("METACOGNITRON_ROUTING_POLICY", "fixed"),
            candidates=tuple(
                dict.fromkeys(
                    model.strip()
                    for model in value(
                        "METACOGNITRON_CANDIDATES", ",".join(DEFAULT_WORKER_MODELS)
                    ).split(",")
                    if model.strip()
                )
            ),
            organization=credentials.get("OPENAI_ORG_ID") or config.get("OPENAI_ORG_ID"),
            base_url=value("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            context_tokens=int(value("METACOGNITRON_CONTEXT_TOKENS", "24000")),
            output_tokens=int(value("METACOGNITRON_OUTPUT_TOKENS", "4096")),
            agent_budget=Decimal(value("METACOGNITRON_AGENT_BUDGET_USD", "2")),
            swarm_budget=Decimal(value("METACOGNITRON_SWARM_BUDGET_USD", "10")),
            max_agents=int(value("METACOGNITRON_MAX_AGENTS", "8")),
            max_calls=int(value("METACOGNITRON_MAX_CALLS", "80")),
            allow_shell=value("METACOGNITRON_ALLOW_SHELL", "false").lower() == "true",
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
