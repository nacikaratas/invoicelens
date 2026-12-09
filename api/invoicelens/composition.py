"""Composition root: the only place that knows which adapters are wired to which ports."""

from __future__ import annotations

from pathlib import Path

from invoicelens.application.pipeline import ExtractionPipeline
from invoicelens.application.service import InvoiceService
from invoicelens.config import Settings
from invoicelens.infrastructure.heuristic import extract_text_fields
from invoicelens.infrastructure.llm import OpenAICompatibleExtractor, ReplayImageExtractor
from invoicelens.infrastructure.pdf_text import PypdfTextReader
from invoicelens.infrastructure.pg import PgInvoiceRepository
from invoicelens.infrastructure.ubl import parse_ubl

SAMPLES_DIR = Path(__file__).resolve().parent / "samples"


class _UblReader:
    def read(self, content: bytes):  # type: ignore[no-untyped-def]
        return parse_ubl(content)


class _HeuristicText:
    def extract_text(self, text: str):  # type: ignore[no-untyped-def]
        return extract_text_fields(text)


def build_pipeline(settings: Settings) -> ExtractionPipeline:
    if settings.extractor == "openai":
        llm = OpenAICompatibleExtractor(
            settings.llm_base_url,
            settings.llm_api_key.get_secret_value(),
            settings.llm_model,
            settings.llm_timeout_seconds,
        )
        return ExtractionPipeline(_UblReader(), PypdfTextReader(), llm, llm)
    replay = ReplayImageExtractor.from_file(SAMPLES_DIR / "recordings.json")
    return ExtractionPipeline(_UblReader(), PypdfTextReader(), _HeuristicText(), replay)


def build_service(settings: Settings) -> tuple[InvoiceService, PgInvoiceRepository]:
    repo = PgInvoiceRepository(settings.database_url)
    service = InvoiceService(repo, build_pipeline(settings), auto_approve=settings.auto_approve)
    return service, repo
