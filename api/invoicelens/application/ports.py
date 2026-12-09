from __future__ import annotations

import builtins
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from invoicelens.domain.fields import Fields, Source
from invoicelens.domain.validation import Issue

ALLOWED_MIME = ("application/pdf", "image/png", "image/jpeg", "application/xml")


class UnsupportedDocument(Exception):
    """The file is understood but this deployment cannot read it (e.g. a photo without a vision provider)."""


class ExtractionFailed(Exception):
    """The extractor ran and produced nothing usable."""


class DuplicateInvoice(Exception):
    def __init__(self, existing_id: UUID | None) -> None:
        super().__init__("an invoice with this seller and number already exists")
        self.existing_id = existing_id


class VersionConflict(Exception):
    """Someone else changed the invoice since it was read (optimistic lock)."""


class NotFound(Exception):
    pass


class InvalidTransition(Exception):
    pass


@dataclass(frozen=True)
class Extraction:
    fields: Fields
    source: Source
    raw_text: str | None


class TextExtractor(Protocol):
    def extract_text(self, text: str) -> Fields: ...


class ImageExtractor(Protocol):
    def extract_image(self, content: bytes, mime: str) -> Fields: ...


class PdfTextReader(Protocol):
    def read(self, content: bytes) -> str: ...


class XmlInvoiceReader(Protocol):
    def read(self, content: bytes) -> tuple[Fields, str]:
        """Fields plus a readable text view of the document."""
        ...


@dataclass(frozen=True)
class InvoiceRecord:
    id: UUID
    document_id: UUID
    filename: str
    mime_type: str
    status: str  # needs_review | approved | rejected
    source: Source
    fields: Fields
    issues: list[Issue]
    min_confidence: float
    review_reasons: list[str]
    raw_text: str | None
    version: int
    claimed_by: str | None
    claimed_until: datetime | None
    reviewed_by: str | None
    created_at: datetime
    # denormalised from fields for indexing and constraints
    summary: dict[str, Any]


@dataclass(frozen=True)
class NewDocument:
    sha256: str
    filename: str
    mime_type: str
    content: bytes


class InvoiceRepository(Protocol):
    def find_by_sha(self, sha256: str) -> InvoiceRecord | None: ...
    def create(
        self, doc: NewDocument, record: InvoiceRecord, actor: str, event: str, detail: dict[str, Any]
    ) -> None: ...
    def get(self, invoice_id: UUID) -> InvoiceRecord: ...
    def update(
        self, record: InvoiceRecord, expected_version: int, actor: str, event: str, detail: dict[str, Any]
    ) -> InvoiceRecord: ...
    def list_invoices(self, status: str | None, limit: int) -> list[InvoiceRecord]: ...
    def claim_next(self, reviewer: str, lease_seconds: int) -> InvoiceRecord | None: ...
    def document(self, invoice_id: UUID) -> tuple[bytes, str]: ...
    def registered_vendor(self, tax_id: str, name: str) -> tuple[str, float] | None:
        """(registered name, trigram similarity to ``name``) when the tax id is a known vendor."""
        ...

    def events(self, invoice_id: UUID) -> builtins.list[dict[str, Any]]: ...
    def stats(self) -> dict[str, Any]: ...
