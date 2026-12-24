"""Bank statement upload screen (FR-04)."""

from datetime import date
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from app.core.dates import MONTHS, add_months
from app.core.errors import AppError
from app.core.models import Bank
from app.core.money import format_inr
from app.core.web import (
    Accounts,
    Db,
    Form,
    download,
    optional_int,
    page,
    redirect,
    required_month,
)
from app.services import config, exports, masters, statements

router = APIRouter(prefix="/statements")


def _screen(request: Request, db: Session, status: int = 200, **context: Any) -> Response:
    today = date.today()
    last = add_months(today.replace(day=1), -1)
    values = {
        "banks": masters.list_masters(db, Bank),
        "months": MONTHS,
        "years": range(today.year, today.year - 8, -1),
        "form": {"year": last.year, "month": last.month, "bank_id": None},
        "problem": None,
    }
    return page(request, db, "recon/upload.html", values | context, status)


def _month(year: Any, month: Any) -> date:
    return required_month(f"{str(year or '')[:4]}-{str(month or '').zfill(2)}")


@router.get("/upload")
def show(request: Request, db: Db, _user: Accounts) -> Response:
    """Show the upload form."""
    return _screen(request, db)


@router.post("/upload")
def upload(request: Request, db: Db, user: Accounts, form: Form) -> Response:
    """Validate and store a statement."""
    entered = {
        "year": str(form.get("year") or ""),
        "month": str(form.get("month") or ""),
        "bank_id": str(form.get("bank_id") or ""),
    }
    try:
        month = _month(entered["year"], entered["month"])
        bank_id = optional_int(entered["bank_id"])
        file = form.get("file")
        if bank_id is None:
            raise AppError("Select the bank.")
        if not isinstance(file, UploadFile) or not file.filename:
            raise AppError("Choose the statement file.")
        bank = masters.get_master(db, Bank, bank_id)
        content = file.file.read(statements.MAX_BYTES + 1)
        recon = statements.upload_statement(db, user, bank, month, file.filename, content)
    except AppError as exc:
        db.rollback()
        return _screen(request, db, 422, form=entered, problem=exc)
    message = "Statement uploaded. Compare the totals with the bank statement, then run matching."
    return redirect(request, db, f"/recon/{recon.id}", message)


@router.get("/previous-closing")
def previous_closing(
    db: Db, _user: Accounts, bank_id: int, year: str = "", month: str = ""
) -> JSONResponse:
    """Return the closing balance of the previous month."""
    try:
        bank = masters.get_master(db, Bank, bank_id)
        balance = statements.check_month(db, bank, _month(year, month))
    except AppError as exc:
        return JSONResponse({"balance": "", "message": exc.message})
    return JSONResponse({"balance": format_inr(balance), "message": ""})


@router.get("/template")
def template(db: Db, _user: Accounts, bank_id: str = "") -> Response:
    """Download an empty statement in the format of the bank."""
    selected = optional_int(bank_id)
    mapping, name = None, "Bank"
    if selected:
        bank = masters.get_master(db, Bank, selected)
        mapping = config.bank_mapping(db, bank.id, bank.statement_format)
        name = bank.statement_format
    content = exports.template_xlsx(name, mapping)
    return download(content, f"{name}_statement_template.xlsx", exports.XLSX)
