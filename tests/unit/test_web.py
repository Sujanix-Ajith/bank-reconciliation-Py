"""Screens, login, roles and configuration (UT_BANKRECON_12, SC_BANKRECON_1 to 12)."""

import re
from datetime import datetime, timedelta
from pathlib import Path

import bcrypt
import pytest
from sqlalchemy import select

from app.core.models import ActivityLog, Bank, ExportJob, Reconciliation, User, UserSession
from app.core.settings import Settings
from app.main import app
from app.reports import common
from app.services import config
from tests.conftest import PASSWORD, bank_form, icici_csv, sbi_csv

ACCOUNTS_ONLY = [
    "/statements/upload",
    "/recon",
    "/recon/exceptions",
    "/rules",
    "/masters/banks",
    "/masters/categories",
    "/masters/vendors",
    "/masters/projects",
]
READERS = [
    "/",
    "/dashboards/projects",
    "/dashboards/banks",
    "/reports/annual?year=2026-27",
    "/reports/vendor",
    "/reports/category",
    "/exports",
]
ADMIN_ONLY = ["/admin/users", "/admin/config", "/admin/activity"]
ENTRIES = [
    (5, "NEFT-HDFC-ABC TRADERS-INV 2231", "N1", "48500", "0"),
    (9, "UPI/PAYMENT/OFFICE SUPPLIES", "", "6240", "0"),
]


def upload(browser, bank_id, content, name="sbi.csv", month="9"):
    data = {"year": "2026", "month": month, "bank_id": str(bank_id)}
    return browser.post("/statements/upload", data, files={"file": (name, content)})


def test_login_opens_a_session(visitor):
    """UT_BANKRECON_12 step 1 / FR-12.1"""
    assert "Overview" in visitor.login("ACCOUNTS01 ").text
    cookie = next(iter(visitor.http.cookies.jar))
    assert cookie.has_nonstandard_attr("HttpOnly")


def test_five_wrong_passwords_lock_the_account(visitor, db):
    """UT_BANKRECON_12 step 2, VD_BR_002"""
    replies = [visitor.login("accounts01", "wrong").text for _ in range(5)]
    assert "Account locked for 15 minutes" in replies[-1]
    assert "account is locked" in visitor.login("accounts01").text
    failures = db.scalars(select(ActivityLog).where(ActivityLog.action == "login_failed")).all()
    assert len(failures) == 6
    user = db.scalar(select(User).where(User.login_id == "accounts01"))
    user.locked_until = datetime.now() - timedelta(seconds=1)
    db.commit()
    assert "Overview" in visitor.login("accounts01").text


def test_unknown_and_inactive_users_are_rejected(visitor, users, db):
    """FR-12 acceptance"""
    users["reviewer"].active = False
    db.commit()
    for login_id in ("nobody", "reviewer01"):
        response = visitor.login(login_id)
        assert response.status_code == 401
        assert "not correct" in response.text


@pytest.mark.parametrize(
    ("login_id", "allowed", "refused"),
    [
        ("accounts01", ACCOUNTS_ONLY + READERS, ADMIN_ONLY),
        ("reviewer01", READERS, ACCOUNTS_ONLY + ADMIN_ONLY),
        ("admin01", ADMIN_ONLY, ACCOUNTS_ONLY + READERS[1:]),
    ],
)
def test_each_role_opens_only_its_screens(visitor, login_id, allowed, refused):
    """UT_BANKRECON_12 step 3, VD_BR_017 / defect ST_001 no. 7"""
    visitor.login(login_id)
    assert {url: visitor.get(url).status_code for url in allowed} == dict.fromkeys(allowed, 200)
    assert {url: visitor.get(url).status_code for url in refused} == dict.fromkeys(refused, 403)


def test_refused_screen_is_logged(visitor, db):
    """UT_BANKRECON_12 step 3"""
    visitor.login("reviewer01")
    visitor.get("/admin/users")
    entry = db.scalar(select(ActivityLog).where(ActivityLog.action == "denied"))
    assert entry.description == "Access denied to /admin/users"


def test_every_route_needs_a_login(visitor):
    """Coding guidelines: every route has a role check"""
    public = {"/login", "/health"}
    checked = 0
    for route in _routes(app.routes):
        path = re.sub(r"\{[^}]+\}", "1", route.path)
        if path in public:
            continue
        for method in route.methods - {"HEAD"}:
            response = visitor.http.request(method, path, follow_redirects=False)
            assert response.headers.get("location") == "/login?expired", (method, path)
            checked += 1
    assert checked > 40


