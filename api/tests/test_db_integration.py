"""Database-level guarantees, against a real PostgreSQL 16 (Testcontainers)."""

from __future__ import annotations

import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from psycopg import errors

from invoicelens.application.ports import DuplicateInvoice, NewDocument, VersionConflict
from invoicelens.application.service import InvoiceService
from invoicelens.infrastructure.migrate import migrate
from invoicelens.infrastructure.pg import PgInvoiceRepository
from tests.helpers import NOW, MemoryRepo, good_fields

pytestmark = pytest.mark.integration


def insert_invoice(
    conn: psycopg.Connection[Any],
    *,
    status: str = "needs_review",
    number: str | None = None,
    seller: str = "1234567808",
    confidence: float = 0.5,
    net: str | None = "100.00",
    vat: str | None = "20.00",
    gross: str | None = "120.00",
) -> Any:
    doc_id, inv_id = uuid4(), uuid4()
    conn.execute(
        "INSERT INTO documents (id, sha256, filename, mime_type, size_bytes, content) VALUES (%s,%s,'f.pdf','application/pdf',3,'abc')",
        (doc_id, hashlib.sha256(doc_id.bytes).hexdigest()),
    )
    reviewed = ("tester", NOW) if status != "needs_review" else (None, None)
    conn.execute(
        """INSERT INTO invoices (id, document_id, status, source, fields, min_confidence, seller_tax_id, invoice_number,
               issue_date, currency, net_total, vat_total, gross_total, reviewed_by, reviewed_at)
           VALUES (%s,%s,%s,'text','{}',%s,%s,%s,'2026-11-01','TRY',%s,%s,%s,%s,%s)""",
        (inv_id, doc_id, status, confidence, seller, number or f"N-{inv_id.hex[:8]}", net, vat, gross, *reviewed),
    )
    return inv_id


@pytest.fixture
def conn(dsn: str) -> Any:
    with psycopg.connect(dsn, autocommit=True) as c:
        yield c


def test_migrations_are_idempotent(dsn: str) -> None:
    assert migrate(dsn) == []


def test_approved_invoice_must_add_up(conn: psycopg.Connection[Any]) -> None:
    insert_invoice(conn, status="approved", gross="120.00")  # 100 + 20: fine
    with pytest.raises(errors.CheckViolation, match="approved_is_consistent"):
        insert_invoice(conn, status="approved", gross="125.00")
    with pytest.raises(errors.CheckViolation, match="approved_is_consistent"):
        insert_invoice(conn, status="approved", net=None)
    insert_invoice(
        conn, status="needs_review", gross="125.00"
    )  # a draft may be inconsistent: that is what review is for


def test_money_columns_do_not_round_silently_in_the_wrong_direction(conn: psycopg.Connection[Any]) -> None:
    inv = insert_invoice(conn, net="100.004")
    assert conn.execute("SELECT net_total::text FROM invoices WHERE id = %s", (inv,)).fetchone() == ("100.00",)


def test_finalised_invoices_are_frozen(conn: psycopg.Connection[Any]) -> None:
    inv = insert_invoice(conn, status="approved")
    with pytest.raises(errors.RaiseException, match="frozen"):
        conn.execute("UPDATE invoices SET gross_total = 999 WHERE id = %s", (inv,))
    with pytest.raises(errors.RaiseException, match="frozen"):
        conn.execute("DELETE FROM invoices WHERE id = %s", (inv,))


def test_audit_events_are_append_only(conn: psycopg.Connection[Any]) -> None:
    inv = insert_invoice(conn)
    conn.execute("INSERT INTO invoice_events (invoice_id, kind, actor) VALUES (%s, 'extracted', 'system')", (inv,))
    with pytest.raises(errors.RaiseException, match="append-only"):
        conn.execute("UPDATE invoice_events SET actor = 'mallory'")
    with pytest.raises(errors.RaiseException, match="append-only"):
        conn.execute("DELETE FROM invoice_events")


def test_one_live_invoice_per_seller_and_number(conn: psycopg.Connection[Any]) -> None:
    first = insert_invoice(conn, number="DUP-1")
    with pytest.raises(errors.UniqueViolation, match="invoices_one_live_per_number"):
        insert_invoice(conn, number="DUP-1")
    insert_invoice(conn, number="DUP-1", seller="4690123457")  # another seller may reuse the number
    conn.execute("UPDATE invoices SET status='rejected', reviewed_by='x', reviewed_at=now() WHERE id=%s", (first,))
    insert_invoice(conn, number="DUP-1")  # a rejected one frees the slot for the corrected re-upload


def test_repository_maps_duplicates_to_domain_error(dsn: str, repo: PgInvoiceRepository) -> None:
    svc_repo = MemoryRepo()
    del svc_repo  # (domain-level duplicate handling is unit-tested; here the real index must raise it)
    from dataclasses import replace

    from invoicelens.application.ports import InvoiceRecord

    def record(number: str) -> InvoiceRecord:
        return InvoiceRecord(
            id=uuid4(),
            document_id=uuid4(),
            filename="a.xml",
            mime_type="application/xml",
            status="needs_review",
            source="ubl",
            fields=good_fields(),
            issues=[],
            min_confidence=0.9,
            review_reasons=[],
            raw_text=None,
            version=1,
            claimed_by=None,
            claimed_until=None,
            reviewed_by=None,
            created_at=NOW,
            summary={
                "seller_tax_id": "1234567808",
                "invoice_number": number,
                "issue_date": None,
                "currency": "TRY",
                "net_total": None,
                "vat_total": None,
                "gross_total": None,
            },
        )

    a = record("X-1")
    repo.create(NewDocument("a" * 64, "a.xml", "application/xml", b"1"), a, "system", "extracted", {})
    with pytest.raises(DuplicateInvoice) as exc:
        repo.create(
            NewDocument("b" * 64, "b.xml", "application/xml", b"2"), replace(record("X-1")), "system", "extracted", {}
        )
    assert exc.value.existing_id == a.id
    assert repo.find_by_sha("b" * 64) is None  # the failed insert rolled the document back too


