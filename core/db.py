"""SQLite persistence: master data, invoices, validation, agent reviews, approvals, ERP, audit."""
import sqlite3
from datetime import datetime

import config as C

SCHEMA = """
CREATE TABLE IF NOT EXISTS vendors(
  vendor_id TEXT PRIMARY KEY, name TEXT, tax_id TEXT, status TEXT, payment_terms TEXT);
CREATE TABLE IF NOT EXISTS purchase_orders(
  po_number TEXT PRIMARY KEY, vendor_id TEXT, po_date TEXT, currency TEXT, status TEXT,
  tax_rate REAL, buyer TEXT, business_owner TEXT);
CREATE TABLE IF NOT EXISTS po_lines(
  po_number TEXT, line_no INTEGER, description TEXT, quantity REAL, unit_price REAL,
  uom TEXT, prior_invoiced_qty REAL DEFAULT 0, PRIMARY KEY(po_number, line_no));
CREATE TABLE IF NOT EXISTS goods_receipts(
  gr_number TEXT PRIMARY KEY, po_number TEXT, gr_date TEXT, received_by TEXT);
CREATE TABLE IF NOT EXISTS gr_lines(
  gr_number TEXT, po_line_no INTEGER, quantity REAL, PRIMARY KEY(gr_number, po_line_no));

CREATE TABLE IF NOT EXISTS invoices(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_file TEXT, file_hash TEXT UNIQUE, pdf_path TEXT, preview_path TEXT,
  raw_json TEXT NOT NULL,        -- immutable copy of what UiPath delivered
  current_json TEXT NOT NULL,    -- working copy (after human corrections)
  invoice_number TEXT, vendor_name TEXT, total_amount REAL, currency TEXT, po_number TEXT,
  status TEXT, risk_level TEXT, recommendation TEXT, run_no INTEGER DEFAULT 0,
  ingested_at TEXT, updated_at TEXT);

CREATE TABLE IF NOT EXISTS validation_results(
  id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_id INTEGER, run_no INTEGER,
  code TEXT, name TEXT, status TEXT, message TEXT, evidence_json TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS agent_reviews(
  id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_id INTEGER, run_no INTEGER, engine TEXT,
  risk_level TEXT, recommendation TEXT, route_to TEXT, summary TEXT,
  anomalies_json TEXT, cannot_determine_json TEXT, guardrail_notes TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS approvals(
  id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_id INTEGER, run_no INTEGER, action TEXT,
  from_status TEXT, to_status TEXT, actor TEXT, target TEXT, comment TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS field_edits(
  id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_id INTEGER, field TEXT, original_value TEXT,
  old_value TEXT, new_value TEXT, editor TEXT, reason TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS erp_pending(
  id INTEGER PRIMARY KEY AUTOINCREMENT, erp_doc_no TEXT, invoice_id INTEGER UNIQUE,
  vendor_id TEXT, vendor_name TEXT, invoice_number TEXT, po_number TEXT, currency TEXT,
  net_amount REAL, tax_amount REAL, gross_amount REAL, posting_status TEXT,
  approved_by TEXT, created_at TEXT, posted_at TEXT);
CREATE TABLE IF NOT EXISTS erp_lines(
  erp_id INTEGER, invoice_id INTEGER, po_number TEXT, po_line_no INTEGER,
  quantity REAL, unit_price REAL);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_id INTEGER, event TEXT, actor TEXT,
  detail TEXT, created_at TEXT);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    C.DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(C.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def reset_db() -> None:
    """Delete the SQLite file (demo reset)."""
    if C.DB_PATH.exists():
        C.DB_PATH.unlink()


def rows(conn, sql, params=()):
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def one(conn, sql, params=()):
    r = conn.execute(sql, params).fetchone()
    return dict(r) if r else None


def audit(conn, invoice_id, event, actor, detail=""):
    conn.execute(
        "INSERT INTO audit_log(invoice_id,event,actor,detail,created_at) VALUES(?,?,?,?,?)",
        (invoice_id, event, actor, detail, now()))
