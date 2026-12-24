"""Amounts in the Indian number format."""

from decimal import Decimal


def format_inr(value: Decimal | None) -> str:
    """Format an amount with lakh and crore separators, for example 1,12,00,000.00."""
    if value is None:
        return ""
    whole, _, fraction = f"{abs(value):.2f}".partition(".")
    head, tail = whole[:-3], whole[-3:]
    groups: list[str] = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    sign = "-" if value < 0 else ""
    return f"{sign}{','.join([*groups, tail])}.{fraction}"
