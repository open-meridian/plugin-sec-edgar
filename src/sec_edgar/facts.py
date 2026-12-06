"""SEC's XBRL company facts, read as rows of `edgar_facts`.

`https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json` answers every
value a company has reported in XBRL, as `facts.<taxonomy>.<concept>.units.
<unit>[]`, each occurrence `{start?, end, val, accn, fy, fp, form, filed,
frame?}`: the value, the period, and the filing that reported it.

**A row per occurrence**, keyed `<cik>:<taxonomy>:<concept>:<unit>:<start>:
<end>` (`row_key`): the same concept, unit and period reported again by a
later filing is the next version of the same key, naming that filing,
whether the value changed (a restatement) or not (a repeat). Occurrences are
sent in `filed` order, so each key's versions arrive in the order SEC
received them.

**Units** (`unit_of`): an ISO 4217 code (`USD`) is an amount in it; a
currency per share (`USD/shares`) an amount per share in that currency, as
an amount of currency is never a UnitValue; `shares` a count of shares;
`pure` a ratio. Any other unit is not recorded, and counted.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from meridian.plugin.v1 import operations_pb2 as ops

#: The longest row key the lake keeps.
MOST_KEY = 128
_ISO = re.compile(r"[A-Z]{3}")


def unit_of(unit: str) -> tuple[str, Any] | None:
    """How a unit is recorded: ("amount", its currency) or ("value", its
    unit); None for a unit not read."""
    if _ISO.fullmatch(unit):
        return "amount", unit
    currency, _, per = unit.partition("/")
    if per == "shares" and _ISO.fullmatch(currency):
        return "amount", currency
    if unit == "shares":
        return "value", ops.VALUE_UNIT_SHARES
    if unit == "pure":
        return "value", ops.VALUE_UNIT_RATIO
    return None


def row_key(cik: str, concept: str, unit: str, start: str, end: str) -> str:
    """The row key of a concept's value for a unit and period. A concept too
    long for the key is shortened, and a digest of it added, so the unit and
    the period stay whole in it and two concepts never share a key."""
    key = f"{cik}:{concept}:{unit}:{start}:{end}"
    if len(key) <= MOST_KEY:
        return key
    digest = hashlib.sha256(concept.encode()).hexdigest()[:12]
    tail = f":{unit}:{start}:{end}"
    room = MOST_KEY - len(cik) - 1 - len(tail) - len(digest) - 1
    return f"{cik}:{concept[: max(room, 0)]}~{digest}{tail}"


@dataclass(frozen=True)
class Stated:
    """One occurrence of a fact as SEC states it, in a unit read."""

    concept: str
    unit: str
    start: str
    end: str
    value: Decimal
    accession: str
    form: str
    filed: date


def _day(text: object) -> date | None:
    try:
        return date.fromisoformat(str(text)[:10])
    except ValueError:
        return None


def stated_facts(answer: Mapping[str, Any]) -> tuple[list[Stated], int]:
    """Every occurrence of a company's facts in a unit read, in `filed` order,
    and how many were in a unit not read. An occurrence missing its end, its
    value, its filing or its date is left out."""
    held: list[Stated] = []
    unread = 0
    taxonomies = answer.get("facts")
    for taxonomy, concepts in (taxonomies or {}).items() if isinstance(taxonomies, Mapping) else ():
        for name, concept in (concepts or {}).items():
            units = concept.get("units") if isinstance(concept, Mapping) else None
            for unit, occurrences in (units or {}).items():
                if not isinstance(occurrences, list):
                    continue
                if unit_of(unit) is None:
                    unread += len(occurrences)
                    continue
                for each in occurrences:
                    read = _occurrence(f"{taxonomy}:{name}", unit, each)
                    if read is not None:
                        held.append(read)
    held.sort(key=lambda s: (s.filed, s.accession, s.concept, s.unit, s.start, s.end))
    return held, unread


def _occurrence(concept: str, unit: str, each: object) -> Stated | None:
    if not isinstance(each, Mapping):
        return None
    filed, end = _day(each.get("filed")), _day(each.get("end"))
    if filed is None or end is None or not each.get("accn") or each.get("val") is None:
        return None
    try:
        value = Decimal(str(each["val"]))
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    start = _day(each.get("start"))
    return Stated(
        concept=concept,
        unit=unit,
        start=start.isoformat() if start else "",
        end=end.isoformat(),
        value=value,
        accession=str(each["accn"]),
        form=str(each.get("form", "")),
        filed=filed,
    )
