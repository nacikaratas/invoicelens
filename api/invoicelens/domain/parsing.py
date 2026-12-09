"""Tolerant parsing of the amounts and dates extractors emit (Turkish and English conventions)."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation

CENT = Decimal("0.01")


def parse_amount(raw: str) -> Decimal | None:
    """'1.250,00' (TR), '1,250.00' (EN), '1250.5', '1 250,00 TL' -> Decimal; None if not a number.

    A lone separator followed by exactly three digits ('1.250') is read as a thousands mark, the Turkish convention.
    """
    text = re.sub(r"[^\d.,\-]", "", raw)
    if not re.search(r"\d", text):
        return None
    negative = text.startswith("-")
    text = text.replace("-", "")
    dot, comma = text.rfind("."), text.rfind(",")
    decimal_sep = ""
    if dot != -1 and comma != -1:
        decimal_sep = "." if dot > comma else ","
    elif dot != -1 or comma != -1:
        sep = "." if dot != -1 else ","
        parts = text.split(sep)
        thousands = len(parts) > 2 or (len(parts[1]) == 3 and 1 <= len(parts[0]) <= 3 and parts[0] != "0")
        decimal_sep = "" if thousands else sep
    if decimal_sep:
        int_part, frac = text.rsplit(decimal_sep, 1)
        cleaned = f"{re.sub(r'[.,]', '', int_part)}.{frac}"
    else:
        cleaned = re.sub(r"[.,]", "", text)
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    return -value if negative else value


def parse_date(raw: str) -> date | None:
    text = raw.strip()
    if m := re.match(r"^(\d{4})-(\d{2})-(\d{2})", text):
        y, mo, d = (int(g) for g in m.groups())
    elif m := re.match(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$", text):
        d, mo, y = (int(g) for g in m.groups())
    else:
        return None
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT)
