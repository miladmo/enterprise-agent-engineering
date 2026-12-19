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

    def _stop(self, reason):
        self.stopped = reason
        raise BackendError(reason)

    def chat(self, messages, tools):
        if self.stopped:
            raise BackendError(self.stopped)
        if self.attempts >= self.max_calls:
            self._stop("pilot_call_limit")
        # Bytes plus framing margin are a conservative proxy, not a provider tokenizer.
        estimate = len(json.dumps({"messages": messages, "tools": tools}, ensure_ascii=False).encode("utf-8")) + 512
        if estimate > MAX_INPUT_ESTIMATE:
            self._stop("input_estimate_limit")
        if self.accounted + self.reservation > self.budget:
            self._stop("estimated_spend_limit")
        before = self.backend.usage.summary()
        self.attempts += 1
        try:
            result = self.backend.chat(messages, tools)
        except BackendError as error:
            self.failure_diagnostic = error.diagnostic()
            self.accounted += self.reservation
            self._stop("provider_failure_reserved_stop")
        after = self.backend.usage.summary()
        if (after["attempts"] - before["attempts"] != 1
                or after["responses_with_usage"] - before["responses_with_usage"] != 1):
            self.accounted += self.reservation
            self._stop("missing_usage_reserved_stop")
        inp = after["reported_prompt_tokens"] - before["reported_prompt_tokens"]
        out = after["reported_completion_tokens"] - before["reported_completion_tokens"]
        if inp < 0 or out < 0:
            self.accounted += self.reservation
            self._stop("invalid_usage_reserved_stop")
        self.accounted += cost(inp, out)
        if inp > MAX_INPUT_ESTIMATE or out > MAX_COMPLETION or self.accounted > self.budget:
            self._stop("reported_usage_exceeded_stop")
        return result

    def summary(self):
        result = {"model": MODEL, "price_date": PRICE_DATE, "budget_usd": str(self.budget),
                "accounted_usd": str(self.accounted), "reservation_per_call_usd": str(self.reservation),
                "attempts": self.attempts, "stopped": self.stopped, "provider_usage": self.backend.usage.summary()}
        if self.failure_diagnostic is not None:
            result["failure_diagnostic"] = self.failure_diagnostic
        return result
