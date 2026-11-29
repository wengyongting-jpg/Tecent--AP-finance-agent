import os
import sys
import tempfile
import unittest
from datetime import date
from decimal import Decimal

os.environ["AP_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.rules import Ctx, build_match, num, r04_duplicate, r06_arithmetic, r07_price, r08_quantity, r09_po_ceiling


def make_ctx(**overrides):
    values = {
        "fields": {}, "conf": {}, "lines": [], "vendors": [], "po": None,
        "po_vendor": None, "po_lines": [], "grs": [], "prior_qty": {}, "others": [],
        "today": date.today(),
    }
    values.update(overrides)
    return Ctx(**values)


class DecimalMoneyTests(unittest.TestCase):
    def test_num_returns_decimal_and_rejects_invalid_values(self):
        self.assertEqual(num(0.1), Decimal("0.1"))
        self.assertEqual(num("S$1,234.50"), Decimal("1234.50"))
        self.assertIsInstance(num(1), Decimal)
        for value in (None, True, False, "", "not a number", "NaN", "Infinity"):
            with self.subTest(value=value):
                self.assertIsNone(num(value))

    def test_arithmetic_rounding_tolerance_is_exact(self):
        def check_total(total):
            ctx = make_ctx(fields={"subtotal": "100.00", "tax_amount": "9.00", "total_amount": total})
            return r06_arithmetic(ctx)

        self.assertEqual(check_total("109.05")["status"], "PASS")
        failed = check_total("109.050001")
        self.assertEqual(failed["status"], "FAIL")
        self.assertEqual(failed["issues"][0]["kind"], "AMOUNT_ARITHMETIC")

    def test_unit_price_two_percent_boundaries(self):
        cases = (("102.00", "OK"), ("98.00", "OK"),
                 ("102.000001", "Variance"), ("97.999999", "Variance"))
        for price, expected in cases:
            with self.subTest(price=price):
                ctx = make_ctx(
                    fields={},
                    lines=[{"line_no": 1, "po_line": 1, "description": "Widget",
                            "quantity": "1", "unit_price": price}],
                    po={"po_number": "PO-1"},
                    po_lines=[{"line_no": 1, "description": "Widget", "quantity": 1.0,
                               "unit_price": 100.0, "uom": "EA"}],
                    grs=[{"gr_number": "GR-1", "lines": {1: 1.0}}],
                    prior_qty={1: 0.0},
                )
                ctx.match = build_match(ctx)
                self.assertEqual(ctx.match[0]["price_status"], expected)
                result = r07_price(ctx)
                self.assertEqual(result["status"], "PASS" if expected == "OK" else "FAIL")

    def test_decimal_accumulation_is_deterministic(self):
        self.assertEqual(num(0.1) + num(0.2), Decimal("0.3"))
        ctx = make_ctx(
            fields={"subtotal": "0.3", "tax_amount": "0.027", "total_amount": "0.327"},
            lines=[{"line_no": 1, "amount": 0.1}, {"line_no": 2, "amount": 0.2}],
        )
        self.assertEqual(r06_arithmetic(ctx)["status"], "PASS")

    def test_duplicate_comparison_accepts_float_totals(self):
        ctx = make_ctx(
            fields={"invoice_number": "INV-1", "vendor_name": "Vendor", "total_amount": "100.00"},
            others=[{"id": 7, "inv_key": "INV1", "vendor_key": "vendor", "tax_key": "",
                     "total": 100.0, "status": "Approved", "source_file": "old.pdf"}],
        )
        result = r04_duplicate(ctx)
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("Amount is identical", result["issues"][0]["facts"][1])

    def test_float_receipts_and_po_lines_work_with_decimal_quantities(self):
        ctx = make_ctx(
            fields={"subtotal": "110.00"},
            lines=[{"line_no": 1, "po_line": 1, "description": "Widget",
                    "quantity": "11", "unit_price": "10", "amount": "110"}],
            po={"po_number": "PO-1"},
            po_lines=[{"line_no": 1, "description": "Widget", "quantity": 10.0,
                       "unit_price": 10.0, "uom": "EA"}],
            grs=[{"gr_number": "GR-1", "lines": {1: 10.0}}],
            prior_qty={1: 0.0},
        )
        ctx.match = build_match(ctx)
        self.assertEqual(ctx.match[0]["qty_status"], "Exceeds receipt")
        self.assertEqual(r08_quantity(ctx)["status"], "FAIL")
        self.assertEqual(r09_po_ceiling(ctx)["status"], "FAIL")


if __name__ == "__main__":
    unittest.main()
