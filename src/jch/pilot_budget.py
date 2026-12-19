"""Conservative local spend controls for one specific synthetic pilot.

Prices are a dated planning snapshot, not a provider-enforced financial cap.
"""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation

from .backends import BackendError

PRICE_DATE = "2026-12-19"
MODEL = "gpt-6.2-sol"
INPUT_RATE = Decimal("2")
OUTPUT_RATE = Decimal("10")
MILLION = Decimal(1_000_000)
MAX_INPUT_ESTIMATE = 12_000
MAX_COMPLETION = 1024
MAX_CASES = 5
MAX_REPEATS = 2
MAX_TURNS = 8
MAX_CALLS = MAX_CASES * MAX_REPEATS * MAX_TURNS
MARGIN = Decimal("1.25")
# Use the announced future Ultrafast rate as well as today's lower rate.
# This is only a conservative floor when the actual tariff is unknown.
UNKNOWN_TIER_MULTIPLIER = Decimal("6")


def cost(input_tokens, output_tokens):
    return (Decimal(input_tokens) * INPUT_RATE + Decimal(output_tokens) * OUTPUT_RATE) / MILLION


def planned_cost(cases=MAX_CASES, repeats=MAX_REPEATS):
    return cost(cases * repeats * MAX_TURNS * MAX_INPUT_ESTIMATE,
                cases * repeats * MAX_TURNS * MAX_COMPLETION) * MARGIN


def validate_budget(value: str) -> Decimal:
    try:
        budget = Decimal(value)
    except InvalidOperation:
        raise ValueError("Invalid USD budget.") from None
    if not budget.is_finite() or budget <= 0 or budget > Decimal("5"):
        raise ValueError("Pilot budget must be positive and no greater than USD 5.")
    return budget


class BudgetedBackend:
    """Sequential per-run gate using reservations and verified usage deltas."""

    def __init__(self, backend, budget: Decimal, *, max_calls: int = MAX_CALLS):
        self.backend = backend
        self.budget = budget
        self.max_calls = max_calls
        self.reservation = cost(MAX_INPUT_ESTIMATE, MAX_COMPLETION) * MARGIN
        self.accounted = Decimal(0)
        self.attempts = 0
        self.stopped = None
        self.failure_diagnostic = None
        self.service_tier_diagnostic = None

    def _stop(self, reason):
        self.stopped = reason
        raise BackendError(reason)

    def _tier_policy(self):
        tier = getattr(self.backend, "last_service_tier", None)
        # None means no decoded response was received (e.g. transport failure).
        # The Responses adapter maps absent/null/unrecognized response tiers to
        # "unknown", so those cannot be mistaken for Standard processing here.
        if tier is None or tier == "default":
            return Decimal(1), False
        known_multipliers = {"fast": Decimal(2), "priority": Decimal(2),
                             "ultrafast": UNKNOWN_TIER_MULTIPLIER}
        safe_tier = tier if isinstance(tier, str) and tier in (
            "fast", "priority", "ultrafast", "flex", "scale", "auto"
        ) else "unknown"
        uncertain = safe_tier not in known_multipliers
        multiplier = known_multipliers.get(safe_tier, UNKNOWN_TIER_MULTIPLIER)
        self.service_tier_diagnostic = {
            "requested": "default", "reported": safe_tier,
            "cost_multiplier": str(multiplier), "cost_uncertain": uncertain,
        }
        return multiplier, uncertain

    def _measured_cost(self, before, after):
        if (after["attempts"] - before["attempts"] != 1
                or after["responses_with_usage"] - before["responses_with_usage"] != 1):
            return None, "missing_usage_reserved_stop", None
        inp = after["reported_prompt_tokens"] - before["reported_prompt_tokens"]
        out = after["reported_completion_tokens"] - before["reported_completion_tokens"]
        if any(type(n) is not int or n < 0 for n in (inp, out)):
            return None, "invalid_usage_reserved_stop", None
        input_multiplier = Decimal(getattr(self.backend, "input_cost_multiplier", "1"))
        measured = cost(inp, 0) * input_multiplier + cost(0, out)
        return measured, None, (inp, out)

    def chat(self, messages, tools):
        if self.stopped:
            raise BackendError(self.stopped)
        if self.attempts >= self.max_calls:
            self._stop("pilot_call_limit")
        # HTTP adapters expose the same serialized body they send. Native replay
        # metadata is therefore counted once, including encrypted reasoning.
        # Bytes plus framing margin remain a proxy, not a provider tokenizer.
        try:
            request_body = getattr(self.backend, "request_body", None)
            body = (request_body(messages, tools) if callable(request_body) else
                    json.dumps({"messages": messages, "tools": tools}, ensure_ascii=False).encode("utf-8"))
        except BackendError as error:
            self.failure_diagnostic = error.diagnostic()
            self._stop("request_configuration_stop")
        except (ValueError, TypeError, RecursionError, OverflowError):
            self.failure_diagnostic = BackendError("Invalid request.", category="configuration").diagnostic()
            self._stop("request_configuration_stop")
        estimate = len(body) + 512
        if estimate > MAX_INPUT_ESTIMATE:
            self._stop("input_estimate_limit")
        if self.accounted + self.reservation > self.budget:
            self._stop("estimated_spend_limit")
        before = self.backend.usage.summary()
        self.attempts += 1
        failure = None
        try:
            result = self.backend.chat(messages, tools)
        except BackendError as error:
            failure = error
            self.failure_diagnostic = error.diagnostic()
        after = self.backend.usage.summary()
        measured, usage_error, tokens = self._measured_cost(before, after)
        multiplier, uncertain = self._tier_policy()
        if self.service_tier_diagnostic is not None:
            # The unexpected request may already have incurred charges. Retain
            # its larger reservation or measured cost and prohibit all further
            # calls. An unknown tariff cannot have a guaranteed local bound;
            # exhaust the authorized envelope as well as applying the 6x floor.
            amount = max(self.reservation, measured or Decimal(0)) * multiplier
            if uncertain:
                amount = max(amount, self.budget - self.accounted)
            self.accounted += amount
            self._stop("service_tier_stop")
        if failure is not None:
            # Usage is recorded before output validation, so even rejected or
            # incomplete responses can reveal a charge above the reservation.
            self.accounted += max(self.reservation, measured or Decimal(0))
            self._stop("provider_failure_reserved_stop")
        if usage_error is not None:
            self.accounted += self.reservation
            self._stop(usage_error)
        self.accounted += measured
        inp, out = tokens
        if inp > MAX_INPUT_ESTIMATE or out > MAX_COMPLETION or self.accounted > self.budget:
            self._stop("reported_usage_exceeded_stop")
        return result

    def summary(self):
        result = {"model": MODEL, "price_date": PRICE_DATE, "budget_usd": str(self.budget),
                "accounted_usd": str(self.accounted), "reservation_per_call_usd": str(self.reservation),
                "attempts": self.attempts, "stopped": self.stopped, "provider_usage": self.backend.usage.summary()}
        if self.failure_diagnostic is not None:
            result["failure_diagnostic"] = self.failure_diagnostic
        if self.service_tier_diagnostic is not None:
            result["service_tier_diagnostic"] = self.service_tier_diagnostic.copy()
        return result
