"""Project master screen. Projects are needed for tagging (FR-05) and the dashboard (FR-07)."""

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.errors import FieldErrors
from app.core.models import Project, User
from app.core.web import Accounts, Db, Form, page, redirect
from app.services import masters
from app.services.masters import ProjectForm, validate

router = APIRouter(prefix="/masters/projects")
URL = "/masters/projects"


def _screen(
    request: Request, db: Session, edit: Project | None, status: int = 200, **context: Any
) -> Response:
    projects = masters.list_masters(db, Project, active=False)
    values = {"projects": projects, "edit": edit, "form": edit}
    return page(request, db, "masters/project.html", values | context, status)


@router.get("")
def show(request: Request, db: Db, _user: Accounts, edit: int | None = None) -> Response:
    """List the projects with the form next to them."""
    return _screen(request, db, masters.get_master(db, Project, edit) if edit else None)


def _save(
    request: Request, db: Session, user: User, form: dict[str, Any], project_id: int | None
) -> Response:
    try:
        project = masters.save_project(db, user, validate(ProjectForm, form), project_id)
    except FieldErrors as exc:
        db.rollback()
        edit = masters.get_master(db, Project, project_id) if project_id else None
        return _screen(request, db, edit, 422, form=form, errors=exc.fields)
    return redirect(request, db, URL, f"{project.name} saved.")


@router.post("")
def create(request: Request, db: Db, user: Accounts, form: Form) -> Response:
    """Add a project."""
    return _save(request, db, user, dict(form), None)


@router.post("/{project_id}")
def update(request: Request, db: Db, user: Accounts, form: Form, project_id: int) -> Response:
    """Edit a project."""
    return _save(request, db, user, dict(form), project_id)


@router.post("/{project_id}/active")
def active(request: Request, db: Db, user: Accounts, form: Form, project_id: int) -> Response:
    """Deactivate or reactivate a project."""
    on = form.get("active") == "1"
    masters.set_active(db, user, Project, project_id, on)
    return redirect(request, db, URL, "Project activated." if on else "Project deactivated.")
