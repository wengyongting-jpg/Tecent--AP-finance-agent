"""AP Invoice Pre-review Agent - Streamlit dashboard.
Run:  streamlit run app.py
"""
import base64
import json
from decimal import Decimal
from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

import config as C
from core import agent, db, ingest, mock_data, pipeline

st.set_page_config(page_title="AP Invoice Pre-review Agent", page_icon="🧾", layout="wide")

# ------------------------------------------------------------------ styling ---
st.markdown("""
<style>
.block-container {padding-top: 1.6rem; max-width: 1500px;}
.badge {display:inline-block; padding:2px 10px; border-radius:12px; color:#fff; font-size:0.78rem;
        font-weight:600; margin-right:6px; vertical-align:middle; white-space:nowrap;}
.hdr {font-size:0.78rem; font-weight:700; color:#5b6b82; text-transform:uppercase; letter-spacing:.04em;}
.small {color:#5b6b82; font-size:0.85rem;}
div[data-testid="stMetricValue"] {font-size:1.35rem;}
</style>""", unsafe_allow_html=True)

RISK_COLOR = {"Low": "#1a7f4b", "Medium": "#b7791f", "High": "#c53030", "Critical": "#7b1113"}
STATUS_COLOR = {C.S_PENDING: "#2b6cb0", C.S_APPROVED: "#1a7f4b", C.S_REJECTED: "#718096",
                C.S_INFO: "#b7791f", C.S_ESCALATED: "#6b46c1", C.S_NEW: "#4a5568"}
SEV_ICON = {"Critical": "🟥", "High": "🔴", "Medium": "🟠", "Low": "🟡", "Info": "🔵"}
CHECK_ICON = {"PASS": "✅", "WARN": "⚠️", "FAIL": "❌", "SKIP": "⏭️", "INFO": "ℹ️"}
PAGES = ["📥 Invoice Queue", "🔍 Invoice Review", "🏦 Mock ERP", "🧾 Audit Trail", "⚙️ Master Data & Settings"]


def badge(text, color):
    return f'<span class="badge" style="background:{color}">{text}</span>'


def risk_badge(r):
    return badge(f"Risk: {r}", RISK_COLOR.get(r, "#4a5568")) if r else ""


def status_badge(s):
    return badge(s, STATUS_COLOR.get(s, "#4a5568"))


def money(cur, v):
    return f"{cur or ''} {v:,.2f}".strip() if isinstance(v, (int, float, Decimal)) else "—"


# ---------------------------------------------------------------- bootstrap ---
def bootstrap():
    conn = db.connect()
    db.init_db(conn)
    mock_data.seed_master(conn)
    if not (C.INBOX_DIR.exists() and any(C.INBOX_DIR.glob("*.json"))):
        mock_data.generate_samples()
    return conn


conn = bootstrap()
st.session_state.setdefault("nav", PAGES[0])
st.session_state.setdefault("up_n", 0)


def open_invoice(inv_id):
    st.session_state["sel"] = inv_id
    st.session_state["nav"] = PAGES[1]


def flash():
    f = st.session_state.pop("flash", None)
    if f:
        getattr(st, f[0])(f[1])


def set_flash(level, msg):
    st.session_state["flash"] = (level, msg)


# ------------------------------------------------------------------ sidebar ---
with st.sidebar:
    st.markdown("## 🧾 AP Pre-review Agent")
    st.caption("UiPath OCR → rules → AI Agent → human approval → mock ERP")
    st.radio("Navigation", PAGES, key="nav", label_visibility="collapsed")
    st.divider()
    reviewer = st.text_input("Reviewer (recorded in audit trail)", value="ap.reviewer", key="reviewer")
    st.divider()
    engine = "LLM + guardrails" if agent.llm_enabled() else "Rule-grounded (offline)"
    st.caption(f"**Agent engine:** {engine}")
    st.caption("No real ERP connection · no payment function")


