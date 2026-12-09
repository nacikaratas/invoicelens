"""Regenerates the bundled sample invoices in invoicelens/samples/ (committed, so users never need to run this).

    python tools/make_samples.py

The photo is drawn with Pillow so the exact pixel position of every printed value is known; the recorded 'model
output' for it (recordings.json) uses those real boxes. The recording is hand-authored to behave like a real vision
model on a poor photo: one digit of the VKN misread, and the blurry grand total reported with low confidence.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from fpdf import FPDF
from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = Path(__file__).resolve().parents[1] / "invoicelens" / "samples"
BUYER = ("Ledgerline Teknoloji A.S.", "9876543217")

UBL_HEAD = """<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
         xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
         xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
  <cbc:UBLVersionID>2.1</cbc:UBLVersionID>
  <cbc:CustomizationID>TR1.2</cbc:CustomizationID>
  <cbc:ID>{number}</cbc:ID>
  <cbc:IssueDate>{date}</cbc:IssueDate>
  <cbc:InvoiceTypeCode>SATIS</cbc:InvoiceTypeCode>
  <cbc:DocumentCurrencyCode>TRY</cbc:DocumentCurrencyCode>
  <cac:AccountingSupplierParty><cac:Party>
    <cac:PartyIdentification><cbc:ID schemeID="VKN">{seller_vkn}</cbc:ID></cac:PartyIdentification>
    <cac:PartyName><cbc:Name>{seller}</cbc:Name></cac:PartyName>
  </cac:Party></cac:AccountingSupplierParty>
  <cac:AccountingCustomerParty><cac:Party>
    <cac:PartyIdentification><cbc:ID schemeID="VKN">{buyer_vkn}</cbc:ID></cac:PartyIdentification>
    <cac:PartyName><cbc:Name>{buyer}</cbc:Name></cac:PartyName>
  </cac:Party></cac:AccountingCustomerParty>
  <cac:TaxTotal><cbc:TaxAmount currencyID="TRY">{vat}</cbc:TaxAmount></cac:TaxTotal>
  <cac:LegalMonetaryTotal>
    <cbc:LineExtensionAmount currencyID="TRY">{net}</cbc:LineExtensionAmount>
    <cbc:TaxExclusiveAmount currencyID="TRY">{net}</cbc:TaxExclusiveAmount>
    <cbc:TaxInclusiveAmount currencyID="TRY">{gross}</cbc:TaxInclusiveAmount>
    <cbc:PayableAmount currencyID="TRY">{gross}</cbc:PayableAmount>
  </cac:LegalMonetaryTotal>
{lines}</Invoice>
"""
UBL_LINE = """  <cac:InvoiceLine>
    <cbc:ID>{n}</cbc:ID>
    <cbc:InvoicedQuantity unitCode="C62">{qty}</cbc:InvoicedQuantity>
    <cbc:LineExtensionAmount currencyID="TRY">{total}</cbc:LineExtensionAmount>
    <cac:TaxTotal><cbc:TaxAmount currencyID="TRY">{tax}</cbc:TaxAmount>
      <cac:TaxSubtotal><cbc:TaxAmount currencyID="TRY">{tax}</cbc:TaxAmount><cbc:Percent>{vat_rate}</cbc:Percent></cac:TaxSubtotal>
    </cac:TaxTotal>
    <cac:Item><cbc:Name>{desc}</cbc:Name></cac:Item>
    <cac:Price><cbc:PriceAmount currencyID="TRY">{price}</cbc:PriceAmount></cac:Price>
  </cac:InvoiceLine>
