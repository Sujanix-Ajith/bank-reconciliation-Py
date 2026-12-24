"""Vendor statement (Function 10)."""

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import Response

from app.core.web import Db, Reader, optional_int
from app.reports.common import respond
from app.services import config, reports

router = APIRouter()


@router.get("/reports/vendor")
def show(
    request: Request,
    db: Db,
    user: Reader,
    tasks: BackgroundTasks,
    year: str = "",
    vendor_id: str = "",
    bank_id: str = "",
    project_id: str = "",
    q: str = "",
) -> Response:
    """Generate the statement of one vendor; the current financial year is the default."""
    year = year or config.current_year(db)
    vendor, bank, project = map(optional_int, (vendor_id, bank_id, project_id))
    statement = None
    if vendor:
        statement = reports.vendor_statement(db, vendor, year, q.strip(), bank, project)
    context = {
        "kind": "vendor",
        "year": year,
        "vendor_id": vendor,
        "bank_id": bank,
        "project_id": project,
        "q": q.strip(),
    }
    return respond(request, db, user, tasks, statement, context)
