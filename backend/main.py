import threading
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from pymongo.errors import PyMongoError

from .config import ROOT, load_config
from .geo import grid
from .places import FIELDS, export_response
from .storage import ConfigurationError, MongoStore
from .worker import WorkerManager


class JobRequest(BaseModel):
    name: str = Field(default="Mosque survey", max_length=100)
    polygon: list[tuple[float, float]]
    size: int = Field(default=500, ge=100, le=5000)
    keywords: list[str] = Field(default=["mosque", "masjid", "মসজিদ"], min_length=1, max_length=8)
    mode: Literal["google", "demo"] = "google"


class ReviewRequest(BaseModel):
    status: Literal["pending", "verified"]


def plan(req):
    keys = list(dict.fromkeys(keyword.strip() for keyword in req.keywords if keyword.strip()))
    if not keys or any(len(keyword) > 80 for keyword in keys):
        raise HTTPException(400, "Use one or more keywords of up to 80 characters.")
    try:
        return keys, grid(req.polygon, req.size, len(keys))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


def create_app(store_factory=MongoStore.connect):
    @asynccontextmanager
    async def lifespan(app):
        load_config()
        app.state.store = None
        app.state.workers = WorkerManager()
        try:
            yield
        finally:
            app.state.workers.close()
            if app.state.store is not None:
                app.state.store.close()

    app = FastAPI(title="GeoScraper", lifespan=lifespan)
    connect_lock = threading.Lock()

    def database():
        with connect_lock:
            if app.state.store is None:
                try:
                    app.state.store = store_factory()
                except ConfigurationError as error:
                    raise HTTPException(503, str(error)) from None
                except (ValueError, PyMongoError):
                    raise HTTPException(503, "Could not connect to MongoDB. Check the URI, database permissions and network access.") from None
            return app.state.store

    @app.exception_handler(PyMongoError)
    def database_error(_request: Request, _error: PyMongoError):
        return JSONResponse(status_code=503, content={"detail": "MongoDB is unavailable. Check the connection and try again."})

    def survey(jid: str, db=Depends(database)):
        workspace = db.for_job(jid)
        job = workspace.get_job(jid)
        if job is None:
            raise HTTPException(404, "Survey not found.")
        return workspace, job

    @app.get("/api/jobs")
    def list_jobs(db=Depends(database)):
        local_job = app.state.workers.local_job()
        return [dict(job, local_worker=job["id"] == local_job) for job in db.list_jobs()]

    @app.post("/api/estimate")
    def estimate(req: JobRequest):
        keys, cells = plan(req)
        return {"cells": len(cells), "queries": len(cells) * len(keys), "centers": cells}

    @app.post("/api/jobs")
    def create(req: JobRequest, db=Depends(database)):
        keys, cells = plan(req)
        settings = {**req.model_dump(mode="json"), "keywords": keys}
        tasks = [{"lat": lat, "lng": lng, "keyword": key, "done": False} for lat, lng in cells for key in keys]
        return db.workspaces[req.mode].create_job(settings, tasks)

    @app.get("/api/jobs/{jid}")
    def job(selected=Depends(survey)):
        return selected[1]

    @app.post("/api/jobs/{jid}/{action}")
    def action(jid: str, action: Literal["resume", "pause", "stop"], selected=Depends(survey)):
        workspace, _ = selected
        if action == "resume":
            error = app.state.workers.start(workspace, jid)
            if error:
                raise HTTPException(409, error)
        elif not workspace.request_stop(jid, "pausing" if action == "pause" else "stopping"):
            raise HTTPException(409, "Survey is no longer running.")
        return {"ok": True}

    @app.get("/api/jobs/{jid}/places")
    def places(jid: str, offset: int = 0, limit: int = 100, selected=Depends(survey)):
        workspace, _ = selected
        return workspace.survey_places(jid, max(0, offset), min(max(limit, 1), 500))

    @app.patch("/api/jobs/{jid}/places/{place_id}")
    def review(jid: str, place_id: str, req: ReviewRequest, selected=Depends(survey)):
        workspace, _ = selected
        if not workspace.review(jid, place_id, req.status):
            raise HTTPException(404, "Result not found in this survey.")
        return {"ok": True}

    @app.delete("/api/jobs/{jid}/places/{place_id}")
    def delete(jid: str, place_id: str, selected=Depends(survey)):
        workspace, _ = selected
        if not workspace.review(jid, place_id, "deleted"):
            raise HTTPException(404, "Result not found in this survey.")
        return {"ok": True}

    @app.get("/api/jobs/{jid}/export/{fmt}")
    def export(jid: str, fmt: str, selected=Depends(survey)):
        workspace, job = selected
        with workspace.survey_places(jid) as rows:
            return export_response(rows, fmt, f"geoscraper-{job['mode']}-{jid}")

    @app.get("/api/export/verified/{fmt}")
    def export_verified(fmt: str, db=Depends(database)):
        with db.workspaces["google"].verified() as rows:
            return export_response(rows, fmt, "geoscraper-verified-mosques",
                                   FIELDS + ["category", "reviewed_at"])

    dist = ROOT / "frontend" / "dist"
    if (dist / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/")
        def index():
            return FileResponse(dist / "index.html")
    else:
        @app.get("/")
        def index():
            return {"message": "Build the GeoScraper frontend first (npm ci && npm run build)."}

    return app


app = create_app()
