"""Month and financial year helpers. The financial year runs from April to March."""

from datetime import date

MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]


def fiscal_year(day: date) -> str:
    """Return the financial year of a date, for example 2026-27."""
    start = day.year if day.month >= 4 else day.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def fiscal_bounds(label: str) -> tuple[date, date]:
    """Return the first and last day of a financial year."""
    start = int(label[:4])
    return date(start, 4, 1), date(start + 1, 3, 31)


def is_fiscal_year(label: str) -> bool:
    """Check the format of a financial year label."""
    if len(label) != 7 or not label[:4].isdigit() or int(label[:4]) < 1990:
        return False
    return fiscal_year(date(int(label[:4]), 4, 1)) == label


def add_months(month: date, count: int) -> date:
    """Move the first day of a month forward or back."""
    index = month.year * 12 + month.month - 1 + count
    return date(index // 12, index % 12 + 1, 1)


def month_label(month: date) -> str:
    """Return a label such as Sep 2026."""
    return f"{MONTHS[month.month - 1][:3]} {month.year}"


def parse_month(value: str) -> date | None:
    """Read YYYY-MM as the first day of that month."""
    try:
        return date.fromisoformat(value + "-01")
    except ValueError:
        return None
