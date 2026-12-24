"""Bank master screen (FR-01)."""

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.dates import parse_month
from app.core.errors import FieldErrors
from app.core.models import Bank, User
from app.core.web import Accounts, Db, Form, page, redirect
from app.services import masters
from app.services.masters import BalanceForm, BankForm, validate

router = APIRouter(prefix="/masters/banks")
ACCOUNT_TYPES = ["Current", "Savings", "Overdraft", "Cash credit"]
FORMATS = ["SBI", "ICICI", "Other"]


def _screen(
    request: Request, db: Session, edit: Bank | None, status: int = 200, **context: Any
) -> Response:
    values = {
        "banks": masters.list_masters(db, Bank, active=False),
        "edit": edit,
        "form": edit,
        "types": ACCOUNT_TYPES,
        "formats": FORMATS,
        "panel": "form",
    }
    return page(request, db, "masters/bank.html", values | context, status)


@router.get("")
def show(
    request: Request, db: Db, _user: Accounts, edit: int | None = None, panel: str = "form"
) -> Response:
    """List the banks with the form next to them."""
    bank = masters.get_master(db, Bank, edit) if edit else None
    return _screen(request, db, bank, panel=panel if bank else "form")


def _save(
    request: Request, db: Session, user: User, form: dict[str, Any], bank_id: int | None
) -> Response:
    try:
        bank = masters.save_bank(db, user, validate(BankForm, form), bank_id)
    except FieldErrors as exc:
        db.rollback()
        edit = masters.get_master(db, Bank, bank_id) if bank_id else None
        return _screen(request, db, edit, 422, form=form, errors=exc.fields)
    return redirect(request, db, "/masters/banks", f"{bank.bank_name} saved.")


@router.post("")
def create(request: Request, db: Db, user: Accounts, form: Form) -> Response:
    """Add a bank."""
    return _save(request, db, user, dict(form), None)


@router.post("/{bank_id}")
def update(request: Request, db: Db, user: Accounts, form: Form, bank_id: int) -> Response:
    """Edit a bank."""
    return _save(request, db, user, dict(form), bank_id)


@router.post("/{bank_id}/balance")
def balance(request: Request, db: Db, user: Accounts, form: Form, bank_id: int) -> Response:
    """Set the opening and closing balance of a month."""
    data = dict(form) | {"month": parse_month(str(form.get("month") or ""))}
    try:
        masters.set_month_balance(db, user, bank_id, validate(BalanceForm, data))
    except FieldErrors as exc:
        db.rollback()
        bank = masters.get_master(db, Bank, bank_id)
        return _screen(
            request, db, bank, 422, panel="balance", balance=dict(form), errors=exc.fields
        )
    return redirect(request, db, "/masters/banks", "Balance saved.")


@router.post("/{bank_id}/active")
def active(request: Request, db: Db, user: Accounts, form: Form, bank_id: int) -> Response:
    """Deactivate or reactivate a bank."""
    on = form.get("active") == "1"
    masters.set_active(db, user, Bank, bank_id, on)
    return redirect(request, db, "/masters/banks", "Bank activated." if on else "Bank deactivated.")
