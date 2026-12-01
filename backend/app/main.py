"""Taha Clinic Management System — FastAPI application."""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.core.deps import ACCESS_COOKIE
from app.routers import (
    ai, appointments, auth, billing, dashboard, departments, doctors, inventory, medical_records, notifications,
    patients, platform, reception, reports, settings as settings_router, staff, subscription, tasks, audit_logs,
    database, portal,
)
from app.services import scheduler, storage

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("tcms")

MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
# Public endpoints that never use the session cookie for authorisation.
CSRF_EXEMPT = ("/api/auth/login", "/api/auth/register", "/api/auth/forgot-password", "/api/auth/reset-password",
               "/api/auth/verify-email", "/api/auth/accept-invite",
               "/api/portal/auth/login", "/api/portal/auth/register")

FIELD_LABELS = {"__root__": "Request"}


@asynccontextmanager
async def lifespan(_: FastAPI):
    storage.upload_root()
    if settings.ENABLE_SCHEDULER:
        scheduler.start()
    log.info("Taha Clinic Management System API started (env=%s, ai=%s:%s, email=%s)",
             settings.APP_ENV, settings.ai_provider, settings.ai_configured, settings.email_configured)
    yield
    scheduler.stop()


app = FastAPI(
    title="Taha Clinic Management System API",
    description="Clinic management API.\n\n"
                "Authenticate with `POST /api/auth/login`, then send `Authorization: Bearer <access_token>`.",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/api/docs",
    redoc_url="/api/redoc",
    openapi_url="/api/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    # CSRF defence for cookie-authenticated requests: browsers cannot send this custom
    # header cross-site without a CORS preflight, which our CORS policy rejects.
    if (
        request.method in MUTATING
        and request.url.path.startswith("/api/")
        and request.url.path not in CSRF_EXEMPT
        and (ACCESS_COOKIE in request.cookies or "tcms_refresh" in request.cookies or "tcms_patient" in request.cookies)
        and not request.headers.get("authorization")
        and request.headers.get("x-requested-with") != "tcms"
    ):
        return JSONResponse({"detail": "Missing CSRF header."}, status_code=403)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.url.path.startswith("/api/") and not request.url.path.startswith(("/api/docs", "/api/redoc")):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


def _humanize(loc: tuple) -> str:
    parts = [str(p) for p in loc if p not in ("body", "query", "path")]
    return " → ".join(p.replace("_", " ") for p in parts) or "request"


@app.exception_handler(RequestValidationError)
async def validation_handler(_: Request, exc: RequestValidationError):
    errors = []
    for e in exc.errors():
        msg = e.get("msg", "Invalid value").removeprefix("Value error, ")
        errors.append({"field": ".".join(str(p) for p in e["loc"] if p not in ("body", "query", "path")),
                       "message": msg})
    summary = "; ".join(f"{_humanize(tuple(e['loc']))}: {errors[i]['message']}" for i, e in enumerate(exc.errors()))
    return JSONResponse({"detail": f"Please check the form: {summary}", "errors": errors}, status_code=422)


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    log.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "An unexpected server error occurred. Please try again; if it persists, contact support."},
                        status_code=500)


for r in (
    auth.router, auth.profile_router, dashboard.router, patients.router, doctors.router, staff.router,
    appointments.router, reception.router, billing.router, departments.router, medical_records.router,
    notifications.router, reports.router, inventory.router, tasks.router, settings_router.router,
    subscription.router, audit_logs.router, ai.router, platform.router, database.router, portal.router,
):
    app.include_router(r, prefix="/api")


@app.get("/api/health", tags=["System"])
def health():
    return {"status": "ok", "app": settings.APP_NAME, "env": settings.APP_ENV}
