"""Shared by the statement screens: paging, exports and background jobs."""

import logging
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import new_session
from app.core.errors import AppError, NotFoundError
from app.core.models import Bank, ExportJob, Project, User, Vendor
from app.core.web import Db, Reader, download, page, redirect
from app.services import config, exports, filestore, masters
from app.services.categories import category_tree
from app.services.reports import Statement

router = APIRouter()
logger = logging.getLogger("bankrecon")
PAGE_SIZE = 200
BACKGROUND_ROWS = 50_000
BUILDERS: dict[str, tuple[Callable[[Statement], bytes], str]] = {
    "xlsx": (exports.statement_xlsx, exports.XLSX),
    "pdf": (exports.statement_pdf, exports.PDF),
}


def filter_lists(db: Session) -> dict[str, Any]:
    """Return the values offered in the filters."""
    return {
        "years": config.financial_years(db),
        "banks": masters.list_masters(db, Bank, active=False),
        "projects": masters.list_masters(db, Project, active=False),
        "vendors": masters.list_masters(db, Vendor, active=False),
        "categories": category_tree(db),
    }


def respond(
    request: Request,
    db: Session,
    user: User,
    tasks: BackgroundTasks,
    statement: Statement | None,
    context: dict[str, Any],
) -> Response:
    """Show a statement, download it, or prepare a large file in the background."""
    file_type = request.query_params.get("format", "")
    if statement and statement.rows and file_type in BUILDERS:
        name = f"{statement.title} {context['year']}.{file_type}".replace(" ", "_")
        if statement.line_count > BACKGROUND_ROWS:
            return _start_job(request, db, user, tasks, statement, name, file_type)
        build, media_type = BUILDERS[file_type]
        return download(build(statement), name, media_type)
    values = filter_lists(db) | {"statement": statement, "query": _query(request)} | context
    if statement:
        number = request.query_params.get("page_no", "1")
        pages = max((len(statement.rows) + PAGE_SIZE - 1) // PAGE_SIZE, 1)
        current = min(max(int(number) if number.isdigit() else 1, 1), pages)
        rows = statement.rows[(current - 1) * PAGE_SIZE : current * PAGE_SIZE]
        values |= {"rows": rows, "page_no": current, "pages": pages}
    return page(request, db, "reports/statement.html", values)


def _query(request: Request) -> dict[str, str]:
    skip = {"format", "page_no"}
    return {k: v for k, v in request.query_params.items() if v and k not in skip}


def _start_job(
    request: Request,
    db: Session,
    user: User,
    tasks: BackgroundTasks,
    statement: Statement,
    name: str,
    file_type: str,
) -> Response:
    job = ExportJob(
        user_id=user.id, title=f"{statement.title}: {statement.subtitle}", file_name=name
    )
    db.add(job)
    db.commit()
    tasks.add_task(run_job, job.id, statement, file_type)
    response = redirect(
        request, db, "/exports", "This statement is large. The file is being prepared."
    )
    response.background = tasks
    return response


def run_job(job_id: int, statement: Statement, file_type: str) -> None:
    """Build a large export and keep it in the encrypted file store."""
    db = new_session()
    try:
        job = db.get(ExportJob, job_id)
        if job is None:
            return
        try:
            job.file_path = filestore.save(db, BUILDERS[file_type][0](statement), "exports")
            job.status = "ready"
        except Exception:
            logger.exception("Export job %s failed", job_id)
            job.status = "failed"
        db.commit()
    finally:
        db.close()


@router.get("/exports")
def show_jobs(request: Request, db: Db, user: Reader) -> Response:
    """List the large files the user asked for."""
    jobs = db.scalars(
        select(ExportJob)
        .where(ExportJob.user_id == user.id)
        .order_by(ExportJob.id.desc())
        .limit(50)
    ).all()
    return page(request, db, "reports/exports.html", {"jobs": jobs})


@router.get("/exports/{job_id}")
def get_job(db: Db, user: Reader, job_id: int) -> Response:
    """Download a finished file."""
    job = db.get(ExportJob, job_id)
    if job is None or job.user_id != user.id:
        raise NotFoundError("The file was not found.")
    if job.status != "ready":
        raise AppError("The file is not ready yet.")
    media_type = BUILDERS[job.file_name.rsplit(".", 1)[-1]][1]
    return download(filestore.load(job.file_path), job.file_name, media_type)