# ---------------------------------------------------------------- page: queue ---
def page_queue():
    st.title("Invoice Queue")
    flash()
    invs = db.rows(conn, "SELECT * FROM invoices ORDER BY id DESC")

    k = st.columns(5)
    k[0].metric("Invoices", len(invs))
    k[1].metric("Awaiting decision", sum(i["status"] in (C.S_PENDING, C.S_INFO, C.S_ESCALATED) for i in invs))
    k[2].metric("High / Critical risk", sum(i["risk_level"] in ("High", "Critical") for i in invs))
    k[3].metric("Approved", sum(i["status"] == C.S_APPROVED for i in invs))
    k[4].metric("Rejected", sum(i["status"] == C.S_REJECTED for i in invs))

    with st.expander("➕ Ingest UiPath output", expanded=not invs):
        a, b = st.columns(2, gap="large")
        with a:
            st.markdown("**Option A · Upload JSON produced by the UiPath Robot**")
            n = st.session_state.up_n
            ups = st.file_uploader("UiPath JSON file(s)", type=["json"], accept_multiple_files=True,
                                   key=f"up_json_{n}")
            atts = st.file_uploader("Optional: original invoice PDF/image (matched by file name)",
                                    type=["pdf", "png", "jpg", "jpeg"], accept_multiple_files=True,
                                    key=f"up_att_{n}")
            if st.button("Ingest & run pre-review", disabled=not ups, key="btn_up"):
                amap = {x.name.lower(): x.getvalue() for x in (atts or [])}
                msgs = [ingest.ingest_json_bytes(conn, f.name, f.getvalue(), amap)[1] for f in ups]
                pipeline.process_new(conn, "system")
                set_flash("success", "\n\n".join(msgs))
                st.session_state.up_n += 1
                st.rerun()
        with b:
            st.markdown("**Option B · Read the UiPath output folder**")
            st.code(str(C.INBOX_DIR), language=None)
            st.caption("The Robot writes `<invoice>.json` (+ the source PDF/PNG) here. "
                       "Already-ingested files are skipped (SHA-256 of the JSON).")
            if st.button("Scan folder & run pre-review", type="primary", key="btn_scan"):
                res = ingest.ingest_folder(conn)
                done = pipeline.process_new(conn, "system")
                set_flash("success", f"{len(res)} file(s) found, {len(done)} new invoice(s) pre-reviewed.")
                st.rerun()

    if not invs:
        st.info("No invoices yet. Use **Scan folder** above to load the demo output from the UiPath Robot.")
        return

    f1, f2, f3 = st.columns([2, 2, 2])
    st_f = f1.multiselect("Status", C.ALL_STATUSES, default=C.ALL_STATUSES)
    rk_f = f2.multiselect("Risk", ["Low", "Medium", "High", "Critical"],
                          default=["Low", "Medium", "High", "Critical"])
    q = f3.text_input("Search (invoice no. / vendor / PO)").strip().lower()
    view = [i for i in invs if i["status"] in st_f and (i["risk_level"] in rk_f or not i["risk_level"])
            and (not q or q in f"{i['invoice_number']} {i['vendor_name']} {i['po_number']}".lower())]

    W = [0.5, 1.7, 2.7, 1.5, 1.2, 1.1, 1.7, 2.0, 0.8]
    h = st.columns(W)
    for c, t in zip(h, ["ID", "Invoice no.", "Vendor", "Amount", "PO", "Risk", "Status", "Agent recommendation", ""]):
        c.markdown(f'<span class="hdr">{t}</span>', unsafe_allow_html=True)
    st.divider()
    for i in view:
        c = st.columns(W)
        c[0].write(f"#{i['id']}")
        c[1].write(i["invoice_number"] or "—")
        c[2].write(i["vendor_name"] or "—")
        c[3].write(money(i["currency"], i["total_amount"]))
        c[4].write(i["po_number"] or "—")
        c[5].markdown(badge(i["risk_level"], RISK_COLOR.get(i["risk_level"], "#4a5568")) if i["risk_level"] else "—",
                      unsafe_allow_html=True)
        c[6].markdown(status_badge(i["status"]), unsafe_allow_html=True)
        c[7].write(agent.ACTION_LABEL.get(i["recommendation"], "—"))
        c[8].button("Open", key=f"open_{i['id']}", on_click=open_invoice, args=(i["id"],))
    if not view:
        st.caption("No invoices match the filters.")


