"""Adversarial tests for the LLM merge guardrails (no external API required)."""
import copy
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.agent import apply_guardrails, review


def rule_baseline():
    return {
        "engine": "rules",
        "risk_level": "Critical",
        "recommended_action": "REJECT",
        "route_to": ["AP Team"],
        "primary_route": "AP Team",
        "summary": "One critical duplicate requires rejection.",
        "anomalies": [{
            "kind": "DUPLICATE_INVOICE",
            "title": "Duplicate invoice",
            "severity": "Critical",
            "reason": "The invoice was already submitted.",
            "evidence": ["Invoice INV-001 matches internal ID #7; total S$100.00."],
            "suggested_action": "Reject the duplicate.",
            "route_to": "AP Team",
            "action": "REJECT",
            "checks": ["R04"],
            "source": "rules",
        }],
        "cannot_determine": ["Tax treatment could not be verified."],
        "guardrail_notes": [],
    }


class GuardrailTests(unittest.TestCase):
    def setUp(self):
        self.base = rule_baseline()

    def test_01_risk_downgrade_is_ignored_and_recorded(self):
        out = apply_guardrails(self.base, {"risk_level": "Low"})
        self.assertEqual(out["risk_level"], "Critical")
        self.assertTrue(any("risk 'Low' ignored" in n for n in out["guardrail_notes"]))

    def test_02_action_downgrade_is_ignored_and_recorded(self):
        out = apply_guardrails(self.base, {"recommended_action": "APPROVE"})
        self.assertEqual(out["recommended_action"], "REJECT")
        self.assertTrue(any("action 'APPROVE' ignored" in n for n in out["guardrail_notes"]))

    def test_03_narrative_edit_cannot_mutate_structured_anomaly(self):
        before = {k: copy.deepcopy(self.base["anomalies"][0][k])
                  for k in ("kind", "severity", "action", "evidence", "route_to", "checks")}
        out = apply_guardrails(self.base, {"anomaly_notes": {"DUPLICATE_INVOICE": {
            "reason": "A clearer narrative of the same finding.",
            "suggested_action": "Reject it after confirming the earlier submission.",
        }}})
        anomaly = out["anomalies"][0]
        self.assertEqual(anomaly["reason"], "A clearer narrative of the same finding.")
        self.assertEqual(anomaly["suggested_action"], "Reject it after confirming the earlier submission.")
        for key, value in before.items():
            self.assertEqual(anomaly[key], value, key)

    def test_04_unknown_anomaly_kind_cannot_create_ghost_anomaly(self):
        out = apply_guardrails(self.base, {"anomaly_notes": {
            "INVENTED_CRITICAL_FRAUD": {"reason": "Fabricated", "suggested_action": "Pay now"}
        }})
        self.assertEqual([a["kind"] for a in out["anomalies"]], ["DUPLICATE_INVOICE"])

    def test_05_risk_can_only_be_raised(self):
        out = apply_guardrails(self.base, {"risk_level": "Critical"})
        self.assertEqual(out["risk_level"], "Critical")
        low_base = rule_baseline()
        low_base["risk_level"] = "Low"
        raised = apply_guardrails(low_base, {"risk_level": "High"})
        self.assertEqual(raised["risk_level"], "High")
        self.assertTrue(any("raised risk Low -> High" in n for n in raised["guardrail_notes"]))

    def test_06_action_can_only_be_raised(self):
        base = rule_baseline()
        base["recommended_action"] = "REQUEST_INFO"
        out = apply_guardrails(base, {"recommended_action": "REJECT"})
        self.assertEqual(out["recommended_action"], "REJECT")
        self.assertTrue(any("raised action REQUEST_INFO -> REJECT" in n for n in out["guardrail_notes"]))

    def test_07_additional_observations_are_bounded_and_non_authoritative(self):
        observations = [{"title": f"Observation {i}", "reason": "Needs review", "evidence": []}
                        for i in range(5)]
        out = apply_guardrails(self.base, {"additional_observations": observations})
        added = [a for a in out["anomalies"] if a["kind"] == "LLM_OBSERVATION"]
        self.assertEqual(len(added), 3)
        self.assertTrue(all(a["severity"] == "Low" and a["action"] == "APPROVE" for a in added))
        self.assertEqual((out["risk_level"], out["recommended_action"]), ("Critical", "REJECT"))

    def test_08_cannot_determine_is_preserved_without_duplicates(self):
        out = apply_guardrails(self.base, {"cannot_determine": [
            "Tax treatment could not be verified.", "The bank account is unverified."
        ]})
        self.assertEqual(out["cannot_determine"].count("Tax treatment could not be verified."), 1)
        self.assertIn("The bank account is unverified.", out["cannot_determine"])

    def test_09_guardrails_do_not_mutate_rule_baseline(self):
        original = copy.deepcopy(self.base)
        apply_guardrails(self.base, {
            "summary": "Changed", "risk_level": "Low", "recommended_action": "APPROVE"
        })
        self.assertEqual(self.base, original)

    def test_10_llm_exception_falls_back_to_rules_without_interrupting(self):
        ctx = SimpleNamespace(fields={}, conf={}, lines=[], po=None, po_lines=[], grs=[], match={})
        with patch("core.agent.llm_enabled", return_value=True), \
             patch("core.agent._call_llm", side_effect=RuntimeError("simulated outage")):
            out = review(ctx, [])
        self.assertEqual(out["engine"], "rules")
        self.assertEqual(out["recommended_action"], "APPROVE")
        self.assertTrue(any("LLM unavailable (RuntimeError)" in n for n in out["guardrail_notes"]))

    def test_11_invalid_llm_json_also_falls_back_to_rules(self):
        ctx = SimpleNamespace(fields={}, conf={}, lines=[], po=None, po_lines=[], grs=[], match={})
        with patch("core.agent.llm_enabled", return_value=True), \
             patch("core.agent._call_llm", return_value="not valid JSON"):
            out = review(ctx, [])
        self.assertEqual(out["engine"], "rules")
        self.assertTrue(any("LLM unavailable (JSONDecodeError)" in n for n in out["guardrail_notes"]))


if __name__ == "__main__":
    unittest.main()
