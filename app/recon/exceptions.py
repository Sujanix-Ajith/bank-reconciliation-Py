"""Exceptions screen and narration rules (FR-06)."""

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app.core.dates import MONTHS, parse_month
from app.core.errors import AppError, FieldErrors
from app.core.models import Bank, NarrationRule, Project, Reconciliation, User, Vendor
from app.core.web import Accounts, Db, Form, optional_int, page, redirect
from app.recon.reconcile import detail_context
from app.services import masters, recon, rules
from app.services.categories import category_tree

router = APIRouter()


def _priority(form: FormData) -> int:
    return optional_int(form.get("priority")) or 10


def apply_tagging(db: Session, user: User, recon_id: int, form: FormData) -> str:
    """Run the action chosen in the tagging panel and return the message to show."""
    ids = [optional_int(value) or 0 for value in form.getlist("line_id")]
    action = form.get("action")
    if action == "pair":
        recon.pair_lines(db, user, recon_id, ids)
        return "The two lines are now a reversal pair."
    if action == "unpair":
        recon.unpair_lines(db, user, recon_id, ids)
        return "Reversal undone. The lines are back in the exceptions."
    request = recon.TagRequest(
        category_id=optional_int(form.get("category_id")),
        vendor_id=optional_int(form.get("vendor_id")),
        project_id=optional_int(form.get("project_id")),
        trans_month=parse_month(str(form.get("trans_month") or "")),
        bill_month=parse_month(str(form.get("bill_month") or "")),
        save_as_rule=form.get("save_as_rule") == "1",
        pattern=str(form.get("pattern") or "")[:500],
        priority=_priority(form),
    )
    return recon.tag_lines(db, user, recon_id, ids, request)


@router.get("/recon/exceptions")
def show(
    request: Request,
    db: Db,
    _user: Accounts,
    bank_id: str = "",
    month: str = "",
    year: str = "",
) -> Response:
    """Load the untagged lines of a bank and month."""
    banks = masters.list_masters(db, Bank, active=False)
    selected = optional_int(bank_id)
    context: dict[str, Any] = {
        "banks": banks,
        "months": MONTHS,
        "bank_id": selected,
        "month": month,
        "year": year,
        "years": sorted({m.year for m in db.scalars(select(Reconciliation.month))}, reverse=True),
        "recon": None,
        "searched": bool(selected),
    }
    wanted = parse_month(f"{year[:4]}-{month.zfill(2)}")
    if selected and wanted:
        item = db.scalar(
            select(Reconciliation).where(
                Reconciliation.bank_id == selected, Reconciliation.month == wanted
            )
        )
        if item:
            context |= detail_context(db, item.id, "exceptions", "", 1)
    else:
        context["open_items"] = _open_items(db)
    return page(request, db, "recon/exceptions.html", context)


@router.post("/recon/{recon_id:int}/tag")
def tag(request: Request, db: Db, user: Accounts, form: Form, recon_id: int) -> Response:
    """Tag, pair or unpair the selected lines."""
    view, search = str(form.get("view") or "all"), str(form.get("q") or "")
    try:
        message, kind = apply_tagging(db, user, recon_id, form), "ok"
    except AppError as exc:
        db.rollback()
        fields = getattr(exc, "fields", None)
        message, kind = ". ".join(fields.values()) if fields else exc.message, "error"
    return redirect(request, db, f"/recon/{recon_id}", message, kind, view=view, q=search)


def _open_items(db: Session) -> list[tuple[Reconciliation, int]]:
    """Return the months that still have untagged lines."""
    items = db.scalars(
        select(Reconciliation)
        .where(Reconciliation.status != "completed")
        .order_by(Reconciliation.month)
    )
    counted = [(item, recon.count_lines(db, item.id).untagged) for item in items]
    return [(item, count) for item, count in counted if count]


def _rules_screen(request: Request, db: Session, status: int = 200, **context: Any) -> Response:
    nodes = category_tree(db)
    query = select(NarrationRule).where(NarrationRule.deleted_at.is_(None))
    query = query.order_by(NarrationRule.priority, NarrationRule.narration_pattern)
    values = {
        "rules": db.scalars(query).all(),
        "categories": [node for node in nodes if node.active],
        "paths": {node.id: node.path for node in nodes},
        "vendors": masters.list_masters(db, Vendor),
        "projects": masters.list_masters(db, Project),
        "edit": None,
        "form": None,
    }
    return page(request, db, "recon/rules.html", values | context, status)


@router.get("/rules")
def show_rules(request: Request, db: Db, _user: Accounts, edit: int | None = None) -> Response:
    """List the narration rules in the order they are applied."""
    rule = db.get(NarrationRule, edit) if edit else None
    form = None
    if rule:
        form = {
            "pattern": rule.narration_pattern,
            "priority": rule.priority,
            "category_id": rule.category_id,
            "vendor_id": rule.vendor_id,
            "project_id": rule.project_id,
        }
    return _rules_screen(request, db, edit=rule, form=form)


def _save_rule(
    request: Request, db: Session, user: User, form: FormData, rule_id: int | None
) -> Response:
    category_id = optional_int(form.get("category_id"))
    text, priority = str(form.get("pattern") or "")[:500], _priority(form)
    vendor_id = optional_int(form.get("vendor_id"))
    project_id = optional_int(form.get("project_id"))
    try:
        if category_id is None:
            raise FieldErrors({"category_id": "Select a category"})
        tagging = (category_id, vendor_id, project_id)
        if rule_id:
            rules.edit_rule(db, user, rule_id, text, priority, tagging)
        else:
            rules.save_rule(db, user, text, priority, tagging)
            db.commit()
    except FieldErrors as exc:
        db.rollback()
        edit = db.get(NarrationRule, rule_id) if rule_id else None
        entered = {
            "pattern": text,
            "priority": priority,
            "category_id": category_id,
            "vendor_id": vendor_id,
            "project_id": project_id,
        }
        return _rules_screen(request, db, 422, edit=edit, form=entered, errors=exc.fields)
    return redirect(request, db, "/rules", "Rule saved.")


@router.post("/rules")
def create_rule(request: Request, db: Db, user: Accounts, form: Form) -> Response:
    """Add a rule."""
    return _save_rule(request, db, user, form, None)


@router.post("/rules/{rule_id}")
def update_rule(request: Request, db: Db, user: Accounts, form: Form, rule_id: int) -> Response:
    """Edit a rule."""
    return _save_rule(request, db, user, form, rule_id)


@router.post("/rules/{rule_id}/remove")
def remove_rule(request: Request, db: Db, user: Accounts, rule_id: int) -> Response:
    """Remove a rule."""
    try:
        rules.remove_rule(db, user, rule_id)
    except AppError as exc:
        return redirect(request, db, "/rules", exc.message, "error")
    return redirect(request, db, "/rules", "Rule removed. Earlier tagging stays as it is.")
