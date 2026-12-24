"""Migration and parallel-run comparison (UT_BANKRECON_13 / FR-13)."""

from datetime import datetime
from decimal import Decimal

import openpyxl
import pytest
from sqlalchemy import create_engine, func, select, text

from app.core.models import (
    Bank,
    Category,
    NarrationRule,
    Reconciliation,
    ReconDetail,
    User,
    Vendor,
)
from app.services.categories import category_tree
from migration.compare_parallel_run import compare, new_lines, old_lines, save
from migration.legacy import LegacyDatabase, is_credit, to_amount, to_date, to_month
from migration.migrate import migrate
from tests.conftest import SEP

COMMON = "created_at TIMESTAMP, updated_at TIMESTAMP, deleted_at TIMESTAMP"
TABLES = {
    "tbl_project_master": f"id INTEGER, name TEXT, description TEXT, {COMMON}",
    "tbl_bank_master": "id INTEGER, bank_name TEXT, account_number TEXT, ifsc_code TEXT, "
    f"opening_balance TEXT, closing_balance TEXT, {COMMON}",
    "tbl_type_master": f"id INTEGER, name TEXT, {COMMON}",
    "tbl_generic_master": "id INTEGER, type_id INTEGER, name TEXT, account_no INTEGER, "
    f"contact TEXT, address TEXT, {COMMON}",
    "tbl_vendor": "id INTEGER, vendor_code TEXT, vendor_name TEXT, vendor_contact_number TEXT, "
    f"vendor_address TEXT, category_id TEXT, {COMMON}",
    "tbl_category_master": f"id INTEGER, name TEXT, description TEXT, {COMMON}",
    "tbl_category_tag_master": "id INTEGER, category_id INTEGER, tag_no TEXT, tag_value TEXT, "
    + COMMON,
    "tbl_bank_adjustment": "id INTEGER, bank_id TEXT, total_amount INTEGER, adjustment_type TEXT, "
    f"adjustment_amount TEXT, adjustment_remarks TEXT, {COMMON}",
    "users": f"id INTEGER, role_id INTEGER, name TEXT, email TEXT, password TEXT, {COMMON}",
    "tbl_reconcilation": "id INTEGER, bank_id TEXT, recon_month TEXT, recon_fiscal_year TEXT, "
    f"opening_balance TEXT, closing_balance TEXT, uploaded_file TEXT, "
    f"is_completed INTEGER, {COMMON}",
    "tbl_recon_details": "id INTEGER, recon_id INTEGER, category_id INTEGER, project_id INTEGER, "
    "generic_id INTEGER, epay_no TEXT, narration TEXT, date TEXT, debit_credit TEXT, "
    "amount INTEGER, bank_balance INTEGER, difference_amount INTEGER, trans_month TEXT, "
    "trans_year INTEGER, bill_month TEXT, bill_year INTEGER, tag1 INTEGER, tag2 INTEGER, "
    f"tag3 INTEGER, tag4 INTEGER, tag5 INTEGER, tag6 INTEGER, {COMMON}",
}
DATA = {
    "tbl_project_master": [{"id": 1, "name": "Project A"}],
    "tbl_bank_master": [
        {
            "id": 1,
            "bank_name": "SBI Test",
            "account_number": "000111222333",
            "ifsc_code": "sbin0000001",
            "opening_balance": "1000.00",
            "closing_balance": "700.00",
        }
    ],
    "tbl_type_master": [{"id": 1, "name": "Vendor"}, {"id": 2, "name": "Client"}],
    "tbl_generic_master": [
        {"id": 5, "type_id": 1, "name": "ABC Traders", "account_no": 123456789},
        {"id": 6, "type_id": 2, "name": "XYZ Ltd"},
    ],
    "tbl_vendor": [{"id": 1, "vendor_code": "V9", "vendor_name": "Listed Vendor"}],
    "tbl_category_master": [{"id": 1, "name": "Income"}, {"id": 2, "name": "Expenditure"}],
    "tbl_category_tag_master": [
        {"id": 10, "category_id": 2, "tag_no": "Tag1", "tag_value": "Office expenses"},
        {"id": 11, "category_id": 2, "tag_no": "Tag2", "tag_value": "Stationery"},
    ],
    "users": [
        {"id": 1, "role_id": 1, "name": "Admin", "email": "A@test", "password": "$2y$10$x"},
        {"id": 2, "role_id": 9, "name": "Other", "email": "b@test", "password": "$2y$10$x"},
    ],
    "tbl_reconcilation": [
        {
            "id": 1,
            "bank_id": "1",
            "recon_month": "March",
            "recon_fiscal_year": "2025",
            "opening_balance": "1000",
            "closing_balance": "900",
            "is_completed": 1,
        },
        {
            "id": 2,
            "bank_id": "1",
            "recon_month": "September",
            "recon_fiscal_year": "2026-27",
            "opening_balance": "900",
            "closing_balance": "700",
            "is_completed": 1,
        },
    ],
}


def detail(number, recon_id, day, balance, **values):
    row = {
        "id": number,
        "recon_id": recon_id,
        "category_id": 2,
        "project_id": 1,
        "generic_id": 5,
        "narration": f"NEFT-ABC TRADERS-INV {number}",
        "date": day,
        "debit_credit": "dr",
        "amount": 100,
        "bank_balance": balance,
        "difference_amount": 0,
        "trans_month": "September",
        "trans_year": 2026,
        "bill_month": "August",
        "bill_year": 2026,
        "tag1": 10,
        "tag2": 11,
    }
    return row | values


