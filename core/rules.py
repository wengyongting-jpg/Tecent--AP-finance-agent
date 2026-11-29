"""Deterministic AP rule engine: field validation, vendor/duplicate checks and three-way match.

Every check returns a dict:
  {code, name, status (PASS|WARN|FAIL|SKIP), message, issues[], data{}, cannot[]}
`issues` are structured findings that the Agent layer reasons over; `cannot` lists
things this check could NOT assess (so the Agent never invents data).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher

import config as C

_ZERO = Decimal("0")
_HALF_CENT = Decimal("0.005")
_EPSILON = Decimal("1e-9")

SEV_ORDER = {"Info": 0, "Low": 1, "Medium": 2, "High": 3, "Critical": 4}
_SUFFIX = {"pte", "ltd", "limited", "co", "inc", "llc", "sdn", "bhd", "corp",
           "corporation", "company"}


# ----------------------------------------------------------------- helpers ---
def num(x):
    if x is None or isinstance(x, bool):
        return None
    s = str(x).strip().replace("S$", "").replace("$", "").replace(",", "")
    if not s:
        return None
    try:
        value = Decimal(s)
    except (InvalidOperation, ValueError):
        return None
    return value if value.is_finite() else None


def blank(v) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def norm_name(s) -> str:
    toks = re.sub(r"[^a-z0-9 ]", " ", str(s or "").lower()).split()
    return " ".join(t for t in toks if t not in _SUFFIX)


def norm_id(s) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


def parse_date(s):
    if isinstance(s, date):
        return s
    s = str(s or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d %b %Y", "%d-%b-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def fmt(x, nd=2) -> str:
    return f"{x:,.{nd}f}"


def issue(kind, severity, facts, level="FAIL"):
    return {"kind": kind, "severity": severity, "facts": facts, "level": level}


def check(code, name, issues, ok_msg, data=None, cannot=None, status=None, message=None):
    if status is None:
        status = "PASS" if not issues else (
            "FAIL" if any(i["level"] == "FAIL" for i in issues) else "WARN")
    if message is None:
        if issues:
            message = issues[0]["facts"][0]
            if len(issues) > 1:
                message += f"  (+{len(issues) - 1} more)"
        else:
            message = ok_msg
    return {"code": code, "name": name, "status": status, "message": message,
            "issues": issues, "data": data or {}, "cannot": cannot or []}


def skip(code, name, reason, cannot=None):
    return {"code": code, "name": name, "status": "SKIP", "message": reason,
            "issues": [], "data": {}, "cannot": cannot or []}


# ----------------------------------------------------------------- context ---
@dataclass
class Ctx:
    fields: dict
    conf: dict
    lines: list
    vendors: list
    po: dict | None
    po_vendor: dict | None
    po_lines: list
    grs: list            # [{"gr_number","gr_date","lines":{po_line_no: qty}}]
    prior_qty: dict      # po_line_no -> qty already invoiced (master + approved here)
    others: list         # other (non-rejected) invoices for duplicate detection
    today: date
    vendor: dict | None = None
    match: list = field(default_factory=list)


def received_qty(c: Ctx, line_no) -> Decimal:
    return sum((num(g["lines"].get(line_no)) or _ZERO for g in c.grs), _ZERO)


def build_match(c: Ctx) -> list:
    """Line-level three-way match table (invoice line <-> PO line <-> goods receipts)."""
    rows = []
    if not c.po:
        return rows
    pol = {l["line_no"]: l for l in c.po_lines}
    for ln in c.lines:
        p = ln.get("po_line")
        try:
            p = int(p) if not blank(p) else None
        except (TypeError, ValueError):
            p = None
        if p not in pol:
            p = None
            best, score = None, 0.0
            for l in c.po_lines:
                s = SequenceMatcher(None, norm_name(ln.get("description")),
                                    norm_name(l["description"])).ratio()
                if s > score:
                    best, score = l, s
            if best and score >= 0.75:
                p = best["line_no"]
        qty, price = num(ln.get("quantity")), num(ln.get("unit_price"))
        row = {"inv_line": ln.get("line_no"), "po_line": p,
               "description": ln.get("description"), "inv_qty": qty, "inv_price": price}
        if p is None:
            row.update(po_description=None, uom=None, po_qty=None, po_price=None,
                       received=None, prior_invoiced=None, billable_qty=None,
                       price_var_pct=None, price_status="Not on PO", qty_status="Not on PO")
        else:
            pl = pol[p]
            rec = received_qty(c, p)
            prior = num(c.prior_qty.get(p)) or _ZERO
            avail = max(rec - prior, _ZERO)
            po_price = num(pl["unit_price"])
            var = None
            if price is not None and po_price:
                var = (price - po_price) / po_price
            pstat = "n/a" if var is None else ("OK" if abs(var) <= C.PRICE_TOL_PCT + _EPSILON else "Variance")
            if not c.grs:
                qstat = "No receipt"
            elif qty is None:
                qstat = "n/a"
            else:
                qstat = "OK" if qty <= avail + C.QTY_TOL + _EPSILON else "Exceeds receipt"
            row.update(po_description=pl["description"], uom=pl["uom"], po_qty=num(pl["quantity"]),
                       po_price=po_price, received=rec, prior_invoiced=prior,
                       billable_qty=avail, price_var_pct=var, price_status=pstat, qty_status=qstat)
        rows.append(row)
    return rows


# ------------------------------------------------------------------ checks ---
def r01_required(c: Ctx):
    missing = [f for f in C.REQUIRED_FIELDS if blank(c.fields.get(f))]
    bad = [f for f in ("subtotal", "tax_amount", "total_amount")
           if not blank(c.fields.get(f)) and num(c.fields.get(f)) is None]
    non_po = [f for f in missing if f != "po_number"]
    issues, cannot = [], []
    if non_po or bad:
        facts = []
        if non_po:
            facts.append("Missing mandatory field(s): " + ", ".join(non_po))
            cannot.append("Checks depending on " + ", ".join(non_po) + " are unreliable because the value is missing.")
        if bad:
            facts.append("Non-numeric amount(s): " + ", ".join(f"{f}={c.fields[f]!r}" for f in bad))
        issues.append(issue("MISSING_FIELDS", "Medium", facts))
    status = "FAIL" if (missing or bad) else "PASS"
    msg = ("Missing/invalid: " + ", ".join(missing + bad)) if status == "FAIL" else \
        f"All {len(C.REQUIRED_FIELDS)} mandatory fields are present"
    return check("R01", "Mandatory fields complete", issues, msg, status=status, message=msg,
                 data={"missing": missing, "invalid": bad}, cannot=cannot)


def r02_confidence(c: Ctx):
    low = []
    for f in C.HEADER_FIELDS:
        cf = c.conf.get(f)
        if cf is not None and not blank(c.fields.get(f)) and cf < C.CONF_WARN:
            low.append((f, c.fields.get(f), cf))
    for ln in c.lines:
        cf = ln.get("confidence")
        if cf is not None and cf < C.CONF_WARN:
            low.append((f"line {ln.get('line_no')}", ln.get("description"), cf))
    if not low:
        return check("R02", "OCR confidence", [], f"All extracted fields have confidence >= {C.CONF_WARN:.0%}")
    must_fix = any(cf < C.CONF_FAIL for _, _, cf in low)
    facts = [f"{f} = {v!r} (OCR confidence {cf:.0%})" for f, v, cf in low]
    return check("R02", "OCR confidence",
                 [issue("LOW_OCR_CONFIDENCE", "Medium", facts, "FAIL" if must_fix else "WARN")], "",
                 data={"low": [{"field": f, "confidence": cf} for f, _, cf in low]},
                 cannot=["Values of " + ", ".join(f for f, _, _ in low) +
                         " are unverified (low OCR confidence); dependent checks may change after correction."])


def r03_vendor(c: Ctx):
    name, tax = c.fields.get("vendor_name"), c.fields.get("vendor_tax_id")
    if blank(name) and blank(tax):
        return skip("R03", "Vendor master data", "No vendor information on invoice",
                    ["Vendor could not be validated: vendor name and tax ID are both missing."])
    n, t = norm_name(name), norm_id(tax)
    by_tax = next((v for v in c.vendors if t and norm_id(v["tax_id"]) == t), None)
    by_name = next((v for v in c.vendors if n and norm_name(v["name"]) == n), None)
    issues, vendor, closest = [], None, None
    if by_tax and by_name and by_tax["vendor_id"] == by_name["vendor_id"]:
        vendor = by_tax
    elif by_tax:
        vendor = by_tax
        issues.append(issue("VENDOR_NAME_MISMATCH", "Medium",
                            [f"Tax ID {tax} belongs to '{by_tax['name']}' in the vendor master, "
                             f"but the invoice shows '{name}'"], "WARN"))
    elif by_name:
        vendor = by_name
        if t:
            issues.append(issue("VENDOR_ID_MISMATCH", "High",
                                [f"Vendor name matches '{by_name['name']}' but invoice tax ID {tax} "
                                 f"differs from master ({by_name['tax_id']})"]))
    else:
        best, score = None, 0.0
        for v in c.vendors:
            s = SequenceMatcher(None, n, norm_name(v["name"])).ratio()
            if s > score:
                best, score = v, s
        if best and score >= 0.8:
            closest = {"vendor_id": best["vendor_id"], "name": best["name"], "similarity": round(score, 3)}
            issues.append(issue("VENDOR_SUSPECT", "High", [
                f"Vendor '{name}' is not in the vendor master but closely resembles "
                f"'{best['name']}' (name similarity {score:.0%})",
                f"Invoice tax ID: {tax or 'n/a'}; master tax ID of '{best['name']}': {best['tax_id']}"]))
        else:
            issues.append(issue("VENDOR_UNKNOWN", "High",
                                [f"Vendor '{name}' (tax ID {tax or 'n/a'}) is not in the vendor master"]))
    if vendor and vendor["status"] != "Active":
        issues.append(issue("VENDOR_BLOCKED", "High",
                            [f"Vendor {vendor['vendor_id']} '{vendor['name']}' has master status "
                             f"'{vendor['status']}'"]))
    c.vendor = vendor
    return check("R03", "Vendor master data", issues,
                 f"Vendor matched: {vendor['vendor_id']} {vendor['name']}" if vendor else "",
                 data={"matched_vendor_id": vendor["vendor_id"] if vendor else None, "closest": closest})


def r04_duplicate(c: Ctx):
    inv_key = norm_id(c.fields.get("invoice_number"))
    if not inv_key:
        return skip("R04", "Duplicate invoice check", "Invoice number missing",
                    ["Duplicate check could not be performed because the invoice number is missing."])
    vk, tk = norm_name(c.fields.get("vendor_name")), norm_id(c.fields.get("vendor_tax_id"))
    total, d = num(c.fields.get("total_amount")), parse_date(c.fields.get("invoice_date"))
    issues = []
    for o in c.others:
        same_vendor = (vk and o["vendor_key"] == vk) or (tk and o["tax_key"] == tk)
        if not same_vendor:
            continue
        other_total = num(o["total"])
        if o["inv_key"] == inv_key:
            same_amt = total is not None and other_total is not None and abs(total - other_total) < _HALF_CENT
            issues.append(issue("DUPLICATE_INVOICE", "High", [
                f"Invoice {c.fields.get('invoice_number')} from this vendor already exists as internal "
                f"ID #{o['id']} (status: {o['status']}, source: {o['source_file']})",
                "Amount is identical to the earlier submission" if same_amt else
                f"Amount differs from earlier submission ({fmt(total) if total is not None else 'n/a'} vs "
                f"{fmt(other_total) if other_total is not None else 'n/a'})"]))
        elif total is not None and other_total is not None and abs(total - other_total) < _HALF_CENT \
                and d and o["date"] == d:
            issues.append(issue("POSSIBLE_DUPLICATE", "Medium", [
                f"Same vendor, date ({d}) and amount ({fmt(total)}) as internal ID #{o['id']} "
                f"(invoice {o['invoice_number']}), but a different invoice number"], "WARN"))
    return check("R04", "Duplicate invoice check", issues,
                 f"No duplicate among {len(c.others)} other invoice(s) on file")


def r05_po(c: Ctx):
    pon = c.fields.get("po_number")
    if blank(pon):
        return check("R05", "PO reference & status", [issue(
            "NO_PO_REFERENCE", "Medium",
            ["The invoice carries no PO number, so a three-way match is not possible"])], "",
            cannot=["PO, price, quantity and goods-receipt matching were NOT performed: "
                    "no PO number on the invoice."])
    if not c.po:
        return check("R05", "PO reference & status", [issue(
            "PO_NOT_FOUND", "High", [f"PO {pon} does not exist in the ERP purchase-order master"])], "",
            cannot=[f"PO, price, quantity and goods-receipt matching were NOT performed: PO {pon} not found."])
    issues = []
    po = c.po
    inv_vid = c.vendor["vendor_id"] if c.vendor else None
    if inv_vid != po["vendor_id"]:
        issues.append(issue("PO_VENDOR_MISMATCH", "High", [
            f"{po['po_number']} was issued to '{c.po_vendor['name'] if c.po_vendor else po['vendor_id']}' "
            f"({po['vendor_id']}), but the invoice vendor is '{c.fields.get('vendor_name')}'"
            + ("" if c.vendor else " (not matched to any vendor master record)")]))
    if po["status"] != "Open":
        issues.append(issue("PO_NOT_OPEN", "High", [f"{po['po_number']} status is '{po['status']}'"]))
    cur = str(c.fields.get("currency") or "").upper()
    if cur and cur != po["currency"]:
        issues.append(issue("CURRENCY_MISMATCH", "High",
                            [f"Invoice currency {cur} differs from PO currency {po['currency']}"]))
    return check("R05", "PO reference & status", issues,
                 f"{po['po_number']} found, Open, vendor and currency consistent")


def r06_arithmetic(c: Ctx):
    sub, tax, tot = (num(c.fields.get(k)) for k in ("subtotal", "tax_amount", "total_amount"))
    if tot is None:
        return skip("R06", "Amount arithmetic & tax rate", "Total amount missing or non-numeric",
                    ["Amount arithmetic could not be verified because the total amount is unavailable."])
    facts, tax_issue = [], []
    if sub is not None and tax is not None and abs(sub + tax - tot) > C.ROUNDING_TOL:
        facts.append(f"Subtotal {fmt(sub)} + tax {fmt(tax)} = {fmt(sub + tax)}, but the invoice total "
                     f"reads {fmt(tot)} (difference {fmt(tot - (sub + tax))})")
    amounts = [num(l.get("amount")) for l in c.lines]
    if c.lines and sub is not None and all(a is not None for a in amounts):
        if abs(sum(amounts) - sub) > C.ROUNDING_TOL:
            facts.append(f"Sum of line amounts {fmt(sum(amounts))} differs from subtotal {fmt(sub)}")
    for l in c.lines:
        q, p, a = num(l.get("quantity")), num(l.get("unit_price")), num(l.get("amount"))
        if None not in (q, p, a) and abs(q * p - a) > C.ROUNDING_TOL:
            facts.append(f"Line {l.get('line_no')}: {q:g} x {fmt(p)} = {fmt(q * p)}, but line amount is {fmt(a)}")
    issues = [issue("AMOUNT_ARITHMETIC", "Medium", facts)] if facts else []
    if sub and tax is not None and sub > 0:
        exp = num(c.po["tax_rate"]) if c.po else C.DEFAULT_TAX_RATE
        rate = tax / sub
        if abs(rate - exp) > C.TAX_RATE_TOL:
            tax_issue.append(issue("TAX_RATE_ANOMALY", "Medium", [
                f"Effective tax rate {rate:.2%} differs from expected {exp:.2%}"], "WARN"))
    issues += tax_issue
    return check("R06", "Amount arithmetic & tax rate", issues,
                 "Subtotal + tax = total, line amounts add up, tax rate as expected")


def r07_price(c: Ctx):
    if not c.po:
        return skip("R07", "Unit price vs PO", "Skipped: no valid PO to compare against")
    issues, worst = [], _ZERO
    for r in c.match:
        if r["price_status"] == "Not on PO":
            issues.append(issue("LINE_NOT_ON_PO", "High", [
                f"Invoice line {r['inv_line']} '{r['description']}' cannot be matched to any line of {c.po['po_number']}"]))
        elif r["price_status"] == "Variance":
            var = r["price_var_pct"]
            impact = (r["inv_price"] - r["po_price"]) * (r["inv_qty"] or 0)
            issues.append(issue("PRICE_VARIANCE", "High" if abs(var) > Decimal("0.05") else "Medium", [
                f"Line {r['inv_line']} '{r['description']}': invoice unit price {fmt(r['inv_price'])} vs "
                f"PO price {fmt(r['po_price'])} ({var:+.2%}); tolerance +/-{C.PRICE_TOL_PCT:.1%}",
                f"Financial impact on this line vs PO price: {fmt(impact)} (net)"]))
        if r["price_var_pct"] is not None:
            worst = max(worst, abs(r["price_var_pct"]))
    return check("R07", "Unit price vs PO", issues,
                 f"All lines within +/-{C.PRICE_TOL_PCT:.1%} of PO price (max variance {worst:.2%})")


def r08_quantity(c: Ctx):
    if not c.po:
        return skip("R08", "Quantity vs goods receipt", "Skipped: no valid PO to compare against")
    if not c.grs:
        return check("R08", "Quantity vs goods receipt", [issue("NO_GOODS_RECEIPT", "Medium", [
            f"No goods receipt has been posted against {c.po['po_number']}",
            "Receipt of the invoiced goods/services cannot be confirmed"])], "",
            cannot=["Quantity match vs goods receipt NOT performed: no goods receipt is recorded for the PO."])
    issues = []
    for r in c.match:
        if r["qty_status"] == "Exceeds receipt":
            excess = r["inv_qty"] - r["billable_qty"]
            grs = ", ".join(f"{g['gr_number']} ({g['lines'].get(r['po_line'], 0):g})" for g in c.grs
                            if g["lines"].get(r["po_line"]))
            issues.append(issue("OVER_INVOICED_QTY", "High", [
                f"Line {r['inv_line']} '{r['description']}': invoiced qty {r['inv_qty']:g} but received "
                f"{r['received']:g} ({grs or 'no receipt for this line'}), previously invoiced "
                f"{r['prior_invoiced']:g} -> billable {r['billable_qty']:g}",
                f"Excess quantity {excess:g} (about {fmt(excess * r['po_price'])} at PO price)"]))
    return check("R08", "Quantity vs goods receipt", issues,
                 "Invoiced quantities are covered by received, not-yet-invoiced quantities")


def r09_po_ceiling(c: Ctx):
    if not c.po:
        return skip("R09", "Cumulative PO value", "Skipped: no valid PO to compare against")
    po_total = sum((num(l["quantity"]) * num(l["unit_price"]) for l in c.po_lines), _ZERO)
    consumed = sum(((num(c.prior_qty.get(l["line_no"])) or _ZERO) * num(l["unit_price"])
                    for l in c.po_lines), _ZERO)
    this = num(c.fields.get("subtotal"))
    if this is None:
        this = sum((num(l.get("amount")) or _ZERO for l in c.lines), _ZERO)
    limit = po_total * (1 + C.PO_VALUE_TOL_PCT)
    issues = []
    if consumed + this > limit + _HALF_CENT:
        issues.append(issue("PO_VALUE_EXCEEDED", "High", [
            f"Previously invoiced {fmt(consumed)} + this invoice {fmt(this)} = {fmt(consumed + this)} "
            f"exceeds PO value {fmt(po_total)} (+{C.PO_VALUE_TOL_PCT:.0%} tolerance)"]))
    return check("R09", "Cumulative PO value", issues,
                 f"Cumulative invoiced value {fmt(consumed + this)} within PO value {fmt(po_total)}",
                 data={"po_total": po_total, "consumed": consumed, "this_invoice": this})


def r10_date(c: Ctx):
    raw = c.fields.get("invoice_date")
    if blank(raw):
        return skip("R10", "Invoice date sanity", "Invoice date missing")
    d = parse_date(raw)
    if d is None:
        return check("R10", "Invoice date sanity", [issue(
            "INVALID_DATE", "Medium", [f"Invoice date {raw!r} cannot be parsed"])], "")
    issues = []
    if d > c.today:
        issues.append(issue("DATE_ANOMALY", "Medium", [f"Invoice date {d} is in the future"]))
    elif (c.today - d).days > C.MAX_INVOICE_AGE_DAYS:
        issues.append(issue("DATE_ANOMALY", "Low", [
            f"Invoice is {(c.today - d).days} days old (limit {C.MAX_INVOICE_AGE_DAYS})"], "WARN"))
    if c.po and c.po.get("po_date") and d < parse_date(c.po["po_date"]):
        issues.append(issue("DATE_ANOMALY", "Low", [
            f"Invoice date {d} precedes PO date {c.po['po_date']} (possible after-the-fact PO)"], "WARN"))
    return check("R10", "Invoice date sanity", issues, f"Invoice date {d} is plausible")


def run_checks(c: Ctx) -> list:
    """Run all checks in dependency order; fills c.match."""
    out = [r01_required(c), r02_confidence(c), r03_vendor(c), r04_duplicate(c)]
    c.match = build_match(c)
    out += [r05_po(c), r06_arithmetic(c), r07_price(c), r08_quantity(c),
            r09_po_ceiling(c), r10_date(c)]
    return out