def test_claims_are_exclusive_under_concurrency(
    dsn: str, repo: PgInvoiceRepository, conn: psycopg.Connection[Any]
) -> None:
    """20 reviewers race for 12 invoices: each invoice is handed to exactly one reviewer, nobody blocks."""
    ids = {insert_invoice(conn, confidence=0.3 + i / 100) for i in range(12)}
    barrier = threading.Barrier(20)

    def grab(n: int) -> Any:
        barrier.wait()
        return repo.claim_next(f"reviewer-{n}", 300)

    with ThreadPoolExecutor(20) as pool:
        results = list(pool.map(grab, range(20)))
    claimed = [r for r in results if r is not None]
    assert len(claimed) == 12 and {r.id for r in claimed} == ids
    assert len({r.id for r in claimed}) == 12  # no invoice assigned twice
    assert results.count(None) == 8


def test_claim_order_is_least_confident_first_and_leases_expire(
    repo: PgInvoiceRepository, conn: psycopg.Connection[Any]
) -> None:
    risky = insert_invoice(conn, confidence=0.1)
    insert_invoice(conn, confidence=0.9)
    first = repo.claim_next("ayse", 300)
    assert first is not None and first.id == risky and first.claimed_by == "ayse"
    second = repo.claim_next("can", 300)
    assert second is not None and second.id != risky
    assert repo.claim_next("zeynep", 300) is None  # everything is leased
    conn.execute("UPDATE invoices SET claimed_until = now() - interval '1 second' WHERE id = %s", (risky,))
    again = repo.claim_next("zeynep", 300)
    assert again is not None and again.id == risky and again.claimed_by == "zeynep"


def test_optimistic_lock_allows_exactly_one_concurrent_writer(
    service: InvoiceService, repo: PgInvoiceRepository
) -> None:
    from invoicelens.infrastructure.pg import fields_to_json  # noqa: F401  (import check)

    rec, _ = service.ingest("bad.xml", (_sample("invoice-ubl-bad-totals.xml")), "application/xml")
    barrier = threading.Barrier(8)
    outcomes: list[str] = []

    def edit(n: int) -> None:
        barrier.wait()
        try:
            service.correct(rec.id, rec.version, {"buyer.name": f"Editor {n}"}, f"editor-{n}")
            outcomes.append("ok")
        except VersionConflict:
            outcomes.append("conflict")

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(edit, range(8)))
    assert sorted(outcomes) == ["conflict"] * 7 + ["ok"]
    assert repo.get(rec.id).version == rec.version + 1


def test_vendor_similarity_uses_trigrams(dsn: str, repo: PgInvoiceRepository, conn: psycopg.Connection[Any]) -> None:
    conn.execute("INSERT INTO vendors VALUES ('3290456789', 'Ege Yazilim Hizmetleri A.S.')")
    near = repo.registered_vendor("3290456789", "EGE Yazilim Hizmetleri AS")
    far = repo.registered_vendor("3290456789", "Karadeniz Insaat Ltd.")
    assert near is not None and far is not None and near[1] > 0.6 > 0.4 > far[1]
    assert repo.registered_vendor("1111111111", "x") is None


def test_review_queue_uses_the_partial_index(conn: psycopg.Connection[Any]) -> None:
    for _ in range(40):
        insert_invoice(conn)
    conn.execute(
        """INSERT INTO documents (id, sha256, filename, mime_type, size_bytes, content)
           SELECT gen_random_uuid(), md5(g::text) || md5((g+1)::text), 'f.pdf', 'application/pdf', 3, 'abc' FROM generate_series(1, 5000) g"""
    )
    conn.execute(
        """INSERT INTO invoices (document_id, status, source, fields, min_confidence, reviewed_by, reviewed_at, seller_tax_id,
                  invoice_number, issue_date, currency, net_total, vat_total, gross_total)
           SELECT d.id, 'approved', 'ubl', '{}', 1, 'system', now(), '1234567808', 'BULK-' || d.sha256, '2026-11-01', 'TRY', 100, 20, 120 FROM documents d WHERE NOT EXISTS (SELECT 1 FROM invoices i WHERE i.document_id = d.id)"""
    )
    conn.execute("ANALYZE invoices")
    plan = "\n".join(
        r[0]
        for r in conn.execute(
            "EXPLAIN SELECT id FROM invoices WHERE status = 'needs_review' ORDER BY min_confidence, created_at LIMIT 10"
        )
    )
    assert "invoices_review_queue" in plan and "Sort" not in plan, plan


def _sample(name: str) -> bytes:
    from pathlib import Path

    return (Path(__file__).resolve().parents[1] / "invoicelens" / "samples" / name).read_bytes()


def test_jsonb_roundtrip_preserves_bbox_and_confidence(service: InvoiceService, repo: PgInvoiceRepository) -> None:
    rec, _ = service.ingest("p.png", _sample("invoice-photo.png"), "image/png")
    loaded = repo.get(rec.id)
    g = loaded.fields["gross_total"]
    assert g.confidence == 0.55 and g.bbox is not None and 0 < g.bbox.x < 1
    assert json.loads(json.dumps(g.bbox.as_list())) == g.bbox.as_list()
    assert isinstance(rec, type(loaded))
