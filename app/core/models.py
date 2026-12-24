"""SQLAlchemy models. Table names follow the data structure in the design document."""

from datetime import date as DateValue
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    inspect,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, EncryptedText, Money

ROLE_ACCOUNTS = "accounts"
ROLE_REVIEWER = "reviewer"
ROLE_ADMIN = "admin"
ROLES = {
    ROLE_ACCOUNTS: "Accounts User",
    ROLE_REVIEWER: "Reviewer",
    ROLE_ADMIN: "Administrator",
}

STATUS_UPLOADED = "uploaded"
STATUS_REVIEW = "in_review"
STATUS_SAVED = "saved"
STATUS_COMPLETED = "completed"
STATUS_LABELS = {
    STATUS_UPLOADED: "Uploaded",
    STATUS_REVIEW: "In review",
    STATUS_SAVED: "Saved",
    STATUS_COMPLETED: "Completed",
}


class Stamps:
    """Created and updated times."""

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.now, onupdate=datetime.now
    )


class User(Stamps, Base):
    """Application user with one role."""

    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    login_id: Mapped[str] = mapped_column(String(100), unique=True)
    name: Mapped[str] = mapped_column(String(191))
    role: Mapped[str] = mapped_column(String(20))
    password: Mapped[str] = mapped_column(String(100))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime)

    @property
    def role_label(self) -> str:
        """Return the role name shown on screen."""
        return ROLES.get(self.role, self.role)


class UserSession(Base):
    """Server-side login session; only a hash of the cookie token is stored."""

    __tablename__ = "user_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    csrf_token: Mapped[str] = mapped_column(String(64))
    last_seen: Mapped[datetime] = mapped_column(DateTime)
    flash: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    user: Mapped[User] = relationship()


class Project(Stamps, Base):
    """Project that a transaction belongs to."""

    __tablename__ = "tbl_project_master"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(191), unique=True)
    description: Mapped[str | None] = mapped_column(Text)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)


class Bank(Stamps, Base):
    """Bank account of the company."""

    __tablename__ = "tbl_bank_master"
    id: Mapped[int] = mapped_column(primary_key=True)
    bank_name: Mapped[str] = mapped_column(String(191))
    branch: Mapped[str] = mapped_column(String(191), default="")
    account_number: Mapped[str] = mapped_column(EncryptedText)
    account_hash: Mapped[str] = mapped_column(String(64), unique=True)
    ifsc_code: Mapped[str] = mapped_column(String(11))
    account_type: Mapped[str] = mapped_column(String(30), default="Current")
    statement_format: Mapped[str] = mapped_column(String(20), default="SBI")
    opening_balance: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    closing_balance: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)

    @property
    def masked_account(self) -> str:
        """Return the account number with only the last four digits visible."""
        return "•••• " + self.account_number[-4:]


class BankAdjustment(Stamps, Base):
    """Opening and closing balance entered by hand for a month."""

    __tablename__ = "tbl_bank_adjustment"
    id: Mapped[int] = mapped_column(primary_key=True)
    bank_id: Mapped[int] = mapped_column(ForeignKey("tbl_bank_master.id"))
    month: Mapped[DateValue] = mapped_column(Date)
    opening_balance: Mapped[Decimal] = mapped_column(Money)
    closing_balance: Mapped[Decimal] = mapped_column(Money)
    remarks: Mapped[str] = mapped_column(String(500), default="")
    adjusted_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


class Category(Stamps, Base):
    """Accounting head in a tree of levels."""

    __tablename__ = "tbl_category_master"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(191))
    level: Mapped[int] = mapped_column(Integer)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("tbl_category_master.id"))
    type: Mapped[str] = mapped_column(String(20))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)


class Vendor(Stamps, Base):
    """Vendor or client ledger."""

    __tablename__ = "tbl_vendor"
    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_code: Mapped[str] = mapped_column(String(50), unique=True)
    vendor_name: Mapped[str] = mapped_column(String(191))
    vendor_type: Mapped[str] = mapped_column(String(10), default="Vendor")
    gstin: Mapped[str] = mapped_column(String(15), default="")
    pan: Mapped[str] = mapped_column(String(10), default="")
    bank_name: Mapped[str] = mapped_column(String(191), default="")
    account_number: Mapped[str | None] = mapped_column(EncryptedText)
    ifsc_code: Mapped[str] = mapped_column(String(11), default="")
    contact: Mapped[str] = mapped_column(String(100), default="")
    address: Mapped[str] = mapped_column(Text, default="")
    project_id: Mapped[int | None] = mapped_column(ForeignKey("tbl_project_master.id"))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)
    project: Mapped[Project | None] = relationship()