# --------------------------------------------------------------- page: review ---
def show_document(inv):
    p, pdf = inv.get("preview_path"), inv.get("pdf_path")
    if p and Path(p).exists():
        st.image(p)
    elif pdf and Path(pdf).exists():
        b64 = base64.b64encode(Path(pdf).read_bytes()).decode()
        components.html(f'<iframe src="data:application/pdf;base64,{b64}" width="100%" height="620" '
                        f'style="border:1px solid #ddd"></iframe>', height=640)
    else:
        st.info("The original document was not delivered with the JSON. Upload it together with the JSON to see it here.")
    if pdf and Path(pdf).exists():
        st.download_button("⬇ Download original PDF", data=Path(pdf).read_bytes(),
                           file_name=Path(pdf).name, mime="application/pdf", key=f"dl_{inv['id']}")
    raw = inv["raw"]
    st.caption(f"Source: {inv['source_file']} · {raw.get('robot', 'UiPath')} · extracted {raw.get('extracted_at', 'n/a')}")


def decision_panel(inv, review):
    st.markdown("#### Reviewer decision")
    if inv["status"] in C.FINAL_STATUSES:
        st.info(f"This invoice is **{inv['status']}** — no further actions are possible. See History for the record.")
        if inv["status"] == C.S_APPROVED:
            erp = db.one(conn, "SELECT * FROM erp_pending WHERE invoice_id=?", (inv["id"],))
            if erp:
                st.success(f"ERP document **{erp['erp_doc_no']}** · {erp['posting_status']}")
        return
    routes = review["route_list"] if review else []
    idx = C.ROUTE_TARGETS.index(routes[0]) if routes and routes[0] in C.ROUTE_TARGETS else 0
    with st.form(f"decision_{inv['id']}_{inv['run_no']}"):
        comment = st.text_area("Comment / justification", height=90,
                               placeholder="Required for Reject / Request info / Escalate, and for Approve when checks failed or risk is High.")
        target = st.selectbox("Route to (Escalate / Request More Information)", C.ROUTE_TARGETS, index=idx)
        r1 = st.columns(2)
        r2 = st.columns(2)
        b_app = r1[0].form_submit_button("✅ Approve", type="primary")
        b_rej = r1[1].form_submit_button("⛔ Reject")
        b_info = r2[0].form_submit_button("📨 Request More Info")
        b_esc = r2[1].form_submit_button("⬆️ Escalate")
    action = "approve" if b_app else "reject" if b_rej else "request_info" if b_info else "escalate" if b_esc else None
    if action:
        try:
            status = pipeline.apply_decision(conn, inv["id"], action, st.session_state.reviewer, comment, target)
            msg = f"Invoice #{inv['id']} → **{status}**."
            if action == "approve":
                msg += " Parked in the mock ERP as *Pending Posting*."
            set_flash("success", msg)
            st.rerun()
        except ValueError as e:
            st.error(str(e))


def tab_agent(inv, review, checks):
    if not review:
        st.info("No agent review yet.")
        return
    with st.container(border=True):
        st.markdown(f"### {agent.ACTION_LABEL[review['recommendation']]}")
        st.markdown(risk_badge(review["risk_level"]) + badge("Route: " + " → ".join(review["route_list"]), "#2d3748"),
                    unsafe_allow_html=True)
        st.write(review["summary"])
        st.caption(f"Engine: {review['engine']} · run #{inv['run_no']} · {review['created_at']} · "
                   "Recommendation only — a human makes the final decision.")
        for n in review["notes"]:
            st.caption(f"🛡️ {n}")
    if review["cannot_determine"]:
        st.warning("**Cannot determine (insufficient information — nothing has been assumed):**\n\n" +
                   "\n".join(f"- {c}" for c in review["cannot_determine"]))
    if not review["anomalies"]:
        st.success("No anomalies detected.")
    for a in review["anomalies"]:
        with st.expander(f"{SEV_ICON.get(a['severity'], '•')} {a['severity']} · {a['title']}   →   {a['route_to']}",
                         expanded=a["severity"] in ("High", "Critical")):
            st.markdown(f"**Why it matters** — {a['reason']}")
            if a["evidence"]:
                st.markdown("**Evidence**\n" + "\n".join(f"- {e}" for e in a["evidence"]))
            st.markdown(f"**Suggested action** — {a['suggested_action']}")
            st.caption(f"Checks: {', '.join(a['checks']) or '—'} · written by: {a['source']}")
    if inv["status"] not in C.FINAL_STATUSES:
        if st.button("↻ Re-run pre-review", key=f"rerun_{inv['id']}"):
            pipeline.run_pipeline(conn, inv["id"], st.session_state.reviewer, "manual re-run")
            set_flash("success", "Pre-review re-run completed.")
            st.rerun()


