from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from invoicelens.application.ports import InvoiceRecord
from invoicelens.domain.review import REVIEW_THRESHOLD, effective_confidence


class FieldOut(BaseModel):
    value: str
    confidence: float = Field(description="Confidence reported by the extractor (1.0 for UBL and human edits)")
    effective_confidence: float = Field(description="Confidence after deterministic validation caps it")
    source: str
    evidence_text: str | None
    bbox: list[float] | None = Field(description="Normalised [x, y, w, h] on the source image, when known")
    needs_attention: bool


class IssueOut(BaseModel):
    code: str
    severity: str
    paths: list[str]
    message: str


class InvoiceSummary(BaseModel):
    id: UUID
    filename: str
    status: str
    source: str
    min_confidence: float
    review_reasons: list[str]
    seller_tax_id: str | None
    invoice_number: str | None
    gross_total: str | None
    currency: str | None
    claimed_by: str | None
    reviewed_by: str | None
    created_at: datetime


class InvoiceDetail(InvoiceSummary):
    mime_type: str
    version: int
    fields: dict[str, FieldOut]
    issues: list[IssueOut]
    raw_text: str | None


class IngestResponse(BaseModel):
    created: bool
    invoice: InvoiceDetail


class CorrectionRequest(BaseModel):
    version: int
    corrections: dict[str, str] = Field(min_length=1)
    reviewer: str = Field(min_length=1, max_length=80)


class DecisionRequest(BaseModel):
    version: int
    reviewer: str = Field(min_length=1, max_length=80)
    reason: str = Field(default="", max_length=500)


class ClaimRequest(BaseModel):
    reviewer: str = Field(min_length=1, max_length=80)


def summary_of(r: InvoiceRecord) -> InvoiceSummary:
    gross = r.summary.get("gross_total")
    return InvoiceSummary(
        id=r.id,
        filename=r.filename,
        status=r.status,
        source=r.source,
        min_confidence=r.min_confidence,
        review_reasons=r.review_reasons,
        seller_tax_id=r.summary.get("seller_tax_id"),
        invoice_number=r.summary.get("invoice_number"),
        gross_total=f"{gross:.2f}" if gross is not None else None,
        currency=r.summary.get("currency"),
        claimed_by=r.claimed_by,
        reviewed_by=r.reviewed_by,
        created_at=r.created_at,
    )


def detail_of(r: InvoiceRecord) -> InvoiceDetail:
    eff = effective_confidence(r.fields, r.issues)
    fields = {
        path: FieldOut(
            value=fv.value,
            confidence=fv.confidence,
            effective_confidence=eff[path],
            source=fv.source,
            evidence_text=fv.evidence_text,
            bbox=fv.bbox.as_list() if fv.bbox else None,
            needs_attention=eff[path] < REVIEW_THRESHOLD,
        )
        for path, fv in r.fields.items()
    }
    issues = [IssueOut(code=i.code, severity=i.severity, paths=list(i.paths), message=i.message) for i in r.issues]
    return InvoiceDetail(
        **summary_of(r).model_dump(),
        mime_type=r.mime_type,
        version=r.version,
        fields=fields,
        issues=issues,
        raw_text=r.raw_text,
    )


def event_out(e: dict[str, Any]) -> dict[str, Any]:
    return {"kind": e["kind"], "actor": e["actor"], "detail": e["detail"], "at": e["at"].isoformat()}