def _routes(routes):
    for route in routes:
        if getattr(route, "methods", None):
            yield route
        elif hasattr(route, "original_router"):
            yield from _routes(route.original_router.routes)


def test_post_without_the_form_token_is_refused(browser, db):
    """Security: cross-site requests"""
    browser.token = "wrong"
    assert browser.post("/masters/projects", {"name": "X"}).status_code == 403


def test_idle_session_expires(browser, db):
    """UT_BANKRECON_12 step 4, VD_BR_018"""
    session = db.scalars(select(UserSession)).one()
    session.last_seen = datetime.now() - timedelta(minutes=30, seconds=1)
    db.commit()
    assert "Sign in" in browser.get("/recon").text


def test_logout_ends_the_session(browser):
    """VD_BR_018: the back button does not reopen a page"""
    assert browser.get("/recon").headers["cache-control"] == "no-store"
    cookie = dict(browser.http.cookies)
    browser.post("/logout")
    browser.http.cookies.update(cookie)
    assert "Sign in" in browser.get("/recon").text


def test_password_change(browser, visitor):
    """FR-12.1 added steps 1 to 5"""

    def change(current, new, confirm):
        return browser.post("/password", {"current": current, "new": new, "confirm": confirm}).text

    assert "current password is not correct" in change("wrong", "New@12345", "New@12345")
    assert "passwords differ" in change(PASSWORD, "New@12345", "New@54321")
    assert "at least 8 characters" in change(PASSWORD, "short1", "short1")
    assert "Password changed" in change(PASSWORD, "New@12345", "New@12345")
    assert visitor.login("accounts01").status_code == 401
    assert visitor.login("accounts01", "New@12345").status_code == 200


def test_php_password_hash_is_accepted_and_renewed(visitor, users, db):
    """TDD 4.7: existing hashes"""
    old = bcrypt.hashpw(b"Old@12345", bcrypt.gensalt(4)).decode().replace("$2b$", "$2y$")
    users["accounts"].password = old
    db.commit()
    assert visitor.login("accounts01", "Old@12345").status_code == 200
    db.refresh(users["accounts"])
    assert users["accounts"].password.startswith("$2b$12$")


def test_admin_creates_a_user_who_must_change_the_password(visitor, db):
    """SC_BANKRECON_12 step 4 / FR-12.2"""
    visitor.login("admin01")
    form = {"login_id": "new.user", "name": "New", "role": "reviewer"}
    page = visitor.post("/admin/users", form).text
    password = re.search(r'class="mono">([^<]+)<', page).group(1)
    assert "already exists" in visitor.post("/admin/users", form).text
    assert password not in visitor.get("/admin/users").text
    visitor.http.cookies.clear()
    assert "Choose your own password" in visitor.login("new.user", password).text
    assert "Choose your own password" in visitor.get("/dashboards/banks").text


def test_admin_resets_and_deactivates_a_user(visitor, users, db):
    """FR-12.2"""
    visitor.login("admin01")
    reviewer, admin = users["reviewer"].id, users["admin"].id
    assert "Temporary password" in visitor.post(f"/admin/users/{reviewer}/reset").text
    form = {"name": "R", "role": "reviewer", "active": "0"}
    assert "User saved" in visitor.post(f"/admin/users/{reviewer}", form).text
    own = visitor.post(f"/admin/users/{admin}", form)
    assert "cannot change your own" in own.text


def test_configuration_is_checked_and_saved(visitor, db, tmp_path):
    """FR-12.3 added steps 1 and 3"""
    visitor.login("admin01")
    form = {
        "current_fy": "2026-27",
        "financial_years": "2027-28, 2026-27",
        "session_timeout": "45",
        "file_store_path": str(tmp_path),
    }
    assert "Settings saved" in visitor.post("/admin/config", form).text
    assert (config.session_minutes(db), "2027-28" in config.financial_years(db)) == (45, True)
    wrong = form | {"current_fy": "2026", "session_timeout": "0", "file_store_path": "x"}
    assert visitor.post("/admin/config", wrong).text.count('class="error"') == 3


def test_new_column_mapping_is_used_by_the_upload(visitor, world, db):
    """UT_BANKRECON_12 step 5"""
    content = sbi_csv(ENTRIES, "1000000").replace(b"Description", b"Particulars")
    visitor.login("accounts01")
    assert "Missing column" in upload(visitor, world.bank.id, content).text
    visitor.http.cookies.clear()
    visitor.login("admin01")
    mapping = {
        "date": "Txn Date",
        "narration": "Particulars",
        "debit": "Debit",
        "credit": "Credit",
        "balance": "Balance",
    }
    url = f"/admin/config/mapping/{world.bank.id}"
    assert "Column mapping saved" in visitor.post(url, mapping).text
    assert "This column is required" in visitor.post(url, mapping | {"debit": ""}).text
    visitor.http.cookies.clear()
    visitor.login("accounts01")
    assert "Statement uploaded" in upload(visitor, world.bank.id, content).text