def tab_fields(inv):
    raw, cur = inv["raw"], inv["cur"]
    edited = {e["field"] for e in db.rows(conn, "SELECT DISTINCT field FROM field_edits WHERE invoice_id=?", (inv["id"],))}
    rows = []
    for k in C.HEADER_FIELDS:
        rf = raw.get("fields", {}).get(k)
        conf = rf.get("confidence") if isinstance(rf, dict) else None
        ov, cv = ingest.original_value(raw, k), cur["fields"].get(k)
        state = "✏️ corrected" if k in edited else ("⚠️ verify" if conf is not None and conf < C.CONF_WARN else "✔")
        rows.append({"Field": C.FIELD_LABELS[k], "Original (UiPath)": "" if ov is None else str(ov),
                     "Current": "" if cv is None else str(cv),
                     "OCR confidence": None if conf is None else conf * 100, "State": state})
    st.dataframe(pd.DataFrame(rows), hide_index=True, column_config={
        "OCR confidence": st.column_config.ProgressColumn("OCR confidence", min_value=0, max_value=100, format="%d%%")})
    st.markdown("**Line items (current values)**")
    ldf = pd.DataFrame(cur["line_items"])
    if not ldf.empty:
        st.dataframe(ldf.rename(columns={"line_no": "Line", "po_line": "PO line", "description": "Description",
                                         "quantity": "Qty", "unit_price": "Unit price", "amount": "Amount",
                                         "confidence": "OCR conf."}), hide_index=True)
    if inv["status"] in C.FINAL_STATUSES:
        return
    with st.expander("✏️ Correct extracted values (the original UiPath data is always preserved)"):
        stamp = f"{inv['id']}_{inv['updated_at']}"
        with st.form(f"edit_{stamp}"):
            cols = st.columns(2)
            vals = {}
            for i, k in enumerate(C.HEADER_FIELDS):
                v = cur["fields"].get(k)
                txt = "" if v is None else (f"{v:.2f}" if k in C.NUMERIC_FIELDS and isinstance(v, (int, float)) else str(v))
                vals[k] = cols[i % 2].text_input(C.FIELD_LABELS[k], value=txt, key=f"f_{k}_{stamp}")
            new_lines = None
            if cur["line_items"]:
                st.markdown("Line items")
                base = pd.DataFrame(cur["line_items"])[["line_no", "po_line", "description", "quantity", "unit_price", "amount"]]
                edf = st.data_editor(base, key=f"lines_{stamp}", hide_index=True, num_rows="fixed", disabled=["line_no"])
                new_lines = edf.to_dict("records")
            reason = st.text_input("Reason for correction (required)", key=f"reason_{stamp}")
            ok = st.form_submit_button("Save corrections & re-run pre-review", type="primary")
        if ok:
            try:
                pipeline.update_fields(conn, inv["id"], vals, new_lines, st.session_state.reviewer, reason)
                set_flash("success", "Corrections saved; rules and agent were re-run on the corrected data.")
                st.rerun()
            except ValueError as e:
                st.error(str(e))


