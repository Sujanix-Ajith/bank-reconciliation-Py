"""Compares a month in the existing and the new application (FR-13.2).

Usage: python -m migration.compare_parallel_run --source mysql+pymysql://... --month 2026-09
"""

import argparse
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import new_session
from app.core.dates import parse_month
from app.core.models import Bank, Project, Reconciliation, ReconDetail, Vendor
from app.services.categories import category_tree
from migration.legacy import LegacyDatabase, is_credit, tag_path, to_amount, to_date

ZERO = Decimal("0.00")


@dataclass(frozen=True)
class Line:
    """One transaction in a form both applications share."""

    account: str
    bank: str
    day: date
    narration: str
    debit: Decimal
    credit: Decimal
    category: str
    vendor: str
    project: str

    @property
    def key(self) -> tuple[Any, ...]:
        """Return the values that identify the line."""
        text = " ".join(self.narration.upper().split())
        return (self.account, self.day, text, self.debit, self.credit)

    @property
    def tagging(self) -> tuple[str, str, str]:
        """Return the tagging."""
        return (self.category, self.vendor, self.project)


@dataclass
class Comparison:
    """Differences between the two applications."""

    lines: list[list[Any]]
    totals: list[list[Any]]
    count: int

    @property
    def equal(self) -> bool:
        """Return True when nothing differs."""
        return not self.lines and all(row[-1] == "Match" for row in self.totals)


def old_lines(source: LegacyDatabase, month: date, divisor: int) -> list[Line]:
    """Read the month from the existing application."""

    def names(table: str, column: str) -> dict[int, str]:
        return {r["id"]: str(r[column] or "").strip() for r in source.rows(table)}

    banks = {r["id"]: r for r in source.rows("tbl_bank_master")}
    recons = {r["id"]: r for r in source.rows(source.recon_table())}
    categories = names("tbl_category_master", "name")
    tags = names("tbl_category_tag_master", "tag_value")
    vendors, projects = names("tbl_generic_master", "name"), names("tbl_project_master", "name")
    result = []
    for row in source.rows("tbl_recon_details"):
        day = to_date(row["date"])
        if day.replace(day=1) != month or row["recon_id"] not in recons:
            continue
        bank = banks[int(recons[row["recon_id"]]["bank_id"])]
        amount, credit = to_amount(row["amount"], divisor), is_credit(row["debit_credit"])
        path = [categories.get(row["category_id"] or 0, "")]
        path += [tags.get(tag, "") for tag in tag_path(row)]
        result.append(
            Line(
                str(bank["account_number"]).replace(" ", ""),
                str(bank["bank_name"]).strip(),
                day,
                str(row["narration"] or ""),
                ZERO if credit else amount,
                amount if credit else ZERO,
                " › ".join(path),
                vendors.get(row["generic_id"] or 0, ""),
                projects.get(row["project_id"] or 0, ""),
            )
        )
    return result


def new_lines(db: Session, month: date) -> list[Line]:
    """Read the month from the new application."""
    paths = {node.id: node.path for node in category_tree(db)}
    query = (
        select(ReconDetail, Bank, Vendor.vendor_name, Project.name)
        .join(Reconciliation, ReconDetail.recon_id == Reconciliation.id)
        .join(Bank, Reconciliation.bank_id == Bank.id)
        .outerjoin(Vendor, ReconDetail.vendor_id == Vendor.id)
        .outerjoin(Project, ReconDetail.project_id == Project.id)
        .where(Reconciliation.month == month)
        .order_by(ReconDetail.recon_id, ReconDetail.line_no)
    )
    return [
        Line(
            bank.account_number,
            bank.bank_name,
            line.date,
            line.narration,
            line.debit,
            line.credit,
            "Reversal" if line.is_reversal else paths.get(line.category_id or 0, ""),
            vendor or "",
            project or "",
        )
        for line, bank, vendor, project in db.execute(query)
    ]


