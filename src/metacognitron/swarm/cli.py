"""Start the local service."""

import argparse
import hashlib
import sys
import tempfile
from pathlib import Path

import httpx

from metacognitron.core import tokenizer

from .settings import Settings


def prepare_tokenizer() -> None:
    """Populate the same verified cache that the offline engine reads."""
    path = tokenizer.cache_path()
    if path is None:
        return
    try:
        if tokenizer.tokenizer_cached():
            return
        response = httpx.get(tokenizer.URL, timeout=10)
        response.raise_for_status()
        if hashlib.sha256(response.content).hexdigest() != tokenizer.SHA256:
            raise ValueError("Tokenizer checksum mismatch.")
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as staging:
            data = Path(staging) / path.name
            data.write_bytes(response.content)
            data.replace(path)
    except (OSError, ValueError, httpx.HTTPError) as error:
        print(f"Tokenizer unavailable. Using byte counts. {error}", file=sys.stderr)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local Metacognitron workbench.")
    parser.add_argument("command", choices=["serve"], nargs="?", default="serve")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    try:
        import uvicorn

        from .api import create_app
    except ModuleNotFoundError as exc:
        if exc.name in {"fastapi", "uvicorn", "pydantic"}:
            parser.exit(2, "Install metacognitron[workbench] to start the service.\n")
        raise

    settings = Settings.load()
    if settings.api_key or settings.google_key or settings.openrouter_key:
        prepare_tokenizer()
    uvicorn.run(
        create_app(settings), host="127.0.0.1", port=args.port, timeout_graceful_shutdown=3
    )
