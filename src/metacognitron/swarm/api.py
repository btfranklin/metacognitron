"""HTTP controls, state snapshots, and live scene events."""

import asyncio
import json
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from metacognitron.core import RunStore

from .missions import evidence, history, missions
from .routing import ModelRoutes
from .settings import Settings
from .summaries import install_summaries
from .swarm import Swarm


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AgentBody(Body):
    name: str = Field(min_length=1, max_length=48)
    role: str = Field(default="Builder", max_length=80)


class TextBody(Body):
    text: str = Field(min_length=1, max_length=24000)


class TaskBody(TextBody):
    model: str | None = Field(default=None, min_length=1, max_length=200)
    web_search: bool = False
    max_calls: int | None = Field(default=None, ge=1, strict=True)
    max_cost_usd: Decimal | None = Field(default=None, gt=0)


class MessageBody(TextBody):
    expected_run_id: str | None


class ControlBody(Body):
    action: str
    expected_run_id: str | None


class WorkspaceBody(Body):
    path: str = Field(min_length=1)
    allow_shell: bool = False


class SharedBody(Body):
    key: str = Field(min_length=1, max_length=120)
    text: str = Field(max_length=24000)
    revision: int = Field(ge=0)


def create_app(
    settings: Settings | None = None, provider: Any = None, use_configured_provider: bool = True
) -> FastAPI:
    settings = settings or Settings.load()
    if (
        provider is None
        and use_configured_provider
        and any((settings.api_key, settings.google_key, settings.openrouter_key))
    ):
        provider = ModelRoutes(settings)
    swarm = Swarm(settings, provider)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        await swarm.close()

    app = FastAPI(title="Metacognitron", lifespan=lifespan)
    app.state.swarm = swarm
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
    )

    @app.middleware("http")
    async def local_controls(request: Request, call_next: Any):
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            if origin:
                try:
                    parsed = urlparse(origin)
                    allowed = (
                        parsed.hostname in {"127.0.0.1", "localhost", "testserver"}
                        and parsed.scheme in {"http", "https"}
                        and parsed.port in {request.url.port, 5173}
                    )
                except ValueError:
                    allowed = False
                if not allowed:
                    return JSONResponse(
                        {"detail": "Use the local application to change swarm state."},
                        status_code=403,
                    )
            if not request.headers.get("content-type", "").startswith("application/json"):
                return JSONResponse(
                    {"detail": "Send application/json for control requests."}, status_code=415
                )
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ValueError)
    async def value_error(request: Request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(KeyError)
    async def key_error(request: Request, exc: KeyError):
        return JSONResponse({"detail": str(exc).strip("'")}, status_code=404)

    @app.get("/api/state")
    async def state():
        return swarm.state()

    @app.get("/api/missions")
    async def list_missions():
        return {"missions": missions(swarm)}

    @app.get("/api/missions/{mission_id}/history")
    async def mission_history(
        mission_id: str,
        before: int | None = Query(default=None, ge=1, le=2**63 - 1),
        limit: int = Query(default=50, ge=1, le=200),
    ):
        return history(swarm, mission_id, before=before, limit=limit)

    @app.get("/api/missions/{mission_id}/evidence/{event_id}")
    async def mission_evidence(mission_id: str, event_id: int):
        if not 0 < event_id < 2**63:
            raise KeyError("Invalid event ID.")
        return await evidence(swarm, mission_id, event_id)

    summary_expenses = install_summaries(app, swarm)

    def require_run(agent_id: str, expected_run_id: str | None) -> None:
        if swarm.get_agent(agent_id)["run_id"] != expected_run_id:
            raise HTTPException(409, "The agent run changed. Open this action again.")

    @app.post("/api/agents", status_code=201)
    async def create_agent(body: AgentBody):
        return swarm.create_agent(body.name, body.role)

    @app.post("/api/agents/{agent_id}/task")
    async def task(agent_id: str, body: TaskBody):
        swarm.start_task(
            agent_id,
            body.text,
            model=body.model,
            web_search=body.web_search,
            max_calls=body.max_calls,
            max_cost_usd=body.max_cost_usd,
        )
        return swarm.get_agent(agent_id)

    @app.post("/api/agents/{agent_id}/message")
    async def message(agent_id: str, body: MessageBody):
        require_run(agent_id, body.expected_run_id)
        swarm.send_user_message(agent_id, body.text)
        return swarm.get_agent(agent_id)

    @app.post("/api/agents/{agent_id}/control")
    async def control(agent_id: str, body: ControlBody):
        require_run(agent_id, body.expected_run_id)
        swarm.control(agent_id, body.action)
        return swarm.get_agent(agent_id)

    @app.get("/api/agents/{agent_id}/context")
    async def context(agent_id: str):
        return swarm.context(agent_id)

    @app.get("/api/agents/{agent_id}/artifacts/{reference}")
    async def artifact(agent_id: str, reference: str, offset: int = 0, limit: int = 12000):
        if offset < 0 or not 1 <= limit <= 64000:
            raise ValueError("Use a nonnegative offset and a limit from 1 to 64000.")
        agent = swarm.get_agent(agent_id)
        if not agent["run_id"]:
            raise HTTPException(404, "This agent has no saved outputs.")
        store = RunStore(settings.state_dir / "runs" / agent["run_id"])
        try:
            page = store.read_artifact(reference, offset, limit + 1)
            text = page[:limit]
            return {
                "reference": reference,
                "offset": offset,
                "text": text,
                "next_offset": offset + len(text),
                "eof": len(page) <= limit,
            }
        except FileNotFoundError as exc:
            raise HTTPException(404, "Saved output was not found.") from exc

    @app.get("/api/expenses")
    async def expenses(limit: int | None = Query(default=None, ge=0, le=200)):
        agents = swarm.ledger.summary()
        summaries = summary_expenses(agents, limit)
        records = swarm.ledger.records() if limit is None else swarm.ledger.recent_records(limit)
        return {
            "summary": agents,
            "records": records,
            "summary_expenses": {"summary": summaries["summary"], "records": summaries["records"]},
            "combined_usd": summaries["combined_usd"],
        }

    @app.get("/api/expenses.csv")
    async def expense_csv():
        path = swarm.ledger.export_csv(settings.state_dir / "exports" / "expenses.csv")
        return FileResponse(path, media_type="text/csv", filename="metacognitron-expenses.csv")

    @app.post("/api/workspace")
    async def workspace(body: WorkspaceBody):
        swarm.workspace(body.path, body.allow_shell)
        return swarm.state()

    @app.post("/api/shared")
    async def shared(body: SharedBody):
        entry = swarm.records.share(body.key, body.text, "user", body.revision)
        swarm.emit("shared.write", None, f"User updated {body.key}", {"entry": entry})
        return entry

    @app.get("/api/events")
    async def events(request: Request):
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        swarm.queues.add(queue)

        async def stream():
            try:
                yield f"event: state\ndata: {json.dumps(swarm.state())}\n\n"
                while not await request.is_disconnected():
                    try:
                        event = await asyncio.wait_for(queue.get(), 12)
                        yield f"event: {event['type']}\ndata: {json.dumps(event['data'])}\n\n"
                    except TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                swarm.queues.discard(queue)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
        )

    if settings.web_dist.is_dir():
        app.mount("/", StaticFiles(directory=settings.web_dist, html=True), name="interface")
    else:

        @app.get("/")
        async def unbuilt_interface():
            return JSONResponse(
                {"detail": "Build the interface with npm --prefix web run build."}, status_code=503
            )

    return app
