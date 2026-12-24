"""Bank statement parser. One parser reads every bank through its column mapping (FR-04)."""

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import openpyxl
import xlrd

from app.core.errors import AppError

MAX_ROWS = 60_000
MAX_COLUMNS = 60
CENT = Decimal("0.01")
LIMIT = Decimal("999999999999.99")
OPENING_TEXT = re.compile(r"\b(opening balance|brought forward|balance b/?f)\b", re.I)
CLOSING_TEXT = re.compile(r"\b(closing balance|carried forward|balance c/?f)\b", re.I)
DEFAULT_SKIP = ["total", "grand total", "sub total", "page total", "statement summary"]
DATE_FORMATS = [
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%d/%m/%y",
    "%d-%m-%y",
    "%d %b %Y",
    "%d-%b-%Y",
    "%d-%b-%y",
    "%d/%b/%Y",
    "%d %B %Y",
    "%Y-%m-%d",
]
MAPPING_FIELDS = {
    "date": "Date",
    "narration": "Narration",
    "reference": "Reference",
    "debit": "Debit",
    "credit": "Credit",
    "amount": "Amount",
    "drcr": "Dr/Cr",
    "balance": "Balance",
}


class StatementError(AppError):
    """The statement is not valid; nothing is saved."""


@dataclass
class ParsedLine:
    """One transaction of the statement."""

    row: int
    date: date
    narration: str
    reference: str
    debit: Decimal
    credit: Decimal
    balance: Decimal


@dataclass
class ParsedStatement:
    """All transactions and the balances around them."""

    lines: list[ParsedLine]
    opening: Decimal
    closing: Decimal
    skipped: int = 0

    @property
    def total_debit(self) -> Decimal:
        """Return the sum of the debits."""
        return sum((line.debit for line in self.lines), Decimal("0.00"))

    @property
    def total_credit(self) -> Decimal:
        """Return the sum of the credits."""
        return sum((line.credit for line in self.lines), Decimal("0.00"))


@dataclass
class _State:
    lines: list[ParsedLine] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    opening: Decimal | None = None
    closing: Decimal | None = None
    totals: tuple[Decimal, Decimal] | None = None
    skipped: int = 0


def parse_statement(content: bytes, file_name: str, mapping: dict[str, Any]) -> ParsedStatement:
    """Read a statement file and return its transactions, or raise StatementError."""
    rows = read_rows(content, file_name)
    header_index, columns = _find_header(rows, mapping)
    skip = [text.lower() for text in mapping.get("skip_rows") or DEFAULT_SKIP]
    formats = [mapping["date_format"]] if mapping.get("date_format") else []
    state = _State()
    _balances_above_header(rows[:header_index], state)
    for number, row in enumerate(rows[header_index + 1 :], start=header_index + 2):
        _read_row(number, row, columns, skip, formats + DATE_FORMATS, state)
    if state.errors:
        raise StatementError(f"{len(state.errors)} rows have errors.", state.errors)
    return _finish(state)


def read_rows(content: bytes, file_name: str) -> list[list[Any]]:
    """Read the cells of an XLSX, XLS or CSV file. Text files saved as .xls are accepted."""
    if not content:
        raise StatementError("The file is empty.")
    if not file_name.lower().endswith((".xls", ".xlsx", ".csv")):
        raise StatementError("Choose an XLS, XLSX or CSV file.")
    try:
        if content[:4] == b"PK\x03\x04":
            rows = _xlsx_rows(content)
        elif content[:4] == b"\xd0\xcf\x11\xe0":
            rows = _xls_rows(content)
        else:
            rows = _text_rows(content)
    except StatementError:
        raise
    except Exception as exc:
        raise StatementError(
            "The file could not be read. Download it from the bank again."
        ) from exc
    if len(rows) > MAX_ROWS:
        raise StatementError(f"The file has more than {MAX_ROWS:,} rows.")
    return rows


def _xlsx_rows(content: bytes) -> list[list[Any]]:
    book = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        sheet = book.worksheets[0]
        sheet.reset_dimensions()
        rows: list[list[Any]] = []
        for row in sheet.iter_rows(values_only=True, max_col=MAX_COLUMNS):
            rows.append(list(row))
            if len(rows) > MAX_ROWS:
                break
        return rows
    finally:
        book.close()


def _xls_rows(content: bytes) -> list[list[Any]]:
    book = xlrd.open_workbook(file_contents=content)
    sheet = book.sheet_by_index(0)
    rows = []
    for index in range(sheet.nrows):
        row = []
        for cell in sheet.row(index)[:MAX_COLUMNS]:
            if cell.ctype == xlrd.XL_CELL_DATE:
                row.append(xlrd.xldate_as_datetime(cell.value, book.datemode))
            else:
                row.append(cell.value)
        rows.append(row)
    return rows


