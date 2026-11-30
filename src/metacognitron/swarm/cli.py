"""Start the local service."""

import argparse

from .settings import Settings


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
    uvicorn.run(
        create_app(settings), host="127.0.0.1", port=args.port, timeout_graceful_shutdown=3
    )