def tab_match(inv, checks):
    po_no = str(inv["cur"]["fields"].get("po_number") or "").strip().upper()
    po = db.one(conn, """SELECT p.*, v.name AS vendor_name FROM purchase_orders p
                         LEFT JOIN vendors v ON v.vendor_id=p.vendor_id WHERE po_number=?""", (po_no,)) if po_no else None
    if not po:
        st.warning("No PO could be matched — the three-way match was **not performed** "
                   "(missing or unknown PO number). The agent does not assume any PO data.")
        return
    c = st.columns(4)
    c[0].metric("PO", po["po_number"])
    c[1].metric("PO vendor", po["vendor_name"])
    c[2].metric("PO status", po["status"])
    c[3].metric("Business owner", po["business_owner"])
    grs = db.rows(conn, "SELECT * FROM goods_receipts WHERE po_number=?", (po_no,))
    if grs:
        st.caption("Goods receipts: " + " · ".join(f"{g['gr_number']} ({g['gr_date']})" for g in grs))
    else:
        st.caption("Goods receipts: none recorded for this PO")
    rows = []
    for r in pipeline.match_table(checks):
        rows.append({
            "Inv line": r["inv_line"], "PO line": r["po_line"], "Description": r["description"],
            "PO qty": r["po_qty"], "Received (GR)": r["received"], "Already invoiced": r["prior_invoiced"],
            "Billable now": r["billable_qty"], "Invoiced qty": r["inv_qty"],
            "Qty check": ("✅ " if r["qty_status"] == "OK" else "❌ ") + r["qty_status"],
            "PO price": r["po_price"], "Invoice price": r["inv_price"],
            "Variance": None if r["price_var_pct"] is None else f"{r['price_var_pct']:+.2%}",
            "Price check": ("✅ " if r["price_status"] == "OK" else "❌ ") + r["price_status"]})
    if rows:
        st.dataframe(pd.DataFrame(rows), hide_index=True)
    st.caption(f"Tolerances: price ±{C.PRICE_TOL_PCT:.1%} · quantity vs receipt ±{C.QTY_TOL:g} · "
               f"PO value +{C.PO_VALUE_TOL_PCT:.0%}")


def tab_checks(checks):
    rows = [{"Code": c["code"], "Check": c["name"], "Result": f"{CHECK_ICON[c['status']]} {c['status']}",
             "Detail": c["message"]} for c in checks if c["code"] != "MATCH"]
    st.dataframe(pd.DataFrame(rows), hide_index=True, column_config={"Detail": st.column_config.TextColumn(width="large")})
    st.caption("PASS = ok · WARN = review · FAIL = rule broken · SKIP = could not be evaluated (insufficient data)")


def tab_history(inv):
    st.markdown("**Audit trail**")
    a = db.rows(conn, "SELECT created_at AS time, event, actor, detail FROM audit_log WHERE invoice_id=? ORDER BY id", (inv["id"],))
    st.dataframe(pd.DataFrame(a), hide_index=True, column_config={"detail": st.column_config.TextColumn(width="large")})
    d = db.rows(conn, "SELECT created_at AS time, action, from_status, to_status, actor, target, comment FROM approvals WHERE invoice_id=? ORDER BY id", (inv["id"],))
    if d:
        st.markdown("**Human decisions**")
        st.dataframe(pd.DataFrame(d), hide_index=True)
    e = db.rows(conn, "SELECT created_at AS time, field, original_value, old_value, new_value, editor, reason FROM field_edits WHERE invoice_id=? ORDER BY id", (inv["id"],))
    if e:
        st.markdown("**Field corrections** (original UiPath value kept)")
        st.dataframe(pd.DataFrame(e), hide_index=True)


