"""Orchestration: run rules + agent, handle human corrections, decisions and the mock ERP."""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import config as C
from core import agent, db, rules
from core.ingest import original_value
from core.rules import num, blank, norm_name, norm_id, parse_date

ACTION_TO_STATUS = {"approve": C.S_APPROVED, "reject": C.S_REJECTED,
                    "request_info": C.S_INFO, "escalate": C.S_ESCALATED}
ACTION_LABEL = {"approve": "Approve", "reject": "Reject",
                "request_info": "Request More Information", "escalate": "Escalate"}


# ---------------------------------------------------------------- loading ---
def get_invoice(conn, invoice_id):
    inv = db.one(conn, "SELECT * FROM invoices WHERE id=?", (invoice_id,))
    if not inv:
        raise ValueError(f"Invoice #{invoice_id} not found")
    inv["raw"] = json.loads(inv["raw_json"])
    inv["cur"] = json.loads(inv["current_json"])
    return inv


def latest_checks(conn, inv):
    out = db.rows(conn, "SELECT * FROM validation_results WHERE invoice_id=? AND run_no=? ORDER BY id",
                  (inv["id"], inv["run_no"]))
    for r in out:
        r["evidence"] = json.loads(r["evidence_json"] or "{}")
    return out


def latest_review(conn, inv):
    r = db.one(conn, "SELECT * FROM agent_reviews WHERE invoice_id=? AND run_no=? ORDER BY id DESC",
               (inv["id"], inv["run_no"]))
    if r:
        r["anomalies"] = json.loads(r["anomalies_json"])
        r["cannot_determine"] = json.loads(r["cannot_determine_json"])
        r["route_list"] = json.loads(r["route_to"])
        r["notes"] = json.loads(r["guardrail_notes"] or "[]")
    return r


def match_table(checks):
    m = next((c for c in checks if c["code"] == "MATCH"), None)
    return m["evidence"].get("rows", []) if m else []


def _build_ctx(conn, inv) -> rules.Ctx:
    cur = inv["cur"]
    f = cur["fields"]
    po_no = str(f.get("po_number") or "").strip().upper()
    po = db.one(conn, "SELECT * FROM purchase_orders WHERE po_number=?", (po_no,)) if po_no else None
    po_vendor = po_lines = None
    grs, prior = [], {}
    if po:
        po_vendor = db.one(conn, "SELECT * FROM vendors WHERE vendor_id=?", (po["vendor_id"],))
        po_lines = db.rows(conn, "SELECT * FROM po_lines WHERE po_number=? ORDER BY line_no", (po_no,))
        for g in db.rows(conn, "SELECT * FROM goods_receipts WHERE po_number=? ORDER BY gr_date", (po_no,)):
            g["lines"] = {r["po_line_no"]: r["quantity"] for r in
                          db.rows(conn, "SELECT * FROM gr_lines WHERE gr_number=?", (g["gr_number"],))}
            grs.append(g)
        for l in po_lines:
            posted = db.one(conn, """SELECT COALESCE(SUM(quantity),0) q FROM erp_lines
                                     WHERE po_number=? AND po_line_no=? AND invoice_id!=?""",
                            (po_no, l["line_no"], inv["id"]))["q"]
            prior[l["line_no"]] = (l["prior_invoiced_qty"] or 0.0) + posted
    others = []
    for o in db.rows(conn, "SELECT * FROM invoices WHERE id!=? AND status NOT IN (?,?)",
                     (inv["id"], C.S_REJECTED, C.S_NEW)):
        of = json.loads(o["current_json"])["fields"]
        others.append({"id": o["id"], "invoice_number": of.get("invoice_number"),
                       "inv_key": norm_id(of.get("invoice_number")),
                       "vendor_key": norm_name(of.get("vendor_name")),
                       "tax_key": norm_id(of.get("vendor_tax_id")),
                       "total": num(of.get("total_amount")), "date": parse_date(of.get("invoice_date")),
                       "status": o["status"], "source_file": o["source_file"]})
    return rules.Ctx(
        fields=f, conf=cur["confidence"], lines=cur["line_items"],
        vendors=db.rows(conn, "SELECT * FROM vendors"), po=po, po_vendor=po_vendor,
        po_lines=po_lines or [], grs=grs, prior_qty=prior, others=others, today=date.today())


