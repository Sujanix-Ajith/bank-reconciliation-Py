"""User and role management, and the activity log (FR-12.2)."""

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.core.errors import FieldErrors
from app.core.models import ROLES, ActivityLog, User
from app.core.web import Admin, Db, Form, page, redirect
from app.services import auth

router = APIRouter(prefix="/admin")
PAGE_SIZE = 100


def _screen(request: Request, db: Session, status: int = 200, **context: Any) -> Response:
    values = {
        "users": db.scalars(select(User).order_by(User.login_id)).all(),
        "roles": ROLES,
        "edit": None,
        "form": None,
        "issued": None,
    }
    return page(request, db, "admin/users.html", values | context, status)


@router.get("/users")
def show(request: Request, db: Db, _admin: Admin, edit: int | None = None) -> Response:
    """List the users with the form next to them."""
    user = auth.get_user(db, edit) if edit else None
    return _screen(request, db, edit=user, form=user)


@router.post("/users")
def create(request: Request, db: Db, admin: Admin, form: Form) -> Response:
    """Create a user and show the temporary password once."""
    login_id = str(form.get("login_id") or "")
    name, role = str(form.get("name") or "")[:191], str(form.get("role") or "")
    try:
        password = auth.create_user(db, admin.id, login_id, name, role)
    except FieldErrors as exc:
        return _screen(request, db, 422, form=dict(form), errors=exc.fields)
    return _screen(request, db, issued={"login_id": login_id.strip().lower(), "password": password})


@router.post("/users/{user_id}")
def update(request: Request, db: Db, admin: Admin, form: Form, user_id: int) -> Response:
    """Change the name, role or status."""
    name, role = str(form.get("name") or "")[:191], str(form.get("role") or "")
    try:
        auth.update_user(db, admin, user_id, name, role, form.get("active") == "1")
    except FieldErrors as exc:
        user = auth.get_user(db, user_id)
        entered = {"name": name, "role": role, "active": form.get("active") == "1"}
        return _screen(request, db, 422, edit=user, form=entered, errors=exc.fields)
    return redirect(request, db, "/admin/users", "User saved.")


@router.post("/users/{user_id}/reset")
def reset(request: Request, db: Db, admin: Admin, user_id: int) -> Response:
    """Set a temporary password and show it once."""
    password = auth.reset_password(db, admin, user_id)
    login_id = auth.get_user(db, user_id).login_id
    return _screen(request, db, issued={"login_id": login_id, "password": password})


@router.get("/activity")
def activity(
    request: Request, db: Db, _admin: Admin, action: str = "", page_no: int = 1
) -> Response:
    """Show the audit trail, newest first."""
    query = select(ActivityLog)
    if action:
        query = query.where(ActivityLog.action == action)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    pages = max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1)
    current = min(max(page_no, 1), pages)
    rows = db.scalars(
        query.options(joinedload(ActivityLog.causer))
        .order_by(ActivityLog.id.desc())
        .offset((current - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE)
    ).all()
    actions = db.scalars(select(ActivityLog.action).distinct().order_by(ActivityLog.action)).all()
    context = {
        "rows": rows,
        "actions": actions,
        "action": action,
        "page_no": current,
        "pages": pages,
        "total": total,
    }
    return page(request, db, "admin/activity.html", context)
