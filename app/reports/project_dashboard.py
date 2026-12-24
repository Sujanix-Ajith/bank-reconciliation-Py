"""Project dashboard (Function 07)."""

from fastapi import APIRouter, Request
from fastapi.responses import Response

from app.core.models import Project
from app.core.web import Db, Reader, optional_int
from app.reports.dashboard_common import respond
from app.services import config, masters, reports

router = APIRouter()


@router.get("/dashboards/projects")
def show(request: Request, db: Db, _user: Reader, year: str = "", project_id: str = "") -> Response:
    """Show income and expenditure by project and accounting head."""
    year = year or config.current_year(db)
    selected = optional_int(project_id)
    data = reports.project_dashboard(db, year, selected)
    choices = masters.list_masters(db, Project, active=False)
    context = {"group": "Project", "field": "project_id", "selected": selected, "choices": choices}
    return respond(request, db, data, year, context)
