"""UBL 2.1 / UBL-TR (Turkish e-Fatura) invoice parser.

XML is data the user uploads, so it is parsed with defusedxml (no entity expansion, no external DTDs). Values come
straight from structured tags, hence confidence 1.0: the only way they are wrong is the sender's bookkeeping, which
the validation rules still check.
"""

from __future__ import annotations

from xml.etree.ElementTree import Element

from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException

from invoicelens.application.ports import ExtractionFailed, UnsupportedDocument
from invoicelens.domain.fields import Fields, FieldValue, line_path
from invoicelens.domain.taxid import normalise_tax_id

NS = {
    "inv": "urn:oasis:names:specification:ubl:schema:xsd:Invoice-2",
    "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
    "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
}


def _text(node: Element | None, path: str) -> str | None:
    if node is None:
        return None
    found = node.find(path, NS)
    return found.text.strip() if found is not None and found.text and found.text.strip() else None


def _party(root: Element, container: str, prefix: str, out: Fields) -> None:
    party = root.find(f"cac:{container}/cac:Party", NS)
    if party is None:
        return
    name = _text(party, "cac:PartyName/cbc:Name") or _text(party, "cac:PartyLegalEntity/cbc:RegistrationName")
    tax_id = None
    for ident in party.findall("cac:PartyIdentification/cbc:ID", NS):
        if (ident.get("schemeID") or "").upper() in ("VKN", "TCKN") and ident.text:
            tax_id = ident.text
            break
    tax_id = tax_id or _text(party, "cac:PartyTaxScheme/cbc:CompanyID")
    if name:
        out[f"{prefix}.name"] = FieldValue(name, 1.0, "ubl", f"{container}/Name")
    if tax_id:
        out[f"{prefix}.tax_id"] = FieldValue(normalise_tax_id(tax_id), 1.0, "ubl", f"{container}/ID")


def parse_ubl(content: bytes) -> tuple[Fields, str]:
    """Returns the fields and a pretty-printed text view of what was read (shown next to the form in the UI)."""
    try:
        root = SafeET.fromstring(content)
    except (SafeET.ParseError, DefusedXmlException) as exc:
        raise ExtractionFailed(f"not well-formed XML: {exc}") from exc
    if root.tag != f"{{{NS['inv']}}}Invoice":
        raise UnsupportedDocument("XML is not a UBL 2.1 Invoice document")

    out: Fields = {}

    def put(path: str, value: str | None, evidence: str) -> None:
        if value:
            out[path] = FieldValue(value, 1.0, "ubl", evidence)

    put("invoice_number", _text(root, "cbc:ID"), "cbc:ID")
    put("issue_date", _text(root, "cbc:IssueDate"), "cbc:IssueDate")
    put("currency", _text(root, "cbc:DocumentCurrencyCode"), "cbc:DocumentCurrencyCode")
    _party(root, "AccountingSupplierParty", "seller", out)
    _party(root, "AccountingCustomerParty", "buyer", out)
    totals = root.find("cac:LegalMonetaryTotal", NS)
    put(
        "net_total",
        _text(totals, "cbc:TaxExclusiveAmount") or _text(totals, "cbc:LineExtensionAmount"),
        "LegalMonetaryTotal",
    )
    put(
        "gross_total",
        _text(totals, "cbc:PayableAmount") or _text(totals, "cbc:TaxInclusiveAmount"),
        "LegalMonetaryTotal",
    )
    put("vat_total", _text(root, "cac:TaxTotal/cbc:TaxAmount"), "TaxTotal")
    for i, line in enumerate(root.findall("cac:InvoiceLine", NS)):
        put(line_path(i, "description"), _text(line, "cac:Item/cbc:Name"), f"InvoiceLine[{i + 1}]")
        put(line_path(i, "quantity"), _text(line, "cbc:InvoicedQuantity"), f"InvoiceLine[{i + 1}]")
        put(line_path(i, "unit_price"), _text(line, "cac:Price/cbc:PriceAmount"), f"InvoiceLine[{i + 1}]")
        put(line_path(i, "vat_rate"), _text(line, "cac:TaxTotal/cac:TaxSubtotal/cbc:Percent"), f"InvoiceLine[{i + 1}]")
        put(line_path(i, "total"), _text(line, "cbc:LineExtensionAmount"), f"InvoiceLine[{i + 1}]")
    if not out:
        raise ExtractionFailed("the UBL document contained no readable invoice data")
    return out, "\n".join(f"{p}: {fv.value}" for p, fv in out.items())
