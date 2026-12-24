"""Statement upload: balance checks and storage in one transaction (FR-04)."""

from datetime import date
from decimal import Decimal

from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.dates import add_months, fiscal_year, month_label
from app.core.models import Bank, BankAdjustment, Reconciliation, ReconDetail, User
from app.services import audit, config, filestore
from app.services.statement_parser import ParsedStatement, StatementError, parse_statement

MAX_BYTES = 10 * 1024 * 1024


def previous_closing(db: Session, bank: Bank, month: date) -> Decimal:
    """Return the balance the statement of this month has to start with."""
    earlier = db.scalar(
        select(Reconciliation)
        .where(Reconciliation.bank_id == bank.id, Reconciliation.month < month)
        .order_by(Reconciliation.month.desc())
    )
    manual = db.scalar(
        select(BankAdjustment)
        .where(BankAdjustment.bank_id == bank.id, BankAdjustment.month == month)
        .order_by(BankAdjustment.id.desc())
    )
    if earlier and earlier.month == add_months(month, -1):
        return earlier.closing_balance
    if manual:
        return manual.opening_balance
    if earlier:
        raise StatementError(
            f"The statement of {month_label(add_months(earlier.month, 1))} is not uploaded yet. "
            "Upload the months in order."
        )
    return bank.opening_balance


def check_month(db: Session, bank: Bank, month: date) -> Decimal:
    """Reject a duplicate or out-of-sequence month and return the expected opening balance."""
    if month > date.today().replace(day=1):
        raise StatementError("This month has not started yet.")
    query = select(Reconciliation).where(Reconciliation.bank_id == bank.id)
    if db.scalar(query.where(Reconciliation.month == month)):
        raise StatementError(
            f"Statement already uploaded for {bank.bank_name}, {month_label(month)}."
        )
    if db.scalar(query.where(Reconciliation.month > month).limit(1)):
        raise StatementError("A later month is already uploaded for this bank.")
    return previous_closing(db, bank, month)


def upload_statement(
    db: Session, user: User, bank: Bank, month: date, file_name: str, content: bytes
) -> Reconciliation:
    """Validate a statement and store it with all its lines, or store nothing."""
    if bank.deleted_at:
        raise StatementError("This bank is inactive.")
    if len(content) > MAX_BYTES:
        raise StatementError("The file is larger than 10 MB.")
    expected = check_month(db, bank, month)
    mapping = config.bank_mapping(db, bank.id, bank.statement_format)
    parsed = parse_statement(content, file_name, mapping)
    outside = [line for line in parsed.lines if line.date.replace(day=1) != month]
    if outside:
        raise StatementError(
            f"{len(outside)} rows are not in {month_label(month)}.",
            [f"Row {line.row}: date {line.date:%d-%m-%Y} is outside the month" for line in outside],
        )
    if parsed.opening != expected:
        raise StatementError(
            f"Balance mismatch: the statement opens with {parsed.opening:,.2f} but the previous "
            f"closing balance is {expected:,.2f}."
        )
    path = filestore.save(db, content, f"statements/{month:%Y-%m}")
    try:
        recon = _store(db, user, bank, month, file_name, path, parsed)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        filestore.discard(path)
        raise StatementError("Statement already uploaded for this bank and month.") from exc
    except Exception:
        db.rollback()
        filestore.discard(path)
        raise
    return recon


def _store(
    db: Session,
    user: User,
    bank: Bank,
    month: date,
    file_name: str,
    path: str,
    parsed: ParsedStatement,
) -> Reconciliation:
    recon = Reconciliation(
        bank_id=bank.id,
        month=month,
        fiscal_year=fiscal_year(month),
        opening_balance=parsed.opening,
        closing_balance=parsed.closing,
        file_name=file_name[-255:],
        file_upload=path,
        recon_by=user.id,
    )
    db.add(recon)
    db.flush()
    running = parsed.opening
    rows = []
    for number, line in enumerate(parsed.lines, start=1):
        running += line.credit - line.debit
        rows.append(
            {
                "recon_id": recon.id,
                "line_no": number,
                "date": line.date,
                "narration": line.narration,
                "reference": line.reference,
                "debit": line.debit,
                "credit": line.credit,
                "balance": line.balance,
                "software_balance": running,
                "trans_month": month,
                "bill_month": month,
            }
        )
    if rows:
        db.execute(insert(ReconDetail), rows)
    audit.record(
        db,
        user.id,
        "upload",
        "reconciliation",
        recon.id,
        f"Uploaded {bank.bank_name}, {month_label(month)}: {len(rows)} lines",
        {"lines": len(rows), "skipped_rows": parsed.skipped},
    )
    return recon
