"""Read the supported workers and their assignment criteria."""

from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

import yaml


@dataclass(frozen=True)
class WorkerProfile:
    use_when: str
    context_tokens: int
    search_routes: tuple[str, ...]


def load_catalog(path: Path | None) -> dict[str, WorkerProfile]:
    source = path or files("metacognitron.swarm").joinpath("model-catalog.yaml")
    catalog = yaml.safe_load(source.read_text(encoding="utf-8"))
    if not isinstance(catalog, dict) or not catalog:
        raise ValueError("The model catalog needs at least one provider.")
    profiles = {}
    for provider, models in catalog.items():
        if not isinstance(models, dict) or not models:
            raise ValueError(f"Add worker models for {provider}.")
        for name, entry in models.items():
            model = f"{provider}/{name}"
            if not isinstance(entry, dict):
                raise ValueError(f"Add a valid catalog profile for {model}.")
            description = entry.get("use_when")
            context = entry.get("context_tokens")
            routes = entry.get("search_routes")
            evidence = entry.get("evidence")
            reviewed = entry.get("reviewed_on")
            if not (
                isinstance(description, str)
                and description.strip()
                and type(context) is int and context > 0
                and isinstance(routes, list)
                and all(route in ("openai", "openrouter") for route in routes)
                and isinstance(evidence, list)
                and evidence
                and all(isinstance(url, str) and url.startswith("https://") for url in evidence)
                and isinstance(reviewed, str)
                and reviewed.strip()
            ):
                raise ValueError(f"Add a valid catalog profile for {model}.")
            profiles[model] = WorkerProfile(description, context, tuple(routes))
    return profiles
