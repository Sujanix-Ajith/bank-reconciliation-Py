"""Reconciliation: automatic matching, tagging, saving and completing (FR-05, FR-06)."""

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.dates import month_label
from app.core.errors import AppError, FieldErrors, NotFoundError
from app.core.models import (
    STATUS_COMPLETED,
    STATUS_REVIEW,
    STATUS_SAVED,
    STATUS_UPLOADED,
    Bank,
    Project,
    Reconciliation,
    ReconDetail,
    User,
    Vendor,
)
from app.services import audit
from app.services.categories import category_tree
from app.services.matching import find_reversals, match_rules, normalise
from app.services.rules import active_rules, save_rule


@dataclass(frozen=True)
class TagRequest:
    """Tagging selected by the user."""

    category_id: int | None
    vendor_id: int | None = None
    project_id: int | None = None
    trans_month: date | None = None
    bill_month: date | None = None
    save_as_rule: bool = False
    pattern: str = ""
    priority: int = 10


@dataclass(frozen=True)
class Counts:
    """Number of lines by state."""

    total: int
    untagged: int
    reversals: int

    @property
    def tagged(self) -> int:
        """Return the lines with a category."""
        return self.total - self.untagged - self.reversals


UNTAGGED = (ReconDetail.category_id.is_(None), ReconDetail.is_reversal.is_(False))


def get_recon(db: Session, recon_id: int, lock: bool = False) -> Reconciliation:
    """Load a reconciliation; lock=True keeps other users from changing it meanwhile."""
    query = select(Reconciliation).where(Reconciliation.id == recon_id)
    recon = db.scalar(query.with_for_update() if lock else query)
    if recon is None:
        raise NotFoundError("The reconciliation was not found.")
    return recon


def count_lines(db: Session, recon_id: int) -> Counts:
    """Count the lines of a reconciliation by state."""
    base = select(func.count()).select_from(ReconDetail).where(ReconDetail.recon_id == recon_id)
    return Counts(
        db.scalar(base) or 0,
        db.scalar(base.where(*UNTAGGED)) or 0,
        db.scalar(base.where(ReconDetail.is_reversal.is_(True))) or 0,
    )


def run_matching(db: Session, user: User, recon_id: int) -> Counts:
    """Pair reversals and apply the narration rules to every line that is still untagged."""
    recon = get_recon(db, recon_id, lock=True)
    if recon.is_completed:
        raise AppError("This month is already complete.")
    lines = db.scalars(
        select(ReconDetail)
        .where(ReconDetail.recon_id == recon_id, *UNTAGGED)
        .order_by(ReconDetail.line_no)
    ).all()
    by_id = {line.id: line for line in lines}
    for debit_id, credit_id in find_reversals(lines):
        _pair(by_id[debit_id], by_id[credit_id])
    rules = active_rules(db)
    rule_by_id = {rule.id: rule for rule in rules}
    results = {}
    for line in lines:
        if line.is_reversal:
            continue
        text = normalise(line.narration)
        if text not in results:
            results[text] = match_rules(line.narration, rules)
        match = results[text]
        if match.rule_id is None:
            line.exception_reason = match.reason
            continue
        rule = rule_by_id[match.rule_id]
        line.category_id = rule.category_id
        line.vendor_id = rule.vendor_id
        line.project_id = rule.project_id
        line.rule_id = rule.id
        line.tag_source = "rule"
        line.exception_reason = ""
    if recon.status == STATUS_UPLOADED:
        recon.status = STATUS_REVIEW
    db.flush()
    counts = count_lines(db, recon_id)
    audit.record(
        db,
        user.id,
        "match",
        "reconciliation",
        recon_id,
        f"Automatic matching: {counts.untagged} of {counts.total} lines left untagged",
    )
    db.commit()
    return counts


def _pair(first: ReconDetail, second: ReconDetail) -> None:
    for line, partner in ((first, second), (second, first)):
        line.is_reversal = True
        line.reversal_of = partner.id
        line.tag_source = "reversal"
        line.category_id = line.vendor_id = line.project_id = line.rule_id = None
        line.exception_reason = ""


