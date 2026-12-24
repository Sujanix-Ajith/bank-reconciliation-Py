"""Fixtures: a disposable database, test users and a browser-like client."""

import os
import re
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path

from cryptography.fernet import Fernet

_FOLDER = tempfile.mkdtemp(prefix="bankrecon-")
os.environ["APP_ENV"] = "test"
os.environ["DATABASE_URL"] = os.getenv(
    "TEST_DATABASE_URL", f"sqlite:///{Path(_FOLDER, 'test.db').as_posix()}"
)
os.environ["ENCRYPTION_KEY"] = Fernet.generate_key().decode()
os.environ["FILE_STORE"] = str(Path(_FOLDER, "files"))
os.environ["COOKIE_SECURE"] = "false"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

from app.core.database import Base, get_engine, new_session  # noqa: E402
from app.core.models import Category, User  # noqa: E402
from app.main import app  # noqa: E402
from app.services import auth, masters, recon, rules, statements  # noqa: E402
from app.services.masters import (  # noqa: E402
    BankForm,
    CategoryForm,
    ProjectForm,
    VendorForm,
)

PASSWORD = "Test@1234"
SEP = date(2026, 9, 1)
OCT = date(2026, 10, 1)


@pytest.fixture(scope="session")
def password_hash():
    return auth.hash_password(PASSWORD)


@pytest.fixture(scope="session", autouse=True)
def schema():
    Base.metadata.create_all(get_engine())
    yield
    Base.metadata.drop_all(get_engine())
    get_engine().dispose()


@pytest.fixture
def db(schema):
    session = new_session()
    yield session
    session.rollback()
    session.execute(Category.__table__.update().values(parent_id=None))
    for table in reversed(Base.metadata.sorted_tables):
        session.execute(delete(table))
    session.commit()
    session.close()


@pytest.fixture
def users(db, password_hash):
    made = {}
    for login_id, role in (
        ("accounts01", "accounts"),
        ("reviewer01", "reviewer"),
        ("admin01", "admin"),
    ):
        made[role] = User(login_id=login_id, name=login_id, role=role, password=password_hash)
    db.add_all(made.values())
    db.commit()
    return made


@pytest.fixture
def user(users):
    return users["accounts"]


class Browser:
    """Test client that fills in the form token like a browser does."""

    def __init__(self):
        self.http = TestClient(app, follow_redirects=True, raise_server_exceptions=False)
        self.token = ""

    def login(self, login_id, password=PASSWORD):
        response = self.http.post("/login", data={"login_id": login_id, "password": password})
        self._remember(response)
        return response

    def _remember(self, response):
        found = re.search(r'name="csrf_token" value="([^"]+)"', response.text)
        if found:
            self.token = found.group(1)

    def get(self, url, **params):
        response = self.http.get(url, params=params or None)
        self._remember(response)
        return response

    def post(self, url, data=None, files=None):
        body = {"csrf_token": self.token} | (data or {})
        response = self.http.post(url, data=body, files=files)
        self._remember(response)
        return response


@pytest.fixture
def browser(users):
    client = Browser()
    client.login("accounts01")
    return client


@pytest.fixture
def visitor(users):
    return Browser()


def bank_form(**changes):
    values = {
        "bank_name": "SBI Test Account",
        "branch": "Test Branch",
        "account_number": "000111222333",
        "ifsc_code": "SBIN0000001",
        "account_type": "Current",
        "statement_format": "SBI",
        "opening_balance": "10,00,000.00",
    }
    return values | changes


