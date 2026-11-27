"""Mock ERP master data (vendors, POs, goods receipts) and sample UiPath output files."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

import config as C
from core import db
from core.render import render_pdf, render_png

VENDORS = [
    ("V1001", "Lumen Office Supplies Pte Ltd", "201234567A", "Active", "Net 30"),
    ("V1002", "Apex IT Solutions Pte Ltd", "200812345K", "Active", "Net 30"),
    ("V1003", "Greenfield Facility Services Pte Ltd", "201998765D", "Active", "Net 45"),
    ("V1004", "Orion Industrial Supplies Pte Ltd", "201556789M", "Active", "Net 30"),
    ("V1005", "Nova Packaging Pte Ltd", "201377421B", "Active", "Net 30"),
    ("V1006", "Meridian Logistics Pte Ltd", "201688990H", "Blocked", "Net 30"),
]
# po, vendor, age_days, buyer, owner, lines[(no, desc, qty, price, uom)], gr: {line: qty} or None
POS = [
    ("PO-45001", "V1001", 60, "Daniel Tan", "Admin Office",
     [(1, "A4 Copy Paper 80gsm (ream)", 200, 5.80, "REAM"), (2, "Toner Cartridge HP 26A", 20, 92.00, "EA")],
     {1: 200, 2: 20}),
    ("PO-45002", "V1002", 55, "Daniel Tan", "IT Department",
     [(1, "Dell Latitude 5440 Laptop", 10, 1850.00, "EA")], {1: 10}),
    ("PO-45003", "V1004", 40, "Priya Nair", "EHS Team",
     [(1, "Safety Helmet EN397", 150, 18.50, "EA")], {1: 150}),
    ("PO-45004", "V1005", 35, "Priya Nair", "Operations",
     [(1, "Corrugated Carton Box 40x30x30cm", 1000, 2.40, "EA")], {1: 600}),   # partial receipt
    ("PO-45005", "V1003", 30, "Daniel Tan", "Facilities",
     [(1, "Water Filter Cartridge", 50, 45.00, "EA")], {1: 50}),
    ("PO-45006", "V1001", 25, "Daniel Tan", "Admin Office",
     [(1, "Whiteboard Marker (box of 12)", 30, 12.00, "BOX")], {1: 30}),
    ("PO-45007", "V1002", 20, "Daniel Tan", "IT Department",
     [(1, "Cisco Catalyst 48-port Switch", 4, 2300.00, "EA")], None),           # not received yet
]


def seed_master(conn):
    if db.one(conn, "SELECT 1 AS x FROM vendors LIMIT 1"):
        return
    today = date.today()
    conn.executemany("INSERT INTO vendors VALUES(?,?,?,?,?)", VENDORS)
    for po, vid, age, buyer, owner, lines, gr in POS:
        conn.execute("INSERT INTO purchase_orders VALUES(?,?,?,?,?,?,?,?)",
                     (po, vid, str(today - timedelta(days=age)), "SGD", "Open", 0.09, buyer, owner))
        for no, desc, qty, price, uom in lines:
            conn.execute("INSERT INTO po_lines VALUES(?,?,?,?,?,?,0)", (po, no, desc, qty, price, uom))
        if gr:
            gno = "GR-9" + po[-4:]
            conn.execute("INSERT INTO goods_receipts VALUES(?,?,?,?)",
                         (gno, po, str(today - timedelta(days=max(age - 15, 5))), "Warehouse"))
            for ln, q in gr.items():
                conn.execute("INSERT INTO gr_lines VALUES(?,?,?)", (gno, ln, q))
    conn.commit()


# ---------------------------------------------------------------- samples ---
def _vendor(vid):
    return next(v for v in VENDORS if v[0] == vid)


# stem, number, vendor name, tax id, age_days, po, lines[(desc, qty, price, po_line)], ocr overrides
SAMPLES = [
    ("INV_0001", "INV-LO-20931", "Lumen Office Supplies Pte Ltd", "201234567A", 12, "PO-45001",
     [("A4 Copy Paper 80gsm (ream)", 200, 5.80, 1), ("Toner Cartridge HP 26A", 20, 92.00, 2)], {}),
    ("INV_0002", "INV-AIT-7714", "Apex IT Solutions Pte Ltd", "200812345K", 9, "PO-45002",
     [("Dell Latitude 5440 Laptop", 10, 1872.00, 1)], {}),            # +1.19% -> within tolerance
    ("INV_0003", "INV-OIS-3302", "Orion Industrial Supplies Pte Ltd", "201556789M", 7, "PO-45003",
     [("Safety Helmet EN397", 150, 19.90, 1)], {}),                    # +7.57% price variance
    ("INV_0004", "INV-NP-88120", "Nova Packaging Pte Ltd", "201377421B", 5, "PO-45004",
     [("Corrugated Carton Box 40x30x30cm", 1000, 2.40, 1)], {}),       # billed 1000, received 600
    ("INV_0005", "INV-LO-20931", "Lumen Office Supplies Pte Ltd", "201234567A", 12, "PO-45001",
     [("A4 Copy Paper 80gsm (ream)", 200, 5.80, 1), ("Toner Cartridge HP 26A", 20, 92.00, 2)], {}),  # re-sent
    ("INV_0006", "INV-GF-1190", "Greenfeld Facility Servces Pte Ltd", "201998765E", 4, "PO-45005",
     [("Water Filter Cartridge", 50, 45.00, 1)], {"vendor_name": (None, 0.92)}),     # look-alike vendor
    ("INV_0007", "INV-AIT-7733", "Apex IT Solutions Pte Ltd", "200812345K", 3, "",
     [("Annual Endpoint Security Subscription", 1, 4200.00, None)], {}),             # no PO
    ("INV_0008", "INV-LO-20987", "Lumen Office Supplies Pte Ltd", "201234567A", 2, "PO-45006",
     [("Whiteboard Marker (box of 12)", 30, 12.00, 1)],
     {"total_amount": (382.40, 0.58), "invoice_date": (None, 0.71)}),                # OCR misread total
    ("INV_0009", "INV-AIT-7741", "Apex IT Solutions Pte Ltd", "200812345K", 1, "PO-45007",
     [("Cisco Catalyst 48-port Switch", 4, 2300.00, 1)], {}),                        # no goods receipt
]


def _build(spec):
    stem, number, vendor, tax_id, age, po, lines, ocr = spec
    ls = [{"line_no": i, "po_line": pl, "description": d, "quantity": q, "unit_price": p,
           "amount": round(q * p, 2)} for i, (d, q, p, pl) in enumerate(lines, start=1)]
    sub = round(sum(l["amount"] for l in ls), 2)
    tax = round(sub * 0.09, 2)
    return {"stem": stem, "number": number, "vendor": vendor, "tax_id": tax_id,
            "date": str(date.today() - timedelta(days=age)), "po": po, "currency": "SGD",
            "lines": ls, "subtotal": sub, "tax": tax, "total": round(sub + tax, 2), "ocr": ocr}


def generate_samples(folder: Path = None, overwrite=False):
    """Write JSON (as UiPath would) + PDF + PNG for each sample invoice."""
    folder = Path(folder or C.INBOX_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    made = []
    for spec in SAMPLES:
        doc = _build(spec)
        jp = folder / f"{doc['stem']}.json"
        if jp.exists() and not overwrite:
            continue

        def fld(name, value, conf=0.98):
            ov = doc["ocr"].get(name)
            if ov:
                value = ov[0] if ov[0] is not None else value
                conf = ov[1]
            return {"value": value, "confidence": conf}

        payload = {
            "schema_version": "1.0", "robot": "UiPath-AP-OCR-01", "process": "AP_Invoice_Extraction",
            "extracted_at": datetime.now().isoformat(timespec="seconds"),
            "source_file": f"{doc['stem']}.pdf",
            "fields": {
                "invoice_number": fld("invoice_number", doc["number"], 0.99),
                "vendor_name": fld("vendor_name", doc["vendor"], 0.97),
                "vendor_tax_id": fld("vendor_tax_id", doc["tax_id"], 0.96),
                "invoice_date": fld("invoice_date", doc["date"], 0.98),
                "currency": fld("currency", doc["currency"], 0.99),
                "po_number": ({"value": None, "confidence": 0.0} if not doc["po"]
                              else fld("po_number", doc["po"], 0.97)),
                "subtotal": fld("subtotal", doc["subtotal"], 0.98),
                "tax_amount": fld("tax_amount", doc["tax"], 0.98),
                "total_amount": fld("total_amount", doc["total"], 0.99),
            },
            "line_items": [{**l, "confidence": 0.96} for l in doc["lines"]],
        }
        jp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        render_png(doc, folder / f"{doc['stem']}.png")      # shows the TRUE document (e.g. real total)
        render_pdf(doc, folder / f"{doc['stem']}.pdf")
        made.append(jp.name)
    return made