def _selected(db: Session, recon_id: int, line_ids: list[int]) -> list[ReconDetail]:
    if not line_ids:
        raise AppError("Select at least one line.")
    lines = list(
        db.scalars(
            select(ReconDetail)
            .where(ReconDetail.recon_id == recon_id, ReconDetail.id.in_(set(line_ids)))
            .order_by(ReconDetail.line_no)
        )
    )
    if len(lines) != len(set(line_ids)):
        raise AppError("Some of the selected lines do not belong to this reconciliation.")
    return lines


def _check_tagging(db: Session, request: TagRequest, lines: list[ReconDetail]) -> int:
    """Check the selection. A value the lines already carry stays valid when inactive."""
    errors = {}
    active = {node.id for node in category_tree(db) if node.active}
    active |= {line.category_id for line in lines if line.category_id}
    if request.category_id is None:
        errors["category_id"] = "Select a category"
    elif request.category_id not in active:
        errors["category_id"] = "This category is not active"
    if request.vendor_id is not None:
        vendor = db.get(Vendor, request.vendor_id)
        kept = any(line.vendor_id == request.vendor_id for line in lines)
        if vendor is None or (vendor.deleted_at and not kept):
            errors["vendor_id"] = "This vendor is not active"
    if request.project_id is not None:
        project = db.get(Project, request.project_id)
        kept = any(line.project_id == request.project_id for line in lines)
        if project is None or (project.deleted_at and not kept):
            errors["project_id"] = "This project is not active"
    if errors or request.category_id is None:
        raise FieldErrors(errors)
    return request.category_id


def tag_lines(
    db: Session, user: User, recon_id: int, line_ids: list[int], request: TagRequest
) -> str:
    """Tag the selected lines by line ID and optionally save narration rules."""
    recon = get_recon(db, recon_id, lock=True)
    lines = _selected(db, recon_id, line_ids)
    if any(line.is_reversal for line in lines):
        raise AppError("Undo the reversal before tagging these lines.")
    category_id = _check_tagging(db, request, lines)
    changes = []
    for line in lines:
        before = [line.category_id, line.vendor_id, line.project_id]
        line.category_id = category_id
        line.vendor_id = request.vendor_id
        line.project_id = request.project_id
        line.trans_month = request.trans_month or line.trans_month
        line.bill_month = request.bill_month or line.bill_month
        line.rule_id = None
        line.tag_source = "manual"
        line.exception_reason = ""
        changes.append({"line_id": line.id, "before": before})
    message = f"{len(lines)} {'line' if len(lines) == 1 else 'lines'} tagged."
    if request.save_as_rule:
        message += _save_rules(db, user, lines, request, category_id)
    if recon.status == STATUS_UPLOADED:
        recon.status = STATUS_REVIEW
    after = [category_id, request.vendor_id, request.project_id]
    audit.record(
        db,
        user.id,
        "retag" if recon.is_completed else "tag",
        "reconciliation",
        recon_id,
        f"Tagged {len(lines)} lines",
        {"after": after, "lines": changes[:500]},
    )
    db.commit()
    return message


def _save_rules(
    db: Session, user: User, lines: list[ReconDetail], request: TagRequest, category_id: int
) -> str:
    narrations = {normalise(line.narration) for line in lines}
    texts = [request.pattern] if request.pattern.strip() else sorted(narrations)
    tagging = (category_id, request.vendor_id, request.project_id)
    actions = [save_rule(db, user, text, request.priority, tagging) for text in texts]
    created, updated = actions.count("create"), actions.count("update")
    parts = [f"{created} saved"] if created else []
    parts += [f"{updated} updated"] if updated else []
    return f" Narration rules: {', '.join(parts)}."


def pair_lines(db: Session, user: User, recon_id: int, line_ids: list[int]) -> None:
    """Mark two selected lines as a reversal pair."""
    recon = get_recon(db, recon_id, lock=True)
    lines = _selected(db, recon_id, line_ids)
    if len(lines) != 2:
        raise AppError("Select exactly two lines: the debit and its reversal.")
    first, second = lines
    if first.is_reversal or second.is_reversal:
        raise AppError("One of these lines is already part of a reversal.")
    if (first.debit, first.credit) != (second.credit, second.debit):
        raise AppError("A reversal needs a debit and a credit of the same amount.")
    _pair(first, second)
    if recon.status == STATUS_UPLOADED:
        recon.status = STATUS_REVIEW
    audit.record(db, user.id, "reversal", "reconciliation", recon_id, "Paired 2 lines as reversal")
    db.commit()


