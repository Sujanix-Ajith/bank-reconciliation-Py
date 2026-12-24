"""Dashboards, statements and exports (UT_BANKRECON_7 to 11)."""

import io
from decimal import Decimal

import openpyxl
import pytest
from pypdf import PdfReader

from app.core.dates import add_months, fiscal_bounds, fiscal_year, is_fiscal_year
from app.core.errors import AppError
from app.core.models import Bank
from app.core.money import format_inr
from app.services import exports, recon, reports
from tests.conftest import OCT, SEP

FY = "2026-27"


@pytest.fixture
def data(world):
    """Two banks, two projects, two months, one reversal and one open month."""
    w = world
    stationery = w.cat["Expenditure/Office expenses/Stationery"]
    a = {"vendor_id": w.abc, "project_id": w.project_a}
    w.complete(
        [
            (5, "ABC RENT", "", "100", "0", a),
            (6, "PENS", "", "25.50", "0", {"category_id": stationery, **a}),
            (7, "CLIENT ONE", "", "0", "900", {"category_id": w.income, "project_id": w.project_b}),
        ]
    )
    w.complete([(5, "TEA", "", "40", "0", {"vendor_id": w.other})], bank=w.icici)
    item = w.upload([(5, "FAILED", "R1", "70", "0"), (5, "FAILED", "R1", "0", "70")], month=OCT)
    recon.run_matching(w.db, w.user, item.id)
    recon.complete_recon(w.db, w.user, item.id)
    w.upload([(5, "NOT DONE", "", "5000", "0")], month=OCT, bank=w.icici)
    return w


def test_project_dashboard_groups_by_project_and_head(data):
    """UT_BANKRECON_7 steps 1 and 3 / Function 07"""
    result = reports.project_dashboard(data.db, FY)
    assert [(r.group, r.head, r.income, r.expenditure) for r in result.rows] == [
        ("Project A", "Expenditure › Office expenses", 0, 100),
        ("Project A", "Expenditure › Office expenses › Stationery", 0, Decimal("25.50")),
        ("Project B", "Income › Client receipts", 900, 0),
        ("No project", "Expenditure › Office expenses", 0, 40),
    ]
    assert (result.income, result.expenditure, result.net) == (
        900,
        Decimal("165.50"),
        Decimal("734.50"),
    )


def test_project_dashboard_filter_and_empty_year(data):
    """UT_BANKRECON_7 steps 2 and 4"""
    result = reports.project_dashboard(data.db, FY, data.project_a)
    assert {r.group for r in result.rows} == {"Project A"}
    assert reports.project_dashboard(data.db, "2024-25").rows == []


def test_bank_dashboard_counts_completed_months_only(data):
    """UT_BANKRECON_8 / defect ST_001 no. 4"""
    result = reports.bank_dashboard(data.db, FY)
    assert result.expenditure == Decimal("165.50")
    only = reports.bank_dashboard(data.db, FY, data.icici.id)
    assert [(r.group, r.expenditure) for r in only.rows] == [("ICICI Test Account", 40)]


def test_annual_statement_has_all_lines_and_month_balances(data):
    """UT_BANKRECON_9 step 1 / Function 09 added steps 1 to 3"""
    result = reports.annual_statement(data.db, FY)
    lines = [r for r in result.rows if r.kind == "line"]
    assert len(lines) == result.line_count == 6
    assert (result.debit, result.credit) == (Decimal("165.50"), 900)
    assert [(b.bank, b.month) for b in result.balances] == [
        ("ICICI Test Account", "Sep 2026"),
        ("SBI Test Account", "Sep 2026"),
        ("SBI Test Account", "Oct 2026"),
    ]
    assert result.balances[1].closing == result.balances[2].opening


def test_annual_statement_leaves_out_other_years(world):
    """UT_BANKRECON_9 step 2 / SRS checklist item 10"""
    world.complete([(31, "MARCH", "", "10", "0", {})], month=SEP.replace(year=2026, month=3))
    world.complete([(1, "APRIL", "", "20", "0", {})], month=SEP.replace(month=4))
    lines = [r for r in reports.annual_statement(world.db, FY).rows if r.kind == "line"]
    assert [r.narration for r in lines] == ["APRIL"]


def test_vendor_statement_has_only_that_vendor(data):
    """UT_BANKRECON_10 steps 1 and 3"""
    result = reports.vendor_statement(data.db, data.abc, FY)
    assert {r.vendor for r in result.rows} == {"ABC Traders"}
    assert result.debit == Decimal("125.50")
    assert reports.vendor_statement(data.db, data.abc, FY, search="pens").line_count == 1
    assert reports.vendor_statement(data.db, data.abc, FY, bank_id=data.icici.id).rows == []
    with pytest.raises(AppError, match="Select a vendor"):
        reports.vendor_statement(data.db, 999, FY)