def page_review():
    st.title("Invoice Review")
    flash()
    invs = db.rows(conn, "SELECT id, invoice_number, vendor_name, status FROM invoices ORDER BY id")
    if not invs:
        st.info("No invoices yet — ingest UiPath output on the Invoice Queue page.")
        return
    ids = [i["id"] for i in invs]
    sel = st.session_state.get("sel", ids[0])
    sel = sel if sel in ids else ids[0]
    labels = {i["id"]: f"#{i['id']} · {i['invoice_number'] or '(no number)'} · {i['vendor_name'] or '?'} · {i['status']}" for i in invs}
    top = st.columns([5, 1.3])
    chosen = top[0].selectbox("Invoice", ids, index=ids.index(sel), format_func=labels.get)
    st.session_state["sel"] = chosen
    pend = [i["id"] for i in invs if i["status"] in (C.S_PENDING, C.S_INFO, C.S_ESCALATED) and i["id"] != chosen]
    nxt = next((p for p in pend if p > chosen), pend[0] if pend else None)
    top[1].write("")
    top[1].button("Next pending ▶", disabled=nxt is None, on_click=open_invoice, args=(nxt,), key="btn_next")

    inv = pipeline.get_invoice(conn, chosen)
    checks = pipeline.latest_checks(conn, inv)
    review = pipeline.latest_review(conn, inv)
    f = inv["cur"]["fields"]

    st.markdown(f"## {inv['invoice_number'] or '(no invoice number)'} &nbsp;" + status_badge(inv["status"]) +
                risk_badge(inv["risk_level"]), unsafe_allow_html=True)
    m = st.columns(4)
    m[0].metric("Vendor", f.get("vendor_name") or "—")
    m[1].metric("Total", money(f.get("currency"), pipeline.num(f.get("total_amount"))))
    m[2].metric("PO", f.get("po_number") or "—")
    m[3].metric("Agent recommendation", agent.ACTION_LABEL.get(inv["recommendation"], "—"))

    left, right = st.columns([5, 7], gap="large")
    with left:
        st.markdown("#### Original document")
        show_document(inv)
        st.divider()
        decision_panel(inv, review)
    with right:
        t = st.tabs(["🤖 Agent Analysis", "📝 OCR Fields", "🔗 Three-way Match", "✅ Rule Checks", "🕘 History"])
        with t[0]:
            tab_agent(inv, review, checks)
        with t[1]:
            tab_fields(inv)
        with t[2]:
            tab_match(inv, checks)
        with t[3]:
            tab_checks(checks)
        with t[4]:
            tab_history(inv)


# ------------------------------------------------------------------ page: ERP ---
def page_erp():
    st.title("Mock ERP · Pending Posting")
    st.caption("Simulation only: approved invoices are parked here as *Pending Posting*. "
               "No real ERP connection and no payment function.")
    flash()
    erp = db.rows(conn, "SELECT * FROM erp_pending ORDER BY id DESC")
    pend = [e for e in erp if e["posting_status"] == "Pending Posting"]
    k = st.columns(3)
    k[0].metric("Pending posting", len(pend))
    k[1].metric("Pending amount", f"{sum(e['gross_amount'] or 0 for e in pend):,.2f}")
    k[2].metric("Posted", sum(e["posting_status"] == "Posted" for e in erp))
    if st.button("▶ Run ERP posting batch (simulated)", type="primary", disabled=not pend):
        n = pipeline.run_erp_posting(conn)
        set_flash("success", f"{n} document(s) posted to the (mock) ledger.")
        st.rerun()
    if not erp:
        st.info("Nothing here yet. Approve an invoice on the Review page and it will appear in this list.")
        return
    df = pd.DataFrame(erp).rename(columns={
        "erp_doc_no": "ERP doc", "invoice_id": "Invoice ID", "vendor_id": "Vendor ID", "vendor_name": "Vendor",
        "invoice_number": "Invoice no.", "po_number": "PO", "currency": "Cur.", "net_amount": "Net",
        "tax_amount": "Tax", "gross_amount": "Gross", "posting_status": "Posting status",
        "approved_by": "Approved by", "created_at": "Parked at", "posted_at": "Posted at"})
    st.dataframe(df.drop(columns=["id"]), hide_index=True)


# ---------------------------------------------------------------- page: audit ---
def page_audit():
    st.title("Audit Trail")
    st.caption("Complete, append-only record: ingestion, rule results, agent advice, corrections, human decisions, ERP events.")
    invs = db.rows(conn, "SELECT id, invoice_number FROM invoices ORDER BY id")
    opts = [None] + [i["id"] for i in invs]
    names = {i["id"]: f"#{i['id']} · {i['invoice_number']}" for i in invs}
    pick = st.selectbox("Invoice", opts, format_func=lambda x: "All invoices" if x is None else names[x])
    w, p = ("WHERE invoice_id=?", (pick,)) if pick else ("", ())
    t = st.tabs(["Events", "Human decisions", "Field corrections", "Agent reviews", "Rule results"])
    with t[0]:
        df = pd.DataFrame(db.rows(conn, f"SELECT created_at AS time, invoice_id, event, actor, detail FROM audit_log {w} ORDER BY id", p))
        st.dataframe(df, hide_index=True, column_config={"detail": st.column_config.TextColumn(width="large")})
        if not df.empty:
            st.download_button("⬇ Export CSV", df.to_csv(index=False).encode("utf-8-sig"), "audit_trail.csv", "text/csv")
    with t[1]:
        st.dataframe(pd.DataFrame(db.rows(conn, f"SELECT created_at AS time, invoice_id, run_no, action, from_status, to_status, actor, target, comment FROM approvals {w} ORDER BY id", p)), hide_index=True)
    with t[2]:
        st.dataframe(pd.DataFrame(db.rows(conn, f"SELECT created_at AS time, invoice_id, field, original_value, old_value, new_value, editor, reason FROM field_edits {w} ORDER BY id", p)), hide_index=True)
    with t[3]:
        st.dataframe(pd.DataFrame(db.rows(conn, f"SELECT created_at AS time, invoice_id, run_no, engine, risk_level, recommendation, route_to, summary FROM agent_reviews {w} ORDER BY id", p)), hide_index=True)
    with t[4]:
        st.dataframe(pd.DataFrame(db.rows(conn, f"SELECT created_at AS time, invoice_id, run_no, code, name, status, message FROM validation_results {w} {'AND' if w else 'WHERE'} code!='MATCH' ORDER BY id", p)), hide_index=True)


