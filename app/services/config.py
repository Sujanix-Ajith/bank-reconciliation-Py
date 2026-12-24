"""Application configuration kept in tbl_generic_master (FR-12.3)."""

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.dates import fiscal_year
from app.core.models import ConfigItem

DEFAULT_MAPPINGS: dict[str, dict[str, Any]] = {
    "SBI": {
        "date": "Txn Date|Transaction Date|Date",
        "narration": "Description|Narration",
        "reference": "Ref No./Cheque No.|Reference",
        "debit": "Debit",
        "credit": "Credit",
        "amount": "",
        "drcr": "",
        "balance": "Balance",
        "date_format": "",
        "skip_rows": ["total", "grand total", "statement summary"],
    },
    "ICICI": {
        "date": "Value Date|Txn Posted Date|Transaction Date",
        "narration": "Narration|Description|Transaction Remarks",
        "reference": "ChequeNo.|Cheque Number",
        "debit": "Withdrawal Amt|Withdrawal Amount (INR)",
        "credit": "Deposit Amt|Deposit Amount (INR)",
        "amount": "",
        "drcr": "",
        "balance": "Closing Balance|Balance (INR)|Available Balance(INR)",
        "date_format": "",
        "skip_rows": ["total", "grand total", "page total", "legends"],
    },
    "Other": {
        "date": "Date",
        "narration": "Narration",
        "reference": "Reference",
        "debit": "Debit",
        "credit": "Credit",
        "amount": "",
        "drcr": "",
        "balance": "Balance",
        "date_format": "",
        "skip_rows": ["total", "grand total"],
    },
}


def get_value(db: Session, name: str, default: Any = None) -> Any:
    """Read one setting."""
    item = db.scalar(select(ConfigItem).where(ConfigItem.name == name))
    return default if item is None else item.value


def set_value(db: Session, name: str, value: Any) -> None:
    """Write one setting. The caller commits."""
    item = db.scalar(select(ConfigItem).where(ConfigItem.name == name))
    if item is None:
        db.add(ConfigItem(name=name, value=value))
    else:
        item.value = value


def session_minutes(db: Session) -> int:
    """Return the idle time after which a session ends."""
    return int(get_value(db, "session_timeout", 30))


def current_year(db: Session) -> str:
    """Return the financial year selected by default."""
    return get_value(db, "current_fy") or fiscal_year(date.today())


def financial_years(db: Session) -> list[str]:
    """Return the financial years offered in the filters, newest first."""
    years = set(get_value(db, "financial_years", []))
    years |= {current_year(db), fiscal_year(date.today())}
    return sorted(years, reverse=True)


def bank_mapping(db: Session, bank_id: int, statement_format: str) -> dict[str, Any]:
    """Return the column mapping of a bank, or the default of its statement format."""
    default = DEFAULT_MAPPINGS.get(statement_format, DEFAULT_MAPPINGS["Other"])
    return get_value(db, f"mapping.{bank_id}") or default
