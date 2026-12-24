"""Excel and PDF exports. Both are built from the statement shown on screen."""

import io
from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from functools import lru_cache
from itertools import chain
from typing import Any

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas

from app.core.money import format_inr
from app.services.config import DEFAULT_MAPPINGS
from app.services.reports import COLUMNS, Dashboard, ReportRow, Statement

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PDF = "application/pdf"
MONEY_FORMAT = "[>=10000000]##\\,##\\,##\\,##0.00;[>=100000]##\\,##\\,##0.00;##,##0.00"
HEADER_FILL = PatternFill("solid", fgColor="E8F0FE")
BOLD = Font(bold=True)
BALANCE_COLUMNS = ["Bank", "Month", "Opening Balance", "Closing Balance"]
MARGIN, PADDING, FONT_SIZE, LEADING = 12 * mm, 3, 7, 8.5
Row = tuple[bool, list[Any]]  # Bold or not, and the cells.


def _cell(sheet: Any, value: Any, bold: bool = False, header: bool = False) -> WriteOnlyCell:
    """Create a cell. Text is never stored as a formula."""
    cell = WriteOnlyCell(sheet, value=value)
    if isinstance(value, str):
        cell.data_type = "s"
        cell.alignment = Alignment(vertical="top", wrap_text=len(value) > 30)
    elif isinstance(value, date):
        cell.number_format = "DD-MM-YYYY"
    elif value is not None and not isinstance(value, int):
        cell.number_format = MONEY_FORMAT
    if bold or header:
        cell.font = BOLD
    if header:
        cell.fill = HEADER_FILL
    return cell


def _sheet(book: Workbook, title: str, widths: list[int], freeze: str = "") -> Any:
    sheet = book.create_sheet(title)
    for index, width in enumerate(widths):
        sheet.column_dimensions[chr(65 + index)].width = width
    if freeze:
        sheet.freeze_panes = freeze
    return sheet


def _bytes(book: Workbook) -> bytes:
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def statement_xlsx(statement: Statement) -> bytes:
    """Build the Excel file of a statement."""
    book = Workbook(write_only=True)
    sheet = _sheet(book, "Statement", [8, 12, 24, 60, 24, 20, 24, 18, 18], "A5")
    sheet.append([_cell(sheet, statement.title, bold=True)])
    sheet.append([_cell(sheet, statement.subtitle)])
    sheet.append([])
    sheet.append([_cell(sheet, name, header=True) for name in COLUMNS])
    for row in statement.rows:
        sheet.append([_cell(sheet, value, bold=row.kind != "line") for value in row.cells()])
    total = ["", None, "", "Total", "", "", "", statement.debit, statement.credit]
    sheet.append([_cell(sheet, value, bold=True) for value in total])
    if statement.balances:
        balances = _sheet(book, "Bank balances", [36, 14, 20, 20], "A2")
        balances.append([_cell(balances, name, header=True) for name in BALANCE_COLUMNS])
        for item in statement.balances:
            values = [item.bank, item.month, item.opening, item.closing]
            balances.append([_cell(balances, value) for value in values])
    return _bytes(book)


def dashboard_xlsx(title: str, group: str, year: str, data: Dashboard) -> bytes:
    """Build the Excel file of a dashboard."""
    book = Workbook(write_only=True)
    sheet = _sheet(book, "Dashboard", [30, 50, 20, 20, 20], "A5")
    sheet.append([_cell(sheet, title, bold=True)])
    sheet.append([_cell(sheet, f"Financial year {year}")])
    sheet.append([])
    names = [group, "Accounting Head", "Income", "Expenditure", "Net"]
    sheet.append([_cell(sheet, name, header=True) for name in names])
    for row in data.rows:
        values = [row.group, row.head, row.income, row.expenditure, row.net]
        sheet.append([_cell(sheet, value) for value in values])
    total = ["Total", "", data.income, data.expenditure, data.net]
    sheet.append([_cell(sheet, value, bold=True) for value in total])
    return _bytes(book)


@lru_cache(maxsize=50_000)
def _wrap(text: str, width: float, font: str) -> tuple[str, ...]:
    """Split text into lines that fit the width, cutting a word only when it is too long."""
    text = text.replace("›", ">").encode("cp1252", "replace").decode("cp1252")
    lines, line = [], ""
    for word in text.split():
        joined = f"{line} {word}" if line else word
        if stringWidth(joined, font, FONT_SIZE) <= width:
            line = joined
            continue
        if line:
            lines.append(line)
        while stringWidth(word, font, FONT_SIZE) > width:
            size = len(word) - 1
            while size > 1 and stringWidth(word[:size], font, FONT_SIZE) > width:
                size -= 1
            lines.append(word[:size])
            word = word[size:]
        line = word
    return (*lines, line)


