"""Dashboard API + static UI.   uvicorn regenerix.api.app:app --port 8000"""

from __future__ import annotations

import hmac
import io
import json
import logging
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import __version__, metrics
from ..config import REPO_ROOT, Settings, get_settings
from ..llm import ProviderNotConfigured, available_providers
from .store import RunStore

WEB_DIR = REPO_ROOT / "web"
PROJECTS = {"claimdesk": REPO_ROOT / "sut"}  # projects the dashboard may run (never a user-supplied path)
SUITE_FILE_SUFFIXES = {".py", ".json", ".ini"}
log = logging.getLogger("regenerix.api")


class RunRequest(BaseModel):
    project: str = "claimdesk"
    provider: Literal["rules", "anthropic", "openai"] = "rules"
    include_ui: bool = True
    mutation: bool = True
    strengthen: bool = True
    compare_handwritten: bool = True


class HealRequest(BaseModel):
    ui_version: Literal["v1", "v2"] = "v2"
    accept: bool = True
    use_llm: bool = False


def create_app(settings: Settings | None = None, pipeline_fn=None, heal_fn=None) -> FastAPI:
    settings = settings or get_settings()
    store = RunStore(settings.runs_dir)
    pool = ThreadPoolExecutor(max_workers=max(1, settings.worker_threads), thread_name_prefix="regenerix")

    if pipeline_fn is None:
        from ..pipeline import run_pipeline as pipeline_fn
    if heal_fn is None:
        from ..heal import run_heal as heal_fn

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store.fail_unfinished()
        yield
        pool.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(title="Regenerix", version=__version__, lifespan=lifespan)
    app.state.store = store

    @app.middleware("http")
    async def headers(request: Request, call_next):
        start = time.perf_counter()
        resp = await call_next(request)
        # Route template (e.g. /api/runs/{run_id}), never the raw path, so label values stay bounded.
        route = request.scope.get("route")
        if route is not None:
            label = getattr(route, "path", None) or "/"
        else:  # served by the static mount (dashboard UI), or matched nothing
            label = "static" if resp.status_code < 400 else "other"
        if label != "/metrics":
            metrics.HTTP_LATENCY.labels(request.method, label).observe(time.perf_counter() - start)
            metrics.HTTP_REQUESTS.labels(request.method, label, str(resp.status_code)).inc()
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; connect-src 'self'"
        )
        return resp

    def require_key_for_llm(uses_llm: bool, key: str | None) -> None:
        if settings.api_key and uses_llm and not (key and hmac.compare_digest(key, settings.api_key)):
            raise HTTPException(401, "LLM-backed runs need a valid X-API-Key header.")

    def run_dir_or_404(run_id: str) -> Path:
        d = store.dir(run_id)
        if d is None:
            raise HTTPException(404, "Run not found.")
        return d

    def emit_for(run_id: str):
        return lambda stage, level, msg: store.add_event(run_id, stage, level, msg)

    # ------------------------------------------------------------------ jobs
    def _pipeline_job(run_id: str, req: RunRequest) -> None:
        from ..pipeline import RunOptions

        store.update(run_id, status="running")
        metrics.RUNS_IN_PROGRESS.inc()
        start, status = time.monotonic(), "failed"
        try:
            opts = RunOptions(
                req.provider, req.include_ui, req.mutation, req.strengthen, settings.max_repairs, req.compare_handwritten
            )
            pipeline_fn(PROJECTS[req.project], settings.runs_dir / run_id, opts, settings, emit=emit_for(run_id))
            store.update(run_id, status="completed")
            status = "completed"
            _observe_report(run_id, req.provider)
        except Exception as exc:  # report every failure to the user; full trace goes to the server log
            log.exception("run %s failed", run_id)
            msg = (
                str(exc)
                if isinstance(exc, (ValueError, RuntimeError, ProviderNotConfigured))
                else f"Internal error: {type(exc).__name__}"
            )
            store.add_event(run_id, "error", "error", msg)
            store.update(run_id, status="failed", error=msg[:500])
        finally:
            metrics.RUNS_IN_PROGRESS.dec()
            metrics.RUNS_FINISHED.labels(req.provider, status).inc()
            metrics.RUN_DURATION.labels(req.provider, status).observe(time.monotonic() - start)

    def _observe_report(run_id: str, provider: str) -> None:
        try:
            f = settings.runs_dir / run_id / "report.json"
            metrics.observe_report(json.loads(f.read_text(encoding="utf-8")) if f.exists() else None, provider)
        except Exception:  # metrics must never fail a run
            log.warning("could not record metrics for run %s", run_id, exc_info=True)

    def _heal_job(run_id: str, project: str, req: HealRequest) -> None:
        import os

        store.update(run_id, heal_status="running")
        start, status = time.monotonic(), "failed"
        try:
            if req.use_llm:
                os.environ["REGENERIX_HEAL_LLM"] = next(
                    p["id"] for p in available_providers() if p["available"] and p["id"] != "rules"
                )
            result = heal_fn(
                PROJECTS[project], settings.runs_dir / run_id, req.ui_version, req.accept, settings, emit=emit_for(run_id)
            )
            store.update(run_id, heal_status="completed")
            status = "completed"
            try:
                metrics.observe_heal(result)
            except Exception:
                log.warning("could not record heal metrics for run %s", run_id, exc_info=True)
        except Exception as exc:
            log.exception("heal on run %s failed", run_id)
            store.add_event(run_id, "heal", "error", str(exc)[:500])
            store.update(run_id, heal_status="failed")
        finally:
            os.environ.pop("REGENERIX_HEAL_LLM", None)
            metrics.HEALS_FINISHED.labels(req.ui_version, status).inc()
            metrics.HEAL_DURATION.labels(req.ui_version).observe(time.monotonic() - start)

    # ------------------------------------------------------------------ routes
    @app.get("/api/health")
    def health() -> dict:
        return {"status": "ok", "version": __version__}

    @app.get("/metrics", include_in_schema=False)
    def prometheus_metrics(authorization: str | None = Header(default=None)) -> Response:
        if settings.metrics_token:
            expected = f"Bearer {settings.metrics_token}"
            if not (authorization and hmac.compare_digest(authorization, expected)):
                raise HTTPException(401, "Metrics need a valid bearer token.")
        body, content_type = metrics.render()
        return Response(body, media_type=content_type)

    @app.get("/api/providers")
    def providers() -> list[dict]:
        return available_providers()

    @app.get("/api/projects")
    def projects() -> list[dict]:
        return [{"id": k, "path": str(v.relative_to(REPO_ROOT))} for k, v in PROJECTS.items()]

    @app.post("/api/runs", status_code=202)
    def create_run(req: RunRequest, x_api_key: str | None = Header(default=None)) -> dict:
        if req.project not in PROJECTS:
            metrics.RUNS_REJECTED.labels("unknown_project").inc()
            raise HTTPException(422, f"Unknown project {req.project!r}.")
        if not next(p for p in available_providers() if p["id"] == req.provider)["available"]:
            metrics.RUNS_REJECTED.labels("provider_not_configured").inc()
            raise HTTPException(422, f"Provider {req.provider!r} is not configured on this server (missing API key).")
        try:
            require_key_for_llm(req.provider != "rules", x_api_key)
        except HTTPException:
            metrics.RUNS_REJECTED.labels("unauthorized").inc()
            raise
        if any(r["status"] in ("queued", "running") for r in store.list(20)):
            metrics.RUNS_REJECTED.labels("busy").inc()
            raise HTTPException(
                409, "Another run is in progress; runs are heavy (browser + mutation testing), so they run one at a time."
            )
        run_id = store.create(req.project, req.model_dump())
        metrics.RUNS_STARTED.labels(req.provider).inc()
        pool.submit(_pipeline_job, run_id, req)
        return {"id": run_id, "status": "queued"}

    @app.get("/api/runs")
    def list_runs(limit: int = Query(default=30, ge=1, le=200)) -> list[dict]:
        return store.list(limit)

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict:
        d = run_dir_or_404(run_id)
        data = store.get(run_id) or {}
        report = d / "report.json"
        data["report"] = json.loads(report.read_text(encoding="utf-8")) if report.exists() else None
        return data

    @app.get("/api/runs/{run_id}/events")
    def run_events(run_id: str, after: int = Query(default=0, ge=0)) -> list[dict]:
        run_dir_or_404(run_id)
        return store.events(run_id, after)

    @app.post("/api/runs/{run_id}/heal", status_code=202)
    def heal(run_id: str, req: HealRequest, x_api_key: str | None = Header(default=None)) -> dict:
        d = run_dir_or_404(run_id)
        run = store.get(run_id) or {}
        if run.get("status") != "completed":
            raise HTTPException(409, "The run has not completed yet.")
        if run.get("heal_status") == "running":
            raise HTTPException(409, "A healing run is already in progress for this run.")
        if not (d / "suite" / "locators.json").exists():
            raise HTTPException(409, "This run has no UI tests.")
        if req.use_llm and not any(p["available"] and p["id"] != "rules" for p in available_providers()):
            raise HTTPException(422, "No LLM provider is configured for the heal tie-breaker.")
        require_key_for_llm(req.use_llm, x_api_key)
        pool.submit(_heal_job, run_id, run["project"], req)
        return {"id": run_id, "heal_status": "queued"}

    @app.get("/api/runs/{run_id}/files")
    def files(run_id: str) -> list[dict]:
        suite = run_dir_or_404(run_id) / "suite"
        if not suite.exists():
            return []
        return [
            {"name": f.name, "bytes": f.stat().st_size}
            for f in sorted(suite.iterdir())
            if f.is_file() and f.suffix in SUITE_FILE_SUFFIXES
        ]

    @app.get("/api/runs/{run_id}/files/{name}", response_class=PlainTextResponse)
    def file_content(run_id: str, name: str) -> str:
        suite = run_dir_or_404(run_id) / "suite"
        allowed = {f["name"] for f in files(run_id)}
        if name not in allowed:  # only names we listed; blocks ../ traversal
            raise HTTPException(404, "File not found.")
        return (suite / name).read_text(encoding="utf-8")

    @app.get("/api/runs/{run_id}/report.md", response_class=PlainTextResponse)
    def report_md(run_id: str) -> str:
        f = run_dir_or_404(run_id) / "report.md"
        if not f.exists():
            raise HTTPException(409, "No report yet.")
        return f.read_text(encoding="utf-8")

    @app.get("/api/runs/{run_id}/download")
    def download(run_id: str) -> Response:
        d = run_dir_or_404(run_id)
        if not (d / "suite").exists():
            raise HTTPException(409, "No suite yet.")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in sorted((d / "suite").rglob("*")):
                rel = f.relative_to(d / "suite")
                if f.is_file() and not any(p.startswith(".") or p == "__pycache__" for p in rel.parts):
                    zf.write(f, f"generated-suite/{rel.as_posix()}")
            for extra in ("report.md", "report.json"):
                if (d / extra).exists():
                    zf.write(d / extra, f"generated-suite/{extra}")
        return Response(buf.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="regenerix-{run_id}.zip"'})  # fmt: skip

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    if WEB_DIR.is_dir():
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


def __getattr__(name: str):
    if name == "app":
        globals()["app"] = create_app()
        return globals()["app"]
    raise AttributeError(name)


__all__ = ["create_app"]