def test_month_from_upload_to_statement(browser, world, db):
    """SC_BANKRECON_4 to 6 and 8 to 11 through the screens"""
    bank_id = world.bank.id
    closing = browser.get(
        "/statements/previous-closing", bank_id=bank_id, year="2026", month="9"
    ).json()
    assert closing["balance"] == "10,00,000.00"
    page = upload(browser, bank_id, sbi_csv(ENTRIES, "1000000"))
    assert "Statement uploaded" in page.text and "54,740.00" in page.text
    assert "already uploaded" in upload(browser, bank_id, sbi_csv(ENTRIES, "1000000")).text
    item = db.scalars(select(Reconciliation)).one()
    url = f"/recon/{item.id}"
    assert "2 exceptions" in browser.post(f"{url}/run").text
    assert "RC-202609" in browser.post(f"{url}/save").text
    assert "2 lines are still untagged" in browser.post(f"{url}/complete").text
    page = browser.get("/recon/exceptions", bank_id=bank_id, month="9", year="2026").text
    assert "Untagged lines: 2 of 2" in page
    ids = re.findall(r'name="line_id" form="tagging" value="(\d+)"', page)
    form = {
        "line_id": ids,
        "action": "tag",
        "category_id": world.office,
        "vendor_id": world.abc,
        "project_id": world.project_a,
        "bill_month": "2026-08",
        "save_as_rule": "1",
        "view": "all",
    }
    page = browser.post(f"{url}/tag", form).text
    assert "2 lines tagged. Narration rules: 2 saved." in page and "Aug 2026" in page
    assert "is complete" in browser.post(f"{url}/complete").text
    assert browser.get(f"{url}/file").content == sbi_csv(ENTRIES, "1000000")
    assert "54,740.00" in browser.get("/dashboards/banks", year="2026-27").text
    query = f"/reports/category?year=2026-27&level=2&category_id={world.office}"
    assert "Sub-total Office expenses" in browser.get(query).text
    for address in ("/reports/annual?year=2026-27", query, "/dashboards/projects?year=2026-27"):
        for kind, start in (("xlsx", b"PK"), ("pdf", b"%PDF")):
            assert browser.get(f"{address}&format={kind}").content.startswith(start)
    assert "SBIN0000001" in browser.get("/masters/banks").text


def test_icici_statement_uploads_with_its_mapping(browser, world):
    """VD_BR_007"""
    page = upload(browser, world.icici.id, icici_csv(ENTRIES, "500000"), "icici.csv")
    assert "Statement uploaded" in page.text


@pytest.mark.parametrize(
    ("content", "name", "message"),
    [
        (sbi_csv(ENTRIES, "5"), "a.csv", "Balance mismatch"),
        (b"text", "a.pdf", "XLS, XLSX or CSV"),
        (b"", "", "Choose the statement file"),
    ],
)
def test_invalid_upload_saves_nothing(browser, world, db, content, name, message):
    """VD_BR_008"""
    page = upload(browser, world.bank.id, content, name)
    assert page.status_code == 422 and message in page.text
    assert db.scalars(select(Reconciliation)).all() == []


def test_large_request_is_refused(browser, world):
    """Coding guidelines: file size"""
    assert upload(browser, world.bank.id, b"x" * (11 * 1024 * 1024 + 1)).status_code == 413


def test_template_has_the_columns_of_the_bank(browser, world):
    """SC_BANKRECON_4 step 2"""
    response = browser.get("/statements/template", bank_id=world.icici.id)
    assert response.content.startswith(b"PK")
    assert "ICICI_statement_template.xlsx" in response.headers["content-disposition"]