class _PdfReport:
    """Draws tables straight onto the pages, which stays fast for tens of thousands of rows."""

    def __init__(self, title: str, subtitle: str) -> None:
        self.buffer = io.BytesIO()
        self.canvas = Canvas(self.buffer, pagesize=landscape(A4), pageCompression=1)
        self.canvas.setTitle(title)
        self.page = 1
        self.top = landscape(A4)[1] - MARGIN
        self.y = self.top - 14
        self.canvas.setFont("Helvetica-Bold", 14)
        self.canvas.drawString(MARGIN, self.y, title)
        self.canvas.setFont("Helvetica", 9)
        for line in _wrap(f"{subtitle} | Amounts in INR", 190 * mm, "Helvetica"):
            self.y -= 14
            self.canvas.drawString(MARGIN, self.y, line)
        self.y -= 4 * mm

    def table(self, head: list[str], widths: list[int], money: int, rows: Iterable[Row]) -> None:
        """Draw a table whose last columns hold money. The heading repeats on every page."""
        self.columns = []
        x = MARGIN
        for index, width in enumerate(widths):
            self.columns.append((x + PADDING, width * mm - 2 * PADDING, index >= len(head) - money))
            x += width * mm
        self.right = x
        self._row(head, bold=True, shaded=True)
        for bold, cells in rows:
            self._row(cells, bold, head=head)
        self.y -= 6 * mm

    def _row(
        self, cells: list[Any], bold: bool, shaded: bool = False, head: list[str] | None = None
    ) -> None:
        font = "Helvetica-Bold" if bold else "Helvetica"
        wrapped = [
            _wrap(_printed(cell), width, font)
            for cell, (_, width, _) in zip(cells, self.columns, strict=True)
        ]
        height = max(len(lines) for lines in wrapped) * LEADING + 2 * PADDING
        if self.y - height < MARGIN + 4 * mm:
            self._end_page()
            self.canvas.showPage()
            self.page += 1
            self.y = self.top
            if head:
                self._row(head, bold=True, shaded=True)
        canvas = self.canvas
        if shaded:
            canvas.setFillColor(HexColor("#E8F0FE"))
            canvas.rect(MARGIN, self.y - height, self.right - MARGIN, height, stroke=0, fill=1)
            canvas.setFillColor(HexColor("#000000"))
        canvas.setFont(font, FONT_SIZE)
        for lines, (x, width, is_money) in zip(wrapped, self.columns, strict=True):
            for number, line in enumerate(lines):
                if line:
                    y = self.y - PADDING - FONT_SIZE - number * LEADING
                    if is_money:
                        canvas.drawRightString(x + width, y, line)
                    else:
                        canvas.drawString(x, y, line)
        self.y -= height
        canvas.setStrokeColor(HexColor("#DADCE0"))
        canvas.setLineWidth(0.25)
        canvas.line(MARGIN, self.y, self.right, self.y)

    def _end_page(self) -> None:
        self.canvas.setFont("Helvetica", FONT_SIZE)
        self.canvas.drawRightString(landscape(A4)[0] - MARGIN, 8 * mm, f"Page {self.page}")

    def finish(self) -> bytes:
        """Close the last page and return the file."""
        self._end_page()
        self.canvas.save()
        return self.buffer.getvalue()


def _printed(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format_inr(value)
    return f"{value:%d-%m-%Y}" if isinstance(value, date) else str(value)


def statement_pdf(statement: Statement) -> bytes:
    """Build the PDF of a statement. Long narrations wrap."""
    report = _PdfReport(statement.title, statement.subtitle)
    if statement.balances:
        balances = [(False, [b.bank, b.month, b.opening, b.closing]) for b in statement.balances]
        report.table(BALANCE_COLUMNS, [90, 30, 45, 45], 2, balances)
    total = ReportRow("subtotal", "Total", debit=statement.debit, credit=statement.credit)
    rows = ((row.kind != "line", row.cells()) for row in chain(statement.rows, [total]))
    report.table(COLUMNS, [12, 18, 32, 80, 32, 26, 27, 23, 23], 2, rows)
    return report.finish()


def dashboard_pdf(title: str, group: str, year: str, data: Dashboard) -> bytes:
    """Build the PDF of a dashboard."""
    report = _PdfReport(title, f"Financial year {year}")
    rows: list[Row] = [
        (False, [row.group, row.head, row.income, row.expenditure, row.net]) for row in data.rows
    ]
    rows.append((True, ["Total", "", data.income, data.expenditure, data.net]))
    head = [group, "Accounting Head", "Income", "Expenditure", "Net"]
    report.table(head, [60, 108, 35, 35, 35], 3, rows)
    return report.finish()


def template_xlsx(statement_format: str, mapping: dict[str, Any] | None = None) -> bytes:
    """Build an empty statement with the columns the bank mapping expects."""
    mapping = mapping or DEFAULT_MAPPINGS["Other"]
    names = ["date", "narration", "reference"]
    names += ["drcr", "amount"] if mapping.get("amount") else ["debit", "credit"]
    names.append("balance")
    columns = [str(mapping.get(n) or "").split("|")[0].strip() for n in names]
    book = Workbook(write_only=True)
    sheet = _sheet(book, f"{statement_format} statement", [14, 50, 22, 16, 16, 18])
    sheet.append([_cell(sheet, name, header=True) for name in columns if name])
    return _bytes(book)
