"""Bank dashboard (Function 08)."""

from fastapi import APIRouter, Request
from fastapi.responses import Response

from app.core.models import Bank
from app.core.web import Db, Reader, optional_int
from app.reports.dashboard_common import respond
from app.services import config, masters, reports

router = APIRouter()


@router.get("/dashboards/banks")
def show(request: Request, db: Db, _user: Reader, year: str = "", bank_id: str = "") -> Response:
    """Show income and expenditure by bank and accounting head."""
    year = year or config.current_year(db)
    selected = optional_int(bank_id)
    data = reports.bank_dashboard(db, year, selected)
    choices = masters.list_masters(db, Bank, active=False)
    context = {"group": "Bank", "field": "bank_id", "selected": selected, "choices": choices}
    return respond(request, db, data, year, context)
