"""Ingest JSON produced by the UiPath Robot (OCR + field extraction).

Expected contract (see README):
{
  "schema_version": "1.0", "robot": "...", "extracted_at": "...", "source_file": "INV_0001.pdf",
  "fields": { "invoice_number": {"value": "...", "confidence": 0.98}, ... },
  "line_items": [ {"line_no":1, "po_line":1, "description":"", "quantity":1, "unit_price":1,
                   "amount":1, "confidence":0.97} ]
}
Plain scalar values (no {"value","confidence"} wrapper) are accepted too (confidence unknown).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import config as C
from core import db
from core.rules import num, blank


def _field(raw_field):
    if isinstance(raw_field, dict) and "value" in raw_field:
        return raw_field.get("value"), raw_field.get("confidence")
    return raw_field, None


def _coerce(name, value):
    if blank(value):
        return None
    if name in C.NUMERIC_FIELDS:
        n = num(value)
        return n if n is not None else value
    return str(value).strip() if isinstance(value, str) else value


def parse_uipath_json(data: dict) -> dict:
    """Validate the UiPath payload and build the working copy ('current_json')."""
    if not isinstance(data, dict) or not isinstance(data.get("fields"), dict):
        raise ValueError("Not a valid UiPath extraction file: missing 'fields' object")
    fields, conf = {}, {}
    for k in set(C.HEADER_FIELDS) | set(data["fields"].keys()):
        v, cf = _field(data["fields"].get(k))
        fields[k] = _coerce(k, v)
        if cf is not None:
            conf[k] = float(cf)
    lines = []
    for i, ln in enumerate(data.get("line_items") or [], start=1):
        lines.append({
            "line_no": ln.get("line_no", i), "po_line": ln.get("po_line"),
            "description": ln.get("description"), "quantity": num(ln.get("quantity")),
            "unit_price": num(ln.get("unit_price")), "amount": num(ln.get("amount")),
            "confidence": float(ln["confidence"]) if ln.get("confidence") is not None else None})
    return {"fields": fields, "confidence": conf, "line_items": lines, "verified": []}


def original_value(raw: dict, name: str):
    v, _ = _field(raw.get("fields", {}).get(name))
    return v


def ingest_json_bytes(conn, filename: str, content: bytes, attachments: dict | None = None):
    """Store one UiPath JSON. `attachments` maps lowercase file name -> bytes (pdf/png/jpg).
    Returns (invoice_id | None, message)."""
    fhash = hashlib.sha256(content).hexdigest()
    existing = db.one(conn, "SELECT id FROM invoices WHERE file_hash=?", (fhash,))
    if existing:
        return existing["id"], f"{filename}: already ingested (invoice #{existing['id']}), skipped"
    try:
        raw = json.loads(content.decode("utf-8-sig"))
        cur = parse_uipath_json(raw)
    except (ValueError, UnicodeDecodeError) as e:
        return None, f"{filename}: rejected - {e}"

    src = raw.get("source_file") or Path(filename).stem + ".pdf"
    stem = Path(src).stem.lower()
    pdf_path = preview_path = None
    for name, blob in (attachments or {}).items():
        p = Path(name)
        if p.stem.lower() != stem:
            continue
        C.ATTACH_DIR.mkdir(parents=True, exist_ok=True)
        dest = C.ATTACH_DIR / p.name
        dest.write_bytes(blob)
        if p.suffix.lower() == ".pdf":
            pdf_path = str(dest)
        elif p.suffix.lower() in (".png", ".jpg", ".jpeg"):
            preview_path = str(dest)

    f = cur["fields"]
    total = num(f.get("total_amount"))
    cur_id = conn.execute(
        """INSERT INTO invoices(source_file,file_hash,pdf_path,preview_path,raw_json,current_json,
           invoice_number,vendor_name,total_amount,currency,po_number,status,run_no,ingested_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (src, fhash, pdf_path, preview_path, json.dumps(raw, ensure_ascii=False),
         json.dumps(cur, ensure_ascii=False, default=float), f.get("invoice_number"), f.get("vendor_name"),
         float(total) if total is not None else None, f.get("currency"), f.get("po_number"), C.S_NEW, 0,
         db.now(), db.now())).lastrowid
    db.audit(conn, cur_id, "INGESTED", f"robot:{raw.get('robot', 'UiPath')}",
             f"JSON {filename} received (source file {src})")
    conn.commit()
    return cur_id, f"{filename}: ingested as invoice #{cur_id}"


def ingest_folder(conn, folder: Path = None):
    """Scan the UiPath output folder: every *.json plus same-stem PDF/PNG attachments."""
    folder = Path(folder or C.INBOX_DIR)
    results = []
    if not folder.exists():
        return results
    atts = {p.name.lower(): p.read_bytes() for p in folder.iterdir()
            if p.suffix.lower() in (".pdf", ".png", ".jpg", ".jpeg")}
    for jp in sorted(folder.glob("*.json")):
        results.append((jp.name,) + ingest_json_bytes(conn, jp.name, jp.read_bytes(), atts))
    return results
