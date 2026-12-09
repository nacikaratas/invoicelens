from __future__ import annotations

import builtins
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg import errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from invoicelens.application.ports import (
    DuplicateInvoice,
    InvalidTransition,
    InvoiceRecord,
    NewDocument,
    NotFound,
    VersionConflict,
)
from invoicelens.domain.fields import BBox, Fields, FieldValue
from invoicelens.domain.validation import Issue

_COLUMNS = """i.id, i.document_id, d.filename, d.mime_type, i.status, i.source, i.fields, i.issues, i.review_reasons,
    i.raw_text, i.min_confidence, i.version, i.claimed_by, i.claimed_until, i.reviewed_by, i.created_at,
    i.seller_tax_id, i.invoice_number, i.issue_date, i.currency, i.net_total, i.vat_total, i.gross_total"""
_FROM = "invoices i JOIN documents d ON d.id = i.document_id"


def fields_to_json(fields: Fields) -> dict[str, Any]:
    return {
        path: {
            "value": fv.value,
            "confidence": fv.confidence,
            "source": fv.source,
            "evidence_text": fv.evidence_text,
            "bbox": fv.bbox.as_list() if fv.bbox else None,
        }
        for path, fv in fields.items()
    }


def fields_from_json(data: dict[str, Any]) -> Fields:
    return {
        path: FieldValue(
            v["value"],
            float(v["confidence"]),
            v["source"],
            v.get("evidence_text"),
            BBox(*v["bbox"]) if v.get("bbox") else None,
        )
        for path, v in data.items()
    }


def _record(row: dict[str, Any]) -> InvoiceRecord:
    summary_keys = (
        "seller_tax_id",
        "invoice_number",
        "issue_date",
        "currency",
        "net_total",
        "vat_total",
        "gross_total",
    )
    return InvoiceRecord(
        id=row["id"],
        document_id=row["document_id"],
        filename=row["filename"],
        mime_type=row["mime_type"],
        status=row["status"],
        source=row["source"],
        fields=fields_from_json(row["fields"]),
        issues=[Issue(i["code"], i["severity"], tuple(i["paths"]), i["message"]) for i in row["issues"]],
        min_confidence=float(row["min_confidence"]),
        review_reasons=row["review_reasons"],
        raw_text=row["raw_text"],
        version=row["version"],
        claimed_by=row["claimed_by"],
        claimed_until=row["claimed_until"],
        reviewed_by=row["reviewed_by"],
        created_at=row["created_at"],
        summary={k: row[k] for k in summary_keys},
    )


def _issues_json(record: InvoiceRecord) -> list[dict[str, Any]]:
    return [
        {"code": i.code, "severity": i.severity, "paths": list(i.paths), "message": i.message} for i in record.issues
    ]