def make_legacy(path, details):
    url = f"sqlite:///{path.as_posix()}"
    engine = create_engine(url)
    with engine.begin() as connection:
        for table, columns in TABLES.items():
            connection.execute(text(f"CREATE TABLE {table} ({columns})"))
        for table, rows in {**DATA, "tbl_recon_details": details}.items():
            for row in rows:
                values = row | {
                    "created_at": datetime(2026, 1, 1),
                    "updated_at": datetime(2026, 1, 1),
                }
                names = ", ".join(values)
                marks = ", ".join(f":{name}" for name in values)
                connection.execute(text(f"INSERT INTO {table} ({names}) VALUES ({marks})"), values)
    engine.dispose()
    return url


@pytest.fixture
def legacy(tmp_path):
    return make_legacy(
        tmp_path / "old.db",
        [
            detail(1, 1, "2025-03-31", 900),
            detail(2, 2, "05-09-2026", 800),
            detail(3, 2, "06-09-2026", 700, tag2=None),
        ],
    )


def test_migration_loads_everything_and_totals_match(legacy, db, tmp_path):
    """UT_BANKRECON_13 steps 1 to 3 / FR-13.1"""
    report, saved = migrate(legacy, db, 1, {1: "admin"})
    assert saved and report.matches and report.rejects == []
    assert ("Transactions: total amount", Decimal(300), Decimal(300)) in report.checks
    assert db.scalar(select(func.count()).select_from(Vendor)) == 3
    assert [u.login_id for u in db.scalars(select(User))] == ["a@test"]
    paths = {node.path for node in category_tree(db)}
    assert "Expenditure › Office expenses › Stationery" in paths
    line = db.scalars(select(ReconDetail).order_by(ReconDetail.id)).all()[1]
    assert (line.debit, line.balance, line.bill_month.month) == (100, 800, 8)
    assert db.scalars(select(Bank)).one().ifsc_code == "SBIN0000001"
    written, rejects = report.save(tmp_path / "out")
    assert written.exists() and openpyxl.load_workbook(rejects).active.max_row == 1


def test_march_belongs_to_the_earlier_financial_year(legacy, db):
    """Defect UT_001 no. 5"""
    migrate(legacy, db, 1, {})
    years = {r.month.year: r.fiscal_year for r in db.scalars(select(Reconciliation))}
    assert years == {2025: "2024-25", 2026: "2026-27"}


def test_amounts_in_paise_are_divided(legacy, db):
    """UT_BANKRECON_13 step 3"""
    migrate(legacy, db, 100, {})
    assert db.scalars(select(ReconDetail.debit)).first() == Decimal("1.00")


def test_rules_come_from_tagging_that_never_changed(legacy, db):
    """FR-13.1: the old database has no narration patterns"""
    migrate(legacy, db, 1, {})
    rules = db.scalars(select(NarrationRule)).all()
    assert rules == []  # The same narration had two different categories.


def test_bad_rows_are_rejected_and_nothing_is_saved(tmp_path, db):
    """TDD 4.8: reject file"""
    url = make_legacy(
        tmp_path / "bad.db",
        [
            detail(1, 2, "not a date", 1),
            detail(2, 2, "05-09-2026", 1, debit_credit="?"),
            detail(3, 77, "05-09-2026", 1),
        ],
    )
    report, saved = migrate(url, db, 1, {})
    assert not saved and {row[1] for row in report.rejects} == {1, 2, 3}
    assert db.scalar(select(func.count()).select_from(Category)) == 0
    assert migrate(url, db, 1, {}, accept=True)[1]
    with pytest.raises(SystemExit, match="already has data"):
        migrate(url, db, 1, {})


def test_comparison_of_equal_results_shows_no_difference(legacy, db):
    """UT_BANKRECON_13 step 4 / FR-13.2"""
    migrate(legacy, db, 1, {})
    result = compare(old_lines(LegacyDatabase(legacy), SEP, 1), new_lines(db, SEP))
    assert result.equal and result.count == 2


def test_comparison_lists_a_changed_tag_and_a_missing_line(legacy, db, tmp_path):
    """UT_BANKRECON_13 step 5"""
    migrate(legacy, db, 1, {})
    before = old_lines(LegacyDatabase(legacy), SEP, 1)
    line = db.scalars(select(ReconDetail).where(ReconDetail.date >= SEP)).first()
    line.vendor_id = None
    db.commit()
    result = compare(before, new_lines(db, SEP))
    assert [row[5:] for row in result.lines] == [
        [
            "Tagging differs",
            "Expenditure › Office expenses › Stationery",
            "Expenditure › Office expenses › Stationery",
            "ABC Traders",
            "",
            "Project A",
            "Project A",
        ]
    ]
    assert compare(before, []).lines[0][5] == "Only in the existing application"
    assert compare([], before).lines[0][5] == "Only in the new application"
    save(result, tmp_path / "compare.xlsx")
    assert openpyxl.load_workbook(tmp_path / "compare.xlsx")["Line differences"].max_row == 2


def test_legacy_values_are_read():
    """UT_BANKRECON_13"""
    assert to_amount("9,22,884.64") == Decimal("922884.64")
    assert (to_month("Sep"), to_month("9")) == (9, 9)
    assert is_credit("CR") and not is_credit("Debit")
    assert to_date(datetime(2026, 9, 1, 5)) == SEP
    for reader, value in ((to_amount, "x"), (to_month, "13"), (is_credit, ""), (to_date, "x")):
        with pytest.raises(ValueError, match="not valid"):
            reader(value)
