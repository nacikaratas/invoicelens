from __future__ import annotations

from io import BytesIO

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from invoicelens.application.ports import ExtractionFailed


class PypdfTextReader:
    def read(self, content: bytes) -> str:
        try:
            reader = PdfReader(BytesIO(content))
            return "\n".join((page.extract_text() or "") for page in reader.pages).strip()
        except (PyPdfError, ValueError, KeyError) as exc:
            raise ExtractionFailed(f"unreadable PDF: {exc}") from exc
