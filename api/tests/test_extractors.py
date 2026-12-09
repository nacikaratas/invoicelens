from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from invoicelens.application.ports import ExtractionFailed, UnsupportedDocument
from invoicelens.infrastructure.heuristic import AMBIGUOUS, extract_text_fields
from invoicelens.infrastructure.llm import OpenAICompatibleExtractor, ReplayImageExtractor, parse_model_json
from invoicelens.infrastructure.pdf_text import PypdfTextReader
from invoicelens.infrastructure.ubl import parse_ubl

SAMPLES = Path(__file__).resolve().parents[1] / "invoicelens" / "samples"

TR_TEXT = """FATURA
Fatura No: ABC2026000000123
Fatura Tarihi: 18.11.2026
Para Birimi: TL
Satıcı: Örnek Ticaret A.Ş.
Satıcı VKN: 1234567808
Alıcı: Ledgerline Teknoloji A.S.
Alıcı VKN: 9876543217
Açıklama Adet Birim Fiyat KDV % Tutar
Kağıt (koli) 10 125,00 20 1.250,00
Ara Toplam: 1.250,00
KDV: 250,00
Genel Toplam: 1.500,00 TL
"""


# ---- UBL -----------------------------------------------------------------------------------------------------


def test_ubl_parses_full_invoice() -> None:
    fields, text = parse_ubl((SAMPLES / "invoice-ubl-clean.xml").read_bytes())
    assert fields["invoice_number"].value == "ANK2026000001101"
    assert fields["seller.tax_id"].value == "1234567808"
    assert fields["gross_total"].value == "3660.00" and fields["vat_total"].value == "610.00"
    assert fields["lines.1.description"].value == "Toner cartridge"
    assert fields["lines.1.vat_rate"].value == "20"
    assert all(f.confidence == 1.0 and f.source == "ubl" for f in fields.values())
    assert "net_total: 3050.00" in text


def test_ubl_rejects_non_invoice_and_malformed_xml() -> None:
    with pytest.raises(UnsupportedDocument):
        parse_ubl(b"<?xml version='1.0'?><Order xmlns='urn:x'/>")
    with pytest.raises(ExtractionFailed):
        parse_ubl(b"<Invoice><unclosed>")


def test_ubl_blocks_entity_expansion_attacks() -> None:
    bomb = b"""<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]><lolz>&b;</lolz>"""
    with pytest.raises(ExtractionFailed):
        parse_ubl(bomb)


def test_ubl_blocks_external_entities() -> None:
    xxe = b"""<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><Invoice>&e;</Invoice>"""
    with pytest.raises(ExtractionFailed):
        parse_ubl(xxe)


# ---- rule-based text -----------------------------------------------------------------------------------------


def test_heuristic_reads_turkish_labels_and_number_formats() -> None:
    f = extract_text_fields(TR_TEXT)
    assert f["invoice_number"].value == "ABC2026000000123"
    assert f["issue_date"].value == "18.11.2026"
    assert f["currency"].value == "TRY"  # TL -> TRY
    assert f["seller.name"].value == "Örnek Ticaret A.Ş."
    assert f["seller.tax_id"].value == "1234567808"
    assert f["gross_total"].value == "1.500,00"
    assert f["lines.0.description"].value == "Kağıt (koli)"
    assert f["lines.0.unit_price"].value == "125,00"


def test_heuristic_header_row_is_not_a_line_item() -> None:
    assert "lines.1.description" not in extract_text_fields(TR_TEXT)


def test_heuristic_conflicting_candidates_lower_confidence() -> None:
    f = extract_text_fields("Total: 100.00\nTotal: 120.00\n")
    assert f["gross_total"].value == "120.00" and f["gross_total"].confidence == AMBIGUOUS


def test_heuristic_ignores_unrelated_text() -> None:
    assert extract_text_fields("Dear customer, thank you for your order.") == {}


def test_pdf_roundtrip_through_real_pdf() -> None:
    text = PypdfTextReader().read((SAMPLES / "invoice-pdf-clean.pdf").read_bytes())
    f = extract_text_fields(text)
    assert f["seller.tax_id"].value == "3290456789" and f["gross_total"].value == "9000.00"


def test_unreadable_pdf() -> None:
    with pytest.raises(ExtractionFailed):
        PypdfTextReader().read(b"%PDF-1.7 this is not really a pdf")


# ---- LLM output handling -------------------------------------------------------------------------------------


def test_model_json_is_sanitised() -> None:
    raw = """```json
    {"fields": {"invoice_number": {"value": "A1", "confidence": 1.7},
                "seller.name": {"value": "ACME", "confidence": "high"},
                "evil.path": {"value": "x", "confidence": 1},
                "gross_total": {"value": "", "confidence": 1},
                "net_total": {"value": 100, "confidence": 0.8, "bbox": [0.1, 0.2, 0.3, 0.1]},
                "vat_total": {"value": "20", "confidence": 0.8, "bbox": [0.9, 0.9, 0.9, 0.9]}}}
    ```"""
    f = parse_model_json(raw, "vision")
    assert set(f) == {"invoice_number", "seller.name", "net_total", "vat_total"}  # unknown path and empty value dropped
    assert f["invoice_number"].confidence == 1.0  # clamped
    assert f["seller.name"].confidence == 0.5  # non-numeric -> neutral
    assert f["net_total"].value == "100" and f["net_total"].bbox is not None
    assert f["vat_total"].bbox is None  # box falls outside the image: ignored


@pytest.mark.parametrize("raw", ["not json", "[]", '{"nope": 1}'])
def test_model_garbage_is_a_clean_failure(raw: str) -> None:
    with pytest.raises(ExtractionFailed):
        parse_model_json(raw, "text")


def _mock_llm(content: str, status: int = 200) -> tuple[OpenAICompatibleExtractor, list[dict[str, object]]]:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"auth": request.headers.get("authorization"), "body": json.loads(request.content)})
        return httpx.Response(status, json={"choices": [{"message": {"content": content}}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return OpenAICompatibleExtractor("https://llm.example/v1", "k3y", "m", client=client), seen


def test_openai_extractor_sends_image_as_data_uri() -> None:
    llm, seen = _mock_llm('{"fields": {"invoice_number": {"value": "Z9", "confidence": 0.9}}}')
    fields = llm.extract_image(b"\x89PNGdata", "image/png")
    assert fields["invoice_number"].value == "Z9" and fields["invoice_number"].source == "vision"
    body = seen[0]["body"]
    assert isinstance(body, dict) and body["temperature"] == 0
    content = body["messages"][1]["content"]
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert seen[0]["auth"] == "Bearer k3y"


def test_openai_extractor_http_error_is_extraction_failure() -> None:
    llm, _ = _mock_llm("{}", status=500)
    with pytest.raises(ExtractionFailed):
        llm.extract_text("some invoice text")


def test_replay_recognises_sample_and_refuses_unknown() -> None:
    replay = ReplayImageExtractor.from_file(SAMPLES / "recordings.json")
    fields = replay.extract_image((SAMPLES / "invoice-photo.png").read_bytes(), "image/png")
    assert fields["gross_total"].confidence == 0.55 and fields["gross_total"].bbox is not None
    with pytest.raises(ExtractionFailed):
        replay.extract_image(b"another photo", "image/png")