# --------------------------------------------------------------- pipeline ---
def run_pipeline(conn, invoice_id, actor="system", note="Automatic pre-review"):
    inv = get_invoice(conn, invoice_id)
    if inv["status"] in C.FINAL_STATUSES:
        raise ValueError(f"Invoice is {inv['status']}; it can no longer be re-processed")
    ctx = _build_ctx(conn, inv)
    checks = rules.run_checks(ctx)
    review = agent.review(ctx, checks)
    run_no = inv["run_no"] + 1
    ts = db.now()
    for ck in checks:
        conn.execute("""INSERT INTO validation_results(invoice_id,run_no,code,name,status,message,
                        evidence_json,created_at) VALUES(?,?,?,?,?,?,?,?)""",
                     (invoice_id, run_no, ck["code"], ck["name"], ck["status"], ck["message"],
                      json.dumps({"issues": ck["issues"], "data": ck["data"], "cannot": ck["cannot"]},
                                 default=float), ts))
    conn.execute("""INSERT INTO validation_results(invoice_id,run_no,code,name,status,message,
                    evidence_json,created_at) VALUES(?,?,?,?,?,?,?,?)""",
                 (invoice_id, run_no, "MATCH", "Three-way match table", "INFO", "",
                  json.dumps({"rows": ctx.match}, default=float), ts))
    conn.execute("""INSERT INTO agent_reviews(invoice_id,run_no,engine,risk_level,recommendation,route_to,
                    summary,anomalies_json,cannot_determine_json,guardrail_notes,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                 (invoice_id, run_no, review["engine"], review["risk_level"], review["recommended_action"],
                  json.dumps(review["route_to"]), review["summary"], json.dumps(review["anomalies"]),
                  json.dumps(review["cannot_determine"]), json.dumps(review["guardrail_notes"]), ts))
    f = inv["cur"]["fields"]
    total = num(f.get("total_amount"))
    status = C.S_PENDING if inv["status"] == C.S_NEW else inv["status"]
    conn.execute("""UPDATE invoices SET run_no=?, risk_level=?, recommendation=?, status=?,
                    invoice_number=?, vendor_name=?, total_amount=?, currency=?, po_number=?, updated_at=?
                    WHERE id=?""",
                 (run_no, review["risk_level"], review["recommended_action"], status,
                  f.get("invoice_number"), f.get("vendor_name"),
                  float(total) if total is not None else None,
                  f.get("currency"), f.get("po_number"), ts, invoice_id))
    n_fail = sum(c["status"] == "FAIL" for c in checks)
    n_warn = sum(c["status"] == "WARN" for c in checks)
    db.audit(conn, invoice_id, "VALIDATED", actor,
             f"Run #{run_no} ({note}): {n_fail} FAIL, {n_warn} WARN, {len(checks) - n_fail - n_warn} PASS/SKIP")
    db.audit(conn, invoice_id, "AGENT_REVIEWED", f"agent:{review['engine']}",
             f"Run #{run_no}: risk {review['risk_level']}, recommendation "
             f"{agent.ACTION_LABEL[review['recommended_action']]}, route {', '.join(review['route_to'])}")
    conn.commit()
    return review


def process_new(conn, actor="system"):
    """Run the pipeline for every freshly ingested invoice."""
    ids = [r["id"] for r in db.rows(conn, "SELECT id FROM invoices WHERE status=? ORDER BY id", (C.S_NEW,))]
    for i in ids:
        run_pipeline(conn, i, actor)
    return ids


# ------------------------------------------------------- human corrections ---
def _same(a, b):
    if blank(a) and blank(b):
        return True
    na, nb = num(a), num(b)
    if na is not None and nb is not None:
        return abs(na - nb) < Decimal("1e-9")
    return str(a).strip() == str(b).strip()


def update_fields(conn, invoice_id, new_fields: dict, new_lines: list | None, editor: str, reason: str):
    inv = get_invoice(conn, invoice_id)
    if inv["status"] in C.FINAL_STATUSES:
        raise ValueError(f"Invoice is {inv['status']}; fields can no longer be edited")
    if not editor.strip():
        raise ValueError("Reviewer name is required")
    if len(reason.strip()) < 3:
        raise ValueError("Please give a short reason for the correction")
    cur, raw = inv["cur"], inv["raw"]
    changes = 0
    for k, v in new_fields.items():
        v = None if blank(v) else (num(v) if k in C.NUMERIC_FIELDS and num(v) is not None else
                                   (str(v).strip() if isinstance(v, str) else v))
        old = cur["fields"].get(k)
        if _same(old, v):
            continue
        conn.execute("""INSERT INTO field_edits(invoice_id,field,original_value,old_value,new_value,editor,
                        reason,created_at) VALUES(?,?,?,?,?,?,?,?)""",
                     (invoice_id, k, str(original_value(raw, k)), str(old), str(v), editor, reason, db.now()))
        cur["fields"][k] = v
        cur["confidence"][k] = 1.0
        if k not in cur["verified"]:
            cur["verified"].append(k)
        changes += 1
    if new_lines is not None:
        raw_lines = raw.get("line_items") or []
        for i, nl in enumerate(new_lines):
            if i >= len(cur["line_items"]):
                break
            ol = cur["line_items"][i]
            touched = False
            for k in ("po_line", "description", "quantity", "unit_price", "amount"):
                nv = nl.get(k)
                nv = None if (nv is None or (isinstance(nv, float) and nv != nv)) else nv
                if k in ("quantity", "unit_price", "amount"):
                    nv = num(nv)
                if k == "po_line" and nv is not None:
                    nv = int(num(nv)) if num(nv) is not None else nv
                if k == "description" and nv is not None:
                    nv = str(nv)
                if _same(ol.get(k), nv):
                    continue
                orig = raw_lines[i].get(k) if i < len(raw_lines) else None
                conn.execute("""INSERT INTO field_edits(invoice_id,field,original_value,old_value,new_value,
                                editor,reason,created_at) VALUES(?,?,?,?,?,?,?,?)""",
                             (invoice_id, f"line[{ol.get('line_no')}].{k}", str(orig), str(ol.get(k)),
                              str(nv), editor, reason, db.now()))
                ol[k] = nv
                touched = True
                changes += 1
            if touched:
                ol["confidence"] = 1.0
    if not changes:
        raise ValueError("No changes detected")
    conn.execute("UPDATE invoices SET current_json=?, updated_at=? WHERE id=?",
                 (json.dumps(cur, ensure_ascii=False, default=float), db.now(), invoice_id))
    db.audit(conn, invoice_id, "FIELDS_CORRECTED", editor, f"{changes} value(s) corrected. Reason: {reason}")
    conn.commit()
    return run_pipeline(conn, invoice_id, editor, "re-run after field correction")


# ---------------------------------------------------------------- decisions ---
def apply_decision(conn, invoice_id, action, actor, comment="", target=None):
    if action not in ACTION_TO_STATUS:
        raise ValueError("Unknown action")
    inv = get_invoice(conn, invoice_id)
    if inv["status"] in C.FINAL_STATUSES:
        raise ValueError(f"Invoice is already {inv['status']}")
    if not actor.strip():
        raise ValueError("Reviewer name is required (see sidebar)")
    checks = latest_checks(conn, inv)
    review = latest_review(conn, inv)
    comment = (comment or "").strip()
    if action == "approve":
        has_fail = any(c["status"] == "FAIL" for c in checks)
        if (has_fail or review["risk_level"] in ("High", "Critical")) and len(comment) < 5:
            raise ValueError("Approving with failed checks or High/Critical risk requires an override justification in the comment box.")
    elif len(comment) < 3:
        raise ValueError(f"A comment is required to {ACTION_LABEL[action].lower()}.")
    if action in ("request_info", "escalate") and not target:
        raise ValueError("Please choose who to route this to.")
    to_status = ACTION_TO_STATUS[action]
    conn.execute("""INSERT INTO approvals(invoice_id,run_no,action,from_status,to_status,actor,target,comment,
                    created_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                 (invoice_id, inv["run_no"], ACTION_LABEL[action], inv["status"], to_status, actor,
                  target if action in ("request_info", "escalate") else None, comment, db.now()))
    conn.execute("UPDATE invoices SET status=?, updated_at=? WHERE id=?", (to_status, db.now(), invoice_id))
    detail = f"{inv['status']} -> {to_status}" + (f"; routed to {target}" if target else "") + \
             (f"; comment: {comment}" if comment else "")
    db.audit(conn, invoice_id, f"DECISION_{action.upper()}", actor, detail)
    if action == "approve":
        _queue_erp(conn, inv, checks, actor)
    conn.commit()
    return to_status


# ----------------------------------------------------------------- mock ERP ---
def _queue_erp(conn, inv, checks, actor):
    f = inv["cur"]["fields"]
    r03 = next((c for c in checks if c["code"] == "R03"), None)
    vid = (r03["evidence"].get("data", {}) or {}).get("matched_vendor_id") if r03 else None
    zero = Decimal("0")
    lines_sum = sum((num(l.get("amount")) or zero for l in inv["cur"]["line_items"]), zero)
    gross = num(f.get("total_amount")) or zero
    tax = num(f.get("tax_amount")) or zero
    net = num(f.get("subtotal"))
    net = net if net is not None else (lines_sum or gross - tax)
    erp_id = conn.execute(
        """INSERT INTO erp_pending(invoice_id,vendor_id,vendor_name,invoice_number,po_number,currency,
           net_amount,tax_amount,gross_amount,posting_status,approved_by,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (inv["id"], vid, f.get("vendor_name"), f.get("invoice_number"), f.get("po_number"),
         f.get("currency"), float(net), float(tax), float(gross), "Pending Posting", actor, db.now())).lastrowid
    doc = f"PI-{date.today().year}-{erp_id:05d}"
    conn.execute("UPDATE erp_pending SET erp_doc_no=? WHERE id=?", (doc, erp_id))
    for r in match_table(checks):
        if r.get("po_line") is not None:
            conn.execute("INSERT INTO erp_lines VALUES(?,?,?,?,?,?)",
                         (erp_id, inv["id"], str(f.get("po_number")).strip().upper(), r["po_line"],
                          float(r["inv_qty"]) if r["inv_qty"] is not None else None,
                          float(r["inv_price"]) if r["inv_price"] is not None else None))
    db.audit(conn, inv["id"], "ERP_QUEUED", "mock-erp", f"Parked document {doc} (Pending Posting)")


def run_erp_posting(conn, actor="mock-erp"):
    """Simulated ERP batch: Pending Posting -> Posted. (No payment is made.)"""
    pend = db.rows(conn, "SELECT * FROM erp_pending WHERE posting_status='Pending Posting'")
    for p in pend:
        conn.execute("UPDATE erp_pending SET posting_status='Posted', posted_at=? WHERE id=?",
                     (db.now(), p["id"]))
        db.audit(conn, p["invoice_id"], "ERP_POSTED", actor, f"{p['erp_doc_no']} posted to ledger (simulated)")
    conn.commit()
    return len(pend)
