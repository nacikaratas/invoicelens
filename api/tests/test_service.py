from __future__ import annotations

from datetime import timedelta

import pytest

from invoicelens.application.pipeline import ExtractionPipeline
from invoicelens.application.ports import (
    DuplicateInvoice,
    ExtractionFailed,
    InvalidTransition,
    UnsupportedDocument,
    VersionConflict,
)
from invoicelens.application.service import InvoiceService
from invoicelens.domain.fields import Fields
from tests.helpers import GOOD_SELLER, NOW, TODAY, MemoryRepo, fv, good_fields


class StubXml:
    def __init__(self, fields: Fields) -> None:
        self.fields = fields

    def read(self, content: bytes) -> tuple[Fields, str]:
        return self.fields, "text"


class StubPdf:
    def __init__(self, text: str = "some text") -> None:
        self.text = text

    def read(self, content: bytes) -> str:
        return self.text


class StubText:
    def __init__(self, fields: Fields) -> None:
        self.fields = fields

    def extract_text(self, text: str) -> Fields:
        return self.fields


def make(fields: Fields, repo: MemoryRepo | None = None, **kw: object) -> tuple[InvoiceService, MemoryRepo]:
    repo = repo or MemoryRepo()
    pipeline = ExtractionPipeline(StubXml(fields), StubPdf(), StubText(fields), None)
    return InvoiceService(repo, pipeline, today=lambda: TODAY, now=lambda: NOW, **kw), repo  # type: ignore[arg-type]


def bad_vkn_fields() -> Fields:
    return good_fields(**{"seller.tax_id": "1234567806"})


def test_clean_invoice_is_auto_approved() -> None:
    svc, repo = make(good_fields())
    record, created = svc.ingest("a.xml", b"<x/>", "application/xml")
    assert created and record.status == "approved" and record.reviewed_by == "system"
    assert record.summary["gross_total"] is not None and str(record.summary["gross_total"]) == "3660.00"
    assert [e[1] for e in repo.event_log] == ["extracted"]


def test_auto_approval_can_be_disabled() -> None:
    svc, _ = make(good_fields(), auto_approve=False)
    assert svc.ingest("a.xml", b"<x/>", "application/xml")[0].status == "needs_review"


def test_validation_failure_goes_to_review() -> None:
    svc, _ = make(bad_vkn_fields())
    record, _ = svc.ingest("a.pdf", b"%PDF", "application/pdf")
    assert record.status == "needs_review" and record.min_confidence == 0.3
    assert [i.code for i in record.issues] == ["invalid_tax_id"]


def test_reupload_of_identical_bytes_is_idempotent() -> None:
    svc, repo = make(good_fields())
    first, _ = svc.ingest("a.xml", b"<x/>", "application/xml")
    again, created = svc.ingest("copy.xml", b"<x/>", "application/xml")
    assert not created and again.id == first.id and len(repo.records) == 1


def test_same_invoice_in_a_different_file_is_a_duplicate() -> None:
    svc, _ = make(good_fields())
    svc.ingest("a.xml", b"<x/>", "application/xml")
    with pytest.raises(DuplicateInvoice):
        svc.ingest("b.xml", b"<y/>", "application/xml")


def test_vendor_name_mismatch_warning_routes_to_review() -> None:
    repo = MemoryRepo(vendors={GOOD_SELLER: ("Anadolu Kirtasiye Ltd. Sti.", 0.12)})
    svc, _ = make(good_fields(**{"seller.name": "Somebody Else Inc."}), repo)
    record, _ = svc.ingest("a.xml", b"<x/>", "application/xml")
    assert record.status == "needs_review"
    assert [i.code for i in record.issues] == ["vendor_name_mismatch"]


def test_similar_vendor_name_is_accepted() -> None:
    repo = MemoryRepo(vendors={GOOD_SELLER: ("Anadolu Kirtasiye Ltd. Sti.", 0.91)})
    svc, _ = make(good_fields(), repo)
    assert svc.ingest("a.xml", b"<x/>", "application/xml")[0].status == "approved"


@pytest.mark.parametrize(("mime", "content"), [("text/plain", b"hi"), ("application/xml", b"")])
def test_rejects_bad_uploads(mime: str, content: bytes) -> None:
    svc, _ = make(good_fields())
    with pytest.raises(UnsupportedDocument):
        svc.ingest("x", content, mime)


def test_photo_without_vision_provider_and_scanned_pdf_are_explained() -> None:
    svc, _ = make(good_fields())
    with pytest.raises(UnsupportedDocument, match="vision provider"):
        svc.ingest("p.png", b"\x89PNGxx", "image/png")
    scanned = ExtractionPipeline(StubXml({}), StubPdf(""), StubText({}), None)
    with pytest.raises(UnsupportedDocument, match="no text layer"):
        InvoiceService(MemoryRepo(), scanned).ingest("s.pdf", b"%PDF", "application/pdf")


