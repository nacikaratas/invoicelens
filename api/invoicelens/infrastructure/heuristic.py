"""Rule-based extractor for text-layer PDFs (English and Turkish labels).

This is the offline path: it needs no API key and is fully deterministic, which also makes it the baseline an LLM
extractor has to beat. Confidence reflects how unambiguous the match was (one labelled line vs several candidates).
"""

from __future__ import annotations

import re

from invoicelens.domain.fields import Fields, FieldValue, line_path
from invoicelens.domain.taxid import normalise_tax_id

LABELLED = 0.95
AMBIGUOUS = 0.70
LINE_ROW = 0.90

_AMOUNT = r"-?\d[\d.,\s]*\d|\d"
_DATE = r"\d{4}-\d{2}-\d{2}|\d{1,2}[./-]\d{1,2}[./-]\d{4}"
_PARTY = r"(?:{label})"
_ROW = re.compile(
    rf"^\s*(?P<desc>.+?)\s+(?P<qty>\d+(?:[.,]\d+)?)\s+(?P<price>{_AMOUNT})\s+%?(?P<vat>\d{{1,2}})%?\s+(?P<total>{_AMOUNT})\s*$"
)


def _patterns() -> dict[str, re.Pattern[str]]:
    flags = re.IGNORECASE | re.MULTILINE
    seller, buyer = r"seller|supplier|satıcı|satici", r"buyer|customer|bill to|alıcı|alici"
    tax = r"(?:vkn|tckn|vkn/tckn|tax\s*id|vergi\s*no)"
    return {
        "invoice_number": re.compile(
            r"^\s*(?:invoice\s*(?:no|number|#)|fatura\s*(?:no|numarası))\s*[:#]\s*(\S+)\s*$", flags
        ),
        "issue_date": re.compile(
            rf"^\s*(?:issue\s*date|invoice\s*date|date|fatura\s*tarihi|tarih)\s*:\s*({_DATE})\s*$", flags
        ),
        "currency": re.compile(r"^\s*(?:currency|para\s*birimi)\s*:\s*([A-Za-z]{2,3})\s*$", flags),
        "seller.name": re.compile(rf"^\s*(?:{seller})\s*:\s*(.+?)\s*$", flags),
        "seller.tax_id": re.compile(rf"^\s*(?:{seller})\s*{tax}\s*:\s*([\d\s-]+?)\s*$", flags),
        "buyer.name": re.compile(rf"^\s*(?:{buyer})\s*:\s*(.+?)\s*$", flags),
        "buyer.tax_id": re.compile(rf"^\s*(?:{buyer})\s*{tax}\s*:\s*([\d\s-]+?)\s*$", flags),
        "net_total": re.compile(
            rf"^\s*(?:subtotal|net\s*total|ara\s*toplam)\s*:?\s*({_AMOUNT})\s*(?:[A-Z]{{3}}|TL)?\s*$", flags
        ),
        "vat_total": re.compile(
            rf"^\s*(?:total\s*vat|vat\s*total|vat|kdv(?:\s*toplam[ıi])?|toplam\s*kdv)\s*:?\s*({_AMOUNT})\s*(?:[A-Z]{{3}}|TL)?\s*$",
            flags,
        ),
        "gross_total": re.compile(
            rf"^\s*(?:grand\s*total|total\s*due|amount\s*due|total|genel\s*toplam|ödenecek\s*tutar)\s*:?\s*({_AMOUNT})\s*(?:[A-Z]{{3}}|TL)?\s*$",
            flags,
        ),
    }


_PATTERNS = _patterns()


def extract_text_fields(text: str) -> Fields:
    out: Fields = {}
    for path, pattern in _PATTERNS.items():
        hits = list(pattern.finditer(text))
        if not hits:
            continue
        hit = hits[-1]  # for totals the last occurrence is the grand figure
        value = hit.group(1).strip()
        if path.endswith("tax_id"):
            value = normalise_tax_id(value)
        if path == "currency":
            value = "TRY" if value.upper() == "TL" else value.upper()
        distinct = {h.group(1).strip() for h in hits}
        out[path] = FieldValue(value, LABELLED if len(distinct) == 1 else AMBIGUOUS, "text", hit.group(0).strip())
    if "currency" not in out and (m := re.search(r"\b(TRY|USD|EUR|GBP)\b", text)):
        out["currency"] = FieldValue(m.group(1), AMBIGUOUS, "text", m.group(0))
    index = 0
    for raw_line in text.splitlines():
        row = _ROW.match(raw_line)
        if not row or re.match(r"^\s*(?:description|açıklama|item)\b", raw_line, re.IGNORECASE):
            continue
        evidence = raw_line.strip()
        for name, group in (
            ("description", "desc"),
            ("quantity", "qty"),
            ("unit_price", "price"),
            ("vat_rate", "vat"),
            ("total", "total"),
        ):
            out[line_path(index, name)] = FieldValue(row.group(group).strip(), LINE_ROW, "text", evidence)
        index += 1
    return out
