"""Web and API application."""

import logging
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from sqlalchemy import text
from starlette.exceptions import HTTPException

from .api import admin, auth, content, meaning, sources
from .api.common import problem
from .config import get_settings
from .context import client_ip, configure_logging, correlation_id
from .db import SessionLocal
from .engine.cache import cache
from .errors import AppError, Invalid, NotFound

log = logging.getLogger("bihive.web")
STATIC = Path(__file__).parent / "static"
API = "/api/v1"
POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    settings, stop, threads = get_settings(), threading.Event(), []
    if settings.environment == "local":
        from .seed import prepare_local

        prepare_local()
    if settings.embedded_worker:
        from .worker import start

        threads = start(stop)
    yield
    stop.set()
    for thread in threads:
        thread.join(timeout=5)


def _caller_address(request: Request) -> str:
    """Trusts X-Forwarded-For only for the configured number of proxies in front of the app."""
    hops = get_settings().trusted_proxy_hops
    forwarded = [p.strip() for p in request.headers.get("X-Forwarded-For", "").split(",") if p.strip()]
    if hops and len(forwarded) >= hops:
        return forwarded[-hops][:64]
    return request.client.host if request.client else ""


def create_app() -> FastAPI:
    app = FastAPI(
        title="BIHive API", version="1.0.0", lifespan=lifespan, openapi_url=f"{API}/openapi.json",
        docs_url=f"{API}/docs" if get_settings().environment != "production" else None, redoc_url=None,
    )  # fmt: skip

    @app.middleware("http")
    async def context(request: Request, call_next):
        sent = request.headers.get("X-Correlation-ID", "")
        try:
            identity = str(uuid.UUID(sent))
        except ValueError:
            identity = str(uuid.uuid4())
        correlation_id.set(identity)
        client_ip.set(_caller_address(request))
        started = time.perf_counter()
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = identity
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if not request.url.path.startswith(f"{API}/docs"):
            response.headers["Content-Security-Policy"] = POLICY
        if get_settings().secure_cookies:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
            fields = {"method": request.method, "path": request.url.path, "status": response.status_code, "ms": int((time.perf_counter() - started) * 1000)}
            log.info("request", extra={"fields": fields})
        return response

    @app.exception_handler(AppError)
    async def app_error(_: Request, error: AppError):
        return problem(error)

    @app.exception_handler(RequestValidationError)
    async def bad_request(_: Request, error: RequestValidationError):
        return problem(_readable(error.errors()))

    @app.exception_handler(ValidationError)
    async def bad_plan(_: Request, error: ValidationError):
        return problem(_readable(error.errors()))

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, error: HTTPException):
        found = NotFound() if error.status_code == 404 else AppError(str(error.detail))
        found.status = error.status_code
        return problem(found)

    @app.exception_handler(Exception)
    async def unexpected(_: Request, error: Exception):
        log.exception("Unhandled error", exc_info=error)
        found = AppError("Something went wrong. Quote this reference when you contact support.")
        found.status, found.code, found.title = 500, "unexpected", "Something went wrong"
        return problem(found)

    @app.get(f"{API}/health", tags=["Platform"])
    def health():
        """Status of the database, cache and queue."""
        checks = {}
        try:
            with SessionLocal() as db:
                db.execute(text("SELECT 1"))
            checks["database"] = "ok"
        except Exception:
            checks["database"] = "failing"
        try:
            checks["cache"] = "ok" if cache().ping() else "failing"
        except Exception:
            checks["cache"] = "failing"
        checks["queue"] = "service bus" if get_settings().service_bus_namespace else "database"
        healthy = "failing" not in checks.values()
        return JSONResponse({"status": "ok" if healthy else "failing", "checks": checks}, 200 if healthy else 503)

    for module in (auth, sources, meaning, content, admin):
        app.include_router(module.router, prefix=API)

    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
    def unknown(path: str):
        raise NotFound("This address does not exist")

    if (STATIC / "app" / "assets").exists():
        app.mount("/assets", StaticFiles(directory=STATIC / "app" / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def page(path: str):
        index = STATIC / "app" / "index.html"
        if not index.exists():
            raise NotFound("The web application has not been built. Run npm run build in frontend.")
        wanted = (STATIC / "app" / path).resolve()
        if path and wanted.is_file() and wanted.is_relative_to((STATIC / "app").resolve()):
            return FileResponse(wanted)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app


def _readable(errors: list) -> Invalid:
    first = errors[0] if errors else {}
    where = [str(p) for p in first.get("loc", ()) if p not in ("body", "query", "path")]
    message = str(first.get("msg", "")).removeprefix("Value error, ")
    detail = f"{'.'.join(where)}: {message}" if where and not str(first.get("msg", "")).startswith("Value error") else message
    return Invalid(detail or "Some values need attention", field=where[-1] if where else "")


app = create_app()