class Reconciliation(Stamps, Base):
    """One uploaded statement of a bank account and month."""

    __tablename__ = "tbl_reconciliation"
    __table_args__ = (
        UniqueConstraint("bank_id", "month", name="uq_recon_bank_month"),
        Base.__table_args__,
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    recon_no: Mapped[str | None] = mapped_column(String(40), unique=True)
    bank_id: Mapped[int] = mapped_column(ForeignKey("tbl_bank_master.id"))
    month: Mapped[DateValue] = mapped_column(Date)
    fiscal_year: Mapped[str] = mapped_column(String(7), index=True)
    opening_balance: Mapped[Decimal] = mapped_column(Money)
    closing_balance: Mapped[Decimal] = mapped_column(Money)
    file_name: Mapped[str] = mapped_column(String(255), default="")
    file_upload: Mapped[str] = mapped_column(String(500), default="")
    status: Mapped[str] = mapped_column(String(20), default=STATUS_UPLOADED, index=True)
    recon_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)
    bank: Mapped[Bank] = relationship()

    @property
    def is_completed(self) -> bool:
        """Return True when the month is marked complete."""
        return self.status == STATUS_COMPLETED

    @property
    def status_label(self) -> str:
        """Return the status shown on screen."""
        return STATUS_LABELS[self.status]


class ReconDetail(Stamps, Base):
    """One statement line. Bank values are fixed; only the tagging columns may change."""

    __tablename__ = "tbl_recon_details"
    __table_args__ = (
        Index("ix_details_recon_line", "recon_id", "line_no"),
        Base.__table_args__,
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    recon_id: Mapped[int] = mapped_column(ForeignKey("tbl_reconciliation.id"))
    line_no: Mapped[int] = mapped_column(Integer)
    date: Mapped[DateValue] = mapped_column(Date, index=True)
    narration: Mapped[str] = mapped_column(Text)
    reference: Mapped[str] = mapped_column(String(191), default="")
    debit: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    credit: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    balance: Mapped[Decimal] = mapped_column(Money)
    software_balance: Mapped[Decimal] = mapped_column(Money)
    trans_month: Mapped[DateValue] = mapped_column(Date)
    bill_month: Mapped[DateValue] = mapped_column(Date)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("tbl_category_master.id"))
    vendor_id: Mapped[int | None] = mapped_column(ForeignKey("tbl_vendor.id"))
    project_id: Mapped[int | None] = mapped_column(ForeignKey("tbl_project_master.id"))
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("tbl_category_tag_master.id"))
    tag_source: Mapped[str] = mapped_column(String(10), default="")
    exception_reason: Mapped[str] = mapped_column(String(191), default="")
    is_reversal: Mapped[bool] = mapped_column(Boolean, default=False)
    reversal_of: Mapped[int | None] = mapped_column(Integer)
    recon: Mapped[Reconciliation] = relationship()
    category: Mapped[Category | None] = relationship()
    vendor: Mapped[Vendor | None] = relationship()
    project: Mapped[Project | None] = relationship()

    @property
    def is_tagged(self) -> bool:
        """Return True when the line needs no more tagging."""
        return self.is_reversal or self.category_id is not None

    @property
    def balance_diff(self) -> Decimal:
        """Return the difference between the software and the bank balance."""
        return self.software_balance - self.balance


class NarrationRule(Stamps, Base):
    """Saved tagging applied to matching narrations. Priority 1 is applied first."""

    __tablename__ = "tbl_category_tag_master"
    id: Mapped[int] = mapped_column(primary_key=True)
    narration_pattern: Mapped[str] = mapped_column(String(500))
    priority: Mapped[int] = mapped_column(Integer, default=10)
    category_id: Mapped[int] = mapped_column(ForeignKey("tbl_category_master.id"))
    vendor_id: Mapped[int | None] = mapped_column(ForeignKey("tbl_vendor.id"))
    project_id: Mapped[int | None] = mapped_column(ForeignKey("tbl_project_master.id"))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)
    category: Mapped[Category] = relationship()
    vendor: Mapped[Vendor | None] = relationship()
    project: Mapped[Project | None] = relationship()


class ConfigItem(Stamps, Base):
    """Application configuration, including one statement column mapping per bank."""

    __tablename__ = "tbl_generic_master"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    value: Mapped[Any] = mapped_column(JSON)


class ActivityLog(Base):
    """Audit trail. Never holds account numbers, statement contents or passwords."""

    __tablename__ = "activity_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    action: Mapped[str] = mapped_column(String(50), index=True)
    subject: Mapped[str] = mapped_column(String(50))
    subject_id: Mapped[int | None] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(String(500))
    causer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    properties: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    causer: Mapped[User | None] = relationship()


class ExportJob(Stamps, Base):
    """Large export prepared in the background."""

    __tablename__ = "tbl_export_job"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    title: Mapped[str] = mapped_column(String(255))
    file_name: Mapped[str] = mapped_column(String(255))
    file_path: Mapped[str] = mapped_column(String(500), default="")
    status: Mapped[str] = mapped_column(String(20), default="running")


BANK_VALUES = (
    "recon_id",
    "line_no",
    "date",
    "narration",
    "reference",
    "debit",
    "credit",
    "balance",
    "software_balance",
)


@event.listens_for(ReconDetail, "before_update")
def _block_bank_value_changes(_mapper: Any, _connection: Any, target: ReconDetail) -> None:
    """Reject any change to a value that came from the bank statement."""
    state = inspect(target)
    changed = [name for name in BANK_VALUES if state.attrs[name].history.has_changes()]
    if changed:
        raise ValueError(f"Bank statement values cannot be changed: {', '.join(changed)}")