# -------------------------------------------------------------- page: settings ---
def page_settings():
    st.title("Master Data & Settings")
    flash()
    t = st.tabs(["Vendors", "Purchase orders", "Goods receipts", "Tolerances", "Agent & demo"])
    with t[0]:
        st.dataframe(pd.DataFrame(db.rows(conn, "SELECT * FROM vendors")), hide_index=True)
    with t[1]:
        st.dataframe(pd.DataFrame(db.rows(conn, """SELECT p.po_number, p.vendor_id, v.name vendor, p.po_date, p.status,
            p.business_owner, l.line_no, l.description, l.quantity, l.unit_price, l.prior_invoiced_qty
            FROM purchase_orders p JOIN po_lines l USING(po_number) LEFT JOIN vendors v USING(vendor_id)
            ORDER BY p.po_number, l.line_no""")), hide_index=True)
    with t[2]:
        st.dataframe(pd.DataFrame(db.rows(conn, """SELECT g.gr_number, g.po_number, g.gr_date, l.po_line_no, l.quantity
            FROM goods_receipts g JOIN gr_lines l USING(gr_number) ORDER BY g.gr_number""")), hide_index=True)
    with t[3]:
        st.dataframe(pd.DataFrame([
            ("Unit price vs PO", f"±{C.PRICE_TOL_PCT:.1%}"), ("Quantity vs received & not yet invoiced", f"±{C.QTY_TOL:g}"),
            ("Cumulative invoiced value vs PO value", f"+{C.PO_VALUE_TOL_PCT:.0%}"),
            ("Arithmetic rounding", f"{C.ROUNDING_TOL:.2f}"), ("Tax rate", f"±{C.TAX_RATE_TOL:.1%} (default {C.DEFAULT_TAX_RATE:.0%})"),
            ("OCR confidence: verify / must correct", f"< {C.CONF_WARN:.0%} / < {C.CONF_FAIL:.0%}"),
            ("Max invoice age", f"{C.MAX_INVOICE_AGE_DAYS} days")], columns=["Rule", "Tolerance"]), hide_index=True)
        st.caption("Edit values in config.py.")
    with t[4]:
        st.markdown(f"**Agent mode:** `{C.AGENT_MODE}` · **LLM active:** `{agent.llm_enabled()}` · model `{C.LLM_MODEL}`")
        st.caption("Set ANTHROPIC_API_KEY (and `pip install anthropic`) to let an LLM write the analysis narrative. "
                   "Guardrails prevent it from dropping anomalies or lowering risk.")
        st.divider()
        st.markdown("**Reset demo** — deletes all invoices, decisions, ERP documents and audit records.")
        if st.checkbox("I understand this cannot be undone") and st.button("Reset demo database"):
            conn.close()
            db.reset_db()
            set_flash("success", "Demo database reset. Re-ingest the UiPath folder to start again.")
            st.rerun()


# ------------------------------------------------------------------- routing ---
{PAGES[0]: page_queue, PAGES[1]: page_review, PAGES[2]: page_erp,
 PAGES[3]: page_audit, PAGES[4]: page_settings}[st.session_state.nav]()
