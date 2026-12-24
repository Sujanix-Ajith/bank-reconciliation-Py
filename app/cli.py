"""Setup commands: python -m app.cli init | create-admin | demo."""

import argparse
import sys
from datetime import date, timedelta
from decimal import Decimal

from cryptography.fernet import Fernet
from sqlalchemy import select

from app.core.settings import BASE_DIR


def init() -> None:
    """Write a .env file for local use with a new encryption key."""
    path = BASE_DIR / ".env"
    if path.exists():
        sys.exit(".env already exists. It holds the encryption key, so it is left unchanged.")
    (BASE_DIR / "data" / "files").mkdir(parents=True, exist_ok=True)
    database = (BASE_DIR / "data" / "bankrecon.db").as_posix()
    path.write_text(
        "APP_ENV=development\n"
        f"DATABASE_URL=sqlite:///{database}\n"
        f"ENCRYPTION_KEY={Fernet.generate_key().decode()}\n"
        "COOKIE_SECURE=false\n",
        encoding="utf-8",
    )
    print("Created .env for local use. Next: alembic upgrade head")


def create_admin(login_id: str, name: str) -> None:
    """Create the first administrator and print the temporary password."""
    from app.core.database import new_session
    from app.services import auth

    db = new_session()
    try:
        password = auth.create_user(db, None, login_id, name, "admin")
    finally:
        db.close()
    print(f"Administrator {login_id} created. Temporary password: {password}")


def demo_statement(month: date, opening: Decimal, style: str) -> tuple[bytes, Decimal]:
    """Build a dummy CSV statement of one month and return it with its closing balance."""
    from app.core.money import format_inr

    tag = f"{month:%y%m}"
    entries = [
        (1, f"NEFT-HDFC-XYZ LTD-INV {tag}1", f"N{tag}00100001", 0, 480000),
        (3, f"NEFT-HDFC-ABC TRADERS-INV {tag}2", f"N{tag}00100002", 48500, 0),
        (4, f"UPI/{tag}26789012/PAYMENT/stationerymart@okaxis", "", 6240, 0),
        (6, "IMPS-CITY POWER-ELECTRICITY BILL", f"I{tag}00100003", 12850, 0),
        (9, "NEFT-SBIN-RETURN TEST PAYEE", f"N{tag}00100004", 15000, 0),
        (10, "NEFT-SBIN-RETURN TEST PAYEE", f"N{tag}00100004", 0, 15000),
        (12, "TEA AND SNACKS COUNTER", "", 450, 0),
        (12, "TEA AND SNACKS COUNTER", "", 450, 0),
        (20, "RTGS-OMEGA INDUSTRIES-MILESTONE", f"R{tag}00100005", 0, 225000),
        (27, "SALARY BATCH TRANSFER", f"S{tag}00100006", 310000, 0),
        (28, "SMS AND ACCOUNT CHARGES", "", 118, 0),
    ]
    sbi = style == "SBI"
    header = (
        "Txn Date,Description,Ref No.,Debit,Credit,Balance"
        if sbi
        else "Value Date,Narration,Cheque Number,Withdrawal Amt,Deposit Amt,Closing Balance"
    ).replace("Ref No.", "Reference")
    rows = ["Dummy statement for demonstration", header]
    rows.append(f'{month:%d/%m/%Y},OPENING BALANCE,,,,"{format_inr(opening)}"')
    balance, debits, credits = opening, Decimal(0), Decimal(0)
    for day, narration, reference, debit, credit in entries:
        balance += Decimal(credit) - Decimal(debit)
        debits, credits = debits + debit, credits + credit
        amounts = f'"{format_inr(Decimal(debit))}",' if debit else ","
        amounts += f'"{format_inr(Decimal(credit))}"' if credit else ""
        when = month + timedelta(days=day - 1)
        rows.append(f'{when:%d/%m/%Y},{narration},{reference},{amounts},"{format_inr(balance)}"')
    rows.append(f'Total,,,"{format_inr(debits)}","{format_inr(credits)}",')
    rows.append("This is a computer generated statement and needs no signature")
    return "\n".join(rows).encode(), balance


