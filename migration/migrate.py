"""Moves masters, rules and past reconciliations from the PHP application (FR-13.1).

Usage: python -m migration.migrate --source mysql+pymysql://user:password@server/bank_recon2

The target is the empty database in DATABASE_URL, created with "alembic upgrade head". Everything
is loaded in one transaction. Rows that fail go to the reject file; nothing is saved when rows were
rejected or totals differ, unless --accept-rejects is given.
"""

import argparse
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.crypto import blind_index
from app.core.database import new_session
from app.core.dates import fiscal_year
from app.core.models import (
    STATUS_COMPLETED,
    STATUS_SAVED,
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
from app.services.matching import is_specific, normalise
from migration.legacy import (
    LegacyDatabase,
    is_credit,
    recon_month,
    tag_path,
    to_amount,
    to_date,
    to_month,
)

ZERO = Decimal("0.00")
MIN_RULE_LINES = 2


@dataclass
class Report:
    """Counts, totals and rejected rows."""

    checks: list[tuple[str, Any, Any]] = field(default_factory=list)
    rejects: list[tuple[str, Any, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def matches(self) -> bool:
        """Return True when every count and total is equal."""
        return all(old == new for _, old, new in self.checks)

    def save(self, folder: Path) -> tuple[Path, Path]:
        """Write the migration report and the reject file."""
        folder.mkdir(parents=True, exist_ok=True)
        report = _write(
            folder / "migration_report.xlsx",
            ["Check", "Existing application", "New application", "Result"],
            [[n, a, b, "Match" if a == b else "DIFFERENT"] for n, a, b in self.checks]
            + [[note] for note in self.notes],
        )
        rejects = _write(
            folder / "migration_rejects.xlsx",
            ["Table", "ID", "Reason"],
            [list(row) for row in self.rejects],
        )
        return report, rejects


def _write(path: Path, header: list[str], rows: list[list[Any]]) -> Path:
    book = Workbook()
    sheet = book.worksheets[0]
    sheet.append(header)
    for row in rows:
        sheet.append(row)
    book.save(path)
    return path


class Migration:
    """One run of the migration."""

    def __init__(
        self, source: LegacyDatabase, db: Session, divisor: int, roles: dict[int, str]
    ) -> None:
        self.source = source
        self.db = db
        self.divisor = divisor
        self.roles = roles
        self.report = Report()
        self.projects: dict[int, int] = {}
        self.banks: dict[int, int] = {}
        self.vendors: dict[int, int] = {}
        self.categories: dict[tuple[int, ...], int] = {}

    def run(self) -> Report:
        """Load every table. The caller commits."""
        self._projects()
        self._banks()
        self._vendors()
        self._users()
        self._categories()
        self._adjustments()
        self._reconciliations()
        self._rules()
        audit.record(self.db, None, "migrate", "database", None, "Existing data migrated")
        self.db.flush()
        return self.report

    def _reject(self, table: str, row: dict[str, Any], reason: str) -> None:
        self.report.rejects.append((table, row.get("id"), reason))

    def _add(self, item: Any) -> int:
        self.db.add(item)
        self.db.flush()
        return item.id

    def _count(self, name: str, old: int, model: Any) -> None:
        new = self.db.scalar(select(func.count()).select_from(model)) or 0
        self.report.checks.append((f"{name}: records", old, new))

    def _projects(self) -> None:
        rows = list(self.source.rows("tbl_project_master"))
        used: Counter[str] = Counter()
        for row in rows:
            name = _unique(str(row["name"] or f"Project {row['id']}").strip(), used)
            item = Project(name=name, description=row["description"], deleted_at=row["deleted_at"])
            self.projects[row["id"]] = self._add(item)
        self._count("Projects", len(rows), Project)

    def _banks(self) -> None:
        rows = list(self.source.rows("tbl_bank_master"))
        for row in rows:
            account = str(row["account_number"] or "").replace(" ", "")
            if not account:
                self._reject("tbl_bank_master", row, "Account number is missing")
                continue
            key = blind_index(account)
            if self.db.scalar(select(Bank.id).where(Bank.account_hash == key)):
                self._reject("tbl_bank_master", row, "Account number already exists")
                continue
            name = str(row["bank_name"] or "").strip()
            style = "ICICI" if "ICICI" in name.upper() else "SBI" if "SBI" in name.upper() else ""
            if not style:
                self.report.notes.append(f"Set the column mapping of bank {name}")
            item = Bank(
                bank_name=name,
                account_number=account,
                account_hash=key,
                ifsc_code=str(row["ifsc_code"] or "").strip().upper()[:11],
                statement_format=style or "Other",
                opening_balance=to_amount(row["opening_balance"]),
                closing_balance=to_amount(row["closing_balance"]),
                deleted_at=row["deleted_at"],
            )
            self.banks[row["id"]] = self._add(item)
        self._count("Banks", len(rows), Bank)

    def _vendors(self) -> None:
        """Load the ledger master (used by the transactions) and the vendor list."""
        ledger = list(self.source.rows("tbl_generic_master"))
        types = {r["id"]: str(r["name"] or "") for r in self.source.rows("tbl_type_master")}
        used: Counter[str] = Counter()
        for row in ledger:
            kind = "Client" if "client" in types.get(row["type_id"], "").lower() else "Vendor"
            item = Vendor(
                vendor_code=_unique(f"L{row['id']:04d}", used),
                vendor_name=str(row["name"] or "").strip(),
                vendor_type=kind,
                account_number=str(row["account_no"] or "") or None,
                contact=str(row["contact"] or "")[:100],
                address=str(row["address"] or ""),
                deleted_at=row["deleted_at"],
            )
            self.vendors[row["id"]] = self._add(item)
        listed = list(self.source.rows("tbl_vendor"))
        for row in listed:
            code = str(row["vendor_code"] or f"V{row['id']:04d}").strip()
            self._add(
                Vendor(
                    vendor_code=_unique(code, used),
                    vendor_name=str(row["vendor_name"] or "").strip(),
                    contact=str(row["vendor_contact_number"] or "")[:100],
                    address=str(row["vendor_address"] or ""),
                    deleted_at=row["deleted_at"],
                )
            )
        self._count("Ledgers and vendors", len(ledger) + len(listed), Vendor)

    def _users(self) -> None:
        for row in self.source.rows("users"):
            role = self.roles.get(int(row["role_id"] or 0))
            if role is None:
                self.report.notes.append(f"User {row['id']} not moved: role {row['role_id']}")
                continue
            login_id = str(row["email"]).strip().lower()
            if self.db.scalar(select(User.id).where(User.login_id == login_id)):
                self.report.notes.append(f"User {row['id']} not moved: user ID already exists")
                continue
            self._add(
                User(login_id=login_id, name=row["name"], role=role, password=row["password"])
            )

    def _categories(self) -> None:
        """Build the tree from the categories, their tags and the tag paths in use."""
        names = {r["id"]: r for r in self.source.rows("tbl_category_master")}
        tags = {r["id"]: r for r in self.source.rows("tbl_category_tag_master")}
        for row in names.values():
            name = str(row["name"] or "").strip()
            item = Category(
                name=name,
                level=1,
                type="income" if "income" in name.lower() else "expenditure",
                deleted_at=row["deleted_at"],
            )
            self.categories[(row["id"],)] = self._add(item)
        paths: set[tuple[int, ...]] = {
            (row["category_id"], row["id"]) for row in tags.values() if _tag_number(row) == 1
        }
        for detail in self.source.rows("tbl_recon_details"):
            if detail["category_id"]:
                path = (int(detail["category_id"]), *tag_path(detail))
                paths |= {path[:size] for size in range(2, len(path) + 1)}
        for path in sorted(paths, key=lambda item: (len(item), item)):
            parent = self.db.get(Category, self.categories.get(path[:-1]) or 0)
            tag = tags.get(path[-1])
            if parent is None or tag is None:
                self._reject("tbl_category_tag_master", {"id": path[-1]}, "Tag or parent missing")
                continue
            item = Category(
                name=str(tag["tag_value"] or "").strip()[:191],
                level=len(path),
                parent_id=parent.id,
                type=parent.type,
                deleted_at=tag["deleted_at"],
            )
            self.categories[path] = self._add(item)
        used = {tag for path in paths for tag in path[1:]}
        for tag_id in sorted(set(tags) - used):
            self.report.notes.append(f"Tag {tag_id} was never used, so its parent is not known")
        self.report.checks.append(
            ("Categories: level 1 records", len(names), sum(len(p) == 1 for p in self.categories))
        )

    def _adjustments(self) -> None:
        rows = list(self.source.rows("tbl_bank_adjustment"))
        for row in rows:
            bank_id = self.banks.get(int(row["bank_id"] or 0))
            if bank_id is None:
                self._reject("tbl_bank_adjustment", row, "Bank is missing")
                continue
            try:
                total = to_amount(row["total_amount"], self.divisor)
                amount = to_amount(row["adjustment_amount"])
                created = to_date(row["created_at"])
            except ValueError as exc:
                self._reject("tbl_bank_adjustment", row, str(exc))
                continue
            remarks = f"{row['adjustment_type'] or ''} {amount}: {row['adjustment_remarks'] or ''}"
            self._add(
                BankAdjustment(
                    bank_id=bank_id,
                    month=created.replace(day=1),
                    opening_balance=total,
                    closing_balance=total,
                    remarks=remarks.strip()[:500],
                )
            )
        self._count("Balance adjustments", len(rows), BankAdjustment)

    def _reconciliations(self) -> None:
        details: dict[int, list[dict[str, Any]]] = defaultdict(list)
        old_total, old_count = ZERO, 0
        for row in self.source.rows("tbl_recon_details"):
            details[row["recon_id"]].append(row)
            old_total += to_amount(row["amount"], self.divisor)
            old_count += 1
        recons = list(self.source.rows(self.source.recon_table()))
        for row in recons:
            self._reconciliation(row, details.pop(row["id"], []))
        for lines in details.values():
            for line in lines:
                self._reject("tbl_recon_details", line, "Reconciliation is missing")
        self._count("Reconciliations", len(recons), Reconciliation)
        self._count("Transactions", old_count, ReconDetail)
        new_total = self.db.scalar(select(func.sum(ReconDetail.debit + ReconDetail.credit)))
        self.report.checks.append(("Transactions: total amount", old_total, new_total or ZERO))

    def _reconciliation(self, row: dict[str, Any], details: list[dict[str, Any]]) -> None:
        table = self.source.recon_table()
        bank_id = self.banks.get(int(row["bank_id"] or 0))
        if bank_id is None:
            self._reject(table, row, "Bank is missing")
            return
        dated = []
        for detail in details:
            try:
                dated.append((to_date(detail["date"]), detail))
            except ValueError as exc:
                self._reject("tbl_recon_details", detail, str(exc))
        try:
            month = recon_month(row, dated[0][0] if dated else None)
            opening, closing = to_amount(row["opening_balance"]), to_amount(row["closing_balance"])
        except ValueError as exc:
            self._reject(table, row, str(exc))
            return
        taken = select(Reconciliation.id).where(
            Reconciliation.bank_id == bank_id, Reconciliation.month == month
        )
        if self.db.scalar(taken):
            self._reject(table, row, "This bank and month was already loaded")
            return
        recon = Reconciliation(
            recon_no=f"OLD-{month:%Y%m}-{row['id']:05d}",
            bank_id=bank_id,
            month=month,
            fiscal_year=fiscal_year(month),
            opening_balance=opening,
            closing_balance=closing,
            file_name=str(row["uploaded_file"] or "")[-255:],
            status=STATUS_COMPLETED if row["is_completed"] else STATUS_SAVED,
            completed_at=row["updated_at"] if row["is_completed"] else None,
        )
        recon_id = self._add(recon)
        for number, (day, detail) in enumerate(dated, start=1):
            try:
                self.db.add(self._line(recon_id, number, day, detail))
            except ValueError as exc:
                self._reject("tbl_recon_details", detail, str(exc))
        self.db.flush()

    def _line(self, recon_id: int, number: int, day: Any, row: dict[str, Any]) -> ReconDetail:
        amount = to_amount(row["amount"], self.divisor)
        credit = is_credit(row["debit_credit"])
        category_id = None
        if row["category_id"]:
            category_id = self.categories.get((int(row["category_id"]), *tag_path(row)))
            if category_id is None:
                raise ValueError("category or tag is missing")
        balance = to_amount(row["bank_balance"], self.divisor)
        difference = to_amount(row["difference_amount"], self.divisor)
        return ReconDetail(
            recon_id=recon_id,
            line_no=number,
            date=day,
            narration=str(row["narration"] or ""),
            reference=str(row["epay_no"] or "")[:191],
            debit=ZERO if credit else amount,
            credit=amount if credit else ZERO,
            balance=balance,
            software_balance=balance + difference,
            trans_month=_month_of(row, "trans", day),
            bill_month=_month_of(row, "bill", day),
            category_id=category_id,
            vendor_id=self.vendors.get(int(row["generic_id"] or 0)),
            project_id=self.projects.get(int(row["project_id"] or 0)),
            tag_source="migrated" if category_id else "",
            exception_reason="" if category_id else "Untagged in the existing application",
        )

    def _rules(self) -> None:
        """Create rules from narrations that always had the same tagging."""
        seen: dict[str, Counter[tuple[int, int | None, int | None]]] = defaultdict(Counter)
        for line in self.db.scalars(select(ReconDetail)):
            if line.category_id:
                tagging = (line.category_id, line.vendor_id, line.project_id)
                seen[normalise(line.narration)][tagging] += 1
        created = 0
        for pattern, taggings in seen.items():
            (tagging, count), *others = taggings.most_common()
            if others or count < MIN_RULE_LINES or not is_specific(pattern) or len(pattern) > 500:
                continue
            self.db.add(
                NarrationRule(
                    narration_pattern=pattern,
                    priority=50,
                    category_id=tagging[0],
                    vendor_id=tagging[1],
                    project_id=tagging[2],
                )
            )
            created += 1
        self.report.notes.append(f"{created} narration rules created from the past tagging")


def _unique(name: str, used: Counter[str]) -> str:
    """Add a number to a repeated name so that the unique keys hold."""
    used[name.lower()] += 1
    count = used[name.lower()]
    return name if count == 1 else f"{name} ({count})"


def _tag_number(row: dict[str, Any]) -> int:
    digits = "".join(char for char in str(row["tag_no"] or "") if char.isdigit())
    return int(digits or 0)


def _month_of(row: dict[str, Any], prefix: str, day: Any) -> Any:
    try:
        return datetime(int(row[f"{prefix}_year"]), to_month(row[f"{prefix}_month"]), 1).date()
    except (TypeError, ValueError):
        return day.replace(day=1)


def migrate(
    source_url: str, db: Session, divisor: int, roles: dict[int, str], accept: bool = False
) -> tuple[Report, bool]:
    """Run the migration and commit only a clean result. Returns the report and the outcome."""
    if db.scalar(select(Reconciliation.id).limit(1)) or db.scalar(select(Bank.id).limit(1)):
        raise SystemExit("The target database already has data. Use an empty database.")
    report = Migration(LegacyDatabase(source_url), db, divisor, roles).run()
    clean = report.matches and not report.rejects
    if clean or accept:
        db.commit()
        return report, True
    db.rollback()
    return report, False


def main() -> None:
    """Read the command line."""
    parser = argparse.ArgumentParser(description="Move the data of the existing application")
    parser.add_argument("--source", required=True, help="address of the existing database")
    parser.add_argument("--output", default="reports", help="folder of the reports")
    parser.add_argument(
        "--amount-divisor", type=int, default=1, help="100 when the old amounts are in paise"
    )
    parser.add_argument(
        "--role", action="append", default=[], help="old role ID and new role, such as 1=admin"
    )
    parser.add_argument("--accept-rejects", action="store_true", help="save despite rejects")
    args = parser.parse_args()
    roles = {int(k): v for k, v in (item.split("=", 1) for item in args.role)}
    if set(roles.values()) - {"accounts", "reviewer", "admin"}:
        parser.error("Roles are accounts, reviewer or admin")
    db = new_session()
    try:
        report, saved = migrate(
            args.source, db, args.amount_divisor, roles, accept=args.accept_rejects
        )
    finally:
        db.close()
    path, rejects = report.save(Path(args.output))
    print(f"Report: {path}\nRejects: {rejects} ({len(report.rejects)} rows)")
    if not saved:
        sys.exit("Nothing was saved: there are differences or rejected rows.")
    print("Migration saved.")


if __name__ == "__main__":
    main()
