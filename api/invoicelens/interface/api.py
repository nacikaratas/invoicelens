from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any
from uuid import UUID

from fastapi import FastAPI, File, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from invoicelens.application.ports import (
    DuplicateInvoice,
    ExtractionFailed,
    InvalidTransition,
    InvoiceRepository,
    NotFound,
    UnsupportedDocument,
    VersionConflict,
)
from invoicelens.application.service import InvoiceService
from invoicelens.interface.schemas import (
    ClaimRequest,
    CorrectionRequest,
    DecisionRequest,
    IngestResponse,
    InvoiceDetail,
    InvoiceSummary,
    detail_of,
    event_out,
    summary_of,
)

SNIFF = {b"%PDF": "application/pdf", b"\x89PNG": "image/png", b"\xff\xd8\xff": "image/jpeg"}


def sniff_mime(content: bytes) -> str | None:
    """Trust the bytes, not the client-supplied Content-Type."""
    for magic, mime in SNIFF.items():
        if content.startswith(magic):
            return mime
    return (
        "application/xml" if content.lstrip()[:5] in (b"<?xml", b"<Invo") or content.lstrip().startswith(b"<") else None
    )


def create_app(
    service: InvoiceService,
    repo: InvoiceRepository,
    cors_origins: list[str],
    lease_seconds: int = 300,
    seeder: Callable[[], Awaitable[int]] | Callable[[], int] | None = None,
) -> FastAPI:
    app = FastAPI(
        title="invoicelens", version="1.0.0", description="Invoice extraction with validation and a human review queue"
    )
    app.add_middleware(CORSMiddleware, allow_origins=cors_origins, allow_methods=["*"], allow_headers=["*"])

    def problem(status: int, code: str, message: str, **extra: Any) -> JSONResponse:
        return JSONResponse(status_code=status, content={"error": code, "message": message, **extra})

    @app.exception_handler(NotFound)
    async def _nf(_: Request, exc: NotFound) -> JSONResponse:
        return problem(404, "not_found", f"no such invoice: {exc}")

    @app.exception_handler(VersionConflict)
    async def _vc(_: Request, __: VersionConflict) -> JSONResponse:
        return problem(409, "version_conflict", "the invoice changed since you loaded it; reload and retry")

    @app.exception_handler(DuplicateInvoice)
    async def _dup(_: Request, exc: DuplicateInvoice) -> JSONResponse:
        return problem(
            409, "duplicate_invoice", str(exc), existing_id=str(exc.existing_id) if exc.existing_id else None
        )

    @app.exception_handler(InvalidTransition)
    async def _it(_: Request, exc: InvalidTransition) -> JSONResponse:
        return problem(422, "invalid_transition", str(exc))

    @app.exception_handler(UnsupportedDocument)
    async def _ud(_: Request, exc: UnsupportedDocument) -> JSONResponse:
        return problem(415, "unsupported_document", str(exc))

    @app.exception_handler(ExtractionFailed)
    async def _ef(_: Request, exc: ExtractionFailed) -> JSONResponse:
        return problem(422, "extraction_failed", str(exc))

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post(
        "/invoices",
        response_model=IngestResponse,
        status_code=201,
        summary="Upload a PDF, PNG/JPEG photo or UBL XML invoice",
    )
    def upload(response: Response, file: Annotated[UploadFile, File()]) -> IngestResponse:
        content = file.file.read()
        mime = sniff_mime(content)
        if mime is None:
            raise UnsupportedDocument("could not recognise the file: use PDF, PNG, JPEG or UBL XML")
        record, created = service.ingest(file.filename or "upload", content, mime)
        if not created:
            response.status_code = 200
        return IngestResponse(created=created, invoice=detail_of(record))

    @app.get("/invoices", response_model=list[InvoiceSummary])
    def list_invoices(
        status: str | None = Query(default=None, pattern="^(needs_review|approved|rejected)$"),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> list[InvoiceSummary]:
        return [summary_of(r) for r in repo.list_invoices(status, limit)]

    @app.get("/invoices/{invoice_id}", response_model=InvoiceDetail)
    def get_invoice(invoice_id: UUID) -> InvoiceDetail:
        return detail_of(repo.get(invoice_id))

    @app.get("/invoices/{invoice_id}/document", summary="The original uploaded file")
    def get_document(invoice_id: UUID) -> Response:
        content, mime = repo.document(invoice_id)
        return Response(content=content, media_type=mime)

    @app.get("/invoices/{invoice_id}/events", summary="Audit trail")
    def get_events(invoice_id: UUID) -> list[dict[str, Any]]:
        repo.get(invoice_id)
        return [event_out(e) for e in repo.events(invoice_id)]

    @app.patch(
        "/invoices/{invoice_id}",
        response_model=InvoiceDetail,
        summary="Apply human corrections (optimistic lock on version)",
    )
    def correct(invoice_id: UUID, body: CorrectionRequest) -> InvoiceDetail:
        return detail_of(service.correct(invoice_id, body.version, body.corrections, body.reviewer))

    @app.post("/invoices/{invoice_id}/approve", response_model=InvoiceDetail)
    def approve(invoice_id: UUID, body: DecisionRequest) -> InvoiceDetail:
        return detail_of(service.approve(invoice_id, body.version, body.reviewer))

    @app.post("/invoices/{invoice_id}/reject", response_model=InvoiceDetail)
    def reject(invoice_id: UUID, body: DecisionRequest) -> InvoiceDetail:
        return detail_of(service.reject(invoice_id, body.version, body.reviewer, body.reason))

    @app.post(
        "/review/claim",
        response_model=InvoiceDetail | None,
        summary="Lease the least-confident unclaimed invoice (SKIP LOCKED)",
    )
    def claim(body: ClaimRequest) -> InvoiceDetail | None:
        record = service.claim_next(body.reviewer, lease_seconds)
        return detail_of(record) if record else None

    @app.get("/stats")
    def stats() -> dict[str, Any]:
        return repo.stats()

    if seeder is not None:

        @app.post("/demo/seed", summary="Load the bundled sample invoices")
        def demo_seed() -> dict[str, int]:
            return {"loaded": int(seeder())}  # type: ignore[arg-type]

    return app