"""


def ubl(
    name: str,
    number: str,
    date: str,
    seller: str,
    vkn: str,
    lines: list[tuple[str, str, str, str, str]],
    net: str,
    vat: str,
    gross: str,
) -> None:
    body = "".join(
        UBL_LINE.format(n=i + 1, desc=d, qty=q, price=p, vat_rate=r, total=t, tax=f"{float(t) * float(r) / 100:.2f}")
        for i, (d, q, p, r, t) in enumerate(lines)
    )
    xml = UBL_HEAD.format(
        number=number,
        date=date,
        seller=seller,
        seller_vkn=vkn,
        buyer=BUYER[0],
        buyer_vkn=BUYER[1],
        net=net,
        vat=vat,
        gross=gross,
        lines=body,
    )
    (OUT / name).write_text(xml, encoding="utf-8")


def pdf(
    name: str,
    number: str,
    date: str,
    seller: str,
    vkn: str,
    lines: list[tuple[str, str, str, str, str]],
    net: str,
    vat: str,
    gross: str,
) -> None:
    doc = FPDF()
    doc.add_page()
    doc.set_font("Helvetica", "B", 16)
    doc.cell(0, 10, "INVOICE / FATURA", new_x="LMARGIN", new_y="NEXT")
    doc.set_font("Courier", "", 10)
    rows = [
        f"Invoice No: {number}",
        f"Date: {date}",
        "Currency: TRY",
        f"Seller: {seller}",
        f"Seller VKN: {vkn}",
        f"Buyer: {BUYER[0]}",
        f"Buyer VKN: {BUYER[1]}",
        "",
        "Description  Qty  Unit Price  VAT %  Total",
        *[f"{d}  {q}  {p}  {r}  {t}" for d, q, p, r, t in lines],
        "",
        f"Subtotal: {net}",
        f"VAT: {vat}",
        f"Total: {gross}",
    ]
    for row in rows:
        doc.cell(0, 6, row, new_x="LMARGIN", new_y="NEXT")
    doc.output(str(OUT / name))


def photo() -> None:
    w, h = 900, 1180
    img = Image.new("RGB", (w, h), (250, 249, 245))
    d = ImageDraw.Draw(img)
    big, mid, small = (ImageFont.load_default(size=s) for s in (34, 22, 18))
    boxes: dict[str, tuple[int, int, int, int]] = {}

    def text(
        path: str | None,
        xy: tuple[int, int],
        value: str,
        font: ImageFont.FreeTypeFont,
        fill: tuple[int, int, int] = (30, 30, 30),
    ) -> None:
        d.text(xy, value, font=font, fill=fill)
        if path:
            x0, y0, x1, y1 = d.textbbox(xy, value, font=font)
            boxes[path] = (x0 - 4, y0 - 3, x1 + 4, y1 + 3)

    text(None, (50, 40), "ANADOLU KIRTASIYE", big)
    text("seller.name", (50, 90), "Anadolu Kirtasiye Ltd. Sti.", mid)
    text("seller.tax_id", (50, 125), "VKN: 1234567808", small)
    text(None, (560, 40), "SATIS FATURASI", mid)
    text("invoice_number", (560, 80), "No: INV-2026-1187", small)
    text("issue_date", (560, 110), "Tarih: 2026-12-01", small)
    text("currency", (560, 140), "TRY", small)
    text("buyer.name", (50, 200), "Ledgerline Teknoloji A.S.", mid)
    text("buyer.tax_id", (50, 235), "VKN: 9876543217", small)
    d.line([(50, 290), (850, 290)], fill=(90, 90, 90), width=2)
    for x, head in ((50, "Aciklama"), (430, "Adet"), (520, "Birim Fiyat"), (680, "KDV %"), (770, "Tutar")):
        text(None, (x, 300), head, small, (90, 90, 90))
    items = [
        ("Printer ink cartridge", "6", "215.50", "20", "1293.00"),
        ("Envelopes (box)", "20", "12.00", "20", "240.00"),
    ]
    for i, (desc, qty, price, rate, total) in enumerate(items):
        y = 345 + i * 45
        for path, x, val in (
            ("description", 50, desc),
            ("quantity", 430, qty),
            ("unit_price", 520, price),
            ("vat_rate", 690, rate),
            ("total", 770, total),
        ):
            text(f"lines.{i}.{path}", (x, y), val, small)
    text("net_total", (640, 500), "Ara Toplam: 1533.00", small)
    text("vat_total", (640, 535), "KDV: 306.60", small)
    text("gross_total", (640, 580), "Genel Toplam: 1839.60", mid)
    gx = boxes["gross_total"]
    region = img.crop(gx).filter(ImageFilter.GaussianBlur(2.2))  # a smudged, out-of-focus total
    img.paste(region, gx[:2])
    img = img.filter(ImageFilter.GaussianBlur(0.4))
    path = OUT / "invoice-photo.png"
    img.save(path)

    def entry(p: str, value: str, conf: float) -> dict[str, object]:
        x0, y0, x1, y1 = boxes[p]
        return {
            "value": value,
            "confidence": conf,
            "bbox": [round(x0 / w, 4), round(y0 / h, 4), round((x1 - x0) / w, 4), round((y1 - y0) / h, 4)],
        }

    fields = {
        "invoice_number": entry("invoice_number", "INV-2026-1187", 0.97),
        "issue_date": entry("issue_date", "2026-12-01", 0.96),
        "currency": entry("currency", "TRY", 0.99),
        "seller.name": entry("seller.name", "Anadolu Kirtasiye Ltd. Sti.", 0.95),
        "seller.tax_id": entry("seller.tax_id", "1234567806", 0.62),  # the model misread the final 8 as a 6
        "buyer.name": entry("buyer.name", "Ledgerline Teknoloji A.S.", 0.96),
        "buyer.tax_id": entry("buyer.tax_id", "9876543217", 0.94),
        "net_total": entry("net_total", "1533.00", 0.93),
        "vat_total": entry("vat_total", "306.60", 0.92),
        "gross_total": entry("gross_total", "1839.60", 0.55),
    }
    for i, (desc, qty, price, rate, total) in enumerate(items):
        for name, val in (
            ("description", desc),
            ("quantity", qty),
            ("unit_price", price),
            ("vat_rate", rate),
            ("total", total),
        ):
            fields[f"lines.{i}.{name}"] = entry(f"lines.{i}.{name}", val, 0.94)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    (OUT / "recordings.json").write_text(json.dumps({sha: {"fields": fields}}, indent=2), encoding="utf-8")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    clean = [("A4 paper (box)", "10", "125.00", "20", "1250.00"), ("Toner cartridge", "4", "450.00", "20", "1800.00")]
    ubl(
        "invoice-ubl-clean.xml",
        "ANK2026000001101",
        "2026-11-18",
        "Anadolu Kirtasiye Ltd. Sti.",
        "1234567808",
        clean,
        "3050.00",
        "610.00",
        "3660.00",
    )
    freight = [
        ("Freight Istanbul-Izmir", "1", "8000.00", "20", "8000.00"),
        ("Cargo insurance", "1", "500.00", "20", "500.00"),
    ]
    # gross total is wrong on purpose: 8500.00 + 1700.00 is 10200.00
    ubl(
        "invoice-ubl-bad-totals.xml",
        "MRL2026000000457",
        "2026-11-20",
        "Marmara Lojistik A.S.",
        "4690123457",
        freight,
        "8500.00",
        "1700.00",
        "10500.00",
    )
    maint = [("Software maintenance (month)", "3", "2500.00", "20", "7500.00")]
    pdf(
        "invoice-pdf-clean.pdf",
        "EY-2026-077",
        "2026-11-25",
        "Ege Yazilim Hizmetleri A.S.",
        "3290456789",
        maint,
        "7500.00",
        "1500.00",
        "9000.00",
    )
    # right VKN, wrong company name: the vendor master catches it via trigram similarity
    pdf(
        "invoice-pdf-name-mismatch.pdf",
        "KI-2026-310",
        "2026-11-27",
        "Karadeniz Insaat Ltd.",
        "3290456789",
        [("Consulting day", "2", "4000.00", "20", "8000.00")],
        "8000.00",
        "1600.00",
        "9600.00",
    )
    photo()
    print("wrote samples to", OUT)


if __name__ == "__main__":
    main()
