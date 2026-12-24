"""Shared by the project and bank dashboards."""

from typing import Any

from fastapi import Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.web import download, page
from app.services import config, exports
from app.services.reports import Dashboard, bank_labels


def respond(
    request: Request, db: Session, data: Dashboard, year: str, context: dict[str, Any]
) -> Response:
    """Show a dashboard or download it."""
    title = f"{context['group']} Dashboard"
    file_type = request.query_params.get("format", "")
    if data.rows and file_type in ("xlsx", "pdf"):
        build = exports.dashboard_xlsx if file_type == "xlsx" else exports.dashboard_pdf
        media_type = exports.XLSX if file_type == "xlsx" else exports.PDF
        name = f"{title}_{year}.{file_type}".replace(" ", "_")
        return download(build(title, context["group"], year, data), name, media_type)
    if context["group"] == "Bank":
        labels = bank_labels(db)
    else:
        labels = {item.id: item.name for item in context["choices"]}
    values = {
        "title": title,
        "data": data,
        "year": year,
        "years": config.financial_years(db),
        "labels": labels,
    }
    return page(request, db, "reports/dashboard.html", values | context)
