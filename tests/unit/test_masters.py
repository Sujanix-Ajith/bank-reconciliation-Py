"""Masters (UT_BANKRECON_1 to 3 / FR-01 to FR-03)."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text

from app.core.errors import AppError, FieldErrors
from app.core.models import ActivityLog, Bank, Category, Vendor
from app.services import masters
from app.services.categories import category_tree
from app.services.masters import BalanceForm, BankForm, CategoryForm, VendorForm, validate
from tests.conftest import bank_form

VENDOR = {"vendor_code": "V1", "vendor_name": "ABC Traders", "vendor_type": "Vendor"}


def test_bank_create_saves_and_logs(db, user):
    """UT_BANKRECON_1 step 1 / FR-01.1"""
    bank = masters.save_bank(db, user, validate(BankForm, bank_form()))
    assert bank.opening_balance == bank.closing_balance == Decimal("1000000.00")
    assert db.scalar(select(ActivityLog).where(ActivityLog.subject == "bank")).causer_id == user.id


def test_bank_duplicate_account_number_is_rejected(db, user):
    """UT_BANKRECON_1 step 2"""
    masters.save_bank(db, user, validate(BankForm, bank_form()))
    with pytest.raises(FieldErrors) as caught:
        masters.save_bank(db, user, validate(BankForm, bank_form(bank_name="Again")))
    assert caught.value.fields == {"account_number": "Account number already exists"}
    assert db.scalar(select(func.count()).select_from(Bank)) == 1


@pytest.mark.parametrize("code", ["ICIC000001", "ICIC1000001", "1CIC0000001", ""])
def test_bank_wrong_ifsc_is_rejected(code):
    """UT_BANKRECON_1 step 3"""
    with pytest.raises(FieldErrors) as caught:
        validate(BankForm, bank_form(ifsc_code=code))
    assert "ifsc_code" in caught.value.fields


def test_bank_ifsc_in_lower_case_is_accepted():
    """Defect UT_001 no. 4"""
    assert validate(BankForm, bank_form(ifsc_code="icic0000001")).ifsc_code == "ICIC0000001"


def test_bank_account_number_is_encrypted_at_rest(world):
    """NFR security, added step 1"""
    stored = world.db.execute(text("SELECT account_number FROM tbl_bank_master")).scalars().all()
    assert all("000111222" not in value for value in stored)
    assert world.bank.masked_account == "•••• 2333"


def test_bank_edit_changes_details(world):
    """FR-01.1: edit"""
    masters.save_bank(world.db, world.user, BankForm(**bank_form(branch="New")), world.bank.id)
    assert world.db.get(Bank, world.bank.id).branch == "New"


def test_balance_of_a_reconciled_month_is_blocked(world):
    """UT_BANKRECON_1 step 4 / FR-01.2"""
    world.upload([(5, "CASH", "", "10", "0")])
    with pytest.raises(FieldErrors, match="highlighted"):
        masters.save_bank(
            world.db, world.user, BankForm(**bank_form(opening_balance="5")), world.bank.id
        )
    form = BalanceForm(month=date(2026, 9, 1), opening_balance="1", closing_balance="1")
    with pytest.raises(FieldErrors) as caught:
        masters.set_month_balance(world.db, world.user, world.bank.id, form)
    assert "already reconciled" in caught.value.fields["month"]


def test_month_balance_is_the_opening_of_that_statement(world):
    """FR-01.2"""
    form = BalanceForm(month=date(2026, 9, 1), opening_balance="750", closing_balance="750")
    masters.set_month_balance(world.db, world.user, world.bank.id, form)
    assert world.upload([(5, "CASH", "", "10", "0")], opening="750").closing_balance == 740


def test_inactive_bank_is_kept_but_not_listed(world):
    """UT_BANKRECON_1 step 5"""
    masters.set_active(world.db, world.user, Bank, world.bank.id, False)
    assert world.bank not in masters.list_masters(world.db, Bank)
    assert world.db.get(Bank, world.bank.id).deleted_at is not None


def test_category_levels_keep_their_parent(world):
    """UT_BANKRECON_2 steps 1 and 2 / FR-02.1"""
    top = world.db.get(Category, world.cat["Expenditure"])
    child = world.db.get(Category, world.office)
    assert (top.level, top.parent_id, child.level, child.parent_id) == (1, None, 2, top.id)


def test_category_without_parent_or_with_wrong_level_is_rejected(world):
    """UT_BANKRECON_2 step 3"""
    for parent, level in ((None, 2), (world.office, 2)):
        with pytest.raises(FieldErrors) as caught:
            masters.save_category(
                world.db, world.user, CategoryForm(name="X", level=level, parent_id=parent)
            )
        assert "parent_id" in caught.value.fields


def test_category_duplicate_under_one_parent_is_rejected(world):
    """UT_BANKRECON_2 step 4"""
    form = CategoryForm(name="office EXPENSES", level=2, parent_id=world.cat["Expenditure"])
    with pytest.raises(FieldErrors) as caught:
        masters.save_category(world.db, world.user, form)
    assert caught.value.fields == {"name": "Category already exists"}


def test_used_category_can_only_be_deactivated(world):
    """UT_BANKRECON_2 step 5 / FR-02.2 added steps 6 and 7"""
    item = world.upload([(5, "CASH", "", "10", "0")])
    world.tag(item, world.lines(item))
    with pytest.raises(AppError, match="Deactivate it instead"):
        masters.delete_category(world.db, world.user, world.office)
    masters.set_active(world.db, world.user, Category, world.office, False)
    assert world.lines(item)[0].category_id == world.office


def test_category_rename_and_children_of_inactive_parent(world):
    """FR-02.2 added steps 1, 4 and 5"""
    form = CategoryForm(name="Office costs", level=2)
    masters.save_category(world.db, world.user, form, world.office)
    masters.set_active(world.db, world.user, Category, world.office, False)
    nodes = {node.path: node.active for node in category_tree(world.db)}
    assert nodes["Expenditure › Office costs"] is False
    assert nodes["Expenditure › Office costs › Stationery"] is False


def test_unused_category_can_be_deleted(world):
    """FR-02.2"""
    masters.delete_category(world.db, world.user, world.cat["Expenditure/Salaries"])
    assert world.db.get(Category, world.cat["Expenditure/Salaries"]) is None


def test_vendor_with_valid_data_is_listed(db, user):
    """UT_BANKRECON_3 step 1 / FR-03.1"""
    form = validate(VendorForm, VENDOR | {"gstin": "29abcde1234f1z5", "pan": "abcde1234f"})
    vendor = masters.save_vendor(db, user, form)
    assert (vendor.gstin, vendor.pan) == ("29ABCDE1234F1Z5", "ABCDE1234F")
    assert masters.find_vendors(db, "abc") == [vendor]


@pytest.mark.parametrize(
    ("field", "value"), [("gstin", "29ABCDE1234"), ("pan", "ABC"), ("account_number", "12")]
)
def test_vendor_with_invalid_format_is_rejected(field, value):
    """UT_BANKRECON_3 step 2"""
    with pytest.raises(FieldErrors) as caught:
        validate(VendorForm, VENDOR | {field: value})
    assert field in caught.value.fields


def test_vendor_duplicate_code_is_rejected(db, user):
    """UT_BANKRECON_3 step 3"""
    masters.save_vendor(db, user, VendorForm(**VENDOR))
    with pytest.raises(FieldErrors) as caught:
        masters.save_vendor(db, user, VendorForm(**VENDOR | {"vendor_code": "v1"}))
    assert "vendor_code" in caught.value.fields


def test_inactive_vendor_is_not_offered(world):
    """UT_BANKRECON_3 step 4"""
    masters.set_active(world.db, world.user, Vendor, world.abc, False)
    assert [v.id for v in masters.list_masters(world.db, Vendor)] == [world.other]


@pytest.mark.parametrize("amount", ["abc", "NaN", "1.234", "9" * 20])
def test_invalid_amount_is_rejected(amount):
    """FR-01.2"""
    with pytest.raises(FieldErrors) as caught:
        validate(BankForm, bank_form(opening_balance=amount))
    assert "opening_balance" in caught.value.fields
