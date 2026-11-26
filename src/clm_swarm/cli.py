"""Start the local service."""

import argparse

import uvicorn

from .api import create_app
from .settings import Settings


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local CLM coding swarm.")
    parser.add_argument("command", choices=["serve"], nargs="?", default="serve")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    settings = Settings.load()
    uvicorn.run(
        create_app(settings), host="127.0.0.1", port=args.port, timeout_graceful_shutdown=3
    )
