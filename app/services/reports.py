"""Dashboards and statements (FR-07 to FR-11). Only completed months are read."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import Row, Select, func, select
from sqlalchemy.orm import Session

from app.core.dates import fiscal_bounds, is_fiscal_year, month_label
from app.core.errors import AppError
from app.core.models import (
    STATUS_COMPLETED,
    Bank,
    Category,
    Project,
    Reconciliation,
    ReconDetail,
    Vendor,
)
from app.services.categories import CategoryNode, category_tree, descendants

ZERO = Decimal("0.00")
NO_PROJECT = "No project"
COLUMNS = ["Sl No", "Date", "Bank", "Narration", "Vendor", "Project", "Category", "Debit", "Credit"]


@dataclass(frozen=True)
class HeadTotal:
    """Income and expenditure of one accounting head in a group."""

    group: str
    head: str
    income: Decimal
    expenditure: Decimal

    @property
    def net(self) -> Decimal:
        """Return income less expenditure."""
        return self.income - self.expenditure


@dataclass
class Dashboard:
    """Rows of a dashboard with its totals."""

    rows: list[HeadTotal]

    @property
    def income(self) -> Decimal:
        """Return the total income."""
        return sum((row.income for row in self.rows), ZERO)

    @property
    def expenditure(self) -> Decimal:
        """Return the total expenditure."""
        return sum((row.expenditure for row in self.rows), ZERO)

    @property
    def net(self) -> Decimal:
        """Return income less expenditure."""
        return self.income - self.expenditure

    @property
    def groups(self) -> list[tuple[str, "Dashboard"]]:
        """Return the rows of each project or bank."""
        grouped: dict[str, list[HeadTotal]] = defaultdict(list)
        for row in self.rows:
            grouped[row.group].append(row)
        return [(name, Dashboard(rows)) for name, rows in grouped.items()]


@dataclass(frozen=True)
class ReportRow:
    """One row of a statement: a head, a transaction or a sub-total."""

    kind: str
    label: str = ""
    depth: int = 0
    number: int = 0
    day: date | None = None
    bank: str = ""
    narration: str = ""
    vendor: str = ""
    project: str = ""
    category: str = ""
    debit: Decimal = ZERO
    credit: Decimal = ZERO

    def cells(self) -> list[Any]:
        """Return the values in the order of COLUMNS."""
        if self.kind == "line":
            return [
                self.number,
                self.day,
                self.bank,
                self.narration,
                self.vendor,
                self.project,
                self.category,
                self.debit,
                self.credit,
            ]
        if self.kind == "head":
            return ["", None, "", self.label, "", "", "", None, None]
        return ["", None, "", self.label, "", "", "", self.debit, self.credit]


@dataclass(frozen=True)
class BalanceRow:
    """Opening and closing balance of a bank for a month."""

    bank: str
    month: str
    opening: Decimal
    closing: Decimal


@dataclass
class Statement:
    """A statement as shown on screen and exported."""

    title: str
    subtitle: str
    rows: list[ReportRow]
    debit: Decimal
    credit: Decimal
    line_count: int
    balances: list[BalanceRow] = field(default_factory=list)


def _check_year(year: str) -> tuple[date, date]:
    if not is_fiscal_year(year):
        raise AppError("Select a valid financial year.")
    return fiscal_bounds(year)


def _completed(query: Select[Any], year: str) -> Select[Any]:
    start, end = _check_year(year)
    return query.join(Reconciliation, ReconDetail.recon_id == Reconciliation.id).where(
        Reconciliation.status == STATUS_COMPLETED, ReconDetail.date.between(start, end)
    )


def _dashboard(
    db: Session, year: str, group_id: Any, labels: dict[int | None, str], where: list[Any]
) -> Dashboard:
    query = select(
        group_id,
        ReconDetail.category_id,
        func.sum(ReconDetail.debit),
        func.sum(ReconDetail.credit),
    ).select_from(ReconDetail)
    query = _completed(query, year).where(ReconDetail.is_reversal.is_(False), *where)
    paths = {node.id: node.path for node in category_tree(db)}
    rows = [
        HeadTotal(labels[group], paths.get(category_id, ""), credit or ZERO, debit or ZERO)
        for group, category_id, debit, credit in db.execute(
            query.group_by(group_id, ReconDetail.category_id)
        )
    ]
    rows.sort(key=lambda row: (row.group == NO_PROJECT, row.group.lower(), row.head.lower()))
    return Dashboard(rows)


def project_dashboard(db: Session, year: str, project_id: int | None = None) -> Dashboard:
    """Return income and expenditure by project and accounting head."""
    labels: dict[int | None, str] = {item.id: item.name for item in db.scalars(select(Project))}
    labels[None] = NO_PROJECT
    where = [ReconDetail.project_id == project_id] if project_id else []
    return _dashboard(db, year, ReconDetail.project_id, labels, where)


def bank_dashboard(db: Session, year: str, bank_id: int | None = None) -> Dashboard:
    """Return income and expenditure by bank and accounting head."""
    where = [Reconciliation.bank_id == bank_id] if bank_id else []
    labels: dict[int | None, str] = dict(bank_labels(db).items())
    return _dashboard(db, year, Reconciliation.bank_id, labels, where)


def bank_labels(db: Session) -> dict[int, str]:
    """Return a distinct label for each bank; the branch is added when names repeat."""
    banks = list(db.scalars(select(Bank)))
    names = [bank.bank_name for bank in banks]
    return {
        bank.id: (
            f"{bank.bank_name} ({bank.branch}, {bank.account_number[-4:]})"
            if names.count(bank.bank_name) > 1
            else bank.bank_name
        )
        for bank in banks
    }


def _lines_query(year: str) -> Select[Any]:
    query: Select[Any] = (
        select(
            ReconDetail.date,
            Reconciliation.bank_id,
            ReconDetail.narration,
            Vendor.vendor_name,
            Project.name.label("project_name"),
            ReconDetail.category_id,
            ReconDetail.debit,
            ReconDetail.credit,
            ReconDetail.is_reversal,
        )
        .select_from(ReconDetail)
        .outerjoin(Vendor, ReconDetail.vendor_id == Vendor.id)
        .outerjoin(Project, ReconDetail.project_id == Project.id)
    )
    return _completed(query, year).order_by(
        ReconDetail.date, Reconciliation.bank_id, ReconDetail.line_no
    )


def _filtered(
    query: Select[Any], search: str, bank_id: int | None, project_id: int | None
) -> Select[Any]:
    if search:
        query = query.where(ReconDetail.narration.icontains(search, autoescape=True))
    if bank_id:
        query = query.where(Reconciliation.bank_id == bank_id)
    if project_id:
        query = query.where(ReconDetail.project_id == project_id)
    return query


class _Builder:
    """Collects report rows and numbers the transactions."""

    def __init__(self, nodes: list[CategoryNode], banks: dict[int, str]) -> None:
        self.rows: list[ReportRow] = []
        self.names = {node.id: node.name for node in nodes}
        self.banks = banks
        self.count = 0

    def add_line(self, row: Row[Any]) -> None:
        self.count += 1
        self.rows.append(
            ReportRow(
                "line",
                number=self.count,
                day=row.date,
                bank=self.banks[row.bank_id],
                narration=row.narration,
                vendor=row.vendor_name or "",
                project=row.project_name or "",
                category="Reversal" if row.is_reversal else self.names.get(row.category_id, ""),
                debit=row.debit,
                credit=row.credit,
            )
        )

    def add_tree(self, nodes: list[CategoryNode], lines: Sequence[Row[Any]]) -> None:
        """Add the lines under their heads with a sub-total for every level."""
        own: dict[int, list[Row[Any]]] = defaultdict(list)
        for line in lines:
            own[line.category_id].append(line)
        known = {node.id for node in nodes}
        children: dict[int | None, list[CategoryNode]] = defaultdict(list)
        for node in nodes:
            children[node.parent_id if node.parent_id in known else None].append(node)

        def visit(node: CategoryNode, depth: int) -> tuple[Decimal, Decimal, bool]:
            position = len(self.rows)
            self.rows.append(ReportRow("head", node.name, depth))
            debit = sum((line.debit for line in own[node.id]), ZERO)
            credit = sum((line.credit for line in own[node.id]), ZERO)
            used = bool(own[node.id])
            for line in own[node.id]:
                self.add_line(line)
            for child in children[node.id]:
                child_debit, child_credit, child_used = visit(child, depth + 1)
                debit, credit = debit + child_debit, credit + child_credit
                used = used or child_used
            if used:
                label = f"Sub-total {node.name}"
                self.rows.append(ReportRow("subtotal", label, depth, debit=debit, credit=credit))
            else:
                del self.rows[position:]
            return debit, credit, used

        for root in children[None]:
            visit(root, 0)


def _totals(lines: Sequence[Row[Any]]) -> tuple[Decimal, Decimal]:
    counted = [line for line in lines if not line.is_reversal]
    return sum((x.debit for x in counted), ZERO), sum((x.credit for x in counted), ZERO)


def annual_statement(db: Session, year: str) -> Statement:
    """Return the whole year under its heads with the month-wise balances of each bank."""
    lines = db.execute(_lines_query(year)).all()
    nodes = category_tree(db)
    builder = _Builder(nodes, bank_labels(db))
    builder.add_tree(nodes, [line for line in lines if not line.is_reversal])
    reversals = [line for line in lines if line.is_reversal]
    if reversals:
        builder.rows.append(ReportRow("head", "Reversals (not counted in the totals)"))
        for line in reversals:
            builder.add_line(line)
    debit, credit = _totals(lines)
    start, end = fiscal_bounds(year)
    months = db.scalars(
        select(Reconciliation)
        .where(Reconciliation.status == STATUS_COMPLETED, Reconciliation.month.between(start, end))
        .order_by(Reconciliation.month)
    ).all()
    balances = [
        BalanceRow(
            builder.banks[item.bank_id],
            month_label(item.month),
            item.opening_balance,
            item.closing_balance,
        )
        for item in sorted(months, key=lambda item: (builder.banks[item.bank_id], item.month))
    ]
    title = "Annual Statement"
    return Statement(
        title, f"Financial year {year}", builder.rows, debit, credit, len(lines), balances
    )


def vendor_statement(
    db: Session,
    vendor_id: int,
    year: str,
    search: str = "",
    bank_id: int | None = None,
    project_id: int | None = None,
) -> Statement:
    """Return the transactions of one vendor in the year."""
    vendor = db.get(Vendor, vendor_id)
    if vendor is None:
        raise AppError("Select a vendor.")
    query = _lines_query(year).where(ReconDetail.vendor_id == vendor_id)
    lines = db.execute(_filtered(query, search, bank_id, project_id)).all()
    builder = _Builder(category_tree(db), bank_labels(db))
    for line in lines:
        builder.add_line(line)
    debit, credit = _totals(lines)
    subtitle = f"{vendor.vendor_name}, financial year {year}"
    return Statement("Vendor Statement", subtitle, builder.rows, debit, credit, len(lines))


def category_statement(
    db: Session,
    level: int,
    category_id: int,
    year: str,
    search: str = "",
    bank_id: int | None = None,
    project_id: int | None = None,
) -> Statement:
    """Return a category and everything below it, with sub-totals at each level."""
    category = db.get(Category, category_id)
    if category is None:
        raise AppError("Select a category.")
    if category.level != level:
        raise AppError(f"{category.name} is not a level {level} category.")
    nodes = category_tree(db)
    wanted = descendants(nodes, category_id)
    query = _lines_query(year).where(ReconDetail.category_id.in_(wanted))
    lines = db.execute(_filtered(query, search, bank_id, project_id)).all()
    builder = _Builder(nodes, bank_labels(db))
    builder.add_tree([node for node in nodes if node.id in wanted], lines)
    debit, credit = _totals(lines)
    path = next(node.path for node in nodes if node.id == category_id)
    subtitle = f"{path}, financial year {year}"
    return Statement("Category Wise Statement", subtitle, builder.rows, debit, credit, len(lines))