def compare(old: list[Line], new: list[Line]) -> Comparison:
    """Compare the tagging of every line and the totals by bank, project and category."""
    old_by_key, new_by_key = _by_key(old), _by_key(new)
    differences: list[list[Any]] = []
    for key in sorted(old_by_key.keys() | new_by_key.keys()):
        left, right = old_by_key.get(key, []), new_by_key.get(key, [])
        same = Counter(x.tagging for x in left) & Counter(x.tagging for x in right)
        left, right = _without(left, same), _without(right, same)
        for index in range(max(len(left), len(right))):
            a = left[index] if index < len(left) else None
            b = right[index] if index < len(right) else None
            differences.append(_difference(a, b))
    totals = []
    for name in ("bank", "project", "category"):
        before, after = _totals(old, name), _totals(new, name)
        for label in sorted(before.keys() | after.keys()):
            a_debit, a_credit = before.get(label, (ZERO, ZERO))
            b_debit, b_credit = after.get(label, (ZERO, ZERO))
            same_total = (a_debit, a_credit) == (b_debit, b_credit)
            totals.append(
                [
                    name.capitalize(),
                    label or "(none)",
                    a_debit,
                    b_debit,
                    a_credit,
                    b_credit,
                    "Match" if same_total else "DIFFERENT",
                ]
            )
    return Comparison(differences, totals, max(len(old), len(new)))


def _by_key(lines: list[Line]) -> dict[tuple[Any, ...], list[Line]]:
    grouped = defaultdict(list)
    for line in lines:
        grouped[line.key].append(line)
    return grouped


def _without(lines: list[Line], same: Counter[tuple[str, str, str]]) -> list[Line]:
    left, rest = same.copy(), []
    for line in lines:
        if left[line.tagging] > 0:
            left[line.tagging] -= 1
        else:
            rest.append(line)
    return rest


def _difference(old: Line | None, new: Line | None) -> list[Any]:
    line = old or new
    if line is None:
        raise ValueError("One of the lines is required")
    problem = "Tagging differs"
    if old is None:
        problem = "Only in the new application"
    elif new is None:
        problem = "Only in the existing application"
    before = old.tagging if old else ("", "", "")
    after = new.tagging if new else ("", "", "")
    values = [value for pair in zip(before, after, strict=True) for value in pair]
    return [line.bank, line.day, line.narration, line.debit, line.credit, problem, *values]


def _totals(lines: list[Line], name: str) -> dict[str, tuple[Decimal, Decimal]]:
    totals: dict[str, tuple[Decimal, Decimal]] = {}
    for line in lines:
        label = getattr(line, name)
        debit, credit = totals.get(label, (ZERO, ZERO))
        totals[label] = (debit + line.debit, credit + line.credit)
    return totals


def save(comparison: Comparison, path: Path) -> None:
    """Write the comparison report."""
    book = Workbook()
    summary = book.worksheets[0]
    summary.title = "Summary"
    summary.append(["Lines compared", comparison.count])
    summary.append(["Lines with differences", len(comparison.lines)])
    summary.append(["Result", "No differences" if comparison.equal else "DIFFERENCES FOUND"])
    lines = book.create_sheet("Line differences")
    header = ["Bank", "Date", "Narration", "Debit", "Credit", "Difference"]
    for name in ("Category", "Vendor", "Project"):
        header += [f"{name} (existing)", f"{name} (new)"]
    lines.append(header)
    for row in comparison.lines:
        lines.append(row)
    totals = book.create_sheet("Totals")
    totals.append(
        [
            "Group",
            "Name",
            "Debit (existing)",
            "Debit (new)",
            "Credit (existing)",
            "Credit (new)",
            "Result",
        ]
    )
    for row in comparison.totals:
        totals.append(row)
    for sheet in (lines, totals):
        for cells in sheet.iter_rows(min_row=2):
            for cell in cells:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
    path.parent.mkdir(parents=True, exist_ok=True)
    book.save(path)


def main() -> None:
    """Read the command line."""
    parser = argparse.ArgumentParser(description="Compare a month in both applications")
    parser.add_argument("--source", required=True, help="address of the existing database")
    parser.add_argument("--month", required=True, help="month such as 2026-09")
    parser.add_argument("--amount-divisor", type=int, default=1)
    parser.add_argument("--output", default="reports/parallel_run_comparison.xlsx")
    args = parser.parse_args()
    month = parse_month(args.month)
    if month is None:
        parser.error("Enter the month as YYYY-MM")
    db = new_session()
    try:
        before = old_lines(LegacyDatabase(args.source), month, args.amount_divisor)
        result = compare(before, new_lines(db, month))
    finally:
        db.close()
    save(result, Path(args.output))
    print(f"{result.count} lines compared, {len(result.lines)} differ. Report: {args.output}")
    if not result.equal:
        sys.exit(1)


if __name__ == "__main__":
    main()
