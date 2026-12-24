"""Category wise statement (Function 11)."""

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import Response

from app.core.web import Db, Reader, optional_int
from app.reports.common import respond
from app.services import config, reports

router = APIRouter()


@router.get("/reports/category")
def show(
    request: Request,
    db: Db,
    user: Reader,
    tasks: BackgroundTasks,
    year: str = "",
    level: str = "",
    category_id: str = "",
    bank_id: str = "",
    project_id: str = "",
    q: str = "",
) -> Response:
    """Generate the statement of a category and the categories below it."""
    year = year or config.current_year(db)
    chosen, category, bank, project = map(optional_int, (level, category_id, bank_id, project_id))
    statement = None
    if category:
        statement = reports.category_statement(
            db, chosen or 1, category, year, q.strip(), bank, project
        )
    context = {
        "kind": "category",
        "year": year,
        "level": chosen or 1,
        "category_id": category,
        "bank_id": bank,
        "project_id": project,
        "q": q.strip(),
    }
    return respond(request, db, user, tasks, statement, context)