class PgInvoiceRepository:
    def __init__(self, dsn: str, max_size: int = 10) -> None:
        self._pool = ConnectionPool(dsn, min_size=1, max_size=max_size, kwargs={"row_factory": dict_row}, open=True)

    def close(self) -> None:
        self._pool.close()

    @contextmanager
    def _tx(self) -> Iterator[psycopg.Connection[dict[str, Any]]]:
        with self._pool.connection() as conn:
            yield cast("psycopg.Connection[dict[str, Any]]", conn)

    def find_by_sha(self, sha256: str) -> InvoiceRecord | None:
        with self._tx() as conn:
            row = conn.execute(f"SELECT {_COLUMNS} FROM {_FROM} WHERE d.sha256 = %s", (sha256,)).fetchone()
        return _record(row) if row else None

    def create(self, doc: NewDocument, record: InvoiceRecord, actor: str, event: str, detail: dict[str, Any]) -> None:
        s = record.summary
        try:
            with self._tx() as conn:
                conn.execute(
                    "INSERT INTO documents (id, sha256, filename, mime_type, size_bytes, content) VALUES (%s,%s,%s,%s,%s,%s)",
                    (record.document_id, doc.sha256, doc.filename, doc.mime_type, len(doc.content), doc.content),
                )
                conn.execute(
                    """INSERT INTO invoices (id, document_id, status, source, fields, issues, review_reasons, raw_text, min_confidence,
                           seller_tax_id, invoice_number, issue_date, currency, net_total, vat_total, gross_total, reviewed_by, reviewed_at)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, CASE WHEN %s <> 'needs_review' THEN now() END)""",
                    (
                        record.id,
                        record.document_id,
                        record.status,
                        record.source,
                        Jsonb(fields_to_json(record.fields)),
                        Jsonb(_issues_json(record)),
                        Jsonb(record.review_reasons),
                        record.raw_text,
                        record.min_confidence,
                        s["seller_tax_id"],
                        s["invoice_number"],
                        s["issue_date"],
                        s["currency"],
                        s["net_total"],
                        s["vat_total"],
                        s["gross_total"],
                        record.reviewed_by,
                        record.status,
                    ),
                )
                self._event(conn, record.id, event, actor, detail)
                if record.status == "approved":
                    self._event(conn, record.id, "approved", actor, {"auto": True})
        except errors.UniqueViolation as exc:
            if "documents_sha256_key" in str(exc):
                raise  # a concurrent identical upload: the caller retries via find_by_sha
            raise DuplicateInvoice(self._existing_for(s["seller_tax_id"], s["invoice_number"])) from exc

    def _existing_for(self, tax_id: str | None, number: str | None) -> UUID | None:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT id FROM invoices WHERE seller_tax_id = %s AND invoice_number = %s AND status <> 'rejected'",
                (tax_id, number),
            ).fetchone()
        return row["id"] if row else None

    def get(self, invoice_id: UUID) -> InvoiceRecord:
        with self._tx() as conn:
            row = conn.execute(f"SELECT {_COLUMNS} FROM {_FROM} WHERE i.id = %s", (invoice_id,)).fetchone()
        if row is None:
            raise NotFound(str(invoice_id))
        return _record(row)

    def update(
        self, record: InvoiceRecord, expected_version: int, actor: str, event: str, detail: dict[str, Any]
    ) -> InvoiceRecord:
        s = record.summary
        try:
            with self._tx() as conn:
                cur = conn.execute(
                    """UPDATE invoices SET status=%s, fields=%s, issues=%s, review_reasons=%s, min_confidence=%s,
                           seller_tax_id=%s, invoice_number=%s, issue_date=%s, currency=%s, net_total=%s, vat_total=%s, gross_total=%s,
                           claimed_by=%s, claimed_until=%s, reviewed_by=%s,
                           reviewed_at = CASE WHEN %s <> 'needs_review' THEN now() END,
                           version = version + 1, updated_at = now()
                       WHERE id = %s AND version = %s""",
                    (
                        record.status,
                        Jsonb(fields_to_json(record.fields)),
                        Jsonb(_issues_json(record)),
                        Jsonb(record.review_reasons),
                        record.min_confidence,
                        s["seller_tax_id"],
                        s["invoice_number"],
                        s["issue_date"],
                        s["currency"],
                        s["net_total"],
                        s["vat_total"],
                        s["gross_total"],
                        record.claimed_by,
                        record.claimed_until,
                        record.reviewed_by,
                        record.status,
                        record.id,
                        expected_version,
                    ),
                )
                if cur.rowcount == 0:
                    exists = conn.execute("SELECT 1 FROM invoices WHERE id = %s", (record.id,)).fetchone()
                    raise VersionConflict(str(record.id)) if exists else NotFound(str(record.id))
                self._event(conn, record.id, event, actor, detail)
        except errors.UniqueViolation as exc:
            raise DuplicateInvoice(self._existing_for(s["seller_tax_id"], s["invoice_number"])) from exc
        except (errors.CheckViolation, errors.RaiseException) as exc:
            raise InvalidTransition(str(exc).splitlines()[0]) from exc
        return self.get(record.id)

    def list_invoices(self, status: str | None, limit: int) -> list[InvoiceRecord]:
        where = "WHERE i.status = %s" if status else ""
        order = "i.min_confidence, i.created_at" if status == "needs_review" else "i.created_at DESC"
        params: tuple[Any, ...] = (status, limit) if status else (limit,)
        with self._tx() as conn:
            rows = conn.execute(f"SELECT {_COLUMNS} FROM {_FROM} {where} ORDER BY {order} LIMIT %s", params).fetchall()
        return [_record(r) for r in rows]

    def claim_next(self, reviewer: str, lease_seconds: int) -> InvoiceRecord | None:
        """Hands each reviewer a different invoice: FOR UPDATE SKIP LOCKED never blocks on, or double-assigns, a row."""
        with self._tx() as conn:
            row = conn.execute(
                """UPDATE invoices SET claimed_by = %s, claimed_until = now() + make_interval(secs => %s), version = version + 1
                   WHERE id = (
                       SELECT id FROM invoices
                       WHERE status = 'needs_review' AND (claimed_until IS NULL OR claimed_until < now() OR claimed_by = %s)
                       ORDER BY min_confidence, created_at
                       FOR UPDATE SKIP LOCKED
                       LIMIT 1)
                   RETURNING id""",
                (reviewer, lease_seconds, reviewer),
            ).fetchone()
            if row is None:
                return None
            self._event(conn, row["id"], "claimed", reviewer, {"lease_seconds": lease_seconds})
        return self.get(row["id"])

    def document(self, invoice_id: UUID) -> tuple[bytes, str]:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT d.content, d.mime_type FROM invoices i JOIN documents d ON d.id = i.document_id WHERE i.id = %s",
                (invoice_id,),
            ).fetchone()
        if row is None:
            raise NotFound(str(invoice_id))
        return bytes(row["content"]), row["mime_type"]

    def registered_vendor(self, tax_id: str, name: str) -> tuple[str, float] | None:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT name, similarity(name, %s) AS sim FROM vendors WHERE tax_id = %s", (name, tax_id)
            ).fetchone()
        return (row["name"], float(row["sim"])) if row else None

    def events(self, invoice_id: UUID) -> builtins.list[dict[str, Any]]:
        with self._tx() as conn:
            return conn.execute(
                "SELECT kind, actor, detail, at FROM invoice_events WHERE invoice_id = %s ORDER BY id", (invoice_id,)
            ).fetchall()

    def stats(self) -> dict[str, Any]:
        with self._tx() as conn:
            counts = {
                r["status"]: r["n"]
                for r in conn.execute("SELECT status, count(*) AS n FROM invoices GROUP BY status").fetchall()
            }
            auto = conn.execute(
                "SELECT count(*) AS n FROM invoices WHERE status = 'approved' AND reviewed_by = 'system'"
            ).fetchone()
            corrections = conn.execute("SELECT count(*) AS n FROM invoice_events WHERE kind = 'corrected'").fetchone()
        assert auto is not None and corrections is not None
        total = sum(counts.values())
        return {
            "total": total,
            "needs_review": counts.get("needs_review", 0),
            "approved": counts.get("approved", 0),
            "rejected": counts.get("rejected", 0),
            "auto_approved": auto["n"],
            "straight_through_rate": round(auto["n"] / total, 3) if total else 0.0,
            "human_corrections": corrections["n"],
        }

    @staticmethod
    def _event(
        conn: psycopg.Connection[dict[str, Any]], invoice_id: UUID, kind: str, actor: str, detail: dict[str, Any]
    ) -> None:
        conn.execute(
            "INSERT INTO invoice_events (invoice_id, kind, actor, detail) VALUES (%s,%s,%s,%s)",
            (invoice_id, kind, actor, Jsonb(detail)),
        )
