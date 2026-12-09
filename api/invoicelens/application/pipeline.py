"""Chooses the extraction route for a document type. Pure orchestration over ports."""

from __future__ import annotations

from invoicelens.application.ports import (
    Extraction,
    ExtractionFailed,
    ImageExtractor,
    PdfTextReader,
    TextExtractor,
    UnsupportedDocument,
    XmlInvoiceReader,
)
from invoicelens.domain.fields import Fields


class ExtractionPipeline:
    def __init__(
        self,
        xml_reader: XmlInvoiceReader,
        pdf_reader: PdfTextReader,
        text_extractor: TextExtractor,
        image_extractor: ImageExtractor | None,
    ) -> None:
        self._xml = xml_reader
        self._pdf = pdf_reader
        self._text = text_extractor
        self._image = image_extractor

    def run(self, content: bytes, mime: str) -> Extraction:
        if mime == "application/xml":
            fields, text = self._xml.read(content)
            return Extraction(fields, "ubl", text)
        if mime == "application/pdf":
            text = self._pdf.read(content)
            if not text:
                raise UnsupportedDocument(
                    "this PDF has no text layer (a scan); upload it as a PNG or JPEG photo instead"
                )
            return Extraction(self._require(self._text.extract_text(text)), "text", text)
        if mime in ("image/png", "image/jpeg"):
            if self._image is None:
                raise UnsupportedDocument("reading photos needs a vision provider; set EXTRACTOR=openai (see README)")
            return Extraction(self._require(self._image.extract_image(content, mime)), "vision", None)
        raise UnsupportedDocument(f"unsupported file type {mime}")

    @staticmethod
    def _require(fields: Fields) -> Fields:
        if not fields:
            raise ExtractionFailed("no invoice fields could be read from the document")
        return fields
