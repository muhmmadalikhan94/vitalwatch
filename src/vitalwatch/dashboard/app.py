"""Ward dashboard (central station): FastAPI + websockets + a static SPA."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..config import ROOT, Settings
from ..storage import Repository
from ..streaming import Bus
from .hub import LiveHub

log = logging.getLogger("vitalwatch.dashboard")
STATIC = Path(__file__).parent / "static"


class AckRequest(BaseModel):
    by: str = Field(min_length=1, max_length=64)
    note: str = Field(default="", max_length=500)


def create_app(bus: Bus, settings: Settings, repo: Repository, start_consumer: bool = True) -> FastAPI:
    hub = LiveHub()
    stop = threading.Event()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        hub.loop = asyncio.get_running_loop()
        ticker = asyncio.create_task(hub.ticker())
        if start_consumer:
            hub.start_consumer(bus, settings, stop, group_id=f"vitalwatch-dashboard-{uuid.uuid4().hex[:6]}")
        try:
            yield
        finally:
            stop.set()
            ticker.cancel()

    app = FastAPI(title="VitalWatch", version="1.0.0", lifespan=lifespan)
    app.state.hub = hub
    app.state.repo = repo

    @app.middleware("http")
    async def always_revalidate(request, call_next):
        # the page and its assets change together, so browsers must check for a newer copy every time
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith(("/static", "/figures")):
            response.headers["Cache-Control"] = "no-cache"
        return response

    # ------------------------------------------------------------------ pages

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    figures = ROOT / "docs" / "figures"
    if figures.exists():
        app.mount("/figures", StaticFiles(directory=figures), name="figures")

    # -------------------------------------------------------------------- api

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True, "readings": hub.readings, "uptime_s": round(time.time() - hub.started)}

    @app.get("/api/snapshot")
    def snapshot() -> dict:
        return hub.snapshot()

    @app.get("/api/stats")
    def stats() -> dict:
        return {"live": hub.stats(), "store": repo.counts()}

    @app.get("/api/patients/{patient_id}/history")
    def history(patient_id: str, minutes: int = 60) -> dict:
        minutes = max(1, min(minutes, 24 * 60))
        latest = hub.latest.get(patient_id)
        now = latest["ts"] if latest else (hub.sim_now or time.time())
        since = now - minutes * 60
        bucket = 0 if minutes <= 30 else (15 if minutes <= 120 else 60)
        return {
            "patient": hub.patients.get(patient_id, {"patient_id": patient_id}),
            "now": now,
            "since": since,
            "bucket_s": bucket,
            "points": repo.history(patient_id, since, now, bucket),
            "alerts": repo.alerts_for(patient_id, since - 3600),
        }

    @app.get("/api/episodes")
    def episodes(status: str | None = None, patient_id: str | None = None, limit: int = 100) -> list[dict]:
        return repo.episodes(status=status, patient_id=patient_id, limit=min(limit, 500))

    @app.post("/api/episodes/{episode_id}/ack")
    def acknowledge(episode_id: str, body: AckRequest) -> dict:
        ep = repo.acknowledge(episode_id, body.by, body.note)
        if ep is None and episode_id in hub.last_alert:
            # the sink may not have stored it yet - store it now (idempotent) and retry
            repo.upsert_alerts([hub.last_alert[episode_id]])
            ep = repo.acknowledge(episode_id, body.by, body.note)
        if ep is None:
            raise HTTPException(404, "unknown episode")
        hub.acknowledge(episode_id, ep["acknowledged"])
        return ep

    @app.get("/api/audit")
    def audit(limit: int = 100) -> list[dict]:
        return repo.audit_log(limit=min(limit, 1000))

    @app.get("/api/evaluation")
    def evaluation() -> JSONResponse:
        path = settings.reports_dir / "evaluation.json"
        if not path.exists():
            return JSONResponse({"available": False})
        return JSONResponse({"available": True, **json.loads(path.read_text(encoding="utf-8"))})

    @app.get("/api/model")
    def model() -> JSONResponse:
        path = settings.model_dir / "metadata.json"
        if not path.exists():
            return JSONResponse({"available": False})
        meta = json.loads(path.read_text(encoding="utf-8"))
        meta.pop("sweeps", None)
        return JSONResponse({"available": True, **meta})

    # -------------------------------------------------------------- websocket

    @app.websocket("/ws")
    async def ws(socket: WebSocket) -> None:
        await socket.accept()
        q: asyncio.Queue = asyncio.Queue()
        hub.clients.add(q)
        try:
            await socket.send_text(json.dumps(hub.snapshot(), allow_nan=False, default=str))
            while True:
                msg = await q.get()
                await socket.send_text(json.dumps(msg, default=str))
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            hub.clients.discard(q)

    return app
