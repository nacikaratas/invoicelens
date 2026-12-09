"""Loads the bundled sample invoices (and a vendor master) so a fresh stack has something to review."""

from __future__ import annotations

import contextlib
from pathlib import Path

import psycopg

from invoicelens.application.ports import DuplicateInvoice, ExtractionFailed, UnsupportedDocument
from invoicelens.application.service import InvoiceService
from invoicelens.interface.api import sniff_mime

VENDORS = {
    "1234567808": "Anadolu Kirtasiye Ltd. Sti.",
    "4690123457": "Marmara Lojistik A.S.",
    "3290456789": "Ege Yazilim Hizmetleri A.S.",
}


def seed_vendors(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        for tax_id, name in VENDORS.items():
            conn.execute("INSERT INTO vendors (tax_id, name) VALUES (%s, %s) ON CONFLICT DO NOTHING", (tax_id, name))


def load_samples(service: InvoiceService, directory: Path) -> int:
    loaded = 0
    for path in sorted(p for p in directory.iterdir() if p.suffix.lower() in (".pdf", ".png", ".jpg", ".xml")):
        content = path.read_bytes()
        mime = sniff_mime(content)
        if mime is None:
            continue
        with contextlib.suppress(DuplicateInvoice, ExtractionFailed, UnsupportedDocument):
            _, created = service.ingest(path.name, content, mime)
            loaded += int(created)
    return loaded
