from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from invoicelens.application.ports import (
    DuplicateInvoice,
    InvoiceRecord,
    NewDocument,
    NotFound,
    VersionConflict,
)
from invoicelens.domain.fields import Fields, FieldValue, line_path

TODAY = date(2026, 12, 9)
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
GOOD_SELLER = "1234567808"  # valid VKN
GOOD_BUYER = "9876543217"  # valid VKN


def fv(value: str, confidence: float = 0.97, source: str = "text") -> FieldValue:
    return FieldValue(value, confidence, source)  # type: ignore[arg-type]


def good_fields(**overrides: str) -> Fields:
    """A fully consistent invoice: 10 x 125.00 + 4 x 450.00 at 20% KDV."""
    base = {
        "invoice_number": "INV-1",
        "issue_date": "2026-11-18",
        "currency": "TRY",
        "seller.name": "Anadolu Kirtasiye Ltd. Sti.",
        "seller.tax_id": GOOD_SELLER,
        "buyer.name": "Ledgerline Teknoloji A.S.",
        "buyer.tax_id": GOOD_BUYER,
        "net_total": "3050.00",
        "vat_total": "610.00",
        "gross_total": "3660.00",
        line_path(0, "description"): "A4 paper",
        line_path(0, "quantity"): "10",
        line_path(0, "unit_price"): "125.00",
        line_path(0, "vat_rate"): "20",
        line_path(0, "total"): "1250.00",
        line_path(1, "description"): "Toner",
        line_path(1, "quantity"): "4",
        line_path(1, "unit_price"): "450.00",
        line_path(1, "vat_rate"): "20",
        line_path(1, "total"): "1800.00",
    }
    base.update(overrides)
    return {path: fv(value) for path, value in base.items() if value != ""}


class MemoryRepo:
    """In-memory InvoiceRepository for unit tests of the service."""

    def __init__(self, vendors: dict[str, tuple[str, float]] | None = None) -> None:
        self.records: dict[UUID, InvoiceRecord] = {}
        self.shas: dict[str, UUID] = {}
        self.event_log: list[tuple[UUID, str, str, dict[str, Any]]] = []
        self.vendors = vendors or {}

    def find_by_sha(self, sha256: str) -> InvoiceRecord | None:
        return self.records.get(self.shas[sha256]) if sha256 in self.shas else None

    def create(self, doc: NewDocument, record: InvoiceRecord, actor: str, event: str, detail: dict[str, Any]) -> None:
        key = (record.summary["seller_tax_id"], record.summary["invoice_number"])
        for other in self.records.values():
            if (
                key[0]
                and key[1]
                and (other.summary["seller_tax_id"], other.summary["invoice_number"]) == key
                and other.status != "rejected"
            ):
                raise DuplicateInvoice(other.id)
        self.records[record.id] = record
        self.shas[doc.sha256] = record.id
        self.event_log.append((record.id, event, actor, detail))

    def get(self, invoice_id: UUID) -> InvoiceRecord:
        if invoice_id not in self.records:
            raise NotFound(str(invoice_id))
        return self.records[invoice_id]

    def update(
        self, record: InvoiceRecord, expected_version: int, actor: str, event: str, detail: dict[str, Any]
    ) -> InvoiceRecord:
        current = self.get(record.id)
        if current.version != expected_version:
            raise VersionConflict(str(record.id))
        from dataclasses import replace

        saved = replace(record, version=current.version + 1)
        self.records[record.id] = saved
        self.event_log.append((record.id, event, actor, detail))
        return saved

    def list_invoices(self, status: str | None, limit: int) -> list[InvoiceRecord]:
        return [r for r in self.records.values() if status in (None, r.status)][:limit]

    def claim_next(self, reviewer: str, lease_seconds: int) -> InvoiceRecord | None:
        return None

    def document(self, invoice_id: UUID) -> tuple[bytes, str]:
        raise NotImplementedError

    def registered_vendor(self, tax_id: str, name: str) -> tuple[str, float] | None:
        return self.vendors.get(tax_id)

    def events(self, invoice_id: UUID) -> list[dict[str, Any]]:
        return [{"kind": k, "actor": a, "detail": d} for i, k, a, d in self.event_log if i == invoice_id]

    def stats(self) -> dict[str, Any]:
        return {}


__all__ = ["GOOD_BUYER", "GOOD_SELLER", "NOW", "TODAY", "Decimal", "MemoryRepo", "fv", "good_fields"]
