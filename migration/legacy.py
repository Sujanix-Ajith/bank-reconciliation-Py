"""Reads the database of the existing PHP application."""

import re
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import MetaData, Table, create_engine, select
from sqlalchemy.engine import Engine

from app.core.dates import MONTHS

DATE_FORMATS = ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y %H:%M:%S")
# The existing database has one misspelt table name.
RECON_TABLES = ("tbl_reconcilation", "tbl_reconciliation")


class LegacyDatabase:
    """Read-only access to the tables of the existing application."""

    def __init__(self, url: str) -> None:
        self.engine: Engine = create_engine(url, hide_parameters=True)
        self.metadata = MetaData()
        self.metadata.reflect(self.engine)

    def recon_table(self) -> str:
        """Return the name of the reconciliation table."""
        return next(name for name in RECON_TABLES if name in self.metadata.tables)

    def rows(self, table: str) -> Iterator[dict[str, Any]]:
        """Return the rows of a table in the order of their ID."""
        source: Table | None = self.metadata.tables.get(table)
        if source is None:
            return
        with self.engine.connect() as connection:
            for row in connection.execute(select(source).order_by(source.c.id)).mappings():
                yield dict(row)


def to_amount(value: Any, divisor: int = 1) -> Decimal:
    """Convert a BIGINT or text amount to a Decimal with two places."""
    text = str(value if value is not None else 0).replace(",", "").strip() or "0"
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"amount {text!r} is not valid") from exc
    return (amount / divisor).quantize(Decimal("0.01"))


def to_date(value: Any) -> date:
    """Convert a stored date."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(str(value).strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError(f"date {value!r} is not valid")


def to_month(value: Any) -> int:
    """Convert a month name or number to 1 to 12."""
    text = str(value or "").strip()
    if text.isdigit() and 1 <= int(text) <= 12:
        return int(text)
    for number, name in enumerate(MONTHS, start=1):
        if len(text) >= 3 and name.lower().startswith(text.lower()):
            return number
    raise ValueError(f"month {value!r} is not valid")


def is_credit(value: Any) -> bool:
    """Read the debit or credit marker."""
    text = str(value or "").strip().lower()
    if text in ("cr", "c", "credit"):
        return True
    if text in ("dr", "d", "debit"):
        return False
    raise ValueError(f"debit/credit {value!r} is not valid")


def recon_month(recon: dict[str, Any], first_line: date | None) -> date:
    """Return the month of a reconciliation; the transaction dates win over the stored year."""
    if first_line is not None:
        return first_line.replace(day=1)
    month = to_month(recon["recon_month"])
    years = re.findall(r"\d{4}", str(recon["recon_fiscal_year"]))
    if not years:
        raise ValueError(f"financial year {recon['recon_fiscal_year']!r} is not valid")
    start = int(years[0])
    return date(start if month >= 4 else start + 1, month, 1)


def tag_path(detail: dict[str, Any]) -> tuple[int, ...]:
    """Return the tags of a transaction, up to the first empty one."""
    path = []
    for number in range(1, 7):
        tag = detail.get(f"tag{number}")
        if not tag:
            break
        path.append(int(tag))
    return tuple(path[:5])
