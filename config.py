"""Central configuration: paths, tolerances, workflow constants."""
import os
from decimal import Decimal
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("AP_DATA_DIR", BASE_DIR / "data"))
INBOX_DIR = DATA_DIR / "uipath_output"      # UiPath Robot drops JSON (+ PDF/PNG) here
ATTACH_DIR = DATA_DIR / "attachments"       # files uploaded through the dashboard
DB_PATH = DATA_DIR / "ap_agent.db"

# ---- Matching tolerances (shown on the Master Data & Settings page) ----------
PRICE_TOL_PCT = Decimal("0.02")        # invoice unit price vs PO price, +/- 2%
QTY_TOL = Decimal("0.0")               # invoiced qty may not exceed received-and-not-yet-invoiced qty
PO_VALUE_TOL_PCT = Decimal("0.02")     # cumulative invoiced value may exceed PO value by 2% (aligned with price tolerance)
ROUNDING_TOL = Decimal("0.05")         # arithmetic tolerance for subtotal/tax/total checks
TAX_RATE_TOL = Decimal("0.005")        # tolerance on effective tax rate
DEFAULT_TAX_RATE = Decimal("0.09")     # Singapore GST 9% (used when no PO is available)
CONF_WARN = 0.85            # OCR confidence below this -> verify
CONF_FAIL = 0.65            # OCR confidence below this -> must correct
MAX_INVOICE_AGE_DAYS = 180

REQUIRED_FIELDS = ["invoice_number", "vendor_name", "invoice_date",
                   "currency", "total_amount", "po_number"]
HEADER_FIELDS = ["invoice_number", "vendor_name", "vendor_tax_id", "invoice_date",
                 "currency", "po_number", "subtotal", "tax_amount", "total_amount"]
FIELD_LABELS = {
    "invoice_number": "Invoice No.", "vendor_name": "Vendor name",
    "vendor_tax_id": "Vendor tax ID (UEN)", "invoice_date": "Invoice date",
    "currency": "Currency", "po_number": "PO number", "subtotal": "Subtotal (net)",
    "tax_amount": "Tax amount", "total_amount": "Total amount",
}
NUMERIC_FIELDS = {"subtotal", "tax_amount", "total_amount"}

# ---- Workflow ----------------------------------------------------------------
S_NEW = "New"
S_PENDING = "Pending Review"
S_APPROVED = "Approved"
S_REJECTED = "Rejected"
S_INFO = "More Info Requested"
S_ESCALATED = "Escalated"
FINAL_STATUSES = {S_APPROVED, S_REJECTED}
ALL_STATUSES = [S_PENDING, S_INFO, S_ESCALATED, S_APPROVED, S_REJECTED]

ROUTE_TARGETS = ["AP Team", "Procurement", "Business Owner", "Finance Controller"]

# ---- Agent -------------------------------------------------------------------
# AP_AGENT_MODE: "auto" (LLM if ANTHROPIC_API_KEY is set, else rules) | "rules" | "llm"
AGENT_MODE = os.getenv("AP_AGENT_MODE", "auto").lower()
LLM_MODEL = os.getenv("AP_AGENT_MODEL", "claude-sonnet-5-5")
