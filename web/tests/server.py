"""Serve an isolated browser fixture without credentials or provider requests."""

import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import uvicorn

from metacognitron.core import Context, ModelReply, RunStore, ToolCall, Usage
from metacognitron.swarm.api import create_app
from metacognitron.swarm.settings import Settings


class OfflineReader:
    """Read one file, keep the rule, and finish the task."""

    def __init__(self):
        self.calls = iter([
            ToolCall("file", "read_file", {"path": "rules.txt", "start_line": 1, "line_count": 1}),
            ToolCall("edit", "edit_context", {
                "expected_revision": 1, "content": "Touching a wall ends the game.",
            }),
        ])

    async def complete(self, request):
        call = next(self.calls, None)
        return ModelReply(
            str(uuid4()), "Checked the rule.", [call] if call else [], Usage(80, 20), [], request.model
        )


with TemporaryDirectory(prefix="metacognitron-browser-") as directory:
    root = Path(directory)
    settings = Settings(
        workspace=root / "workspace",
        state_dir=root / "state",
        web_dist=Path(__file__).resolve().parents[1] / "dist",
    )
    reader = OfflineReader() if "--reader" in sys.argv else None
    app = create_app(settings, reader, use_configured_provider=False)
    if reader:
        (settings.workspace / "rules.txt").write_text("Touching a wall ends the game.")
        if "--empty" not in sys.argv:
            app.state.swarm.create_agent("Vega", "Builder")
    elif "--empty" not in sys.argv:
        swarm = app.state.swarm
        agent = swarm.create_agent("Atlas", "Builder")
        owner = swarm._agent(agent["id"])
        owner.current.update(run_id="browser-fixture", root_run_id="browser-fixture",
                             status="completed", task="Inspect saved evidence")
        swarm.records.save_agent(owner)
        agent = owner.snapshot()
        store = RunStore(settings.state_dir / "runs" / agent["run_id"])
        store.save_checkpoint({"context": Context(agent["task"]).snapshot()})
        store.save_artifact("A" * 12000 + "🛰" * 12000 + "C" * 12000 + "End 🌙")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        print(f"BROWSER_TEST_URL=http://127.0.0.1:{listener.getsockname()[1]}", flush=True)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", timeout_graceful_shutdown=1))
        server.run(sockets=[listener])
