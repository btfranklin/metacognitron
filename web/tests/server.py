"""Serve an isolated browser fixture without credentials or provider requests."""

import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn

from metacognitron.core import Context, RunStore
from metacognitron.swarm.api import create_app
from metacognitron.swarm.settings import Settings

with TemporaryDirectory(prefix="metacognitron-browser-") as directory:
    root = Path(directory)
    settings = Settings(
        workspace=root / "workspace",
        state_dir=root / "state",
        web_dist=Path(__file__).resolve().parents[1] / "dist",
    )
    app = create_app(settings, use_configured_provider=False)
    if "--empty" not in sys.argv:
        swarm = app.state.swarm
        agent = swarm.create_agent("Atlas", "Builder")
        agent.update(run_id="browser-fixture", status="completed", task="Inspect saved evidence")
        swarm.records.save_agent(agent)
        store = RunStore(settings.state_dir / "runs" / agent["run_id"])
        store.save_checkpoint({"context": Context(agent["task"]).snapshot()})
        store.save_artifact("A" * 12000 + "🛰" * 12000 + "C" * 12000 + "End 🌙")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        print(f"BROWSER_TEST_URL=http://127.0.0.1:{listener.getsockname()[1]}", flush=True)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", timeout_graceful_shutdown=1))
        server.run(sockets=[listener])
