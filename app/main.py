"""FastAPI application: routers, security headers and common exception handling."""

import logging
import secrets
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.exceptions import HTTPException

from app.admin import auth, config, users
from app.core.errors import AccessDenied, AppError, LoginRequired, NotFoundError
from app.core.settings import BASE_DIR, get_settings
from app.core.web import Db, render
from app.masters import bank, category, project, vendor
from app.recon import exceptions, reconcile
from app.reports import (
    annual_statement,
    bank_dashboard,
    category_statement,
    common,
    project_dashboard,
    vendor_statement,
)
from app.statements import upload

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("bankrecon")
MAX_REQUEST = 11 * 1024 * 1024
CSP = (
    "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
    "frame-ancestors 'none'; form-action 'self'"
)

app = FastAPI(title="Bank Reconciliation", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=BASE_DIR / "app" / "static"), name="static")
for module in (
    auth,
    users,
    config,
    bank,
    category,
    vendor,
    project,
    upload,
    reconcile,
    exceptions,
    project_dashboard,
    bank_dashboard,
    annual_statement,
    vendor_statement,
    category_statement,
    common,
):
    app.include_router(module.router)


@app.middleware("http")
async def security(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Limit the request size and add the security headers."""
    length = request.headers.get("content-length", "0")
    if not length.isdigit() or int(length) > MAX_REQUEST:
        return Response("The file is larger than 10 MB.", status_code=413)
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    if get_settings().cookie_secure:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    if not request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/health")
def health(db: Db) -> JSONResponse:
    """Report that the application and database respond."""
    db.execute(text("SELECT 1"))
    return JSONResponse({"status": "ok"})


def _message(request: Request, title: str, message: str, status: int) -> Response:
    return render(request, "message.html", {"title": title, "message": message}, status)


@app.exception_handler(LoginRequired)
def on_login_required(_request: Request, _exc: LoginRequired) -> Response:
    """Send the user to the login page."""
    return RedirectResponse("/login?expired", status_code=303)


@app.exception_handler(AppError)
def on_app_error(request: Request, exc: AppError) -> Response:
    """Show a business message."""
    if isinstance(exc, AccessDenied):
        if exc.message == "password":
            return RedirectResponse("/password", status_code=303)
        return _message(request, "No access", exc.message, 403)
    if isinstance(exc, NotFoundError):
        return _message(request, "Not found", exc.message, 404)
    return _message(request, "This cannot be done", exc.message, 400)


@app.exception_handler(RequestValidationError)
def on_invalid(request: Request, _exc: RequestValidationError) -> Response:
    """Show a message for an address with invalid values."""
    return _message(request, "Not found", "The address or a selected value is not valid.", 404)


@app.exception_handler(HTTPException)
def on_http_error(request: Request, exc: HTTPException) -> Response:
    """Show a message for unknown addresses."""
    return _message(request, "Not found", "This page does not exist.", exc.status_code)


@app.exception_handler(Exception)
def on_error(request: Request, exc: Exception) -> Response:
    """Log an unexpected error and show its reference number."""
    reference = secrets.token_hex(4).upper()
    logger.error("Error %s at %s %s", reference, request.method, request.url.path, exc_info=exc)
    text_shown = f"Nothing was saved. Give the reference number {reference} to the administrator."
    return _message(request, "Something went wrong", text_shown, 500)