def test_empty_extraction_fails_cleanly() -> None:
    svc, _ = make({})
    with pytest.raises(ExtractionFailed):
        svc.ingest("a.pdf", b"%PDF", "application/pdf")


# ---- human in the loop ---------------------------------------------------------------------------------------


def test_correct_then_approve() -> None:
    svc, repo = make(bad_vkn_fields())
    rec, _ = svc.ingest("a.pdf", b"%PDF", "application/pdf")
    with pytest.raises(InvalidTransition, match="validation error"):
        svc.approve(rec.id, rec.version, "ayse")
    fixed = svc.correct(rec.id, rec.version, {"seller.tax_id": "VKN 1234567808"}, "ayse")
    assert fixed.fields["seller.tax_id"].value == "1234567808" and fixed.fields["seller.tax_id"].source == "human"
    assert fixed.issues == [] and fixed.status == "needs_review"  # a human must still sign off
    done = svc.approve(fixed.id, fixed.version, "ayse")
    assert done.status == "approved" and done.reviewed_by == "ayse"
    assert [e[1] for e in repo.event_log] == ["extracted", "corrected", "approved"]
    assert repo.event_log[1][3]["changes"]["seller.tax_id"] == {"old": "1234567806", "new": "1234567808"}


def test_correction_that_does_not_fix_the_arithmetic_still_blocks_approval() -> None:
    svc, _ = make(good_fields(gross_total="3700.00"), auto_approve=True)
    rec, _ = svc.ingest("a.pdf", b"%PDF", "application/pdf")
    fixed = svc.correct(rec.id, rec.version, {"vat_total": "650.00"}, "ayse")  # now vat is wrong against the lines
    assert {i.code for i in fixed.issues} >= {"vat_total_mismatch"}
    with pytest.raises(InvalidTransition):
        svc.approve(fixed.id, fixed.version, "ayse")


def test_noop_correction_changes_nothing() -> None:
    svc, repo = make(bad_vkn_fields())
    rec, _ = svc.ingest("a.pdf", b"%PDF", "application/pdf")
    same = svc.correct(rec.id, rec.version, {"seller.tax_id": "1234567806"}, "ayse")
    assert same.version == rec.version and len(repo.event_log) == 1


def test_clearing_a_field_removes_it() -> None:
    svc, _ = make(bad_vkn_fields())
    rec, _ = svc.ingest("a.pdf", b"%PDF", "application/pdf")
    out = svc.correct(rec.id, rec.version, {"buyer.name": ""}, "ayse")
    assert "buyer.name" not in out.fields


def test_unknown_field_path_rejected() -> None:
    svc, _ = make(bad_vkn_fields())
    rec, _ = svc.ingest("a.pdf", b"%PDF", "application/pdf")
    with pytest.raises(InvalidTransition, match="unknown field"):
        svc.correct(rec.id, rec.version, {"seller.password": "x"}, "ayse")


def test_stale_version_is_a_conflict() -> None:
    svc, _ = make(bad_vkn_fields())
    rec, _ = svc.ingest("a.pdf", b"%PDF", "application/pdf")
    svc.correct(rec.id, rec.version, {"buyer.name": "X"}, "ayse")
    with pytest.raises(VersionConflict):
        svc.correct(rec.id, rec.version, {"buyer.name": "Y"}, "can")


def test_finalised_invoice_cannot_be_changed() -> None:
    svc, _ = make(bad_vkn_fields())
    rec, _ = svc.ingest("a.pdf", b"%PDF", "application/pdf")
    rejected = svc.reject(rec.id, rec.version, "ayse", "duplicate of a paper copy")
    assert rejected.status == "rejected"
    with pytest.raises(InvalidTransition, match="already rejected"):
        svc.approve(rec.id, rejected.version, "ayse")


def test_someone_elses_active_claim_blocks_edits() -> None:
    from dataclasses import replace

    svc, repo = make(bad_vkn_fields())
    rec, _ = svc.ingest("a.pdf", b"%PDF", "application/pdf")
    repo.records[rec.id] = replace(rec, claimed_by="can", claimed_until=NOW + timedelta(minutes=5))
    with pytest.raises(InvalidTransition, match="being reviewed by can"):
        svc.correct(rec.id, rec.version, {"buyer.name": "X"}, "ayse")
    svc.correct(rec.id, rec.version, {"buyer.name": "X"}, "can")  # the holder may
    repo.records[rec.id] = replace(repo.records[rec.id], claimed_until=NOW - timedelta(seconds=1))
    svc.correct(rec.id, repo.records[rec.id].version, {"buyer.name": "Z"}, "ayse")  # lease expired


def test_confidence_of_extracted_fields_is_preserved() -> None:
    fields = good_fields()
    fields["gross_total"] = fv("3660.00", 0.4, "vision")
    svc, _ = make(fields)
    rec, _ = svc.ingest("a.pdf", b"%PDF", "application/pdf")
    assert rec.status == "needs_review" and rec.fields["gross_total"].confidence == 0.4
