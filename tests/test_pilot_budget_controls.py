"""Budget regressions using in-memory transports and usage records only."""

import json
import unittest
from decimal import Decimal

from jch.backends import BackendError, Usage
from jch.pilot_budget import BudgetedBackend


class MeteredBackend:
    input_cost_multiplier = "1.25"

    def __init__(self, *, tier="default", tokens=(2000, 400), failure=None, body=b"{}"):
        self.usage = Usage()
        self.last_service_tier = None
        self.tier = tier
        self.tokens = tokens
        self.failure = failure
        self.body = body
        self.calls = 0

    def request_body(self, messages, tools):
        return self.body

    def chat(self, messages, tools):
        self.calls += 1
        self.usage.attempts += 1
        # Match the adapter contract: None means no decoded response; "unknown"
        # means a decoded response whose tariff is absent/null/unrecognized.
        self.last_service_tier = self.tier
        if self.tokens is not None:
            self.usage.measured += 1
            self.usage.prompt_tokens += self.tokens[0]
            self.usage.completion_tokens += self.tokens[1]
        if self.failure is not None:
            raise self.failure
        self.usage.completed += 1
        return {"role": "assistant", "content": "Completed."}


class PilotBudgetControlTests(unittest.TestCase):
    def gate(self, backend, budget="0.50"):
        return BudgetedBackend(backend, Decimal(budget))

    def assert_stopped_once(self, gate, backend, reason):
        with self.assertRaisesRegex(BackendError, reason):
            gate.chat([], [])
        self.assertEqual(backend.calls, 1)
        accounted = gate.accounted
        with self.assertRaisesRegex(BackendError, reason):
            gate.chat([], [])
        self.assertEqual(backend.calls, 1)
        self.assertEqual(gate.accounted, accounted)

    def test_default_tier_keeps_standard_conservative_accounting(self):
        backend = MeteredBackend()
        gate = self.gate(backend)
        self.assertEqual(gate.chat([], [])["content"], "Completed.")
        self.assertEqual(gate.accounted, Decimal("0.009"))
        self.assertIsNone(gate.stopped)
        self.assertNotIn("service_tier_diagnostic", gate.summary())

    def test_fast_and_priority_reserve_both_input_and_output_premium_and_stop(self):
        for tier in ("fast", "priority"):
            with self.subTest(tier=tier):
                backend = MeteredBackend(tier=tier)
                gate = self.gate(backend)
                self.assert_stopped_once(gate, backend, "service_tier_stop")
                self.assertEqual(gate.accounted, Decimal("0.0856000"))
                self.assertEqual(gate.summary()["service_tier_diagnostic"], {
                    "requested": "default", "reported": tier,
                    "cost_multiplier": "2", "cost_uncertain": False,
                })

    def test_unexpected_tier_accounts_measured_cost_above_scaled_reservation(self):
        backend = MeteredBackend(tier="fast", tokens=(20000, 1024))
        gate = self.gate(backend)
        self.assert_stopped_once(gate, backend, "service_tier_stop")
        self.assertEqual(gate.accounted, Decimal("0.120480"))

    def test_ultrafast_uses_announced_sixfold_ceiling_without_clock_dependency(self):
        backend = MeteredBackend(tier="ultrafast")
        gate = self.gate(backend)
        self.assert_stopped_once(gate, backend, "service_tier_stop")
        self.assertEqual(gate.accounted, Decimal("0.2568000"))
        self.assertFalse(gate.summary()["service_tier_diagnostic"]["cost_uncertain"])

    def test_unknown_or_unsupported_tier_exhausts_budget_and_redacts_values(self):
        for tier in ("unknown", "auto", "scale", "flex", "sensitive-provider-value", {}):
            with self.subTest(tier=tier):
                backend = MeteredBackend(tier=tier)
                gate = self.gate(backend)
                self.assert_stopped_once(gate, backend, "service_tier_stop")
                self.assertEqual(gate.accounted, Decimal("0.50"))
                diagnostic = gate.summary()["service_tier_diagnostic"]
                self.assertTrue(diagnostic["cost_uncertain"])
                self.assertEqual(diagnostic["cost_multiplier"], "6")
                self.assertNotIn("sensitive-provider-value", json.dumps(gate.summary()))

    def test_unknown_tier_keeps_floor_even_when_it_exceeds_authorized_budget(self):
        backend = MeteredBackend(tier="unknown")
        gate = self.gate(backend, "0.10")
        self.assert_stopped_once(gate, backend, "service_tier_stop")
        self.assertEqual(gate.accounted, Decimal("0.2568000"))

    def test_unknown_tier_exhausts_remaining_budget_after_standard_call(self):
        backend = MeteredBackend()
        gate = self.gate(backend)
        gate.chat([], [])
        self.assertEqual(gate.accounted, Decimal("0.009"))
        backend.tier = "unknown"
        with self.assertRaisesRegex(BackendError, "service_tier_stop"):
            gate.chat([], [])
        self.assertEqual(gate.accounted, Decimal("0.50"))
        self.assertEqual(backend.calls, 2)

    def test_tier_deviation_without_valid_usage_retains_scaled_reservation(self):
        for tokens in (None, (-1, 100)):
            for tier, expected in (("fast", "0.0856000"), ("unknown", "0.50")):
                with self.subTest(tokens=tokens, tier=tier):
                    backend = MeteredBackend(tier=tier, tokens=tokens)
                    gate = self.gate(backend)
                    self.assert_stopped_once(gate, backend, "service_tier_stop")
                    self.assertEqual(gate.accounted, Decimal(expected))

    def test_incomplete_response_does_not_hide_unexpected_tier_or_usage(self):
        backend = MeteredBackend(tier="fast", tokens=(20000, 1024),
                                 failure=BackendError("Sensitive output.", category="invalid_response"))
        gate = self.gate(backend)
        self.assert_stopped_once(gate, backend, "service_tier_stop")
        self.assertEqual(gate.accounted, Decimal("0.120480"))
        self.assertEqual(gate.summary()["failure_diagnostic"]["category"], "invalid_response")
        self.assertNotIn("Sensitive output", json.dumps(gate.summary()))

    def test_rejected_default_response_books_known_usage_above_reservation(self):
        backend = MeteredBackend(tokens=(20000, 1024),
                                 failure=BackendError("Invalid envelope.", category="invalid_response"))
        gate = self.gate(backend)
        self.assert_stopped_once(gate, backend, "provider_failure_reserved_stop")
        self.assertEqual(gate.accounted, Decimal("0.060240"))

    def test_transport_failure_without_response_preserves_standard_reservation(self):
        backend = MeteredBackend(tier=None, tokens=None,
                                 failure=BackendError("Timeout.", category="transport_error"))
        gate = self.gate(backend)
        self.assert_stopped_once(gate, backend, "provider_failure_reserved_stop")
        self.assertEqual(gate.accounted, Decimal("0.0428000"))
        self.assertNotIn("service_tier_diagnostic", gate.summary())

    def test_serialized_request_replaces_duplicate_internal_history_estimate(self):
        backend = MeteredBackend(body=b'{"input":"small provider payload"}')
        gate = self.gate(backend)
        # These private normalized copies are not part of this adapter's body.
        history = [{"role": "assistant", "content": "x" * 12000,
                    "_responses_output": [{"type": "message", "content": "x" * 12000}]}]
        self.assertEqual(gate.chat(history, [])["content"], "Completed.")
        self.assertEqual(backend.calls, 1)

    def test_input_limit_includes_serialized_encrypted_context_at_exact_boundary(self):
        for size, permitted in ((11488, True), (11489, False)):
            with self.subTest(size=size):
                prefix = b'{"input":[{"type":"reasoning","encrypted_content":"'
                suffix = b'"}]}'
                body = prefix + b"x" * (size - len(prefix) - len(suffix)) + suffix
                backend = MeteredBackend(body=body)
                gate = self.gate(backend)
                if permitted:
                    gate.chat([], [])
                    self.assertEqual(backend.calls, 1)
                else:
                    with self.assertRaisesRegex(BackendError, "input_estimate_limit"):
                        gate.chat([], [])
                    self.assertEqual(backend.calls, 0)
                    self.assertEqual(gate.accounted, 0)

    def test_serialization_failure_stops_before_attempt_without_charge(self):
        class InvalidRequestBackend(MeteredBackend):
            def request_body(self, messages, tools):
                raise BackendError("Sensitive request data.", category="configuration")

        backend = InvalidRequestBackend()
        gate = self.gate(backend)
        with self.assertRaisesRegex(BackendError, "request_configuration_stop"):
            gate.chat([], [])
        self.assertEqual(backend.calls, 0)
        self.assertEqual(gate.attempts, 0)
        self.assertEqual(gate.accounted, 0)
        self.assertNotIn("Sensitive request data", json.dumps(gate.summary()))


if __name__ == "__main__":
    unittest.main()
