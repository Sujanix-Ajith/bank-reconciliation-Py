"""Configuration screen (FR-12.3)."""

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app.core.dates import is_fiscal_year
from app.core.errors import FieldErrors
from app.core.models import Bank
from app.core.web import Admin, Db, Form, page, redirect
from app.services import audit, config, filestore, masters
from app.services.reports import bank_labels
from app.services.statement_parser import MAPPING_FIELDS

router = APIRouter(prefix="/admin/config")


def _screen(request: Request, db: Session, status: int = 200, **context: Any) -> Response:
    banks = masters.list_masters(db, Bank)
    values = {
        "banks": banks,
        "labels": bank_labels(db),
        "mappings": {b.id: config.bank_mapping(db, b.id, b.statement_format) for b in banks},
        "fields": MAPPING_FIELDS,
        "edit": None,
        "form": {
            "current_fy": config.current_year(db),
            "financial_years": ", ".join(config.financial_years(db)),
            "session_timeout": config.session_minutes(db),
            "file_store_path": str(filestore.store_path(db)),
        },
    }
    return page(request, db, "admin/config.html", values | context, status)


@router.get("")
def show(request: Request, db: Db, _admin: Admin, edit: int | None = None) -> Response:
    """Show the settings and the column mapping of each bank."""
    bank = masters.get_master(db, Bank, edit) if edit else None
    mapping = config.bank_mapping(db, bank.id, bank.statement_format) if bank else None
    return _screen(request, db, edit=bank, mapping=mapping)


def _check(form: FormData) -> dict[str, Any]:
    errors = {}
    years = [y.strip() for y in str(form.get("financial_years") or "").split(",") if y.strip()]
    current = str(form.get("current_fy") or "").strip()
    timeout = str(form.get("session_timeout") or "").strip()
    path = str(form.get("file_store_path") or "").strip()
    if not is_fiscal_year(current):
        errors["current_fy"] = "Enter a financial year such as 2026-27"
    if not all(is_fiscal_year(year) for year in years):
        errors["financial_years"] = "Enter years such as 2026-27, separated by commas"
    if not timeout.isdigit() or not 5 <= int(timeout) <= 240:
        errors["session_timeout"] = "Enter 5 to 240 minutes"
    if not Path(path).is_absolute() or not Path(path).is_dir():
        errors["file_store_path"] = "Enter the full path of a folder that exists on the server"
    if errors:
        raise FieldErrors(errors)
    return {
        "current_fy": current,
        "financial_years": sorted({*years, current}),
        "session_timeout": int(timeout),
        "file_store_path": path,
    }


@router.post("")
def save(request: Request, db: Db, admin: Admin, form: Form) -> Response:
    """Save the application settings."""
    try:
        values = _check(form)
    except FieldErrors as exc:
        return _screen(request, db, 422, form=dict(form), errors=exc.fields)
    for name, value in values.items():
        config.set_value(db, name, value)
    audit.record(db, admin.id, "update", "config", None, "Application settings saved")
    db.commit()
    return redirect(request, db, "/admin/config", "Settings saved.")


@router.post("/mapping/{bank_id}")
def save_mapping(request: Request, db: Db, admin: Admin, form: Form, bank_id: int) -> Response:
    """Save the statement column mapping of a bank."""
    bank = masters.get_master(db, Bank, bank_id)
    mapping: dict[str, Any] = {
        name: str(form.get(name) or "").strip()[:300] for name in [*MAPPING_FIELDS, "date_format"]
    }
    skip = str(form.get("skip_rows") or "").split(",")
    mapping["skip_rows"] = [text.strip().lower() for text in skip if text.strip()]
    needed = ["date", "narration", "balance"]
    needed += ["amount", "drcr"] if mapping["amount"] or mapping["drcr"] else ["debit", "credit"]
    errors = {name: "This column is required" for name in needed if not mapping[name]}
    if errors:
        return _screen(request, db, 422, edit=bank, mapping=mapping, errors=errors)
    config.set_value(db, f"mapping.{bank_id}", mapping)
    audit.record(
        db, admin.id, "update", "config", bank_id, f"Column mapping saved for {bank.bank_name}"
    )
    db.commit()
    return redirect(request, db, "/admin/config", f"Column mapping saved for {bank.bank_name}.")
