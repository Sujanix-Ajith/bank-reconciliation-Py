"""Bank, category, vendor and project masters (FR-01 to FR-03)."""

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, Field, ValidationError, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.crypto import blind_index
from app.core.dates import month_label
from app.core.errors import AppError, FieldErrors, NotFoundError
from app.core.models import (
    Bank,
    BankAdjustment,
    Category,
    NarrationRule,
    Project,
    Reconciliation,
    ReconDetail,
    User,
    Vendor,
)
from app.services import audit

IFSC = re.compile(r"[A-Z]{4}0[A-Z0-9]{6}")
GSTIN = re.compile(r"\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]")
PAN = re.compile(r"[A-Z]{5}\d{4}[A-Z]")


def _money(value: Any) -> Any:
    if isinstance(value, Decimal):
        return value
    text = str(value or "0").replace(",", "").replace("₹", "").strip() or "0"
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("Enter an amount such as 10,00,000.00") from exc
    if not amount.is_finite() or abs(amount) > Decimal("999999999999.99"):
        raise ValueError("Enter an amount such as 10,00,000.00")
    if amount != amount.quantize(Decimal("0.01")):
        raise ValueError("Use at most two decimal places")
    return amount.quantize(Decimal("0.01"))


def _optional_id(value: Any) -> Any:
    return None if value in ("", None) else value


Amount = Annotated[Decimal, BeforeValidator(_money)]
OptionalId = Annotated[int | None, BeforeValidator(_optional_id)]


class BankForm(BaseModel):
    """Bank master fields."""

    bank_name: str = Field(min_length=1, max_length=191)
    branch: str = Field(min_length=1, max_length=191)
    account_number: str
    ifsc_code: str
    account_type: str = Field(pattern="^(Current|Savings|Overdraft|Cash credit)$")
    statement_format: str = Field(pattern="^(SBI|ICICI|Other)$")
    opening_balance: Amount = Decimal("0.00")

    @field_validator("account_number")
    @classmethod
    def _account(cls, value: str) -> str:
        value = value.replace(" ", "")
        if not re.fullmatch(r"\d{9,18}", value):
            raise ValueError("Enter 9 to 18 digits")
        return value

    @field_validator("ifsc_code")
    @classmethod
    def _ifsc(cls, value: str) -> str:
        return _code(value, IFSC, "Enter an IFSC such as SBIN0001234")


class BalanceForm(BaseModel):
    """Opening and closing balance of a month."""

    month: date
    opening_balance: Amount
    closing_balance: Amount
    remarks: str = Field(default="", max_length=500)


class CategoryForm(BaseModel):
    """Category master fields."""

    name: str = Field(min_length=1, max_length=191)
    level: int = Field(ge=1, le=6)
    parent_id: OptionalId = None
    type: str = Field(default="expenditure", pattern="^(income|expenditure)$")


class VendorForm(BaseModel):
    """Vendor ledger master fields."""

    vendor_code: str = Field(min_length=1, max_length=50)
    vendor_name: str = Field(min_length=1, max_length=191)
    vendor_type: str = Field(pattern="^(Vendor|Client)$")
    gstin: str = ""
    pan: str = ""
    bank_name: str = Field(default="", max_length=191)
    account_number: str = ""
    ifsc_code: str = ""
    contact: str = Field(default="", max_length=100)
    address: str = Field(default="", max_length=2000)
    project_id: OptionalId = None

    @field_validator("gstin")
    @classmethod
    def _gstin(cls, value: str) -> str:
        return _code(value, GSTIN, "Enter a GSTIN such as 29ABCDE1234F1Z5", optional=True)

    @field_validator("pan")
    @classmethod
    def _pan(cls, value: str) -> str:
        return _code(value, PAN, "Enter a PAN such as ABCDE1234F", optional=True)

    @field_validator("ifsc_code")
    @classmethod
    def _ifsc(cls, value: str) -> str:
        return _code(value, IFSC, "Enter an IFSC such as SBIN0001234", optional=True)

    @field_validator("account_number")
    @classmethod
    def _account(cls, value: str) -> str:
        value = value.replace(" ", "")
        if value and not re.fullmatch(r"\d{9,18}", value):
            raise ValueError("Enter 9 to 18 digits")
        return value


class ProjectForm(BaseModel):
    """Project master fields."""

    name: str = Field(min_length=1, max_length=191)
    description: str = Field(default="", max_length=2000)


def _code(value: str, pattern: re.Pattern[str], message: str, optional: bool = False) -> str:
    value = value.strip().upper()
    if optional and not value:
        return ""
    if not pattern.fullmatch(value):
        raise ValueError(message)
    return value