def _text_rows(content: bytes) -> list[list[Any]]:
    if b"\x00" in content[:2000] and content[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        raise StatementError("The file is not a bank statement.")
    text = ""
    encodings = ["utf-16"] if content[:2] in (b"\xff\xfe", b"\xfe\xff") else ["utf-8-sig", "cp1252"]
    for encoding in encodings:
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    sample = text[:20_000]
    delimiter = max(",\t;|", key=sample.count)
    return [list(row) for row in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)]


def _key(value: Any) -> str:
    """Compare column names without case, spaces or punctuation."""
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _aliases(mapping: dict[str, Any], name: str) -> list[str]:
    return [part.strip() for part in str(mapping.get(name) or "").split("|") if part.strip()]


def _find_header(
    rows: list[list[Any]], mapping: dict[str, Any]
) -> tuple[int, dict[str, list[int]]]:
    required = ["date", "narration", "balance"]
    required += ["amount", "drcr"] if _aliases(mapping, "amount") else ["debit", "credit"]
    best: tuple[int, dict[str, list[int]]] = (0, {})
    for index, row in enumerate(rows[:200]):
        keys = [_key(cell) for cell in row]
        found: dict[str, list[int]] = {}
        for name in MAPPING_FIELDS:
            positions = [keys.index(_key(a)) for a in _aliases(mapping, name) if _key(a) in keys]
            if positions:
                found[name] = positions
        if len(found) > len(best[1]):
            best = (index, found)
        if all(name in found for name in required):
            return index, found
    missing = [
        f'"{" or ".join(_aliases(mapping, name)) or MAPPING_FIELDS[name]}"'
        for name in required
        if name not in best[1]
    ]
    raise StatementError(f"Missing column: {', '.join(missing)}. Check the column mapping.")


def _cell(row: list[Any], positions: list[int] | None) -> Any:
    """Return the first filled cell among the mapped columns."""
    for position in positions or []:
        if position < len(row):
            value = row[position]
            if isinstance(value, str):
                value = value.strip()
            if value not in (None, "", "-"):
                return value
    return None


def parse_amount(value: Any) -> Decimal | None:
    """Convert a cell to Decimal. A trailing Dr makes a balance negative."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("not an amount")
    text = str(value).strip().replace(",", "").replace("₹", "").replace("INR", "").strip()
    if not text or text == "-":
        return None
    sign = 1
    suffix = re.search(r"\s*(cr|dr)\.?$", text, re.I)
    if suffix:
        sign = -1 if suffix.group(1).lower() == "dr" else 1
        text = text[: suffix.start()].strip()
    if text.startswith("(") and text.endswith(")"):
        sign, text = -sign, text[1:-1]
    try:
        amount = Decimal(text)
        if not amount.is_finite() or abs(amount) > LIMIT:
            raise ValueError("not an amount")
        return (amount * sign).quantize(CENT)
    except InvalidOperation as exc:
        raise ValueError("not an amount") from exc


def parse_date(value: Any, formats: list[str]) -> date | None:
    """Convert a cell to a date, or return None when it is not a date."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    for candidate in (text, text.split(" ")[0]):
        for fmt in formats:
            try:
                return datetime.strptime(candidate, fmt).date()
            except ValueError:
                continue
    return None


def _row_text(row: list[Any]) -> str:
    return " ".join(str(cell).strip() for cell in row if isinstance(cell, str) and cell.strip())


def _last_amount(row: list[Any]) -> Decimal | None:
    for cell in reversed(row):
        try:
            amount = parse_amount(cell)
        except ValueError:
            continue
        if amount is not None:
            return amount
    return None


def _balances_above_header(rows: list[list[Any]], state: _State) -> None:
    for row in rows:
        text = _row_text(row)
        if OPENING_TEXT.search(text):
            state.opening = _last_amount(row)


def _amounts(row: list[Any], columns: dict[str, list[int]]) -> tuple[Decimal, Decimal]:
    zero = Decimal("0.00")
    if "amount" in columns and "drcr" in columns:
        amount = parse_amount(_cell(row, columns["amount"]))
        if amount is None:
            return zero, zero
        side = str(_cell(row, columns["drcr"]) or "").strip().upper()
        if side not in ("DR", "CR", "D", "C", "DEBIT", "CREDIT"):
            raise ValueError("Dr/Cr is missing")
        return (amount, zero) if side.startswith("D") else (zero, amount)
    debit = parse_amount(_cell(row, columns.get("debit")))
    credit = parse_amount(_cell(row, columns.get("credit")))
    return debit or zero, credit or zero


