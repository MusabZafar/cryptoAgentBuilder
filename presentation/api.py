"""Non-blocking Starlette HTTP API adapter."""
from __future__ import annotations

import logging
import hmac
import threading
import time
from contextlib import asynccontextmanager

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from domain.exceptions import (
    AnalysisAlreadyRunningError,
    CoinNotFoundError,
    ConfigurationError,
    DomainError,
    InvalidCoinQueryError,
    JobNotFoundError,
    RateLimitError,
    UpstreamServiceError,
)
from presentation.container import AppContainer, build_container

logger = logging.getLogger(__name__)


def _error_response(exc: DomainError, container: AppContainer) -> JSONResponse:
    if isinstance(exc, (InvalidCoinQueryError, ConfigurationError)):
        return JSONResponse({"error": str(exc)}, status_code=400)
    if isinstance(exc, (CoinNotFoundError, JobNotFoundError)):
        return JSONResponse({"error": str(exc)}, status_code=404)
    if isinstance(exc, AnalysisAlreadyRunningError):
        payload: dict = {"error": str(exc), "job_id": exc.active_job_id}
        try:
            payload["job"] = container.analysis_service.get_job(exc.active_job_id).model_dump()
        except JobNotFoundError:
            pass
        return JSONResponse(payload, status_code=409)
    if isinstance(exc, RateLimitError):
        return JSONResponse({"error": str(exc)}, status_code=429)
    if isinstance(exc, UpstreamServiceError):
        return JSONResponse({"error": str(exc)}, status_code=502)
    return JSONResponse({"error": str(exc)}, status_code=500)


def create_app(container: AppContainer | None = None) -> Starlette:
    ctx = container or build_container()
    rate_lock = threading.Lock()
    recent_runs: dict[str, list[float]] = {}

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            ctx.analysis_service.close()

    async def index(_request: Request) -> FileResponse:
        return FileResponse(ctx.settings.static_dir / "index.html")

    async def health(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "model": ctx.settings.agentrouter_model,
                "agents": 5,
                "analysis_ready": not (ctx.settings.missing_analysis_keys() + ctx.settings.missing_analysis_runtime()),
                "worker_online": ctx.analysis_service.worker_online() if hasattr(ctx.analysis_service, "worker_online") else False,
                "keys_configured": {
                    "agentrouter": bool(ctx.settings.agentrouter_api_key),
                    "serper": bool(ctx.settings.serper_api_key),
                    "coingecko": bool(ctx.settings.coingecko_api_key),
                },
            }
        )

    async def search_coins(request: Request) -> JSONResponse:
        q = request.query_params.get("q") or ""
        try:
            items = await run_in_threadpool(ctx.market_service.search, q, 10)
            return JSONResponse({"coins": [item.model_dump() for item in items]})
        except DomainError as exc:
            return _error_response(exc, ctx)

    async def trending_coins(_request: Request) -> JSONResponse:
        try:
            items = await run_in_threadpool(ctx.market_service.trending, 10)
            return JSONResponse({"coins": [item.model_dump() for item in items]})
        except DomainError as exc:
            return _error_response(exc, ctx)

    async def top_coins(request: Request) -> JSONResponse:
        try:
            limit = int(request.query_params.get("limit", "10"))
        except ValueError:
            limit = 10
        try:
            items = await run_in_threadpool(ctx.market_service.top, limit)
            return JSONResponse({"coins": [item.model_dump() for item in items]})
        except DomainError as exc:
            return _error_response(exc, ctx)

    async def coin_snapshot(request: Request) -> JSONResponse:
        coin = request.query_params.get("coin") or "bitcoin"
        try:
            snapshot = await run_in_threadpool(ctx.market_service.get_snapshot, coin)
            return JSONResponse(snapshot.model_dump())
        except DomainError as exc:
            return _error_response(exc, ctx)

    async def latest_report(_request: Request) -> JSONResponse:
        report = await run_in_threadpool(ctx.analysis_service.get_latest_report)
        if not report.exists:
            return JSONResponse({"exists": False})
        return JSONResponse(report.model_dump())

    async def start_analysis(request: Request) -> JSONResponse:
        client = request.client.host if request.client else "unknown"
        now = time.monotonic()
        with rate_lock:
            recent_runs[client] = [t for t in recent_runs.get(client, []) if now - t < 60]
            if len(recent_runs[client]) >= 3:
                return JSONResponse({"error": "Analysis rate limit: three runs per minute."}, status_code=429)
            recent_runs[client].append(now)
        try:
            body = await request.json()
        except Exception:
            body = {}
        coin = (body or {}).get("coin") if isinstance(body, dict) else None
        try:
            job = await run_in_threadpool(ctx.analysis_service.start_analysis, coin)
            return JSONResponse(job.model_dump(), status_code=202)
        except DomainError as exc:
            return _error_response(exc, ctx)

    async def list_jobs(_request: Request) -> JSONResponse:
        jobs = await run_in_threadpool(ctx.analysis_service.list_jobs)
        return JSONResponse({"jobs": [j.model_dump() for j in jobs]})

    async def get_job(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        try:
            job = await run_in_threadpool(ctx.analysis_service.get_job, job_id)
            return JSONResponse(job.model_dump())
        except DomainError as exc:
            return _error_response(exc, ctx)

    routes = [
        Route("/", index, methods=["GET"]),
        Route("/api/health", health, methods=["GET"]),
        Route("/api/search", search_coins, methods=["GET"]),
        Route("/api/trending", trending_coins, methods=["GET"]),
        Route("/api/top", top_coins, methods=["GET"]),
        Route("/api/snapshot", coin_snapshot, methods=["GET"]),
        Route("/api/latest-report", latest_report, methods=["GET"]),
        Route("/api/analyze", start_analysis, methods=["POST"]),
        Route("/api/jobs", list_jobs, methods=["GET"]),
        Route("/api/jobs/{job_id}", get_job, methods=["GET"]),
        Mount("/static", StaticFiles(directory=str(ctx.settings.static_dir)), name="static"),
    ]
    app = Starlette(debug=False, routes=routes, lifespan=lifespan)

    async def require_api_token(request: Request, call_next):
        token = ctx.settings.api_token
        if token and request.url.path.startswith("/api/"):
            provided = request.headers.get("authorization", "").removeprefix("Bearer ")
            if not hmac.compare_digest(provided, token):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return await call_next(request)
    app.add_middleware(BaseHTTPMiddleware, dispatch=require_api_token)
    return app