def validate[FormT: BaseModel](form: type[FormT], data: dict[str, Any]) -> FormT:
    """Build a form model, turning validation errors into messages for each field."""
    cleaned = {k: v.strip() if isinstance(v, str) else v for k, v in data.items()}
    try:
        return form.model_validate(cleaned)
    except ValidationError as exc:
        fields: dict[str, str] = {}
        for error in exc.errors():
            name = str(error["loc"][0]) if error["loc"] else "form"
            fields.setdefault(name, _message(error))
        raise FieldErrors(fields) from exc


def _message(error: Any) -> str:
    if error["type"] in ("missing", "string_too_short"):
        return "This field is required"
    if error["type"] == "string_too_long":
        return f"Use at most {error['ctx']['max_length']} characters"
    if error["type"] == "value_error":
        return str(error["ctx"]["error"])
    return "Select a valid value"


def get_master[MasterT: (Bank, Category, Vendor, Project)](
    db: Session, model: type[MasterT], record_id: int
) -> MasterT:
    """Load a master record or raise NotFoundError."""
    record = db.get(model, record_id)
    if record is None:
        raise NotFoundError("The record was not found.")
    return record


def _commit(db: Session, field: str, message: str) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise FieldErrors({field: message}) from exc


def list_masters[MasterT: (Bank, Category, Vendor, Project)](
    db: Session, model: type[MasterT], active: bool = True, search: str = ""
) -> list[MasterT]:
    """List master records by name."""
    names: dict[Any, Any] = {
        Bank: Bank.bank_name,
        Vendor: Vendor.vendor_name,
        Category: Category.name,
        Project: Project.name,
    }
    column = names[model]
    query = select(model).order_by(column)
    if active:
        query = query.where(model.deleted_at.is_(None))
    if search:
        query = query.where(column.icontains(search, autoescape=True))
    return list(db.scalars(query))


def save_bank(db: Session, user: User, form: BankForm, bank_id: int | None = None) -> Bank:
    """Create or edit a bank account."""
    account_hash = blind_index(form.account_number)
    clash = db.scalar(select(Bank.id).where(Bank.account_hash == account_hash))
    if clash and clash != bank_id:
        raise FieldErrors({"account_number": "Account number already exists"})
    bank = get_master(db, Bank, bank_id) if bank_id else Bank()
    has_recon = bank_id and db.scalar(
        select(Reconciliation.id).where(Reconciliation.bank_id == bank_id).limit(1)
    )
    if has_recon and form.opening_balance != bank.opening_balance:
        raise FieldErrors(
            {"opening_balance": "Cannot be changed: a month of this bank is already reconciled"}
        )
    if not has_recon:
        bank.closing_balance = form.opening_balance
    for name, value in form.model_dump().items():
        setattr(bank, name, value)
    bank.account_hash = account_hash
    db.add(bank)
    db.flush()
    action = "update" if bank_id else "create"
    audit.record(db, user.id, action, "bank", bank.id, f"Bank {bank.bank_name} {action}d")
    _commit(db, "account_number", "Account number already exists")
    return bank


def set_month_balance(db: Session, user: User, bank_id: int, form: BalanceForm) -> None:
    """Set the opening and closing balance of a month that has no statement yet."""
    bank = get_master(db, Bank, bank_id)
    uploaded = db.scalar(
        select(Reconciliation).where(
            Reconciliation.bank_id == bank_id, Reconciliation.month >= form.month
        )
    )
    if uploaded:
        raise FieldErrors({"month": f"{month_label(uploaded.month)} is already reconciled"})
    earlier = db.scalar(select(Reconciliation.id).where(Reconciliation.bank_id == bank_id).limit(1))
    if earlier is None:
        bank.opening_balance = form.opening_balance
    bank.closing_balance = form.closing_balance
    db.add(BankAdjustment(bank_id=bank_id, adjusted_by=user.id, **form.model_dump()))
    audit.record(
        db,
        user.id,
        "balance",
        "bank",
        bank_id,
        f"Balance of {bank.bank_name} set for {month_label(form.month)}",
    )
    db.commit()


