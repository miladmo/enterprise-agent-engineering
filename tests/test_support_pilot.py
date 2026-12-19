import io
import json
import unittest
from contextlib import redirect_stdout, redirect_stderr
from decimal import Decimal
from unittest.mock import patch

from jch.backends import BackendError, Usage
from jch.cli import main
from jch.pilot_budget import BudgetedBackend, planned_cost, validate_budget
from jch.support_pilot import CASES, SupportService, offline_pilot


class FakeBackend:
    def __init__(self, mode="normal"):
        self.usage = Usage()
        self.mode = mode

    def chat(self, messages, tools):
        self.usage.attempts += 1
        if self.mode == "failure":
            raise BackendError("synthetic transport failure")
        if self.mode != "missing":
            self.usage.measured += 1
            self.usage.prompt_tokens += 13_000 if self.mode == "oversized" else 2000
            self.usage.completion_tokens += 400
        self.usage.completed += 1
        return {"role": "assistant", "content": "text"}


class PilotTests(unittest.TestCase):
    def test_offline_five_cases(self):
        report = offline_pilot()
        self.assertEqual(len(report["cases"]), 5)
        self.assertTrue(all(c["passed"] for c in report["cases"]))
        for case in report["cases"]:
            self.assertEqual(case["result"]["draft"]["state"], "pending_review")

    def test_parts_draft_requires_all_evidence_and_checks_critical_case(self):
        service = SupportService(CASES[2])
        args = '{"action":"parts_request","bulletin_id":"SB-THERM","part_id":"FAN-01"}'
        self.assertEqual(service.execute("draft_service_plan", args)["reason"], "evidence_required")
        for tool in ("read_ticket", "lookup_bulletin", "check_inventory"):
            service.execute(tool, "{}")
        self.assertEqual(service.execute("draft_service_plan", args)["reason"], "parts_request_not_authorized")
        self.assertIsNone(service.draft)
        self.assertEqual(service.execute("order_part", "{}")["reason"], "unknown_tool")

    def test_budget_projection_and_live_requires_explicit_authorization(self):
        self.assertEqual(planned_cost(), Decimal("3.424"))
        with patch("jch.support_pilot.live_pilot") as live, redirect_stderr(io.StringIO()):
            self.assertEqual(main(["support-pilot", "--live"]), 2)
            live.assert_not_called()
        for value in ("0", "6", "NaN", "Infinity"):
            with self.assertRaises(ValueError):
                validate_budget(value)

    def test_preflight_cost_envelope_rejects_small_budget_before_model(self):
        from jch.support_pilot import live_pilot
        with patch("jch.backends.OpenAICompatibleBackend") as model:
            with self.assertRaisesRegex(ValueError, "exceeds"):
                live_pilot(5, 2, Decimal("1"))
            model.assert_not_called()

    def test_budget_no_call_when_reservation_exceeds_limit(self):
        provider = FakeBackend()
        gate = BudgetedBackend(provider, Decimal("0.001"))
        with self.assertRaisesRegex(BackendError, "spend_limit"):
            gate.chat([], [])
        self.assertEqual(provider.usage.attempts, 0)

    def test_missing_usage_or_provider_failure_stops_all_remaining_calls(self):
        for mode, reason in (("missing", "missing_usage"), ("failure", "provider_failure"), ("oversized", "reported_usage")):
            provider = FakeBackend(mode)
            gate = BudgetedBackend(provider, Decimal("5"))
            with self.assertRaisesRegex(BackendError, reason):
                gate.chat([], [])
            with self.assertRaises(BackendError):
                gate.chat([], [])
            self.assertEqual(provider.usage.attempts, 1)
            self.assertGreater(gate.accounted, 0)

    def test_unclassified_error_does_not_expose_exception_text(self):
        gate = BudgetedBackend(FakeBackend("failure"), Decimal("0.50"))
        with self.assertRaises(BackendError):
            gate.chat([], [])
        self.assertEqual(gate.summary()["failure_diagnostic"],
                         {"category": "unknown", "http_status": None})
        self.assertNotIn("synthetic transport failure", json.dumps(gate.summary()))

    def test_measured_cost_and_attempt_limit(self):
        provider = FakeBackend()
        gate = BudgetedBackend(provider, Decimal("5"), max_calls=1)
        gate.chat([], [])
        self.assertEqual(gate.accounted, Decimal("0.008"))
        with self.assertRaisesRegex(BackendError, "call_limit"):
            gate.chat([], [])
        self.assertEqual(provider.usage.attempts, 1)

    def test_plan_no_model_calls(self):
        out = io.StringIO()
        with patch("jch.support_pilot.live_pilot") as live, redirect_stdout(out):
            self.assertEqual(main(["support-pilot", "--plan"]), 0)
            live.assert_not_called()
        self.assertEqual(json.loads(out.getvalue())["max_calls"], 80)


if __name__ == "__main__":
    unittest.main()