def test_masters_through_the_screens(browser, db):
    """SC_BANKRECON_1 to 3"""
    form = bank_form()
    assert "SBI Test Account saved" in browser.post("/masters/banks", form).text
    page = browser.post("/masters/banks", form)
    assert page.status_code == 422 and "Account number already exists" in page.text
    bank_id = db.scalars(select(Bank)).one().id
    balance = {"month": "2026-09", "opening_balance": "5", "closing_balance": "5"}
    assert "Balance saved" in browser.post(f"/masters/banks/{bank_id}/balance", balance).text
    assert (
        "Select a valid"
        in browser.post(f"/masters/banks/{bank_id}/balance", balance | {"month": ""}).text
    )
    assert "deactivated" in browser.post(f"/masters/banks/{bank_id}/active", {"active": "0"}).text
    top = {"name": "Expenditure", "level": "1", "type": "expenditure"}
    assert "Expenditure saved" in browser.post("/masters/categories", top).text
    child = {"name": "Office", "level": "2", "parent_id": ""}
    assert "Select the parent" in browser.post("/masters/categories", child).text
    assert "Project X saved" in browser.post("/masters/projects", {"name": "Project X"}).text
    vendor = {"vendor_code": "V1", "vendor_name": "<b>ABC</b>", "vendor_type": "Vendor"}
    page = browser.post("/masters/vendors", vendor).text
    assert "&lt;b&gt;ABC&lt;/b&gt;" in page and "<b>ABC" not in page
    bad = vendor | {"gstin": "12"}
    assert "Enter a GSTIN" in browser.post("/masters/vendors", bad).text
    for url in ("/masters/banks", "/masters/categories", "/masters/projects", "/masters/vendors"):
        assert browser.get(f"{url}?edit=1").status_code in (200, 404)


def test_rules_screen(browser, world):
    """FR-05.3"""
    form = {"pattern": "NEFT ABC", "priority": "2", "category_id": world.office}
    page = browser.post("/rules", form).text
    assert "Rule saved" in page and "NEFT ABC" in page
    rule = re.search(r"\?edit=(\d+)", page).group(1)
    assert 'value="2"' in browser.get(f"/rules?edit={rule}").text
    assert "too many lines" in browser.post(f"/rules/{rule}", form | {"pattern": "UPI"}).text
    assert "Rule saved" in browser.post(f"/rules/{rule}", form | {"priority": "3"}).text
    assert "Select a category" in browser.post("/rules", form | {"category_id": ""}).text
    assert "Rule removed" in browser.post(f"/rules/{rule}/remove").text


def test_large_statement_is_prepared_in_the_background(browser, world, db, monkeypatch):
    """TDD 4.6: more than 50,000 rows"""
    world.complete([(5, "A", "", "10", "0", {}), (6, "B", "", "10", "0", {})])
    monkeypatch.setattr(common, "BACKGROUND_ROWS", 1)
    assert "being prepared" in browser.get("/reports/annual?year=2026-27&format=xlsx").text
    job = db.scalars(select(ExportJob)).one()
    assert job.status == "ready"
    assert not Path(job.file_path).read_bytes().startswith(b"PK")
    assert browser.get(f"/exports/{job.id}").content.startswith(b"PK")


def test_unexpected_error_shows_a_reference_number(browser, world, monkeypatch, caplog):
    """TDD 4.9"""
    monkeypatch.setattr(config, "financial_years", lambda db: 1 / 0)
    page = browser.get("/dashboards/banks")
    reference = re.search(r"reference number ([0-9A-F]{8})", page.text).group(1)
    assert page.status_code == 500 and reference in caplog.text


def test_logs_hold_no_account_numbers_or_narrations(browser, world, db, caplog):
    """Coding guidelines: logging"""
    upload(browser, world.bank.id, sbi_csv(ENTRIES, "1000000"))
    logged = caplog.text + " ".join(
        f"{x.description} {x.properties}" for x in db.scalars(select(ActivityLog))
    )
    assert "000111222333" not in logged and "ABC TRADERS" not in logged


def test_public_demo_locks_users_passwords_and_settings(visitor, users, monkeypatch):
    """The demo logins are public, so nobody may lock out the others."""
    monkeypatch.setattr(Settings, "is_demo", property(lambda self: True))
    assert "Password: Test@1234" in visitor.get("/login").text
    page = visitor.login("admin01")
    assert "Public demo with dummy data" in page.text
    for url in ("/password", "/admin/config", "/admin/users", f"/admin/users/{users['admin'].id}"):
        response = visitor.post(url)
        assert response.status_code == 403 and "public demo" in response.text


def test_unknown_page_and_health(browser):
    """TDD 4.9"""
    assert "does not exist" in browser.get("/nothing").text
    assert browser.get("/recon/999").status_code == 404
    assert browser.get("/reports/annual?year=x").status_code == 400
    assert browser.get("/health").json() == {"status": "ok"}
    assert "default-src 'self'" in browser.get("/recon").headers["content-security-policy"]