def save_category(
    db: Session, user: User, form: CategoryForm, category_id: int | None = None
) -> Category:
    """Create a category under its parent, or rename one."""
    category = get_master(db, Category, category_id) if category_id else Category()
    if category_id is None:
        _place_category(db, category, form)
    clash = db.scalar(
        select(Category.id).where(
            (
                Category.parent_id.is_(None)
                if category.parent_id is None
                else Category.parent_id == category.parent_id
            ),
            func.lower(Category.name) == form.name.lower(),
            Category.id != (category_id or 0),
        )
    )
    if clash:
        raise FieldErrors({"name": "Category already exists"})
    category.name = form.name
    db.add(category)
    db.flush()
    action = "update" if category_id else "create"
    audit.record(db, user.id, action, "category", category.id, f"Category {form.name} {action}d")
    db.commit()
    return category


def _place_category(db: Session, category: Category, form: CategoryForm) -> None:
    category.level = form.level
    if form.level == 1:
        category.parent_id, category.type = None, form.type
        return
    parent = db.get(Category, form.parent_id) if form.parent_id else None
    if parent is None:
        raise FieldErrors({"parent_id": "Select the parent category"})
    if parent.level != form.level - 1:
        raise FieldErrors({"parent_id": f"Select a parent of level {form.level - 1}"})
    if parent.deleted_at:
        raise FieldErrors({"parent_id": "The parent category is inactive"})
    category.parent_id, category.type = parent.id, parent.type


def delete_category(db: Session, user: User, category_id: int) -> None:
    """Delete a category that was never used; a used one can only be deactivated."""
    category = get_master(db, Category, category_id)
    used = db.scalar(select(ReconDetail.id).where(ReconDetail.category_id == category_id).limit(1))
    if used:
        raise AppError("This category is used in a reconciliation. Deactivate it instead.")
    if db.scalar(select(NarrationRule.id).where(NarrationRule.category_id == category_id).limit(1)):
        raise AppError("This category is used in a narration rule. Deactivate it instead.")
    if db.scalar(select(Category.id).where(Category.parent_id == category_id).limit(1)):
        raise AppError("This category has child categories. Deactivate it instead.")
    audit.record(
        db, user.id, "delete", "category", category_id, f"Category {category.name} deleted"
    )
    db.delete(category)
    db.commit()


def save_vendor(db: Session, user: User, form: VendorForm, vendor_id: int | None = None) -> Vendor:
    """Create or edit a vendor or client."""
    clash = db.scalar(
        select(Vendor.id).where(func.lower(Vendor.vendor_code) == form.vendor_code.lower())
    )
    if clash and clash != vendor_id:
        raise FieldErrors({"vendor_code": "Vendor code already exists"})
    if form.project_id and db.get(Project, form.project_id) is None:
        raise FieldErrors({"project_id": "Select a valid value"})
    vendor = get_master(db, Vendor, vendor_id) if vendor_id else Vendor()
    for name, value in form.model_dump().items():
        setattr(vendor, name, value)
    db.add(vendor)
    db.flush()
    action = "update" if vendor_id else "create"
    audit.record(
        db, user.id, action, "vendor", vendor.id, f"{form.vendor_type} {form.vendor_name} {action}d"
    )
    _commit(db, "vendor_code", "Vendor code already exists")
    return vendor


def find_vendors(db: Session, search: str) -> list[Vendor]:
    """Search vendors by name or code, inactive ones included."""
    query = select(Vendor).order_by(Vendor.vendor_name)
    if search:
        query = query.where(
            or_(
                Vendor.vendor_name.icontains(search, autoescape=True),
                Vendor.vendor_code.icontains(search, autoescape=True),
            )
        )
    return list(db.scalars(query))


def save_project(
    db: Session, user: User, form: ProjectForm, project_id: int | None = None
) -> Project:
    """Create or edit a project."""
    clash = db.scalar(select(Project.id).where(func.lower(Project.name) == form.name.lower()))
    if clash and clash != project_id:
        raise FieldErrors({"name": "Project already exists"})
    project = get_master(db, Project, project_id) if project_id else Project()
    project.name, project.description = form.name, form.description
    db.add(project)
    db.flush()
    action = "update" if project_id else "create"
    audit.record(db, user.id, action, "project", project.id, f"Project {form.name} {action}d")
    _commit(db, "name", "Project already exists")
    return project


def set_active[MasterT: (Bank, Category, Vendor, Project)](
    db: Session, user: User, model: type[MasterT], record_id: int, active: bool
) -> None:
    """Deactivate or reactivate a master record; it is never removed."""
    record = get_master(db, model, record_id)
    record.deleted_at = None if active else datetime.now()
    subject = model.__name__.lower()
    action = "activate" if active else "deactivate"
    audit.record(db, user.id, action, subject, record_id, f"{model.__name__} {action}d")
    db.commit()
