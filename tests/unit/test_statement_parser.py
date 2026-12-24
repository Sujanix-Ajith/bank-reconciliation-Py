"""Statement parsing (UT_BANKRECON_4 / FR-04)."""

import io
from datetime import date, datetime
from decimal import Decimal

import openpyxl
import pytest
import xlwt

from app.services.config import DEFAULT_MAPPINGS
from app.services.statement_parser import (
    StatementError,
    parse_amount,
    parse_date,
    parse_statement,
)
from tests.conftest import icici_csv, sbi_csv

SBI, ICICI = DEFAULT_MAPPINGS["SBI"], DEFAULT_MAPPINGS["ICICI"]
ENTRIES = [
    (5, "NEFT-HDFC-ABC TRADERS-INV 2231", "N1", "48500.00", "0"),
    (9, "UPI/PAYMENT/OFFICE SUPPLIES", "", "6240.50", "0"),
    (14, "IMPS CREDIT CLIENT XYZ LTD", "N3", "0", "120000.00"),
]
HEADER = ["Txn Date", "Description", "Reference", "Debit", "Credit", "Balance"]


def rows_to_csv(*rows):
    return "\n".join(rows).encode()


def make_xlsx(rows):
    book = openpyxl.Workbook()
    for row in rows:
        book.active.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def test_parse_sbi_xlsx_loads_all_lines_with_matching_totals():
    """UT_BANKRECON_4 step 1 / FR-04.1"""
    content = make_xlsx(
        [
            ["Account Name", "Dummy"],
            HEADER,
            [datetime(2026, 9, 1), "OPENING BALANCE", None, None, None, 1000.10],
            [datetime(2026, 9, 5), "NEFT-ABC TRADERS", "N1", 100.10, None, 900],
            [datetime(2026, 9, 6), "IMPS CREDIT", 123456.0, None, 50.05, 950.05],
            ["Total", None, None, 100.10, 50.05, None],
            ["This is a computer generated statement"],
        ]
    )
    result = parse_statement(content, "sbi_sep2026.xlsx", SBI)
    assert (result.total_debit, result.total_credit) == (Decimal("100.10"), Decimal("50.05"))
    assert (result.opening, result.closing) == (Decimal("1000.10"), Decimal("950.05"))
    assert [line.reference for line in result.lines] == ["N1", "123456"]


def test_parse_icici_csv_loads_all_columns():
    """UT_BANKRECON_4 step 2 / FR-04.1"""
    result = parse_statement(icici_csv(ENTRIES, "500000"), "icici_sep2026.csv", ICICI)
    first = result.lines[0]
    assert len(result.lines) == 3
    assert (first.date, first.narration) == (date(2026, 9, 5), "NEFT-HDFC-ABC TRADERS-INV 2231")
    assert (first.debit, first.credit) == (Decimal("48500.00"), Decimal("0.00"))
    assert first.balance == Decimal("451500.00")


def test_parse_xls_reads_dates_and_amounts():
    """UT_BANKRECON_4 / FR-04.1: old Excel format"""
    book = xlwt.Workbook()
    sheet = book.add_sheet("s")
    style = xlwt.easyxf(num_format_str="DD/MM/YYYY")
    for column, name in enumerate(HEADER):
        sheet.write(0, column, name)
    sheet.write(1, 0, datetime(2026, 9, 2), style)
    for column, value in ((1, "CASH"), (3, 10.5), (5, 89.5)):
        sheet.write(1, column, value)
    buffer = io.BytesIO()
    book.save(buffer)
    result = parse_statement(buffer.getvalue(), "old.xls", SBI)
    assert result.lines[0].date == date(2026, 9, 2)
    assert result.opening == Decimal("100.00")


def test_parse_tab_separated_text_named_xls_is_accepted():
    """UT_BANKRECON_4 / FR-04.1: banks export text files with the .xls name"""
    content = "\t".join(HEADER) + "\n02 Sep 2026\tCASH\t\t10.00\t\t90.00\n"
    assert len(parse_statement(content.encode(), "sbi.xls", SBI).lines) == 1


def test_parse_amount_with_dr_cr_column_uses_the_side():
    """UT_BANKRECON_4 / FR-04.1: format shown in the design document"""
    mapping = ICICI | {"amount": "Transaction Amount(INR)", "drcr": "Cr/Dr"}
    content = rows_to_csv(
        "No.,Transaction ID,Value Date,Txn Posted Date,ChequeNo.,Description,Cr/Dr,"
        "Transaction Amount(INR),Available Balance(INR)",
        '1,S1,04/04/2020,04/04/2020 12:45:42 PM,-,CITRUS PAYMENT,DR,12,"1,088.00"',
        '2,S2,,07/04/2020 12:14:14 PM,-,REFUND,CR,2,"1,090.00"',
    )
    lines = parse_statement(content, "icici.csv", mapping).lines
    assert (lines[0].debit, lines[1].credit) == (Decimal("12.00"), Decimal("2.00"))
    assert lines[1].date == date(2020, 4, 7)
    assert lines[0].reference == ""


