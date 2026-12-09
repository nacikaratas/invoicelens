"""Deterministic checks that no model can talk its way around: checksums and arithmetic.

The extractor proposes, these rules dispose. A failed rule names the fields it implicates, which is what the
review screen highlights and what caps their effective confidence.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from invoicelens.domain.fields import REQUIRED_FIELDS, Fields, line_path
from invoicelens.domain.invoice import Invoice, build_invoice
from invoicelens.domain.parsing import CENT, money
from invoicelens.domain.taxid import is_valid_tax_id

Severity = Literal["error", "warning"]

# Turkish KDV rates seen on invoices (historic and current), plus exempt.
KNOWN_VAT_RATES = frozenset(Decimal(r) for r in ("0", "1", "8", "10", "18", "20"))
ROUNDING_TOLERANCE = Decimal("0.02")
_CURRENCY = re.compile(r"^[A-Z]{3}$")


@dataclass(frozen=True)
class Issue:
    code: str
    severity: Severity
    paths: tuple[str, ...]
    message: str


def _err(code: str, paths: tuple[str, ...], message: str) -> Issue:
    return Issue(code, "error", paths, message)


def validate(fields: Fields, today: date) -> list[Issue]:
    inv = build_invoice(fields)
    issues: list[Issue] = []
    issues += _required(fields)
    issues += [_err("unparsable", (p,), f"'{fields[p].value}' is not a valid value for {p}") for p in inv.unparsable]
    issues += _identity(inv, today)
    issues += _lines(inv)
    issues += _totals(inv)
    return issues


def _required(fields: Fields) -> list[Issue]:
    return [
        _err("missing_required", (p,), f"{p} is required")
        for p in REQUIRED_FIELDS
        if p not in fields or not fields[p].value.strip()
    ]


def _identity(inv: Invoice, today: date) -> list[Issue]:
    out: list[Issue] = []
    for path, value in (("seller.tax_id", inv.seller_tax_id), ("buyer.tax_id", inv.buyer_tax_id)):
        if value is not None and not is_valid_tax_id(value):
            kind = "VKN" if len(value) == 10 else "TCKN" if len(value) == 11 else "tax id"
            out.append(
                _err("invalid_tax_id", (path,), f"{value} fails the {kind} checksum (a digit was likely misread)")
            )
    if inv.currency is not None and not _CURRENCY.match(inv.currency):
        out.append(_err("invalid_currency", ("currency",), f"'{inv.currency}' is not a 3-letter ISO 4217 code"))
    if inv.issue_date is not None and inv.issue_date > today:
        out.append(_err("future_date", ("issue_date",), f"issue date {inv.issue_date} is in the future"))
    return out


def _lines(inv: Invoice) -> list[Issue]:
    if not inv.lines:
        return [_err("no_lines", (), "the invoice has no line items")]
    out: list[Issue] = []
    for ln in inv.lines:
        if ln.quantity is not None and ln.unit_price is not None and ln.total is not None:
            expected = money(ln.quantity * ln.unit_price)
            if abs(expected - ln.total) > ROUNDING_TOLERANCE:
                paths = tuple(line_path(ln.index, n) for n in ("quantity", "unit_price", "total"))
                out.append(
                    _err(
                        "line_total_mismatch",
                        paths,
                        f"line {ln.index + 1}: {ln.quantity} x {ln.unit_price} = {expected}, not {ln.total}",
                    )
                )
        if ln.vat_rate is not None and ln.vat_rate not in KNOWN_VAT_RATES:
            out.append(
                Issue(
                    "unknown_vat_rate",
                    "warning",
                    (line_path(ln.index, "vat_rate"),),
                    f"line {ln.index + 1}: {ln.vat_rate}% is not a Turkish KDV rate",
                )
            )
    return out


def _totals(inv: Invoice) -> list[Issue]:
    out: list[Issue] = []
    complete = [ln for ln in inv.lines if ln.total is not None]
    if inv.net_total is not None and complete and len(complete) == len(inv.lines):
        line_sum = sum((ln.total for ln in complete if ln.total is not None), Decimal(0))
        if abs(line_sum - inv.net_total) > ROUNDING_TOLERANCE:
            paths = ("net_total", *(line_path(ln.index, "total") for ln in complete))
            out.append(
                _err("net_total_mismatch", paths, f"lines add up to {money(line_sum)}, net total says {inv.net_total}")
            )
    if (
        inv.vat_total is not None
        and inv.lines
        and all(ln.total is not None and ln.vat_rate is not None for ln in inv.lines)
    ):
        by_rate: dict[Decimal, Decimal] = defaultdict(Decimal)
        for ln in inv.lines:
            assert ln.total is not None and ln.vat_rate is not None
            by_rate[ln.vat_rate] += ln.total
        expected_vat = sum((money(base * rate / 100) for rate, base in by_rate.items()), Decimal(0))
        if abs(expected_vat - inv.vat_total) > ROUNDING_TOLERANCE * len(by_rate):
            paths = ("vat_total", *(line_path(ln.index, "vat_rate") for ln in inv.lines))
            out.append(
                _err(
                    "vat_total_mismatch",
                    paths,
                    f"VAT computed from line rates is {expected_vat}, invoice says {inv.vat_total}",
                )
            )
    net, vat, gross = inv.net_total, inv.vat_total, inv.gross_total
    if net is not None and vat is not None and gross is not None and abs(net + vat - gross) > CENT:
        message = f"{net} + {vat} is {net + vat}, gross total says {gross}"
        out.append(_err("gross_total_mismatch", ("net_total", "vat_total", "gross_total"), message))
    return out
