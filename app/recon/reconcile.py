"""Reconciliation screens: list, automatic matching, saving and completing (FR-05)."""

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from sqlalchemy import func, select

from app.core.errors import AppError
from app.core.models import Bank, Project, Reconciliation, ReconDetail, Vendor
from app.core.web import Accounts, Db, download, optional_int, page, redirect
from app.services import filestore, masters, recon
from app.services.categories import category_tree
from app.services.reports import bank_labels

router = APIRouter(prefix="/recon")
PAGE_SIZE = 100
VIEWS = {
    "all": "All lines",
    "exceptions": "Exceptions",
    "tagged": "Tagged",
    "reversals": "Reversals",
}


@router.get("")
def show_list(request: Request, db: Db, _user: Accounts, bank_id: str = "") -> Response:
    """List the uploaded statements, newest month first."""
    selected = optional_int(bank_id)
    query = select(Reconciliation).order_by(Reconciliation.month.desc(), Reconciliation.id.desc())
    if selected:
        query = query.where(Reconciliation.bank_id == selected)
    items = db.scalars(query.limit(300)).all()
    ids = [item.id for item in items]
    totals = select(ReconDetail.recon_id, func.count()).where(ReconDetail.recon_id.in_(ids))
    totals = totals.group_by(ReconDetail.recon_id)
    context = {
        "items": items,
        "labels": bank_labels(db),
        "lines": dict(db.execute(totals).tuples().all()),
        "untagged": dict(db.execute(totals.where(*recon.UNTAGGED)).tuples().all()),
        "banks": masters.list_masters(db, Bank, active=False),
        "bank_id": selected,
    }
    return page(request, db, "recon/list.html", context)


def detail_context(db: Any, recon_id: int, view: str, search: str, number: int) -> dict[str, Any]:
    """Collect everything the reconciliation screen shows."""
    item = recon.get_recon(db, recon_id)
    view = view if view in VIEWS else "all"
    number = max(number, 1)
    lines, total = recon.list_lines(db, recon_id, view, search.strip(), number, PAGE_SIZE)
    pages = max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1)
    nodes = category_tree(db)
    sums = db.execute(
        select(func.sum(ReconDetail.debit), func.sum(ReconDetail.credit)).where(
            ReconDetail.recon_id == recon_id
        )
    ).one()
    return {
        "recon": item,
        "bank_label": bank_labels(db)[item.bank_id],
        "lines": lines,
        "counts": recon.count_lines(db, recon_id),
        "total_debit": sums[0] or 0,
        "total_credit": sums[1] or 0,
        "categories": [node for node in nodes if node.active],
        "paths": {node.id: node.path for node in nodes},
        "vendors": masters.list_masters(db, Vendor),
        "projects": masters.list_masters(db, Project),
        "views": VIEWS,
        "view": view,
        "q": search.strip(),
        "page_no": number,
        "pages": pages,
        "matches": total,
    }


@router.get("/{recon_id:int}")
def show(
    request: Request,
    db: Db,
    _user: Accounts,
    recon_id: int,
    view: str = "all",
    q: str = "",
    page_no: int = 1,
) -> Response:
    """Show the statement lines with their tagging."""
    return page(
        request, db, "recon/detail.html", detail_context(db, recon_id, view, q[:100], page_no)
    )


@router.post("/{recon_id:int}/run")
def run(request: Request, db: Db, user: Accounts, recon_id: int) -> Response:
    """Run automatic matching."""
    counts = recon.run_matching(db, user, recon_id)
    message = f"Matching finished: {counts.tagged} tagged, {counts.reversals} reversals, "
    message += f"{counts.untagged} exceptions."
    view = "exceptions" if counts.untagged else "all"
    return redirect(request, db, f"/recon/{recon_id}", message, view=view)


@router.post("/{recon_id:int}/save")
def save(request: Request, db: Db, user: Accounts, recon_id: int) -> Response:
    """Save the reconciliation and update the bank balance."""
    item = recon.save_recon(db, user, recon_id)
    message = f"Saved as {item.recon_no}. The bank closing balance is up to date."
    return redirect(request, db, f"/recon/{recon_id}", message)


@router.post("/{recon_id:int}/complete")
def complete(request: Request, db: Db, user: Accounts, recon_id: int) -> Response:
    """Mark the month complete."""
    try:
        item = recon.complete_recon(db, user, recon_id)
    except AppError as exc:
        db.rollback()
        return redirect(request, db, f"/recon/{recon_id}", exc.message, "error", view="exceptions")
    return redirect(request, db, f"/recon/{recon_id}", f"{item.recon_no} is complete.")


@router.get("/{recon_id:int}/file")
def file(db: Db, _user: Accounts, recon_id: int) -> Response:
    """Download the statement file that was uploaded."""
    item = recon.get_recon(db, recon_id)
    if not item.file_upload:
        raise AppError("No file is stored for this month.")
    try:
        content = filestore.load(item.file_upload)
    except FileNotFoundError as exc:
        raise AppError("The stored file was not found. Tell the administrator.") from exc
    return download(content, item.file_name, "application/octet-stream")
