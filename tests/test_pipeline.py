"""End-to-end tests of the core (no Streamlit needed). Run: python -m unittest discover -s tests -v"""
import os, sys, tempfile, unittest
os.environ["AP_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config as C
from core import db, mock_data, ingest, pipeline


class AP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = db.connect(); db.init_db(cls.conn); mock_data.seed_master(cls.conn)
        mock_data.generate_samples()
        ingest.ingest_folder(cls.conn)
        pipeline.process_new(cls.conn)

    def inv(self, n):
        return db.one(self.conn, "SELECT * FROM invoices WHERE id=?", (n,))

    def kinds(self, n):
        return {a["kind"] for a in pipeline.latest_review(self.conn, pipeline.get_invoice(self.conn, n))["anomalies"]}

    def test_01_scenarios(self):
        self.assertEqual((self.inv(1)["risk_level"], self.inv(1)["recommendation"]), ("Low", "APPROVE"))
        self.assertEqual(self.inv(2)["recommendation"], "APPROVE")            # +1.19% inside tolerance
        self.assertIn("PRICE_VARIANCE", self.kinds(3))
        self.assertIn("OVER_INVOICED_QTY", self.kinds(4))
        self.assertIn("DUPLICATE_INVOICE", self.kinds(5)); self.assertEqual(self.inv(5)["recommendation"], "REJECT")
        self.assertIn("VENDOR_IMPERSONATION_RISK", self.kinds(6)); self.assertEqual(self.inv(6)["risk_level"], "Critical")
        self.assertIn("NO_PO_REFERENCE", self.kinds(7))
        self.assertIn("NO_GOODS_RECEIPT", self.kinds(9))

    def test_02_no_po_is_reported_as_cannot_determine(self):
        rev = pipeline.latest_review(self.conn, pipeline.get_invoice(self.conn, 7))
        self.assertTrue(any("NOT performed" in c for c in rev["cannot_determine"]))
        self.assertNotIn("PRICE_VARIANCE", self.kinds(7))                      # nothing invented

    def test_03_correct_ocr_and_rerun_keeps_original(self):
        self.assertIn("AMOUNT_ARITHMETIC", self.kinds(8))
        pipeline.update_fields(self.conn, 8, {"total_amount": "392.40"}, None, "tester", "total misread by OCR")
        i = pipeline.get_invoice(self.conn, 8)
        self.assertEqual(i["raw"]["fields"]["total_amount"]["value"], 382.4)   # original preserved
        self.assertEqual(i["cur"]["fields"]["total_amount"], 392.4)
        self.assertEqual(i["run_no"], 2)
        self.assertNotIn("AMOUNT_ARITHMETIC", self.kinds(8))
        self.assertEqual(len(db.rows(self.conn, "SELECT * FROM field_edits WHERE invoice_id=8")), 1)

    def test_04_decision_guards_and_erp(self):
        with self.assertRaises(ValueError):                                     # reject needs a comment
            pipeline.apply_decision(self.conn, 5, "reject", "tester", "")
        with self.assertRaises(ValueError):                                     # high risk approve needs override
            pipeline.apply_decision(self.conn, 3, "approve", "tester", "")
        pipeline.apply_decision(self.conn, 1, "approve", "tester", "")
        erp = db.one(self.conn, "SELECT * FROM erp_pending WHERE invoice_id=1")
        self.assertEqual((erp["posting_status"], erp["gross_amount"]), ("Pending Posting", 3270.0))
        with self.assertRaises(ValueError):                                     # final state
            pipeline.apply_decision(self.conn, 1, "reject", "tester", "oops")
        # approved qty now counts as invoiced -> the duplicate is also over-invoiced
        pipeline.run_pipeline(self.conn, 5, "tester", "re-run")
        self.assertIn("OVER_INVOICED_QTY", self.kinds(5))
        pipeline.apply_decision(self.conn, 5, "reject", "tester", "Duplicate of #1")
        pipeline.apply_decision(self.conn, 4, "escalate", "tester", "Check receipt", "Business Owner")
        self.assertEqual(self.inv(4)["status"], C.S_ESCALATED)
        self.assertEqual(pipeline.run_erp_posting(self.conn), 1)

    def test_05_audit_trail(self):
        ev = {r["event"] for r in db.rows(self.conn, "SELECT event FROM audit_log WHERE invoice_id=1")}
        self.assertTrue({"INGESTED", "VALIDATED", "AGENT_REVIEWED", "DECISION_APPROVE", "ERP_QUEUED", "ERP_POSTED"} <= ev)

    def test_06_bad_json_rejected_and_hash_dedup(self):
        iid, msg = ingest.ingest_json_bytes(self.conn, "bad.json", b'{"foo": 1}')
        self.assertIsNone(iid)
        src = (C.INBOX_DIR / "INV_0001.json").read_bytes()
        iid, msg = ingest.ingest_json_bytes(self.conn, "INV_0001.json", src)
        self.assertIn("already ingested", msg)


if __name__ == "__main__":
    unittest.main()
