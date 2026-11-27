"""Render sample invoice documents (PNG preview + PDF) so the dashboard has an original file to show."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def _font(size, bold=False):
    for name in (("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"),
                 ("Arial Bold.ttf" if bold else "Arial.ttf"), "LiberationSans-Regular.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def render_png(doc: dict, path: Path):
    W, H = 900, 1100
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    navy = (23, 43, 77)
    d.rectangle([0, 0, W, 90], fill=navy)
    d.text((40, 28), doc["vendor"], font=_font(30, True), fill="white")
    d.text((40, 115), "TAX INVOICE", font=_font(34, True), fill=navy)
    y = 175
    for label, val in (("Invoice No.", doc["number"]), ("Invoice Date", doc["date"]),
                       ("Vendor UEN", doc["tax_id"]), ("PO Reference", doc["po"] or "-"),
                       ("Currency", doc["currency"])):
        d.text((40, y), f"{label}:", font=_font(20), fill=(90, 90, 90))
        d.text((220, y), str(val), font=_font(20, True), fill="black")
        y += 34
    d.text((40, y + 10), "Bill To: Demo Holdings Pte Ltd, 1 Raffles Place, Singapore", font=_font(18), fill=(90, 90, 90))
    y += 70
    d.rectangle([40, y, W - 40, y + 38], fill=(230, 235, 245))
    for x, t in ((50, "#"), (95, "Description"), (520, "Qty"), (610, "Unit price"), (740, "Amount")):
        d.text((x, y + 8), t, font=_font(18, True), fill=navy)
    y += 48
    for ln in doc["lines"]:
        d.text((50, y), str(ln["line_no"]), font=_font(18), fill="black")
        d.text((95, y), ln["description"][:38], font=_font(18), fill="black")
        d.text((520, y), f"{ln['quantity']:g}", font=_font(18), fill="black")
        d.text((610, y), f"{ln['unit_price']:,.2f}", font=_font(18), fill="black")
        d.text((740, y), f"{ln['amount']:,.2f}", font=_font(18), fill="black")
        y += 36
        d.line([40, y - 6, W - 40, y - 6], fill=(220, 220, 220))
    y += 30
    for label, val, bold in (("Subtotal", doc["subtotal"], False), ("GST", doc["tax"], False),
                             ("TOTAL", doc["total"], True)):
        d.text((560, y), label, font=_font(20, bold), fill="black")
        d.text((740, y), f"{val:,.2f}", font=_font(20, bold), fill="black")
        y += 36
    d.text((40, H - 70), "Payment terms: Net 30 days. Thank you for your business.", font=_font(16), fill=(120, 120, 120))
    img.save(path)


def render_pdf(doc: dict, path: Path):
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen import canvas
    except ImportError:
        return
    c = canvas.Canvas(str(path), pagesize=A4)
    w, h = A4
    c.setFont("Helvetica-Bold", 16)
    c.drawString(40, h - 50, doc["vendor"])
    c.setFont("Helvetica-Bold", 20)
    c.drawString(40, h - 90, "TAX INVOICE")
    c.setFont("Helvetica", 11)
    y = h - 120
    for label, val in (("Invoice No.", doc["number"]), ("Invoice Date", doc["date"]), ("Vendor UEN", doc["tax_id"]),
                       ("PO Reference", doc["po"] or "-"), ("Currency", doc["currency"])):
        c.drawString(40, y, f"{label}: {val}")
        y -= 16
    y -= 14
    c.setFont("Helvetica-Bold", 11)
    c.drawString(40, y, "#   Description")
    c.drawString(330, y, "Qty")
    c.drawString(390, y, "Unit price")
    c.drawString(480, y, "Amount")
    c.setFont("Helvetica", 11)
    y -= 18
    for ln in doc["lines"]:
        c.drawString(40, y, f"{ln['line_no']}   {ln['description'][:44]}")
        c.drawString(330, y, f"{ln['quantity']:g}")
        c.drawString(390, y, f"{ln['unit_price']:,.2f}")
        c.drawString(480, y, f"{ln['amount']:,.2f}")
        y -= 16
    y -= 14
    for label, val in (("Subtotal", doc["subtotal"]), ("GST", doc["tax"]), ("TOTAL", doc["total"])):
        c.drawString(390, y, label)
        c.drawString(480, y, f"{val:,.2f}")
        y -= 16
    c.save()
