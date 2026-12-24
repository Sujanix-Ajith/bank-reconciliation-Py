"""Vendor ledger master screen (FR-03)."""

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.errors import FieldErrors
from app.core.models import Project, User, Vendor
from app.core.web import Accounts, Db, Form, page, redirect
from app.services import masters
from app.services.masters import VendorForm, validate

router = APIRouter(prefix="/masters/vendors")
URL = "/masters/vendors"


def _screen(
    request: Request, db: Session, edit: Vendor | None, status: int = 200, **context: Any
) -> Response:
    search = request.query_params.get("q", "")
    values = {
        "vendors": masters.find_vendors(db, search),
        "projects": masters.list_masters(db, Project),
        "edit": edit,
        "form": edit,
        "q": search,
    }
    return page(request, db, "masters/vendor.html", values | context, status)


@router.get("")
def show(request: Request, db: Db, _user: Accounts, edit: int | None = None) -> Response:
    """List vendors and clients with the form next to them."""
    return _screen(request, db, masters.get_master(db, Vendor, edit) if edit else None)


def _save(
    request: Request, db: Session, user: User, form: dict[str, Any], vendor_id: int | None
) -> Response:
    try:
        vendor = masters.save_vendor(db, user, validate(VendorForm, form), vendor_id)
    except FieldErrors as exc:
        db.rollback()
        edit = masters.get_master(db, Vendor, vendor_id) if vendor_id else None
        return _screen(request, db, edit, 422, form=form, errors=exc.fields)
    return redirect(request, db, URL, f"{vendor.vendor_name} saved.")


@router.post("")
def create(request: Request, db: Db, user: Accounts, form: Form) -> Response:
    """Add a vendor or client."""
    return _save(request, db, user, dict(form), None)


@router.post("/{vendor_id}")
def update(request: Request, db: Db, user: Accounts, form: Form, vendor_id: int) -> Response:
    """Edit a vendor or client."""
    return _save(request, db, user, dict(form), vendor_id)


@router.post("/{vendor_id}/active")
def active(request: Request, db: Db, user: Accounts, form: Form, vendor_id: int) -> Response:
    """Deactivate or reactivate a vendor."""
    on = form.get("active") == "1"
    masters.set_active(db, user, Vendor, vendor_id, on)
    return redirect(request, db, URL, "Vendor activated." if on else "Vendor deactivated.")
