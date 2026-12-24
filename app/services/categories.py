"""Category tree helpers shared by the screens and reports."""

from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import Category


@dataclass(frozen=True)
class CategoryNode:
    """Category with its full path."""

    id: int
    name: str
    path: str
    level: int
    type: str
    parent_id: int | None
    active: bool


def category_tree(db: Session) -> list[CategoryNode]:
    """Return all categories in tree order. A child of an inactive parent is inactive."""
    children: dict[int | None, list[Category]] = defaultdict(list)
    for item in db.scalars(select(Category).order_by(Category.name)):
        children[item.parent_id].append(item)
    result: list[CategoryNode] = []

    def visit(parent: CategoryNode | None) -> None:
        for item in children[parent.id if parent else None]:
            path = f"{parent.path} › {item.name}" if parent else item.name
            active = item.deleted_at is None and (parent is None or parent.active)
            node = CategoryNode(
                item.id, item.name, path, item.level, item.type, item.parent_id, active
            )
            result.append(node)
            visit(node)

    visit(None)
    return result


def descendants(nodes: list[CategoryNode], category_id: int) -> set[int]:
    """Return the category and everything below it."""
    found = {category_id}
    for node in nodes:
        if node.parent_id in found:
            found.add(node.id)
    return found
