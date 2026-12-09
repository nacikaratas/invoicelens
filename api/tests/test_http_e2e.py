"""The whole product through its HTTP API, on real PostgreSQL, with the bundled sample invoices."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from invoicelens.demo import seed_vendors

pytestmark = pytest.mark.integration
SAMPLES = Path(__file__).resolve().parents[1] / "invoicelens" / "samples"


@pytest.fixture(autouse=True)
def _vendors(dsn: str, _clean: None) -> None:
    seed_vendors(dsn)


def upload(client: TestClient, name: str, content: bytes | None = None, ctype: str = "application/octet-stream") -> Any:
    data = content if content is not None else (SAMPLES / name).read_bytes()
    return client.post("/invoices", files={"file": (name, data, ctype)})


def test_clean_ubl_is_straight_through(client: TestClient) -> None:
    r = upload(client, "invoice-ubl-clean.xml")
    assert r.status_code == 201
    inv = r.json()["invoice"]
    assert inv["status"] == "approved" and inv["reviewed_by"] == "system" and inv["gross_total"] == "3660.00"
    assert inv["issues"] == [] and inv["fields"]["seller.tax_id"]["value"] == "1234567808"


def test_ubl_with_wrong_total_waits_for_a_human(client: TestClient) -> None:
    inv = upload(client, "invoice-ubl-bad-totals.xml").json()["invoice"]
    assert inv["status"] == "needs_review"
    issue = inv["issues"][0]
    assert issue["code"] == "gross_total_mismatch" and "gross_total" in issue["paths"]
    gross = inv["fields"]["gross_total"]
    assert gross["confidence"] == 1.0 and gross["effective_confidence"] == 0.3 and gross["needs_attention"]


def test_pdf_text_layer_clean_and_vendor_mismatch(client: TestClient) -> None:
    clean = upload(client, "invoice-pdf-clean.pdf").json()["invoice"]
    assert (
        clean["status"] == "approved"
        and clean["source"] == "text"
        and clean["fields"]["gross_total"]["value"] == "9000.00"
    )
    mismatch = upload(client, "invoice-pdf-name-mismatch.pdf").json()["invoice"]
    assert mismatch["status"] == "needs_review"
    assert [i["code"] for i in mismatch["issues"]] == ["vendor_name_mismatch"]
    assert "Ege Yazilim" in mismatch["issues"][0]["message"]


def test_photo_review_flow_end_to_end(client: TestClient) -> None:
    r = upload(client, "invoice-photo.png")
    inv = r.json()["invoice"]
    assert inv["status"] == "needs_review" and inv["source"] == "vision" and inv["min_confidence"] == 0.3
    assert [i["code"] for i in inv["issues"]] == ["invalid_tax_id"]
    assert inv["fields"]["gross_total"]["bbox"] is not None  # the UI highlights it on the image
    assert inv["fields"]["gross_total"]["needs_attention"]

    img = client.get(f"/invoices/{inv['id']}/document")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png" and img.content.startswith(b"\x89PNG")

    # approving with an unresolved checksum error is refused
    refused = client.post(f"/invoices/{inv['id']}/approve", json={"version": inv["version"], "reviewer": "ayse"})
    assert refused.status_code == 422 and refused.json()["error"] == "invalid_transition"

    fixed = client.patch(
        f"/invoices/{inv['id']}",
        json={"version": inv["version"], "reviewer": "ayse", "corrections": {"seller.tax_id": "1234567808"}},
    )
    assert fixed.status_code == 200 and fixed.json()["issues"] == []
    stale = client.patch(
        f"/invoices/{inv['id']}",
        json={"version": inv["version"], "reviewer": "can", "corrections": {"buyer.name": "Y"}},
    )
    assert stale.status_code == 409 and stale.json()["error"] == "version_conflict"

    done = client.post(f"/invoices/{inv['id']}/approve", json={"version": fixed.json()["version"], "reviewer": "ayse"})
    assert done.status_code == 200 and done.json()["status"] == "approved"

    trail = client.get(f"/invoices/{inv['id']}/events").json()
    assert [e["kind"] for e in trail] == ["extracted", "corrected", "approved"]
    assert trail[1]["detail"]["changes"]["seller.tax_id"] == {"old": "1234567806", "new": "1234567808"}


def test_reupload_duplicate_and_conflicting_number(client: TestClient) -> None:
    first = upload(client, "invoice-ubl-clean.xml")
    again = upload(client, "invoice-ubl-clean.xml")
    assert again.status_code == 200 and again.json()["created"] is False
    assert again.json()["invoice"]["id"] == first.json()["invoice"]["id"]
    altered = (
        (SAMPLES / "invoice-ubl-clean.xml").read_bytes().replace(b"1250.00", b"1250.00 ")
    )  # different bytes, same invoice
    dup = upload(client, "copy.xml", altered)
    assert dup.status_code == 409 and dup.json()["error"] == "duplicate_invoice"
    assert dup.json()["existing_id"] == first.json()["invoice"]["id"]


def test_reject_frees_the_number_for_a_corrected_upload(client: TestClient) -> None:
    bad = upload(client, "invoice-ubl-bad-totals.xml").json()["invoice"]
    rejected = client.post(
        f"/invoices/{bad['id']}/reject", json={"version": bad["version"], "reviewer": "ayse", "reason": "wrong total"}
    )
    assert rejected.json()["status"] == "rejected"
    fixed = (SAMPLES / "invoice-ubl-bad-totals.xml").read_bytes().replace(b"10500.00", b"10200.00")
    r = upload(client, "fixed.xml", fixed)
    assert r.status_code == 201 and r.json()["invoice"]["status"] == "approved"


def test_review_queue_endpoints(client: TestClient) -> None:
    for name in ("invoice-ubl-bad-totals.xml", "invoice-photo.png", "invoice-ubl-clean.xml"):
        upload(client, name)
    queue = client.get("/invoices", params={"status": "needs_review"}).json()
    assert [q["min_confidence"] for q in queue] == sorted(q["min_confidence"] for q in queue) and len(queue) == 2
    first = client.post("/review/claim", json={"reviewer": "ayse"}).json()
    second = client.post("/review/claim", json={"reviewer": "can"}).json()
    assert first["id"] != second["id"] and first["claimed_by"] == "ayse"
    assert client.post("/review/claim", json={"reviewer": "zeynep"}).json() is None
    # a claimed invoice cannot be edited by someone else
    blocked = client.patch(
        f"/invoices/{first['id']}",
        json={"version": first["version"], "reviewer": "can", "corrections": {"buyer.name": "X"}},
    )
    assert blocked.status_code == 422 and "being reviewed by ayse" in blocked.json()["message"]
    stats = client.get("/stats").json()
    assert stats["total"] == 3 and stats["auto_approved"] == 1 and stats["needs_review"] == 2


def test_bad_inputs_are_explained(client: TestClient) -> None:
    assert upload(client, "notes.txt", b"hello world").status_code == 415
    assert upload(client, "x.xml", b"<?xml version='1.0'?><Order xmlns='urn:x'/>").status_code == 415
    bomb = b'<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><Invoice>&b;</Invoice>'
    assert upload(client, "bomb.xml", bomb).status_code == 422
    assert client.get("/invoices/00000000-0000-0000-0000-000000000000").status_code == 404
    assert client.get("/invoices", params={"status": "bogus"}).status_code == 422
    assert upload(client, "scan.pdf", b"%PDF-1.4 broken").status_code == 422


def test_photo_without_recording_is_refused_in_offline_mode(client: TestClient) -> None:
    r = upload(client, "other.png", b"\x89PNG\r\n\x1a\n" + b"x" * 100)
    assert r.status_code == 422 and "offline mode" in r.json()["message"]


def test_openapi_documents_the_api(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    assert {"/invoices", "/invoices/{invoice_id}", "/review/claim"} <= set(spec["paths"])
