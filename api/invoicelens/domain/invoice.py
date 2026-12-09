"""Typed view over the flat field map. Anything that cannot be parsed is reported, never guessed."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from invoicelens.domain.fields import Fields, line_indexes, line_path
from invoicelens.domain.parsing import parse_amount, parse_date


@dataclass(frozen=True)
class Line:
    index: int
    description: str | None
    quantity: Decimal | None
    unit_price: Decimal | None
    vat_rate: Decimal | None
    total: Decimal | None


@dataclass(frozen=True)
class Invoice:
    invoice_number: str | None
    issue_date: date | None
    currency: str | None
    seller_name: str | None
    seller_tax_id: str | None
    buyer_name: str | None
    buyer_tax_id: str | None
    net_total: Decimal | None
    vat_total: Decimal | None
    gross_total: Decimal | None
    lines: list[Line] = field(default_factory=list)
    # paths whose raw text could not be parsed into the expected type
    unparsable: list[str] = field(default_factory=list)


def _text(fields: Fields, path: str) -> str | None:
    fv = fields.get(path)
    return fv.value.strip() or None if fv else None


def build_invoice(fields: Fields) -> Invoice:
    unparsable: list[str] = []

    def amount(path: str) -> Decimal | None:
        raw = _text(fields, path)
        if raw is None:
            return None
        parsed = parse_amount(raw)
        if parsed is None:
            unparsable.append(path)
        return parsed

    def day(path: str) -> date | None:
        raw = _text(fields, path)
        if raw is None:
            return None
        parsed = parse_date(raw)
        if parsed is None:
            unparsable.append(path)
        return parsed

    currency = _text(fields, "currency")
    lines = [
        Line(
            index=i,
            description=_text(fields, line_path(i, "description")),
            quantity=amount(line_path(i, "quantity")),
            unit_price=amount(line_path(i, "unit_price")),
            vat_rate=amount(line_path(i, "vat_rate")),
            total=amount(line_path(i, "total")),
        )
        for i in line_indexes(fields)
    ]
    return Invoice(
        invoice_number=_text(fields, "invoice_number"),
        issue_date=day("issue_date"),
        currency=currency.upper() if currency else None,
        seller_name=_text(fields, "seller.name"),
        seller_tax_id=_text(fields, "seller.tax_id"),
        buyer_name=_text(fields, "buyer.name"),
        buyer_tax_id=_text(fields, "buyer.tax_id"),
        net_total=amount("net_total"),
        vat_total=amount("vat_total"),
        gross_total=amount("gross_total"),
        lines=lines,
        unparsable=unparsable,
    )