def unpair_lines(db: Session, user: User, recon_id: int, line_ids: list[int]) -> None:
    """Undo reversal pairs; both lines go back to the exceptions."""
    recon = get_recon(db, recon_id, lock=True)
    if recon.is_completed:
        raise AppError("This month is complete, so a reversal cannot be undone.")
    lines = [line for line in _selected(db, recon_id, line_ids) if line.is_reversal]
    if not lines:
        raise AppError("Select a reversal line.")
    partners = [line.reversal_of for line in lines if line.reversal_of]
    for line in {*lines, *_selected(db, recon_id, partners)}:
        line.is_reversal = False
        line.reversal_of = None
        line.tag_source = ""
        line.exception_reason = "Reversal undone"
    audit.record(db, user.id, "reversal", "reconciliation", recon_id, "Undid a reversal pair")
    db.commit()


def save_recon(db: Session, user: User, recon_id: int, commit: bool = True) -> Reconciliation:
    """Give the reconciliation its ID and update the closing balance of the bank."""
    recon = get_recon(db, recon_id, lock=True)
    if recon.status == STATUS_UPLOADED:
        raise AppError("Run the matching first.")
    if recon.recon_no is None:
        recon.recon_no = f"RC-{recon.month:%Y%m}-{recon.id:05d}"
    if recon.status == STATUS_REVIEW:
        recon.status = STATUS_SAVED
    _update_bank_balance(db, recon)
    audit.record(
        db,
        user.id,
        "save",
        "reconciliation",
        recon_id,
        f"Saved {recon.recon_no}; closing balance of {recon.bank.bank_name} updated",
    )
    if commit:
        db.commit()
    return recon


def _update_bank_balance(db: Session, recon: Reconciliation) -> None:
    """Set the closing balance unless a later month is already saved."""
    later = db.scalar(
        select(Reconciliation.id).where(
            Reconciliation.bank_id == recon.bank_id,
            Reconciliation.month > recon.month,
            Reconciliation.status.in_([STATUS_SAVED, STATUS_COMPLETED]),
        )
    )
    if later is None:
        bank = db.get(Bank, recon.bank_id)
        if bank is not None:
            bank.closing_balance = recon.closing_balance


def complete_recon(db: Session, user: User, recon_id: int) -> Reconciliation:
    """Mark the month complete; blocked while a line is untagged."""
    recon = get_recon(db, recon_id, lock=True)
    if recon.is_completed:
        raise AppError("This month is already complete.")
    untagged = count_lines(db, recon_id).untagged
    if untagged:
        noun = "line is" if untagged == 1 else "lines are"
        raise AppError(f"{untagged} {noun} still untagged. Tag them before you complete the month.")
    if recon.status == STATUS_UPLOADED:
        recon.status = STATUS_REVIEW
    save_recon(db, user, recon_id, commit=False)
    recon.status = STATUS_COMPLETED
    recon.completed_at = datetime.now()
    audit.record(
        db,
        user.id,
        "complete",
        "reconciliation",
        recon_id,
        f"Completed {recon.bank.bank_name}, {month_label(recon.month)}",
    )
    db.commit()
    return recon


def list_lines(
    db: Session, recon_id: int, view: str, search: str, page: int, size: int
) -> tuple[list[ReconDetail], int]:
    """Return one page of lines and the number of lines in the view."""
    query = select(ReconDetail).where(ReconDetail.recon_id == recon_id)
    if view == "exceptions":
        query = query.where(*UNTAGGED)
    elif view == "reversals":
        query = query.where(ReconDetail.is_reversal.is_(True))
    elif view == "tagged":
        query = query.where(ReconDetail.category_id.is_not(None))
    if search:
        query = query.where(
            or_(
                ReconDetail.narration.icontains(search, autoescape=True),
                ReconDetail.reference.icontains(search, autoescape=True),
            )
        )
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.scalars(
        query.order_by(ReconDetail.line_no).offset((page - 1) * size).limit(size)
    ).all()
    return list(rows), total