def demo() -> None:
    """Load dummy masters, users and statements for local use."""
    from app.core.database import new_session
    from app.core.dates import add_months
    from app.core.models import User
    from app.core.settings import get_settings
    from app.services import auth, masters, recon, rules, statements
    from app.services.masters import BankForm, CategoryForm, ProjectForm, VendorForm

    if get_settings().is_production:
        sys.exit("Demo data cannot be loaded in production.")
    db = new_session()
    if db.scalar(select(User.id).limit(1)):
        sys.exit("The database already has users. Demo data is only for an empty database.")
    for login_id, name, role in (
        ("accounts01", "Accounts User 1", "accounts"),
        ("reviewer01", "Reviewer 1", "reviewer"),
        ("admin01", "Administrator 1", "admin"),
    ):
        auth.create_user(db, None, login_id, name, role)
        account = db.scalar(select(User).where(User.login_id == login_id))
        assert account is not None
        account.password, account.must_change_password = auth.hash_password("Test@1234"), False
    db.commit()
    user = db.scalars(select(User).where(User.role == "accounts")).one()
    tree: dict[str, int] = {}
    for path, kind in (
        ("Income", "income"),
        ("Income/Client receipts", "income"),
        ("Expenditure", "expenditure"),
        ("Expenditure/Office expenses", "expenditure"),
        ("Expenditure/Office expenses/Stationery", "expenditure"),
        ("Expenditure/Office expenses/Electricity", "expenditure"),
        ("Expenditure/Salaries", "expenditure"),
        ("Expenditure/Vendor payments", "expenditure"),
        ("Expenditure/Bank charges", "expenditure"),
    ):
        parent, _, name = path.rpartition("/")
        form = CategoryForm(
            name=name, level=path.count("/") + 1, parent_id=tree.get(parent), type=kind
        )
        tree[path] = masters.save_category(db, user, form).id
    projects = [
        masters.save_project(db, user, ProjectForm(name=name)).id
        for name in ("Project A", "Project B")
    ]
    ledger = {}
    for code, name, kind, project in (
        ("V001", "ABC Traders", "Vendor", 0),
        ("V002", "Stationery Mart", "Vendor", 1),
        ("C001", "XYZ Ltd", "Client", 0),
        ("C002", "Omega Industries", "Client", 1),
    ):
        vendor = VendorForm(
            vendor_code=code, vendor_name=name, vendor_type=kind, project_id=projects[project]
        )
        ledger[code] = masters.save_vendor(db, user, vendor).id
    for text, path, code, project_id in (
        ("NEFT ABC TRADERS", "Expenditure/Vendor payments", "V001", projects[0]),
        ("NEFT XYZ LTD", "Income/Client receipts", "C001", projects[0]),
        ("RTGS OMEGA INDUSTRIES", "Income/Client receipts", "C002", projects[1]),
        (
            "UPI STATIONERYMART@OKAXIS",
            "Expenditure/Office expenses/Stationery",
            "V002",
            projects[1],
        ),
        ("SALARY BATCH", "Expenditure/Salaries", "", projects[0]),
        ("CITY POWER", "Expenditure/Office expenses/Electricity", "", None),
        ("ACCOUNT CHARGES", "Expenditure/Bank charges", "", None),
    ):
        rules.save_rule(db, user, text, 10, (tree[path], ledger.get(code), project_id))
    db.commit()
    first = add_months(date.today().replace(day=1), -4)
    for style, name, number, ifsc, opening in (
        ("SBI", "SBI Test Account", "000111222333", "SBIN0000001", "1000000"),
        ("ICICI", "ICICI Test Account", "000111222444", "ICIC0000001", "650000"),
    ):
        balance = Decimal(opening)
        bank = masters.save_bank(
            db,
            user,
            BankForm(
                bank_name=name,
                branch="Test Branch",
                account_number=number,
                ifsc_code=ifsc,
                account_type="Current",
                statement_format=style,
                opening_balance=balance,
            ),
        )
        for index in range(3):
            month = add_months(first, index)
            content, balance = demo_statement(month, balance, style)
            item = statements.upload_statement(db, user, bank, month, "demo.csv", content)
            recon.run_matching(db, user, item.id)
            if index < 2:
                lines, _ = recon.list_lines(db, item.id, "exceptions", "", 1, 100)
                office = tree["Expenditure/Office expenses"]
                request = recon.TagRequest(category_id=office)
                recon.tag_lines(db, user, item.id, [line.id for line in lines], request)
                recon.complete_recon(db, user, item.id)
    db.close()
    print("Demo data loaded. Users: accounts01, reviewer01, admin01. See README for the password.")


def main() -> None:
    """Read the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="create .env for local use")
    commands.add_parser("demo", help="load dummy data for local use")
    admin = commands.add_parser("create-admin", help="create the first administrator")
    admin.add_argument("login_id")
    admin.add_argument("name")
    args = parser.parse_args()
    if args.command == "init":
        init()
    elif args.command == "demo":
        demo()
    else:
        create_admin(args.login_id, args.name)


if __name__ == "__main__":
    main()