def test_missing_column_is_named():
    """UT_BANKRECON_4 step 3 / FR-04.2"""
    content = rows_to_csv("Txn Date,Description,Debit,Credit", "05/09/2026,A,1,")
    with pytest.raises(StatementError, match='Missing column: "Balance"'):
        parse_statement(content, "missing_column.csv", SBI)


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        ("31/02/2026,CASH,,10,,90", "date is not valid"),
        ("05/09/2026,CASH,,ten,,90", "amount is not valid"),
        ("05/09/2026,CASH,,10,20,90", "both debit and credit are filled"),
        ("05/09/2026,CASH,,-10,,90", "amount is negative"),
        ("05/09/2026,CASH,,,,90", "amount is missing"),
        ("05/09/2026,CASH,,10,,", "balance is missing"),
        ("05/09/2026,CASH,,10,,x", "balance is not valid"),
        ("05/09/2026,,,10,,90", "narration is missing"),
        (",CASH,,10,,90", "date is not valid"),
    ],
)
def test_bad_row_is_reported_with_its_number(row, reason):
    """UT_BANKRECON_4 step 4 / FR-04.2"""
    with pytest.raises(StatementError) as caught:
        parse_statement(rows_to_csv(",".join(HEADER), row), "bad_date.csv", SBI)
    assert caught.value.details == [f"Row 2: {reason}"]


def test_header_opening_totals_and_disclaimer_rows_are_skipped():
    """FR-04.3 / added steps 1 to 4"""
    for content, mapping in (
        (sbi_csv(ENTRIES, "1000000"), SBI),
        (icici_csv(ENTRIES, "1000000"), ICICI),
    ):
        result = parse_statement(content, "a.csv", mapping)
        text = " ".join(line.narration for line in result.lines).lower()
        assert len(result.lines) == len(ENTRIES)
        assert not any(word in text for word in ("opening", "total", "computer", "legends"))


def test_transaction_with_total_in_its_narration_is_kept():
    """FR-04.3: only rows without a date are treated as footers"""
    entries = [(5, "TOTAL GAS STATION", "", "10", "0")]
    assert len(parse_statement(sbi_csv(entries, "100"), "a.csv", SBI).lines) == 1


def test_wrong_totals_row_is_rejected():
    """FR-04 acceptance: totals match the statement"""
    content = sbi_csv(ENTRIES, "1000000").replace(b"Total,,,54740.50", b"Total,,,54740.51")
    with pytest.raises(StatementError, match="totals row does not match"):
        parse_statement(content, "a.csv", SBI)


def test_missing_transaction_breaks_the_balance():
    """FR-04.2: a row removed from the file is found"""
    rows = sbi_csv(ENTRIES, "1000000").splitlines()
    del rows[4], rows[-2]
    with pytest.raises(StatementError) as caught:
        parse_statement(b"\n".join(rows), "a.csv", SBI)
    assert "Row 5" in caught.value.details[0]


def test_opening_row_that_does_not_fit_is_rejected():
    """FR-04.2"""
    content = sbi_csv(ENTRIES, "1000000").replace(
        b"OPENING BALANCE,,,,1000000", b"OPENING BALANCE,,,,7"
    )
    with pytest.raises(StatementError, match="opening balance"):
        parse_statement(content, "a.csv", SBI)


def test_newest_first_statement_is_put_in_order():
    """FR-04: statements listed from the latest transaction"""
    content = rows_to_csv(
        ",".join(HEADER), "06/09/2026,B,,20,,70", "05/09/2026,A,,10,,90", "05/09/2026,Z,,,40,100"
    )
    result = parse_statement(content, "a.csv", SBI)
    assert [line.narration for line in result.lines] == ["Z", "A", "B"]
    assert (result.opening, result.closing) == (Decimal("60.00"), Decimal("70.00"))


def test_month_without_transactions_keeps_the_balance():
    """FR-04: dormant account"""
    result = parse_statement(sbi_csv([], "250.00"), "a.csv", SBI)
    assert (result.lines, result.opening, result.closing) == ([], Decimal(250), Decimal(250))


@pytest.mark.parametrize(
    ("content", "name", "message"),
    [
        (b"", "a.csv", "empty"),
        (b"hello", "a.pdf", "XLS, XLSX or CSV"),
        (b"PK\x03\x04broken", "a.xlsx", "could not be read"),
        (b"\xd0\xcf\x11\xe0broken", "a.xls", "could not be read"),
        (b"MZ\x00\x01", "a.csv", "not a bank statement"),
        (",".join(HEADER).encode(), "a.csv", "No transactions"),
    ],
)
def test_file_that_is_not_a_statement_is_rejected(content, name, message):
    """UT_BANKRECON_4 / security: file type"""
    with pytest.raises(StatementError, match=message):
        parse_statement(content, name, SBI)


def test_amounts_are_decimal():
    """UT_BANKRECON_4 step 7"""
    for line in parse_statement(sbi_csv(ENTRIES, "1000000"), "a.csv", SBI).lines:
        assert all(isinstance(v, Decimal) for v in (line.debit, line.credit, line.balance))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1,12,00,000.50", "11200000.50"),
        ("₹ 500", "500.00"),
        ("250.00 Dr", "-250.00"),
        ("250.00Cr", "250.00"),
        ("(75.25)", "-75.25"),
        (0.1 + 0.2, "0.30"),
        ("", None),
        ("-", None),
    ],
)
def test_parse_amount_reads_bank_formats(text, expected):
    """UT_BANKRECON_4 / FR-04.1"""
    assert parse_amount(text) == (Decimal(expected) if expected else None)


@pytest.mark.parametrize("value", ["12.5.1", "NaN", "1e99", True])
def test_parse_amount_rejects_other_text(value):
    """UT_BANKRECON_4 / FR-04.2"""
    with pytest.raises(ValueError, match="not an amount"):
        parse_amount(value)


def test_parse_date_prefers_the_configured_format():
    """FR-12.3"""
    assert parse_date("09/05/2026", ["%m/%d/%Y"]) == date(2026, 9, 5)
    assert parse_date(date(2026, 9, 5), []) == date(2026, 9, 5)
    assert parse_date(5, []) is None
