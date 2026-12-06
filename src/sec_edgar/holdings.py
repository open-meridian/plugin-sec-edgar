"""A 13F's information table, read as rows of `edgar_13f`.

A manager's `13F-HR` (or `13F-HR/A`) lists its holdings in an XML
information table, one of the filing's documents: `index.json` names them,
and the table is the `.xml` that is not `primary_doc.xml` (`table_of`). Each
`infoTable` states the issuer's name, the class, the CUSIP, optionally a
FIGI, the value, the amount and whether it is shares (`SH`) or principal
(`PRN`), and `putCall` for an option position (`table_rows`).

**One holding per security per report** (`held_of`): a table lists a
security on several rows (by other manager, by discretion), so rows naming
the same CUSIP and type are summed. A row with `putCall` has no field on a
holding: not recorded, and counted. `value` is in dollars for filings from
3 January 2023, in thousands before.

**Complete** (`complete_of`): an original lists every holding; an amendment
does where its `primary_doc.xml` says `RESTATEMENT`, not `NEW HOLDINGS`.

The XML is read with the standard library's parser, which expands no
external entity.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

#: The first filing day whose values are in dollars, not thousands.
DOLLARS_FROM = date(2023, 1, 3)
PRIMARY = "primary_doc.xml"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(element: ET.Element, name: str) -> ET.Element | None:
    for child in element.iter():
        if child is not element and _local(child.tag) == name:
            return child
    return None


def _text(element: ET.Element, name: str) -> str:
    found = _child(element, name)
    return (found.text or "").strip() if found is not None else ""


def _number(text: str) -> Decimal | None:
    try:
        value = Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def table_of(index: Mapping[str, Any]) -> str:
    """The information table's name among a filing's documents; empty where
    the filing lists none."""
    directory = index.get("directory")
    items = directory.get("item") if isinstance(directory, Mapping) else None
    for item in items if isinstance(items, list) else ():
        name = str(item.get("name", "")) if isinstance(item, Mapping) else ""
        if name.lower().endswith(".xml") and name.lower() != PRIMARY:
            return name
    return ""


@dataclass(frozen=True)
class Row:
    """One row of an information table, or the rows of one security summed."""

    position: int
    issuer: str
    title: str
    cusip: str
    figi: str
    value: Decimal
    amount: Decimal
    kind: str
    put_call: str = ""


def table_rows(body: bytes) -> list[Row]:
    """The rows of an information table, in its order, numbered from 1; a
    row whose numbers do not read left out. ValueError where it is not XML."""
    try:
        root = ET.fromstring(body)
    except ET.ParseError as unread:
        raise ValueError(f"not an information table: {unread}") from unread
    rows: list[Row] = []
    tables = [e for e in root.iter() if _local(e.tag) == "infoTable"]
    for position, each in enumerate(tables, start=1):
        value, amount = _number(_text(each, "value")), _number(_text(each, "sshPrnamt"))
        if value is None or amount is None:
            continue
        rows.append(
            Row(
                position=position,
                issuer=_text(each, "nameOfIssuer"),
                title=_text(each, "titleOfClass"),
                cusip=_text(each, "cusip").upper(),
                figi=_text(each, "figi").upper(),
                value=value,
                amount=amount,
                kind=_text(each, "sshPrnamtType").upper() or "SH",
                put_call=_text(each, "putCall"),
            )
        )
    return rows


def held_of(rows: list[Row], filed: date) -> tuple[list[Row], int]:
    """One row per security and type, summed, valued in dollars, in the order
    each first appears; and how many put or call rows were left out."""
    scale = 1 if filed >= DOLLARS_FROM else 1000
    held: dict[tuple[str, str], Row] = {}
    options = 0
    for row in rows:
        if row.put_call:
            options += 1
            continue
        key = (row.cusip or f"row{row.position}", row.kind)
        was = held.get(key)
        if was is None:
            held[key] = replace(row, value=row.value * scale)
        else:
            held[key] = replace(
                was,
                value=was.value + row.value * scale,
                amount=was.amount + row.amount,
                figi=was.figi or row.figi,
            )
    return list(held.values()), options


def complete_of(form: str, primary: bytes | None) -> bool:
    """Whether a 13F lists every holding: an original does; an amendment
    where its primary document says it restates the report."""
    if not form.strip().upper().endswith("/A"):
        return True
    if not primary:
        return False
    try:
        root = ET.fromstring(primary)
    except ET.ParseError:
        return False
    return _text(root, "amendmentType").upper() == "RESTATEMENT"