class World:
    """Masters and helpers shared by the reconciliation tests."""

    def __init__(self, db, user):
        self.db, self.user = db, user
        self.bank = masters.save_bank(db, user, BankForm(**bank_form()))
        self.icici = masters.save_bank(
            db,
            user,
            BankForm(
                **bank_form(
                    bank_name="ICICI Test Account",
                    account_number="000111222444",
                    ifsc_code="ICIC0000001",
                    statement_format="ICICI",
                    opening_balance="500000",
                )
            ),
        )
        self.cat = {}
        for path, kind in (
            ("Income", "income"),
            ("Income/Client receipts", "income"),
            ("Expenditure", "expenditure"),
            ("Expenditure/Office expenses", "expenditure"),
            ("Expenditure/Office expenses/Stationery", "expenditure"),
            ("Expenditure/Salaries", "expenditure"),
        ):
            parent, _, name = path.rpartition("/")
            form = CategoryForm(
                name=name, level=path.count("/") + 1, parent_id=self.cat.get(parent), type=kind
            )
            self.cat[path] = masters.save_category(db, user, form).id
        self.project_a = masters.save_project(db, user, ProjectForm(name="Project A")).id
        self.project_b = masters.save_project(db, user, ProjectForm(name="Project B")).id
        self.abc = self.vendor("V001", "ABC Traders")
        self.other = self.vendor("V002", "Other Supplies")
        self.office = self.cat["Expenditure/Office expenses"]
        self.income = self.cat["Income/Client receipts"]

    def vendor(self, code, name):
        form = VendorForm(vendor_code=code, vendor_name=name, vendor_type="Vendor")
        return masters.save_vendor(self.db, self.user, form).id

    def rule(self, text, category_id=None, vendor_id=None, project_id=None, priority=10):
        tagging = (category_id or self.office, vendor_id, project_id)
        rules.save_rule(self.db, self.user, text, priority, tagging)
        self.db.commit()

    def upload(self, entries, month=SEP, bank=None, opening=None):
        bank = bank or self.bank
        opening = Decimal(opening) if opening is not None else bank.closing_balance
        content = sbi_csv(entries, opening, month)
        if bank is self.icici:
            content = icici_csv(entries, opening, month)
        return statements.upload_statement(self.db, self.user, bank, month, "test.csv", content)

    def lines(self, item, view="all"):
        return recon.list_lines(self.db, item.id, view, "", 1, 1000)[0]

    def tag(self, item, lines, category_id=None, **values):
        request = recon.TagRequest(category_id=category_id or self.office, **values)
        return recon.tag_lines(self.db, self.user, item.id, [x.id for x in lines], request)

    def complete(self, entries, month=SEP, bank=None):
        """Upload, tag and complete. Entries: day, narration, reference, dr, cr, tagging."""
        item = self.upload([entry[:5] for entry in entries], month, bank)
        for line, entry in zip(self.lines(item), entries, strict=True):
            self.tag(item, [line], **entry[5])
        recon.complete_recon(self.db, self.user, item.id)
        return item


@pytest.fixture
def world(db, user):
    return World(db, user)


def _csv(header, entries, opening, month, footer):
    balance = Decimal(opening)
    rows = ["Account statement (dummy)", header, f"{month:%d/%m/%Y},OPENING BALANCE,,,,{balance}"]
    debits = credits = Decimal(0)
    for day, narration, reference, debit, credit in entries:
        debit, credit = Decimal(str(debit)), Decimal(str(credit))
        balance += credit - debit
        debits, credits = debits + debit, credits + credit
        when = month.replace(day=day)
        rows.append(
            f"{when:%d/%m/%Y},{narration},{reference},{debit or ''},{credit or ''},{balance}"
        )
    rows += [f"Total,,,{debits},{credits},", footer]
    return "\n".join(rows).encode()


def sbi_csv(entries, opening, month=SEP):
    header = "Txn Date,Description,Reference,Debit,Credit,Balance"
    return _csv(header, entries, opening, month, "This is a computer generated statement")


def icici_csv(entries, opening, month=SEP):
    header = "Value Date,Narration,Cheque Number,Withdrawal Amt,Deposit Amt,Closing Balance"
    return _csv(header, entries, opening, month, "Legends used in the statement")


def users_by_role(db):
    return {u.role: u for u in db.scalars(select(User))}