def test_category_statement_includes_children_with_subtotals(data):
    """UT_BANKRECON_11 steps 1 and 2"""
    result = reports.category_statement(data.db, 2, data.office, FY)
    subtotals = {r.label: r.debit for r in result.rows if r.kind == "subtotal"}
    assert subtotals == {
        "Sub-total Office expenses": Decimal("165.50"),
        "Sub-total Stationery": Decimal("25.50"),
    }


def test_category_of_another_level_is_refused(data):
    """UT_BANKRECON_11 step 3"""
    with pytest.raises(AppError, match="not a level 3 category"):
        reports.category_statement(data.db, 3, data.office, FY)


@pytest.mark.parametrize("year", ["2026", "2026-28", "abcd-ef", ""])
def test_invalid_year_is_refused(data, year):
    """TDD 4.6"""
    with pytest.raises(AppError, match="valid financial year"):
        reports.annual_statement(data.db, year)


def test_excel_and_pdf_have_the_totals_of_the_screen(data):
    """UT_BANKRECON_9 step 3 / defect ST_001 no. 5"""
    statement = reports.annual_statement(data.db, FY)
    book = openpyxl.load_workbook(io.BytesIO(exports.statement_xlsx(statement)))
    last = [cell.value for cell in list(book["Statement"].rows)[-1]]
    assert (Decimal(str(last[7])), Decimal(str(last[8]))) == (statement.debit, statement.credit)
    assert book["Bank balances"].max_row == 4
    reader = PdfReader(io.BytesIO(exports.statement_pdf(statement)))
    text = " ".join(page.extract_text() for page in reader.pages)
    assert "165.50" in text and "900.00" in text


def test_long_narration_wraps_in_the_pdf(world):
    """Defect ST_001 no. 5"""
    long_text = "NEFT " + "ABCDEFGHIJ" * 15 + " LASTWORD"
    world.complete([(5, long_text, "", "10", "0", {})])
    content = exports.statement_pdf(reports.annual_statement(world.db, FY))
    text = "".join(p.extract_text() for p in PdfReader(io.BytesIO(content)).pages)
    assert "LASTWORD" in text.replace("\n", "")


def test_narration_is_never_an_excel_formula(world):
    """Security: spreadsheet formulas from a bank narration"""
    world.complete([(5, "=1+1", "", "10", "0", {})])
    content = exports.statement_xlsx(reports.annual_statement(world.db, FY))
    cells = [
        c for row in openpyxl.load_workbook(io.BytesIO(content))["Statement"].rows for c in row
    ]
    assert next(c for c in cells if c.value == "=1+1").data_type == "s"


def test_dashboard_exports_have_the_totals(data):
    """SRS 4c: dashboards can be exported"""
    result = reports.bank_dashboard(data.db, FY)
    content = exports.dashboard_xlsx("Bank Dashboard", "Bank", FY, result)
    sheet = openpyxl.load_workbook(io.BytesIO(content)).active
    assert [c.value for c in list(sheet.rows)[-1]][:4] == ["Total", None, 900, 165.5]
    assert exports.dashboard_pdf("Bank Dashboard", "Bank", FY, result).startswith(b"%PDF")


def test_banks_with_one_name_stay_apart(world):
    """SRS checklist item 4"""
    world.icici.bank_name = "SBI Test Account"
    world.db.commit()
    assert len(set(reports.bank_labels(world.db).values())) == 2
    assert world.db.get(Bank, world.bank.id).bank_name == "SBI Test Account"


@pytest.mark.parametrize(
    ("day", "year"),
    [("2025-03-31", "2024-25"), ("2025-04-01", "2025-26"), ("2099-12-01", "2099-00")],
)
def test_financial_year_runs_from_april_to_march(day, year):
    """Defect UT_001 no. 5"""
    from datetime import date

    assert fiscal_year(date.fromisoformat(day)) == year
    assert is_fiscal_year(year)
    start, end = fiscal_bounds(year)
    assert start <= date.fromisoformat(day) <= end


def test_month_and_amount_helpers():
    """SRS checklist item 1"""
    assert add_months(SEP, 4).isoformat() == "2027-01-01"
    assert add_months(SEP, -9).isoformat() == "2025-12-01"
    amounts = ["0", "999.5", "100000", "11200000", "-68300.25"]
    assert [format_inr(Decimal(x)) for x in amounts] == [
        "0.00",
        "999.50",
        "1,00,000.00",
        "1,12,00,000.00",
        "-68,300.25",
    ]
