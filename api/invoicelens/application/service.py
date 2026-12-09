"""Use cases: ingest a document, let a human correct it, approve or reject it."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from invoicelens.application.pipeline import ExtractionPipeline
from invoicelens.application.ports import (
    ALLOWED_MIME,
    InvalidTransition,
    InvoiceRecord,
    InvoiceRepository,
    NewDocument,
    UnsupportedDocument,
)
from invoicelens.domain.fields import Fields, FieldValue, is_known_path
from invoicelens.domain.invoice import build_invoice
from invoicelens.domain.parsing import money
from invoicelens.domain.review import REVIEW_THRESHOLD, decide
from invoicelens.domain.taxid import normalise_tax_id
from invoicelens.domain.validation import Issue, validate

VENDOR_NAME_MIN_SIMILARITY = 0.4
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
SYSTEM_ACTOR = "system"


def issue_to_dict(issue: Issue) -> dict[str, Any]:
    return {"code": issue.code, "severity": issue.severity, "paths": list(issue.paths), "message": issue.message}


MAX_COLUMN_AMOUNT = Decimal(10) ** 15


def _column_amount(value: Decimal | None) -> Decimal | None:
    """Fit NUMERIC(18,2): round to cents, and drop absurd values (they are already flagged by validation)."""
    return money(value) if value is not None and abs(value) < MAX_COLUMN_AMOUNT else None


class InvoiceService:
    def __init__(
        self,
        repo: InvoiceRepository,
        pipeline: ExtractionPipeline,
        today: Callable[[], date] = lambda: datetime.now(UTC).date(),
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        auto_approve: bool = True,
        threshold: float = REVIEW_THRESHOLD,
    ) -> None:
        self._repo, self._pipeline = repo, pipeline
        self._today, self._now = today, now
        self._auto_approve, self._threshold = auto_approve, threshold

    # ---- ingest -------------------------------------------------------------------------------------------
    def ingest(self, filename: str, content: bytes, mime: str) -> tuple[InvoiceRecord, bool]:
        """Returns (record, created). Re-uploading identical bytes returns the existing record."""
        if mime not in ALLOWED_MIME:
            raise UnsupportedDocument(f"unsupported file type {mime}; use PDF, PNG, JPEG or UBL XML")
        if not content or len(content) > MAX_UPLOAD_BYTES:
            raise UnsupportedDocument("file is empty or larger than 10 MB")
        sha = hashlib.sha256(content).hexdigest()
        if (existing := self._repo.find_by_sha(sha)) is not None:
            return existing, False
        extraction = self._pipeline.run(content, mime)
        issues, decision = self._assess(extraction.fields)
        auto = self._auto_approve and not decision.needs_review
        now = self._now()
        record = InvoiceRecord(
            id=uuid4(),
            document_id=uuid4(),
            filename=filename[:255],
            mime_type=mime,
            status="approved" if auto else "needs_review",
            source=extraction.source,
            fields=extraction.fields,
            issues=issues,
            min_confidence=decision.min_confidence,
            review_reasons=decision.reasons,
            raw_text=extraction.raw_text,
            version=1,
            claimed_by=None,
            claimed_until=None,
            reviewed_by=SYSTEM_ACTOR if auto else None,
            created_at=now,
            summary=self._summary(extraction.fields),
        )
        detail = {
            "source": extraction.source,
            "min_confidence": decision.min_confidence,
            "reasons": decision.reasons,
            "auto_approved": auto,
        }
        self._repo.create(NewDocument(sha, record.filename, mime, content), record, SYSTEM_ACTOR, "extracted", detail)
        return self._repo.get(record.id), True

    # ---- review -------------------------------------------------------------------------------------------
    def claim_next(self, reviewer: str, lease_seconds: int = 300) -> InvoiceRecord | None:
        return self._repo.claim_next(reviewer, lease_seconds)

    def correct(self, invoice_id: UUID, version: int, corrections: dict[str, str], actor: str) -> InvoiceRecord:
        record = self._open_for(invoice_id, actor)
        unknown = [p for p in corrections if not is_known_path(p)]
        if unknown:
            raise InvalidTransition(f"unknown field path(s): {', '.join(unknown)}")
        fields: Fields = dict(record.fields)
        changes: dict[str, dict[str, str | None]] = {}
        for path, raw in corrections.items():
            value = normalise_tax_id(raw) if path.endswith("tax_id") else raw.strip()
            old = fields[path].value if path in fields else None
            if value == (old or ""):
                continue
            changes[path] = {"old": old, "new": value or None}
            if value:
                fields[path] = FieldValue(
                    value,
                    1.0,
                    "human",
                    fields[path].evidence_text if path in fields else None,
                    fields[path].bbox if path in fields else None,
                )
            else:
                fields.pop(path, None)
        if not changes:
            return record
        updated = self._reassessed(record, fields, status="needs_review")
        return self._repo.update(updated, version, actor, "corrected", {"changes": changes})

    def approve(self, invoice_id: UUID, version: int, actor: str) -> InvoiceRecord:
        record = self._open_for(invoice_id, actor)
        errors = [i for i in record.issues if i.severity == "error"]
        if errors:
            raise InvalidTransition(
                f"{len(errors)} validation error(s) must be fixed before approval: {errors[0].message}"
            )
        done = replace(record, status="approved", reviewed_by=actor, claimed_by=None, claimed_until=None)
        return self._repo.update(done, version, actor, "approved", {"warnings": [i.code for i in record.issues]})

    def reject(self, invoice_id: UUID, version: int, actor: str, reason: str) -> InvoiceRecord:
        record = self._open_for(invoice_id, actor)
        done = replace(record, status="rejected", reviewed_by=actor, claimed_by=None, claimed_until=None)
        return self._repo.update(done, version, actor, "rejected", {"reason": reason})

    # ---- helpers ------------------------------------------------------------------------------------------
    def _open_for(self, invoice_id: UUID, actor: str) -> InvoiceRecord:
        record = self._repo.get(invoice_id)
        if record.status != "needs_review":
            raise InvalidTransition(f"invoice is already {record.status}")
        if (
            record.claimed_by not in (None, actor)
            and record.claimed_until is not None
            and record.claimed_until > self._now()
        ):
            raise InvalidTransition(f"invoice is being reviewed by {record.claimed_by}")
        return record

    def _assess(self, fields: Fields) -> tuple[list[Issue], Any]:
        issues = validate(fields, self._today())
        issues += self._vendor_issues(fields)
        return issues, decide(fields, issues, self._threshold)

    def _vendor_issues(self, fields: Fields) -> list[Issue]:
        tax, name = fields.get("seller.tax_id"), fields.get("seller.name")
        if tax is None or name is None:
            return []
        found = self._repo.registered_vendor(tax.value, name.value)
        if found is None or found[1] >= VENDOR_NAME_MIN_SIMILARITY:
            return []
        message = f"tax id {tax.value} is registered to '{found[0]}', not '{name.value}'"
        return [Issue("vendor_name_mismatch", "warning", ("seller.name", "seller.tax_id"), message)]

    def _reassessed(self, record: InvoiceRecord, fields: Fields, status: str) -> InvoiceRecord:
        issues, decision = self._assess(fields)
        return replace(
            record,
            fields=fields,
            issues=issues,
            status=status,
            min_confidence=decision.min_confidence,
            review_reasons=decision.reasons,
            summary=self._summary(fields),
        )

    @staticmethod
    def _summary(fields: Fields) -> dict[str, Any]:
        inv = build_invoice(fields)
        return {
            "seller_tax_id": inv.seller_tax_id,
            "invoice_number": inv.invoice_number,
            "issue_date": inv.issue_date,
            "currency": inv.currency if inv.currency and len(inv.currency) == 3 else None,
            "net_total": _column_amount(inv.net_total),
            "vat_total": _column_amount(inv.vat_total),
            "gross_total": _column_amount(inv.gross_total),
        }
