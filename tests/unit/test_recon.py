"""Upload, matching, tagging and completing (UT_BANKRECON_4 to 6 / FR-04 to FR-06)."""

from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.core.errors import AppError, FieldErrors
from app.core.models import ActivityLog, Bank, NarrationRule, Reconciliation, ReconDetail, Vendor
from app.services import audit, filestore, masters, recon, statements
from app.services.statement_parser import StatementError
from tests.conftest import OCT, SEP

ABC = (5, "NEFT-HDFC-ABC TRADERS-INV 2231", "N1", "48500", "0")
SUPPLIES = (9, "UPI/PAYMENT/OFFICE SUPPLIES", "", "6240", "0")
CLIENT = (14, "IMPS CREDIT CLIENT XYZ LTD", "", "0", "120000")


def count(db, model):
    return db.scalar(select(func.count()).select_from(model))


def test_upload_stores_lines_and_encrypts_the_file(world):
    """UT_BANKRECON_4 step 1 / FR-04, NFR security added step 2"""
    item = world.upload([ABC, SUPPLIES, CLIENT])
    lines = world.lines(item)
    assert (item.fiscal_year, item.closing_balance) == ("2026-27", Decimal("1065260.00"))
    assert [x.balance_diff for x in lines] == [0, 0, 0]
    assert b"ABC TRADERS" not in Path(item.file_upload).read_bytes()
    assert b"ABC TRADERS" in filestore.load(item.file_upload)


def test_upload_with_other_opening_balance_is_rejected(world):
    """UT_BANKRECON_4 step 5 / FR-04.2"""
    with pytest.raises(StatementError, match="Balance mismatch"):
        world.upload([ABC], opening="999999")
    assert count(world.db, Reconciliation) == 0


def test_upload_twice_is_rejected(world):
    """UT_BANKRECON_4 step 6"""
    world.upload([ABC])
    with pytest.raises(StatementError, match="already uploaded"):
        world.upload([ABC])


def test_upload_out_of_sequence_is_rejected(world):
    """TDD 4.2: out-of-sequence statement"""
    item = world.upload([ABC])
    with pytest.raises(StatementError, match="Oct 2026 is not uploaded"):
        world.upload([ABC], month=SEP.replace(month=11), opening=item.closing_balance)
    with pytest.raises(StatementError, match="later month"):
        world.upload([ABC], month=SEP.replace(month=8))


def test_upload_with_dates_of_another_month_is_rejected(world):
    """FR-04.2"""
    from tests.conftest import sbi_csv

    content = sbi_csv([ABC], "1000000", OCT)
    with pytest.raises(StatementError, match="not in Sep 2026") as caught:
        statements.upload_statement(world.db, world.user, world.bank, SEP, "a.csv", content)
    assert caught.value.details


def test_failed_upload_leaves_no_data_and_no_file(world, monkeypatch):
    """Coding guidelines: single transaction"""
    monkeypatch.setattr(audit, "record", lambda *a, **k: 1 / 0)
    before = list(filestore.store_path(world.db).rglob("*.enc"))
    with pytest.raises(ZeroDivisionError):
        world.upload([ABC])
    assert count(world.db, Reconciliation) == count(world.db, ReconDetail) == 0
    assert list(filestore.store_path(world.db).rglob("*.enc")) == before


def test_matching_tags_known_lines_and_lists_the_rest(world):
    """UT_BANKRECON_5 steps 1 and 2 / FR-05.1"""
    world.rule("NEFT ABC TRADERS", vendor_id=world.abc, project_id=world.project_a)
    item = world.upload([ABC, SUPPLIES])
    counts = recon.run_matching(world.db, world.user, item.id)
    first, second = world.lines(item)
    assert (first.category_id, first.vendor_id, first.project_id, first.tag_source) == (
        world.office,
        world.abc,
        world.project_a,
        "rule",
    )
    assert (counts.tagged, counts.untagged) == (1, 1)
    assert second.exception_reason == "No matching rule"


def test_reversal_comes_before_the_rules(world):
    """FR-06.3 added step 6 / defect ST_001 no. 2"""
    world.rule("NEFT ABC TRADERS")
    item = world.upload([ABC, (6, "NEFT-HDFC-ABC TRADERS-INV 2231", "N1", "0", "48500"), SUPPLIES])
    recon.run_matching(world.db, world.user, item.id)
    assert [x.is_reversal for x in world.lines(item)] == [True, True, False]
    assert world.lines(item)[0].category_id is None


def test_rule_with_inactive_vendor_is_not_applied(world):
    """FR-05.1"""
    world.rule("NEFT ABC TRADERS", vendor_id=world.abc)
    masters.set_active(world.db, world.user, Vendor, world.abc, False)
    item = world.upload([ABC])
    assert recon.run_matching(world.db, world.user, item.id).untagged == 1


def test_matching_again_keeps_manual_tagging(world):
    """FR-05: a second run only fills untagged lines"""
    item = world.upload([ABC])
    world.tag(item, world.lines(item), world.income)
    world.rule("NEFT ABC TRADERS")
    recon.run_matching(world.db, world.user, item.id)
    assert world.lines(item)[0].category_id == world.income


def test_save_gives_an_id_and_updates_the_bank(world):
    """UT_BANKRECON_5 step 4 / FR-05.2"""
    item = world.upload([ABC])
    with pytest.raises(AppError, match="Run the matching first"):
        recon.save_recon(world.db, world.user, item.id)
    recon.run_matching(world.db, world.user, item.id)
    saved = recon.save_recon(world.db, world.user, item.id)
    assert saved.recon_no == f"RC-202609-{item.id:05d}"
    assert world.db.get(Bank, world.bank.id).closing_balance == Decimal("951500.00")


