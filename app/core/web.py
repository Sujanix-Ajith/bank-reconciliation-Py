"""Template rendering, session handling and role checks shared by all routers."""

import hashlib
import secrets
from collections.abc import Callable
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app.core.database import get_db
from app.core.dates import month_label, parse_month
from app.core.errors import AccessDenied, AppError, LoginRequired
from app.core.models import ROLE_ACCOUNTS, ROLE_ADMIN, ROLE_REVIEWER, User, UserSession
from app.core.money import format_inr
from app.core.settings import BASE_DIR, get_settings
from app.services import audit, auth
from app.services.matching import normalise

COOKIE = "bankrecon_session"
templates = Jinja2Templates(directory=BASE_DIR / "app" / "templates")
templates.env.filters["inr"] = format_inr
templates.env.filters["month"] = month_label
templates.env.filters["normalise"] = normalise
templates.env.filters["zip"] = zip
# A changed stylesheet or script gets a new address, so browsers never use an old copy.
templates.env.globals["demo"] = lambda: get_settings().is_demo
templates.env.globals["version"] = hashlib.sha256(
    b"".join(p.read_bytes() for p in sorted((BASE_DIR / "app" / "static").glob("*.[cj]s*")))
).hexdigest()[:12]

Db = Annotated[Session, Depends(get_db)]


async def read_form(request: Request) -> FormData:
    """Read the posted form."""
    return await request.form()


async def _posted_token(request: Request) -> str:
    if request.method in ("GET", "HEAD"):
        return ""
    return str((await request.form()).get("csrf_token") or "")


Form = Annotated[FormData, Depends(read_form)]


def _is_locked_in_demo(path: str) -> bool:
    return path.startswith("/admin/") or path == "/password"


def current_session(
    request: Request, db: Db, posted: Annotated[str, Depends(_posted_token)]
) -> UserSession:
    """Return the session of the request; check the form token on every change."""
    session = auth.find_session(db, request.cookies.get(COOKIE))
    if session is None:
        raise LoginRequired
    if request.method not in ("GET", "HEAD") and not secrets.compare_digest(
        posted.encode(), session.csrf_token.encode()
    ):
        raise AccessDenied("The form has expired. Open the page again and retry.")
    if request.method == "POST" and get_settings().is_demo and _is_locked_in_demo(request.url.path):
        raise AccessDenied("Users, passwords and settings cannot be changed in the public demo.")
    request.state.session = session
    request.state.view = {
        "user": {
            "name": session.user.name,
            "role": session.user.role,
            "role_label": session.user.role_label,
            "must_change": session.user.must_change_password,
        },
        "csrf_token": session.csrf_token,
        "flash": session.flash,
    }
    return session


CurrentSession = Annotated[UserSession, Depends(current_session)]


def require(*roles: str) -> Callable[..., User]:
    """Return a dependency that allows only the given roles and logs every refusal."""

    def check(request: Request, db: Db, session: CurrentSession) -> User:
        user = session.user
        if user.role not in roles:
            audit.record(
                db, user.id, "denied", "screen", None, f"Access denied to {request.url.path}"
            )
            db.commit()
            raise AccessDenied("Your role does not include this screen.")
        if user.must_change_password:
            raise AccessDenied("password")
        return user

    return check


Accounts = Annotated[User, Depends(require(ROLE_ACCOUNTS))]
Reader = Annotated[User, Depends(require(ROLE_ACCOUNTS, ROLE_REVIEWER))]
Admin = Annotated[User, Depends(require(ROLE_ADMIN))]
AnyUser = Annotated[User, Depends(require(ROLE_ACCOUNTS, ROLE_REVIEWER, ROLE_ADMIN))]


def render(
    request: Request, name: str, context: dict[str, Any] | None = None, status: int = 200
) -> HTMLResponse:
    """Render a page with the signed-in user, the form token and any waiting message."""
    values: dict[str, Any] = {"user": None, "csrf_token": "", "flash": None, "errors": {}}
    values |= getattr(request.state, "view", {})
    return templates.TemplateResponse(request, name, values | (context or {}), status_code=status)


def clear_flash(request: Request, db: Session) -> None:
    """Forget the message after it was shown."""
    session: UserSession | None = getattr(request.state, "session", None)
    if session is not None and session.flash:
        session.flash = None
        db.commit()


def page(
    request: Request,
    db: Session,
    name: str,
    context: dict[str, Any] | None = None,
    status: int = 200,
) -> HTMLResponse:
    """Render a page and clear the message it showed."""
    response = render(request, name, context, status)
    clear_flash(request, db)
    return response


def redirect(
    request: Request,
    db: Session,
    url: str,
    message: str = "",
    kind: str = "ok",
    **query: Any,
) -> RedirectResponse:
    """Redirect after a change and show a message on the next page."""
    if message:
        request.state.session.flash = {"text": message, "kind": kind}
        db.commit()
    filled = {key: value for key, value in query.items() if value not in (None, "")}
    return RedirectResponse(url + (f"?{urlencode(filled)}" if filled else ""), status_code=303)


def download(content: bytes, file_name: str, media_type: str) -> Response:
    """Send a file."""
    safe = "".join(c if c.isascii() and (c.isalnum() or c in "-_.") else "_" for c in file_name)
    headers = {"Content-Disposition": f'attachment; filename="{safe}"'}
    return Response(content, media_type=media_type, headers=headers)


def optional_int(value: Any) -> int | None:
    """Read an optional number from a query or form value."""
    text = str(value or "").strip()
    if not text:
        return None
    if not text.isdigit() or len(text) > 9:
        raise AppError("The selection is not valid.")
    return int(text)


def required_month(value: Any) -> Any:
    """Read a YYYY-MM month or raise AppError."""
    month = parse_month(str(value or ""))
    if month is None:
        raise AppError("Select the year and month.")
    return month
