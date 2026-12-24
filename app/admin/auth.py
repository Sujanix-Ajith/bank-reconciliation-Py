"""Login, logout, password change and the home page (FR-12.1)."""

from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select

from app.core.dates import add_months, fiscal_bounds
from app.core.errors import AppError, FieldErrors
from app.core.models import ROLE_ADMIN, Bank, Reconciliation
from app.core.settings import get_settings
from app.core.web import COOKIE, AnyUser, CurrentSession, Db, Form, page, redirect, render
from app.services import auth, config, masters, recon
from app.services.reports import bank_labels

router = APIRouter()


@router.get("/login")
def show_login(request: Request, db: Db) -> Response:
    """Show the login page."""
    if auth.find_session(db, request.cookies.get(COOKIE)):
        return RedirectResponse("/", status_code=303)
    return render(request, "admin/login.html", {"expired": "expired" in request.query_params})


@router.post("/login")
def login(request: Request, db: Db, form: Form) -> Response:
    """Check the user ID and password."""
    login_id = str(form.get("login_id") or "")[:100]
    password = str(form.get("password") or "")[:200]
    try:
        _user, token = auth.login(db, login_id, password)
    except AppError as exc:
        context = {"problem": exc.message, "login_id": login_id}
        return render(request, "admin/login.html", context, 401)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        COOKIE, token, httponly=True, secure=get_settings().cookie_secure, samesite="lax"
    )
    return response


@router.post("/logout")
def logout(db: Db, session: CurrentSession) -> Response:
    """End the session."""
    auth.close_session(db, session)
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE)
    return response


@router.get("/password")
def show_password(request: Request, db: Db, _session: CurrentSession) -> Response:
    """Show the password form."""
    return page(request, db, "admin/password.html")


@router.post("/password")
def change_password(request: Request, db: Db, session: CurrentSession, form: Form) -> Response:
    """Change the user's own password."""
    values = [str(form.get(name) or "") for name in ("current", "new", "confirm")]
    try:
        auth.change_password(db, session, values[0], values[1], values[2])
    except FieldErrors as exc:
        return page(request, db, "admin/password.html", {"errors": exc.fields}, 422)
    return redirect(request, db, "/", "Password changed.")


@router.get("/")
def home(request: Request, db: Db, user: AnyUser, year: str = "") -> Response:
    """Show the state of every month and bank in the financial year."""
    if user.role == ROLE_ADMIN:
        return RedirectResponse("/admin/users", status_code=303)
    years = config.financial_years(db)
    year = year if year in years else config.current_year(db)
    start, end = fiscal_bounds(year)
    this_month = date.today().replace(day=1)
    months = [add_months(start, i) for i in range(12) if add_months(start, i) <= this_month]
    items = db.scalars(select(Reconciliation).where(Reconciliation.month.between(start, end)))
    found = {(item.bank_id, item.month): item for item in items}
    untagged = {
        item.id: recon.count_lines(db, item.id).untagged
        for item in found.values()
        if not item.is_completed
    }
    context = {
        "banks": masters.list_masters(db, Bank),
        "labels": bank_labels(db),
        "months": months[::-1],
        "found": found,
        "untagged": untagged,
        "year": year,
        "years": years,
    }
    return page(request, db, "home.html", context)
