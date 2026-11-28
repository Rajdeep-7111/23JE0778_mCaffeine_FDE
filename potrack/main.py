"""App assembly: middleware, error handling, /health, logging, startup."""
from __future__ import annotations

import contextvars
import logging
import sys
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from .database import create_schema, database_is_up
from .errors import TITLES, AppError
from .settings import settings
from .web import STATIC_DIR, render

request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


class _RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id.get()
        return True


def setup_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(_RequestIdFilter())
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s req=%(request_id)s %(message)s", "%Y-%m-%dT%H:%M:%S%z"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    logging.getLogger("uvicorn.access").disabled = True  # our middleware logs each request instead
    for noisy in ("pdfminer", "httpx", "httpcore", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


log = logging.getLogger("potrack")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    setup_logging()
    problems = settings.problems()
    if problems:
        for p in problems:
            log.critical("config problem: %s", p)
        raise SystemExit("Refusing to start: fix the configuration problems logged above.")
    await run_in_threadpool(create_schema)
    from .seed import seed_users
    try:
        await run_in_threadpool(seed_users)
    except Exception:  # a seeding hiccup (e.g. Supabase admin API) must not take the app down
        log.exception("could not create test users")
    log.info("started env=%s auth=%s storage=%s ocr=%s", settings.environment, settings.auth_mode,
             settings.storage_mode, settings.ocr_enabled)
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="PO Tracker", lifespan=lifespan, docs_url="/api/docs", redoc_url=None,
                  openapi_url="/api/openapi.json")

    @app.middleware("http")
    async def log_and_harden(request: Request, call_next):
        rid = request.headers.get("x-request-id", "")[:64] or uuid.uuid4().hex[:12]
        token = request_id.set(rid)
        started = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers["X-Request-ID"] = rid
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Referrer-Policy"] = "same-origin"
            if request.url.path.startswith(("/pos", "/api/pos")):
                response.headers["Cache-Control"] = "no-store"
            return response
        finally:
            if request.url.path != "/health" or status != 200:
                log.info("%s %s -> %s %.0fms user=%s", request.method, request.url.path, status,
                         (time.perf_counter() - started) * 1000, getattr(request.state, "user", "-"))
            request_id.reset(token)

    app.add_middleware(
        SessionMiddleware, secret_key=settings.secret_key, session_cookie="potrack_session",
        max_age=settings.session_hours * 3600, same_site="lax", https_only=settings.is_production,
    )

    def wants_json(request: Request) -> bool:
        return request.url.path.startswith("/api/") or "application/json" in request.headers.get("accept", "")

    def error_response(request: Request, status: int, message: str, details: dict | None = None):
        if wants_json(request):
            body = {"error": {"status": status, "message": message, **(details or {})}}
            if status >= 500:
                body["error"]["reference"] = request_id.get()
            return JSONResponse(body, status_code=status)
        if status == 401:
            return RedirectResponse(f"/login?next={request.url.path}", status_code=303)
        return render(request, "error.html", {
            "status": status, "title": TITLES.get(status, "Error"), "message": message,
            "reference": request_id.get() if status >= 500 else None,
        }, status_code=status)

    @app.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError):
        if exc.status >= 500:
            log.error("%s %s failed: %s", request.method, request.url.path, exc.message)
        return error_response(request, exc.status, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def bad_input(request: Request, exc: RequestValidationError):
        fields = {".".join(str(p) for p in e["loc"][1:]): e["msg"] for e in exc.errors()}
        return error_response(request, 422, "Some of the data sent is missing or invalid.", {"fields": fields})

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        message = {404: "That page doesn't exist.", 405: "That action isn't available here."}.get(
            exc.status_code, str(exc.detail))
        return error_response(request, exc.status_code, message)

    @app.exception_handler(Exception)
    async def crash(request: Request, exc: Exception):
        # Full stack trace goes to the logs only; the user gets a reference to quote.
        log.exception("unhandled error on %s %s", request.method, request.url.path)
        return error_response(request, 500, "Something went wrong on our side. Please try again; "
                                            "if it keeps happening, send us the reference below.")

    @app.get("/health", include_in_schema=False)
    def health():
        db_ok = database_is_up()
        return JSONResponse({"status": "ok" if db_ok else "error", "database": "ok" if db_ok else "unreachable"},
                            status_code=200 if db_ok else 503)

    from .api import router as api_router
    from .pages import router as pages_router

    app.include_router(api_router)
    app.include_router(pages_router)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


app = create_app()
