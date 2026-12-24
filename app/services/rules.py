"""Narration rules (FR-05.3, FR-06.2)."""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.errors import AppError, FieldErrors, NotFoundError
from app.core.models import NarrationRule, User
from app.services import audit
from app.services.categories import category_tree
from app.services.matching import is_specific, normalise

Tagging = tuple[int, int | None, int | None]


def active_rules(db: Session) -> list[NarrationRule]:
    """Return the rules whose category, vendor and project are all active, by priority."""
    rules = db.scalars(
        select(NarrationRule)
        .where(NarrationRule.deleted_at.is_(None))
        .options(joinedload(NarrationRule.vendor), joinedload(NarrationRule.project))
        .order_by(NarrationRule.priority, NarrationRule.id)
    ).all()
    categories = {node.id for node in category_tree(db) if node.active}
    return [
        rule
        for rule in rules
        if rule.category_id in categories
        and not (rule.vendor and rule.vendor.deleted_at)
        and not (rule.project and rule.project.deleted_at)
    ]


def save_rule(db: Session, user: User, text: str, priority: int, tagging: Tagging) -> str:
    """Create a rule, or update the one with the same pattern. The caller commits."""
    pattern = normalise(text)
    if not is_specific(pattern):
        raise FieldErrors(
            {"pattern": "Name the payee as well; this text would match too many lines"}
        )
    if not 1 <= priority <= 999:
        raise FieldErrors({"priority": "Enter a priority from 1 to 999"})
    category_id, vendor_id, project_id = tagging
    existing = db.scalar(
        select(NarrationRule).where(
            NarrationRule.narration_pattern == pattern, NarrationRule.deleted_at.is_(None)
        )
    )
    rule = existing or NarrationRule(narration_pattern=pattern)
    rule.priority = priority
    rule.category_id, rule.vendor_id, rule.project_id = category_id, vendor_id, project_id
    db.add(rule)
    db.flush()
    action = "update" if existing else "create"
    audit.record(
        db,
        user.id,
        action,
        "rule",
        rule.id,
        f"Narration rule {action}d with priority {priority}",
        {"category_id": category_id, "vendor_id": vendor_id, "project_id": project_id},
    )
    return action


def edit_rule(
    db: Session, user: User, rule_id: int, text: str, priority: int, tagging: Tagging
) -> None:
    """Change a rule from the rules screen."""
    rule = db.get(NarrationRule, rule_id)
    if rule is None or rule.deleted_at:
        raise NotFoundError("The rule was not found.")
    pattern = normalise(text)
    clash = db.scalar(
        select(NarrationRule.id).where(
            NarrationRule.narration_pattern == pattern,
            NarrationRule.deleted_at.is_(None),
            NarrationRule.id != rule_id,
        )
    )
    if clash:
        raise FieldErrors({"pattern": "Another rule already uses this text"})
    rule.narration_pattern = pattern
    save_rule(db, user, text, priority, tagging)
    db.commit()


def remove_rule(db: Session, user: User, rule_id: int) -> None:
    """Deactivate a rule; earlier tagging stays as it is."""
    rule = db.get(NarrationRule, rule_id)
    if rule is None or rule.deleted_at:
        raise AppError("The rule was not found.")
    rule.deleted_at = datetime.now()
    audit.record(db, user.id, "deactivate", "rule", rule.id, "Narration rule removed")
    db.commit()
