"""LLM extractors over any OpenAI-compatible endpoint (Gemini, Groq, Ollama, OpenAI) plus an offline replay.

The model is asked for field values with a self-reported confidence and, for photos, a bounding box. Its output is
untrusted input: unknown paths are dropped, confidences are clamped, and every value is re-checked by the
deterministic validation rules afterwards.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import httpx

from invoicelens.application.ports import ExtractionFailed
from invoicelens.domain.fields import BBox, Fields, FieldValue, Source, is_known_path

SYSTEM_PROMPT = """You extract structured data from invoices (Turkish e-Fatura/e-Arsiv or international).
Reply with ONE JSON object, no prose: {"fields": {<path>: {"value": <string>, "confidence": <0..1>, "bbox": [x, y, w, h] | null}}}.
Paths: invoice_number, issue_date (YYYY-MM-DD), currency (ISO 4217), seller.name, seller.tax_id, buyer.name, buyer.tax_id,
net_total, vat_total, gross_total, and per line lines.<n>.description / quantity / unit_price / vat_rate (percent) / total (n from 0).
Amounts are plain decimals with a dot ("1250.00"), tax ids are digits only.
confidence is how sure you are the value is exactly what is printed; use a LOW value when text is blurry, cut off or ambiguous.
bbox is the normalised (0..1) rectangle of the value on the image, or null. Never invent a value: omit the field instead."""


def parse_model_json(raw: str, source: Source) -> Fields:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ExtractionFailed(f"model did not return JSON: {exc}") from exc
    raw_fields = payload.get("fields") if isinstance(payload, dict) else None
    if not isinstance(raw_fields, dict):
        raise ExtractionFailed("model JSON has no 'fields' object")
    out: Fields = {}
    for path, item in raw_fields.items():
        if not is_known_path(path) or not isinstance(item, dict) or item.get("value") in (None, ""):
            continue
        conf = item.get("confidence", 0.5)
        confidence = min(1.0, max(0.0, float(conf))) if isinstance(conf, int | float) else 0.5
        out[path] = FieldValue(str(item["value"]).strip(), confidence, source, None, _bbox(item.get("bbox")))
    return out


def _bbox(raw: Any) -> BBox | None:
    if not (isinstance(raw, list) and len(raw) == 4 and all(isinstance(v, int | float) for v in raw)):
        return None
    x, y, w, h = (float(v) for v in raw)
    if not (0 <= x and 0 <= y and 0 < w and 0 < h and x + w <= 1.001 and y + h <= 1.001):
        return None
    return BBox(x, y, w, h)


class OpenAICompatibleExtractor:
    def __init__(
        self, base_url: str, api_key: str, model: str, timeout: float = 60.0, client: httpx.Client | None = None
    ) -> None:
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = client or httpx.Client(timeout=timeout)

    def extract_text(self, text: str) -> Fields:
        content: list[dict[str, Any]] = [{"type": "text", "text": f"Invoice text:\n\n{text[:20_000]}"}]
        return parse_model_json(self._complete(content), "text")

    def extract_image(self, content: bytes, mime: str) -> Fields:
        data_uri = f"data:{mime};base64,{base64.b64encode(content).decode()}"
        parts: list[dict[str, Any]] = [
            {"type": "text", "text": "Extract this invoice."},
            {"type": "image_url", "image_url": {"url": data_uri}},
        ]
        return parse_model_json(self._complete(parts), "vision")

    def _complete(self, user_content: list[dict[str, Any]]) -> str:
        body = {
            "model": self._model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user_content}],
        }
        try:
            response = self._client.post(self._url, json=body, headers=self._headers)
            response.raise_for_status()
            return str(response.json()["choices"][0]["message"]["content"])
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
            raise ExtractionFailed(f"LLM request failed: {exc}") from exc


class ReplayImageExtractor:
    """Offline stand-in for a vision model: returns a recorded response for known sample images (matched by sha256).

    Recordings are hand-authored to look like real model output, including a misread digit and a low-confidence
    amount, so the review flow can be demonstrated without an API key. It is a demo fixture, not a benchmark.
    """

    def __init__(self, recordings: dict[str, str]) -> None:
        self._recordings = recordings

    @classmethod
    def from_file(cls, path: Path) -> ReplayImageExtractor:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        return cls({sha: json.dumps(resp) for sha, resp in data.items()})

    def extract_image(self, content: bytes, mime: str) -> Fields:
        recorded = self._recordings.get(hashlib.sha256(content).hexdigest())
        if recorded is None:
            raise ExtractionFailed(
                "offline mode only recognises the bundled sample photos; set EXTRACTOR=openai for real ones"
            )
        return parse_model_json(recorded, "vision")
