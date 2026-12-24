"""Annual statement (Function 09)."""

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import Response

from app.core.web import Db, Reader
from app.reports.common import respond
from app.services import config, reports

router = APIRouter()


@router.get("/reports/annual")
def show(
    request: Request, db: Db, user: Reader, tasks: BackgroundTasks, year: str = ""
) -> Response:
    """Generate the annual statement of a financial year."""
    statement = reports.annual_statement(db, year) if year else None
    context = {"kind": "annual", "year": year or config.current_year(db)}
    return respond(request, db, user, tasks, statement, context)
