"""Automatic matching rules (UT_BANKRECON_5 / FR-05, FR-06.3)."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import pytest

from app.services.matching import (
    find_reversals,
    is_specific,
    match_rules,
    normalise,
    pattern_matches,
)


@dataclass
class Line:
    id: int
    date: date
    narration: str
    reference: str
    debit: Decimal
    credit: Decimal


@dataclass
class Rule:
    id: int
    narration_pattern: str
    priority: int = 10


def line(number, day, debit=0, credit=0, reference="", narration="X"):
    return Line(number, date(2026, 9, day), narration, reference, Decimal(debit), Decimal(credit))


@pytest.mark.parametrize(
    ("narration", "expected"),
    [
        ("NEFT-HDFC-ABC TRADERS-INV 2231", "NEFT HDFC ABC TRADERS INV"),
        ("UPI/423456789012/Pay/ram.kumar@okaxis", "UPI PAY RAM.KUMAR@OKAXIS"),
        ("upi/1/9876543210@ybl", "UPI 9876543210@YBL"),
        ("IMPS-512345678901-CITY POWER 05/09/2026 1,200.50", "IMPS CITY POWER"),
        ("RTGS UTIBR52026090500012345 OMEGA", "RTGS OMEGA"),
    ],
)
def test_normalise_keeps_channel_and_payee_only(narration, expected):
    """UT_BANKRECON_5 / TDD 4.3 step 3"""
    assert normalise(narration) == expected


def test_upi_payees_stay_apart():
    """Defect ST_001 no. 1: two UPI vendors were tagged to the same vendor"""
    rules = [Rule(1, "UPI A.SHOP@OKSBI"), Rule(2, "UPI B.SHOP@OKSBI")]
    assert match_rules("UPI/111122223333/PAY/b.shop@oksbi", rules).rule_id == 2


def test_known_narration_matches_its_rule():
    """UT_BANKRECON_5 step 1 / FR-05.1"""
    match = match_rules("NEFT-HDFC-ABC TRADERS-INV 2231", [Rule(7, "NEFT ABC TRADERS")])
    assert match.rule_id == 7


def test_unknown_narration_is_an_exception():
    """UT_BANKRECON_5 step 2"""
    match = match_rules("UPI/PAYMENT/OFFICE SUPPLIES", [Rule(7, "NEFT ABC TRADERS")])
    assert (match.rule_id, match.reason) == (None, "No matching rule")


def test_two_rules_of_one_priority_are_an_exception():
    """UT_BANKRECON_5 step 3 / FR-05.3 added step 3"""
    match = match_rules("NEFT ABC TRADERS", [Rule(1, "NEFT ABC"), Rule(2, "ABC TRADERS")])
    assert (match.rule_id, match.reason) == (None, "2 rules of priority 10 match")


@pytest.mark.parametrize(("first", "second", "winner"), [(1, 5, 1), (5, 1, 2)])
def test_higher_priority_rule_wins(first, second, winner):
    """FR-05.3 added steps 1 and 2 / defect UT_001 no. 2"""
    rules = [Rule(1, "NEFT ABC", first), Rule(2, "ABC TRADERS", second)]
    assert match_rules("NEFT ABC TRADERS", rules).rule_id == winner


def test_pattern_words_must_be_whole_and_in_order():
    """UT_BANKRECON_5"""
    assert not pattern_matches("RAM", "UPI RAMESH")
    assert not pattern_matches("TRADERS ABC", "NEFT ABC TRADERS")
    assert not pattern_matches("", "NEFT")


@pytest.mark.parametrize(
    ("pattern", "expected"), [("UPI", False), ("NEFT TO", False), ("", False), ("UPI ABC", True)]
)
def test_rule_must_name_more_than_the_channel(pattern, expected):
    """FR-06.2"""
    assert is_specific(pattern) is expected


def test_reversal_on_same_or_next_day_is_paired():
    """FR-06.3 added steps 2 and 3"""
    lines = [
        line(1, 5, debit=100, reference="A123"),
        line(2, 5, credit=100, reference="A123"),
        line(3, 8, debit=50, reference="B123"),
        line(4, 9, credit=50, reference="B123"),
    ]
    assert find_reversals(lines) == [(1, 2), (3, 4)]


def test_other_reference_amount_or_day_is_not_paired():
    """FR-06.3 added steps 4 and 5"""
    lines = [
        line(1, 5, debit=100, reference="A123"),
        line(2, 5, credit=100, reference="Z999"),
        line(3, 5, debit=70, reference="C123"),
        line(4, 5, credit=71, reference="C123"),
        line(5, 5, debit=30, reference="D123"),
        line(6, 8, credit=30, reference="D123"),
        line(7, 5, debit=20),
        line(8, 5, credit=20),
    ]
    assert find_reversals(lines) == []


def test_identical_debits_are_not_paired_and_one_credit_reverses_one_debit():
    """FR-06.3 added step 9 / SRS checklist item 8"""
    lines = [
        line(1, 5, debit=100, reference="A123"),
        line(2, 5, debit=100, reference="A123"),
        line(3, 6, credit=100, reference="A123"),
    ]
    assert find_reversals(lines) == [(1, 3)]


def test_reference_inside_the_narration_is_used():
    """FR-06.3: banks without a reference column"""
    lines = [
        line(1, 5, debit=100, narration="IMPS/512345678901/RAM"),
        line(2, 5, credit=100, narration="REV-IMPS/512345678901/RAM"),
    ]
    assert find_reversals(lines) == [(1, 2)]
