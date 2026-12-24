"""Automatic matching: reversals first, then narration rules by priority (FR-05, FR-06.3)."""

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol

CHANNELS = {"UPI", "NEFT", "IMPS", "RTGS"}
FILLER = {"TO", "FROM", "BY", "FOR", "THE", "AND", "OF", "TRANSFER", "PAYMENT", "INV", "REF", "NO"}
DATE_TEXT = re.compile(r"\b\d{1,2}[/\-.](?:\d{1,2}|[A-Z]{3})[/\-.]\d{2,4}\b")
AMOUNT_TEXT = re.compile(r"(?:\b(?:RS|INR)\.?\s*)?\b\d[\d,]*\.\d{1,2}\b(?!@)")
SEPARATORS = re.compile(r"[/\s:,*|;()\[\]]+")
HANDLE = re.compile(r"[A-Z0-9._\-]+@[A-Z0-9.]+")


class LineLike(Protocol):
    """Values the matching needs from a statement line."""

    id: int
    date: date
    narration: str
    reference: str
    debit: Decimal
    credit: Decimal


class RuleLike(Protocol):
    """Values the matching needs from a narration rule."""

    id: int
    narration_pattern: str
    priority: int


@dataclass(frozen=True)
class RuleMatch:
    """Result of matching one narration with the rules."""

    rule_id: int | None
    reason: str = ""


def normalise(narration: str) -> str:
    """Remove dates, amounts and reference numbers; keep the channel, payee and UPI handle."""
    text = AMOUNT_TEXT.sub(" ", DATE_TEXT.sub(" ", narration.upper()))
    tokens: list[str] = []
    for part in SEPARATORS.split(text):
        pieces = [part] if HANDLE.fullmatch(part) else part.split("-")
        for piece in pieces:
            token = piece if "@" in piece else piece.strip(".-_#&'\"")
            if token and ("@" in token or not _is_reference(token)):
                tokens.append(token)
    return " ".join(tokens)


def _is_reference(token: str) -> bool:
    digits = sum(char.isdigit() for char in token)
    return digits == len(token) or digits >= 5


def is_specific(pattern: str) -> bool:
    """Check that a pattern names something besides the channel, so it cannot match everything."""
    return any(
        len(token) >= 3 and token not in CHANNELS and token not in FILLER
        for token in pattern.split()
    )


def pattern_matches(pattern: str, narration: str) -> bool:
    """Check that all words of the pattern occur in the narration in the same order."""
    words = iter(narration.split())
    wanted = pattern.split()
    return bool(wanted) and all(token in words for token in wanted)


def match_rules(narration: str, rules: Sequence[RuleLike]) -> RuleMatch:
    """Return the highest priority rule; two rules of that priority send the line to exceptions."""
    text = normalise(narration)
    matches = [r for r in rules if pattern_matches(normalise(r.narration_pattern), text)]
    if not matches:
        return RuleMatch(None, "No matching rule")
    top = min(rule.priority for rule in matches)
    first = [rule for rule in matches if rule.priority == top]
    if len(first) > 1:
        return RuleMatch(None, f"{len(first)} rules of priority {top} match")
    return RuleMatch(first[0].id)


def line_reference(line: LineLike) -> str:
    """Return the reference column, or the longest reference number in the narration."""
    column = re.sub(r"[^A-Z0-9]", "", (line.reference or "").upper())
    if column.strip("0"):
        return column
    tokens = re.findall(r"[A-Z0-9]+", DATE_TEXT.sub(" ", line.narration.upper()))
    references = [t for t in tokens if sum(c.isdigit() for c in t) >= 6]
    return max(references, key=len, default="")


def find_reversals(lines: Sequence[LineLike]) -> list[tuple[int, int]]:
    """Pair a debit and a credit of the same amount and reference on the same or next day."""
    debits: dict[tuple[str, Decimal], list[LineLike]] = defaultdict(list)
    credits: dict[tuple[str, Decimal], list[LineLike]] = defaultdict(list)
    for line in lines:
        reference = line_reference(line)
        if not reference:
            continue
        side = debits if line.debit else credits
        side[(reference, line.debit or line.credit)].append(line)
    pairs = []
    for key, items in debits.items():
        waiting = list(credits.get(key, []))
        for debit in items:
            near = [c for c in waiting if abs((c.date - debit.date).days) <= 1]
            if near:
                partner = min(near, key=lambda c: (abs((c.date - debit.date).days), c.id))
                waiting.remove(partner)
                pairs.append((debit.id, partner.id))
    return pairs
