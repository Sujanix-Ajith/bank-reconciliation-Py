# Bank Reconciliation

Upload monthly SBI and ICICI statements, tag every line to a category, vendor and project
automatically, clear the exceptions by hand, and read dashboards and statements from the result.
Everything is Python: FastAPI and SQLAlchemy behind server-rendered Jinja2 screens, on MySQL 8.

## Run it on your PC

Needs Python 3.12. No database server is needed: local use runs on SQLite.

```
python -m venv .venv
.venv\Scripts\activate          (Linux: source .venv/bin/activate)
pip install -r requirements-dev.txt
python -m app.cli init          creates .env with a new encryption key
alembic upgrade head            creates the tables
python -m app.cli demo          optional dummy data
uvicorn app.main:app --port 8010
```

Open http://localhost:8010. The demo users `accounts01`, `reviewer01` and `admin01` have the
password `Test@1234`. Demo data is refused in production.

## Roles

| Role | Can open |
|---|---|
| Accounts User | Masters, upload, reconciliation, narration rules, dashboards, statements |
| Reviewer | Dashboards and statements |
| Administrator | Users, configuration, activity log |

## Where each requirement is

| Function | Screen | Code | Tests |
|---|---|---|---|
| FR-01 Bank Master | /masters/banks | `app/masters/bank.py`, `app/services/masters.py` | `test_masters.py` |
| FR-02 Category Master, 6 levels | /masters/categories | `app/masters/category.py`, `app/services/categories.py` | `test_masters.py` |
| FR-03 Vendor Master | /masters/vendors | `app/masters/vendor.py` | `test_masters.py` |
| FR-04 Statement upload | /statements/upload | `app/services/statement_parser.py`, `statements.py` | `test_statement_parser.py` |
| FR-05 Automatic matching | /recon, /rules | `app/services/matching.py`, `recon.py`, `rules.py` | `test_matching.py`, `test_recon.py` |
| FR-06 Exceptions and completion | /recon/exceptions | `app/recon/exceptions.py`, `app/services/recon.py` | `test_recon.py` |
| FR-07, 08 Dashboards | /dashboards/projects, /dashboards/banks | `app/services/reports.py` | `test_reports.py` |
| FR-09, 10, 11 Statements | /reports/annual, /vendor, /category | `app/services/reports.py`, `exports.py` | `test_reports.py` |
| FR-12 Login, roles, configuration | /login, /admin/... | `app/services/auth.py`, `app/admin/` | `test_web.py` |
| FR-13 Migration, parallel run | command line | `migration/` | `test_migration.py` |

## Decisions made where the documents left room

- Dashboards and statements count only months that are marked complete.
- A category is needed to tag a line; vendor and project are optional.
- The bill month starts as the transaction month and can be changed.
- A Project Master screen was added, because lines are tagged to projects.
- The existing database holds no narration patterns, so the migration derives rules from
  narrations that were always tagged the same way (at least two lines).

## Checks

```
pytest -n 4                     unit and screen tests
python -m tests.performance     response times from the SRS, about a minute
black --check . ; ruff check . ; mypy app migration
```

CI runs all of these except the performance check, and repeats the tests on MySQL 8.

## Deploy

Copy `.env.example` to `.env` on the server and fill it in. **Keep a copy of `ENCRYPTION_KEY`
somewhere safe: without it, account numbers and stored statements cannot be read.**

- **Ubuntu server:** put the code in `/opt/bankrecon` with its `.venv`, install
  `deploy/bankrecon.service` and `deploy/nginx.conf`, and schedule `deploy/backup.sh`.
- **Public demo:** `render.yaml` runs dummy data only on Render; it resets at every start.
- **Docker:** `docker compose -f deploy/docker-compose.yml up -d --build`, with nginx in front.

Then create the first administrator: `python -m app.cli create-admin admin.user "Admin Name"`.
The application must be served over HTTPS, since the login cookie is sent only over HTTPS.

## Move from the existing application

```
python -m migration.migrate --source mysql+pymysql://user:password@server/bank_recon2 --role 1=admin
python -m migration.compare_parallel_run --source ... --month 2026-09
```

The migration loads everything or nothing, and writes a reconciliation report and a reject file.

Fonts: Google Sans Flex and Google Sans Code (SIL OFL). Icons: Material Symbols (Apache 2.0).
