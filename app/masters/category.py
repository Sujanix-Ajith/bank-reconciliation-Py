"""Category master screen (FR-02)."""

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.errors import FieldErrors
from app.core.models import Category, User
from app.core.web import Accounts, Db, Form, page, redirect
from app.services import masters
from app.services.categories import category_tree
from app.services.masters import CategoryForm, validate

router = APIRouter(prefix="/masters/categories")
URL = "/masters/categories"


def _screen(
    request: Request, db: Session, edit: Category | None, status: int = 200, **context: Any
) -> Response:
    values = {"nodes": category_tree(db), "edit": edit, "form": edit, "levels": range(1, 7)}
    return page(request, db, "masters/category.html", values | context, status)


@router.get("")
def show(
    request: Request, db: Db, _user: Accounts, edit: int | None = None, parent: int | None = None
) -> Response:
    """Show the category tree with the form next to it."""
    if edit:
        return _screen(request, db, masters.get_master(db, Category, edit))
    if parent:
        above = masters.get_master(db, Category, parent)
        return _screen(
            request, db, None, form={"level": above.level + 1, "parent_id": above.id, "name": ""}
        )
    return _screen(request, db, None)


def _save(
    request: Request, db: Session, user: User, form: dict[str, Any], category_id: int | None
) -> Response:
    data = dict(form)
    if category_id:
        current = masters.get_master(db, Category, category_id)
        data |= {"level": current.level, "parent_id": current.parent_id, "type": current.type}
    try:
        category = masters.save_category(db, user, validate(CategoryForm, data), category_id)
    except FieldErrors as exc:
        db.rollback()
        edit = masters.get_master(db, Category, category_id) if category_id else None
        return _screen(request, db, edit, 422, form=data, errors=exc.fields)
    return redirect(request, db, URL, f"{category.name} saved.")


@router.post("")
def create(request: Request, db: Db, user: Accounts, form: Form) -> Response:
    """Add a category."""
    return _save(request, db, user, dict(form), None)


@router.post("/{category_id}")
def update(request: Request, db: Db, user: Accounts, form: Form, category_id: int) -> Response:
    """Rename a category."""
    return _save(request, db, user, dict(form), category_id)


@router.post("/{category_id}/active")
def active(request: Request, db: Db, user: Accounts, form: Form, category_id: int) -> Response:
    """Deactivate or reactivate a category."""
    on = form.get("active") == "1"
    masters.set_active(db, user, Category, category_id, on)
    return redirect(request, db, URL, "Category activated." if on else "Category deactivated.")


@router.post("/{category_id}/delete")
def delete(request: Request, db: Db, user: Accounts, category_id: int) -> Response:
    """Delete an unused category."""
    masters.delete_category(db, user, category_id)
    return redirect(request, db, URL, "Category deleted.")
