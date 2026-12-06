"""Cash dividends declared in an 8-K's exhibit 99, read as rows of
`edgar_dividends` by one rule, `edgar_8k_dividend`, version 1 (`RULE`).

An issuer announces a dividend in a press release filed as exhibit 99 to an
8-K under item 8.01 or 7.01; `exhibits_of` finds the exhibit among the
filing's documents (`index.json`) by its name. Its text, tags stripped, is
read paragraph by paragraph (`declared_in`).

**The rule.** A dividend is recorded only where one paragraph states, in
words, a dividend's amount per share in dollars -- one amount, no other --
and all four of its dates: the day it was declared, the ex-dividend date,
the record date and the payment date. Each date is the role of the word
nearest before it ("declared", "ex-dividend", "record", "payable"), or,
where none is, the first after it, as in "On October 21, 2026, the Board
declared ...". A paragraph stating fewer dates, two different dates for one
role, or two amounts records nothing. **No date is inferred**: an exhibit
that states no ex-dividend date records nothing, however its record date
falls.
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

#: The rule's definition and version, named on every row it finds.
RULE = ("edgar_8k_dividend", 1)
#: The 8-K items a dividend is announced under.
ITEMS = ("8.01", "7.01")

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}  # fmt: skip
_DATE = re.compile(
    r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
    r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+(\d{1,2}),?\s+(\d{4})\b",
    re.IGNORECASE,
)
_AMOUNT = re.compile(
    r"\$\s?(\d{1,6}(?:\.\d{1,6})?)\s+(?:per|a)\s+(?:[A-Za-z]+\s+){0,3}?share\b", re.IGNORECASE
)
_ROLES = re.compile(
    r"\b(?P<ex>ex[-\s]?dividend|ex[-\s]date)\b|\b(?P<declared>declare[sd]?)\b|"
    r"\b(?P<record>record)\b|\b(?P<payable>payable|paid|payment)\b",
    re.IGNORECASE,
)
_DIVIDEND = re.compile(r"\bdividends?\b", re.IGNORECASE)
_BLOCK = re.compile(r"<\s*/?\s*(?:p|div|br|tr|li|h[1-6]|table|section)\b[^>]*>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]*>")
_EXHIBIT = re.compile(r"ex[-_]?99", re.IGNORECASE)


@dataclass(frozen=True)
class Declared:
    """A cash dividend as one paragraph states it."""

    amount: Decimal
    declared: date
    ex_date: date
    record: date
    payable: date


def exhibits_of(index: Mapping[str, Any]) -> list[str]:
    """The names of a filing's exhibits 99, as its documents list them."""
    directory = index.get("directory")
    items = directory.get("item") if isinstance(directory, Mapping) else None
    names = []
    for item in items if isinstance(items, list) else ():
        name = str(item.get("name", "")) if isinstance(item, Mapping) else ""
        if _EXHIBIT.search(name) and name.lower().endswith((".htm", ".html", ".txt")):
            names.append(name)
    return names


def paragraphs(text: str) -> list[str]:
    """A document's paragraphs, tags stripped, each on one line."""
    plain = html.unescape(_TAG.sub(" ", _BLOCK.sub("\n\n", text)))
    held = (" ".join(p.split()) for p in re.split(r"\n\s*\n", plain))
    return [p for p in held if p]


def mentions(text: str) -> bool:
    """Whether a document mentions a dividend at all."""
    return bool(_DIVIDEND.search(text))


def _day(found: re.Match[str]) -> date | None:
    month = _MONTHS[found.group(1)[:3].lower()]
    try:
        return date(int(found.group(3)), month, int(found.group(2)))
    except ValueError:
        return None


def _role(span: str, last: bool) -> str:
    named = [m.lastgroup for m in _ROLES.finditer(span) if m.lastgroup]
    if not named:
        return ""
    return named[-1] if last else named[0]


def _paragraph(text: str) -> Declared | None:
    if not _DIVIDEND.search(text):
        return None
    amounts = {m.group(1) for m in _AMOUNT.finditer(text)}
    if len(amounts) != 1:
        return None
    dates = list(_DATE.finditer(text))
    roles: dict[str, date] = {}
    for i, found in enumerate(dates):
        day = _day(found)
        if day is None:
            return None
        before = text[dates[i - 1].end() if i else 0 : found.start()]
        after = text[found.end() : dates[i + 1].start() if i + 1 < len(dates) else len(text)]
        role = _role(before, last=True) or _role(after, last=False)
        if not role:
            continue
        if roles.get(role, day) != day:
            return None
        roles[role] = day
    if set(roles) != {"declared", "ex", "record", "payable"}:
        return None
    try:
        amount = Decimal(amounts.pop())
    except InvalidOperation:
        return None
    return Declared(amount, roles["declared"], roles["ex"], roles["record"], roles["payable"])


def declared_in(text: str) -> Declared | None:
    """The cash dividend a document declares, by the rule: the first
    paragraph stating one amount per share and all four dates; None where
    none does."""
    for each in paragraphs(text):
        said = _paragraph(each)
        if said is not None:
            return said
    return None
