"""The extraction result is a flat map of field paths to values with provenance.

A flat map (instead of nested objects) lets every source (UBL parser, text rules, vision model, a human) and every
consumer (validation, the review UI, corrections) address a field the same way: ``seller.tax_id``, ``lines.0.total``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

Source = Literal["ubl", "text", "vision", "human"]

HEADER_FIELDS = (
    "invoice_number",
    "issue_date",
    "currency",
    "seller.name",
    "seller.tax_id",
    "buyer.name",
    "buyer.tax_id",
    "net_total",
    "vat_total",
    "gross_total",
)
LINE_FIELDS = ("description", "quantity", "unit_price", "vat_rate", "total")
REQUIRED_FIELDS = (
    "invoice_number",
    "issue_date",
    "currency",
    "seller.name",
    "seller.tax_id",
    "net_total",
    "vat_total",
    "gross_total",
)
_LINE_PATH = re.compile(r"^lines\.(\d+)\.(description|quantity|unit_price|vat_rate|total)$")


@dataclass(frozen=True)
class BBox:
    """Normalised (0..1) rectangle on the source image: x, y, width, height."""

    x: float
    y: float
    w: float
    h: float

    def as_list(self) -> list[float]:
        return [self.x, self.y, self.w, self.h]


@dataclass(frozen=True)
class FieldValue:
    value: str
    confidence: float
    source: Source
    evidence_text: str | None = None
    bbox: BBox | None = None

    def __post_init__(self) -> None:
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError(f"confidence out of range: {self.confidence}")


Fields = dict[str, FieldValue]


def line_path(index: int, name: str) -> str:
    return f"lines.{index}.{name}"


def is_known_path(path: str) -> bool:
    return path in HEADER_FIELDS or _LINE_PATH.match(path) is not None


def line_indexes(fields: Fields) -> list[int]:
    found = {int(m.group(1)) for p in fields if (m := _LINE_PATH.match(p))}
    return sorted(found)