def _read_row(
    number: int,
    row: list[Any],
    columns: dict[str, list[int]],
    skip: list[str],
    formats: list[str],
    state: _State,
) -> None:
    text = _row_text(row)
    if not any(cell not in (None, "") for cell in row):
        return
    raw_date = _cell(row, columns["date"])
    day = parse_date(raw_date, formats)
    problem = ""
    debit = credit = Decimal("0.00")
    try:
        debit, credit = _amounts(row, columns)
    except ValueError as exc:
        problem = str(exc) if "Dr/Cr" in str(exc) else "amount is not valid"
    has_amount = bool(debit or credit)
    if not has_amount and OPENING_TEXT.search(text):
        state.opening = _balance_of(row, columns)
        state.skipped += 1
        return
    if not has_amount and CLOSING_TEXT.search(text):
        state.closing = _balance_of(row, columns)
        state.skipped += 1
        return
    if day is None and _is_footer(row, skip):
        if has_amount and state.totals is None:
            state.totals = (debit, credit)
        state.skipped += 1
        return
    if day is None and not has_amount and (not problem or raw_date is None):
        state.skipped += 1
        return
    _add_line(number, row, columns, (day, debit, credit, problem), state)


def _balance_of(row: list[Any], columns: dict[str, list[int]]) -> Decimal | None:
    try:
        balance = parse_amount(_cell(row, columns["balance"]))
    except ValueError:
        balance = None
    return balance if balance is not None else _last_amount(row)


def _is_footer(row: list[Any], skip: list[str]) -> bool:
    cells = [str(c).strip().lower().rstrip(":") for c in row if isinstance(c, str) and c.strip()]
    return any(cell == text or cell.startswith(text + " ") for cell in cells[:3] for text in skip)


def _add_line(
    number: int,
    row: list[Any],
    columns: dict[str, list[int]],
    values: tuple[date | None, Decimal, Decimal, str],
    state: _State,
) -> None:
    day, debit, credit, problem = values
    problems = [problem] if problem else []
    if day is None:
        problems.append("date is not valid")
    if not problem and not debit and not credit:
        problems.append("amount is missing")
    if debit and credit:
        problems.append("both debit and credit are filled")
    if debit < 0 or credit < 0:
        problems.append("amount is negative")
    balance = None
    try:
        balance = parse_amount(_cell(row, columns["balance"]))
        if balance is None:
            problems.append("balance is missing")
    except ValueError:
        problems.append("balance is not valid")
    narration = " ".join(str(_cell(row, columns["narration"]) or "").split())
    if not narration:
        problems.append("narration is missing")
    if problems or day is None or balance is None:
        state.errors.append(f"Row {number}: {', '.join(problems)}")
        return
    reference = _cell(row, columns.get("reference"))
    if isinstance(reference, float) and reference.is_integer():
        reference = int(reference)
    state.lines.append(
        ParsedLine(
            number, day, narration, str(reference or "").strip()[:191], debit, credit, balance
        )
    )


def _breaks(lines: list[ParsedLine]) -> list[int]:
    """Return the positions where the running balance does not follow the amounts."""
    return [
        index
        for index in range(1, len(lines))
        if lines[index - 1].balance + lines[index].credit - lines[index].debit
        != lines[index].balance
    ]


def _finish(state: _State) -> ParsedStatement:
    lines = state.lines
    if not lines:
        if state.opening is None:
            raise StatementError("No transactions were found in the file.")
        closing = state.closing if state.closing is not None else state.opening
        if closing != state.opening:
            raise StatementError("The balance changes but no transactions were found.")
        return ParsedStatement([], state.opening, closing, state.skipped)
    if _breaks(lines) and not _breaks(lines[::-1]):
        lines = lines[::-1]
    breaks = _breaks(lines)
    if breaks:
        raise StatementError(
            f"The balance does not follow the amounts in {len(breaks)} rows.",
            [f"Row {lines[i].row}: balance does not follow the row before it" for i in breaks],
        )
    derived = lines[0].balance - lines[0].credit + lines[0].debit
    if state.opening is not None and state.opening != derived:
        raise StatementError(
            f"The opening balance {state.opening:,.2f} does not lead to the first transaction."
        )
    if state.closing is not None and state.closing != lines[-1].balance:
        raise StatementError(
            f"The closing balance {state.closing:,.2f} differs from the last transaction."
        )
    result = ParsedStatement(lines, derived, lines[-1].balance, state.skipped)
    if state.totals and state.totals != (result.total_debit, result.total_credit):
        raise StatementError(
            "The totals row does not match the transactions: "
            f"debit {state.totals[0]:,.2f} against {result.total_debit:,.2f}, "
            f"credit {state.totals[1]:,.2f} against {result.total_credit:,.2f}."
        )
    return result