@pytest.mark.parametrize("field", ["debit", "balance", "narration", "date"])
def test_bank_values_cannot_be_changed(world, field):
    """UT_BANKRECON_5 step 5"""
    line = world.lines(world.upload([ABC]))[0]
    setattr(line, field, {"narration": "x", "date": OCT}.get(field, Decimal("1.00")))
    with pytest.raises(ValueError, match="cannot be changed"):
        world.db.commit()


def test_failed_save_rolls_back_everything(world, monkeypatch):
    """UT_BANKRECON_5 step 6"""
    item = world.upload([ABC])
    recon.run_matching(world.db, world.user, item.id)
    monkeypatch.setattr(audit, "record", lambda *a, **k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        recon.save_recon(world.db, world.user, item.id)
    world.db.rollback()
    assert world.db.get(Reconciliation, item.id).recon_no is None
    assert world.db.get(Bank, world.bank.id).closing_balance == Decimal("1000000.00")


def test_tagging_one_line_reduces_the_exceptions(world):
    """UT_BANKRECON_6 step 1 / FR-06.1"""
    item = world.upload([ABC, SUPPLIES, CLIENT])
    world.tag(item, world.lines(item)[:1])
    assert recon.count_lines(world.db, item.id).untagged == 2


def test_group_tagging_covers_identical_lines(world):
    """UT_BANKRECON_6 step 2 / defect ST_001 no. 3"""
    item = world.upload([SUPPLIES, SUPPLIES])
    world.tag(item, world.lines(item), vendor_id=world.abc, project_id=world.project_a)
    assert {(x.category_id, x.vendor_id, x.project_id) for x in world.lines(item)} == {
        (world.office, world.abc, world.project_a)
    }


def test_saved_rule_is_applied_to_the_next_month(world):
    """UT_BANKRECON_6 step 3, SC_BANKRECON_6 step 5 / FR-06.2"""
    item = world.upload([SUPPLIES])
    message = world.tag(item, world.lines(item), vendor_id=world.abc, save_as_rule=True)
    assert "1 saved" in message
    recon.complete_recon(world.db, world.user, item.id)
    following = world.upload([SUPPLIES], month=OCT)
    recon.run_matching(world.db, world.user, following.id)
    assert world.lines(following)[0].vendor_id == world.abc


def test_saving_the_same_rule_again_updates_it(world):
    """FR-06.2: no second rule that would clash with the first"""
    item = world.upload([SUPPLIES])
    world.tag(item, world.lines(item), save_as_rule=True)
    assert "1 updated" in world.tag(item, world.lines(item), world.income, save_as_rule=True)
    rule = world.db.scalars(select(NarrationRule)).one()
    assert rule.category_id == world.income


def test_rule_for_the_channel_only_is_refused_and_nothing_is_tagged(world):
    """FR-06.2"""
    item = world.upload([(5, "UPI/123456789012", "", "10", "0")])
    with pytest.raises(FieldErrors):
        world.tag(item, world.lines(item), save_as_rule=True)
    world.db.rollback()
    assert recon.count_lines(world.db, item.id).untagged == 1


def test_complete_is_blocked_while_a_line_is_untagged(world):
    """UT_BANKRECON_6 step 4"""
    item = world.upload([ABC])
    with pytest.raises(AppError, match="1 line is still untagged"):
        recon.complete_recon(world.db, world.user, item.id)


def test_complete_after_all_lines_are_tagged(world):
    """UT_BANKRECON_6 step 5"""
    item = world.upload([ABC])
    world.tag(item, world.lines(item))
    assert recon.complete_recon(world.db, world.user, item.id).is_completed
    actions = world.db.scalars(select(ActivityLog.action)).all()
    assert {"upload", "tag", "save", "complete"} <= set(actions)
    with pytest.raises(AppError, match="already complete"):
        recon.complete_recon(world.db, world.user, item.id)


def test_retagging_a_completed_month_is_logged(world):
    """TDD 4.4"""
    item = world.upload([ABC])
    world.tag(item, world.lines(item))
    recon.complete_recon(world.db, world.user, item.id)
    world.tag(item, world.lines(item), world.income)
    entry = world.db.scalar(select(ActivityLog).where(ActivityLog.action == "retag"))
    assert entry.properties["lines"][0]["before"][0] == world.office
    assert entry.properties["after"][0] == world.income


def test_reversal_can_be_paired_and_undone_by_hand(world):
    """FR-06.3"""
    item = world.upload([ABC, (20, "RETURNED ABC", "", "0", "48500"), SUPPLIES])
    first, second, third = world.lines(item)
    with pytest.raises(AppError, match="same amount"):
        recon.pair_lines(world.db, world.user, item.id, [first.id, third.id])
    recon.pair_lines(world.db, world.user, item.id, [first.id, second.id])
    assert recon.count_lines(world.db, item.id).reversals == 2
    with pytest.raises(AppError, match="Undo the reversal"):
        world.tag(item, [first])
    recon.unpair_lines(world.db, world.user, item.id, [second.id])
    assert recon.count_lines(world.db, item.id).untagged == 3


def test_lines_of_another_statement_are_refused(world):
    """Security: line IDs are checked"""
    first = world.upload([ABC])
    second = world.upload([ABC], bank=world.icici)
    with pytest.raises(AppError, match="do not belong"):
        world.tag(second, world.lines(first))


def test_inactive_values_are_refused_for_new_tagging(world):
    """FR-02.2 added step 5"""
    masters.set_active(world.db, world.user, Vendor, world.abc, False)
    item = world.upload([ABC])
    with pytest.raises(FieldErrors) as caught:
        world.tag(item, world.lines(item), vendor_id=world.abc)
    assert "vendor_id" in caught.value.fields
    with pytest.raises(FieldErrors):
        world.tag(item, world.lines(item), category_id=99999)
