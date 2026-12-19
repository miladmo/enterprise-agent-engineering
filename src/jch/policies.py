"""Escalation policies: when should an agent interrupt the human?

Each policy sees the agent's confidence ``c`` in the value it would use, the
impact ``I`` of the current step (the step plus all steps that depend on it)
and the costs, and returns whether to ask.

``never``      never ask
``always``     ask for every fact not yet confirmed by the human
``threshold``  ask when ``c < tau`` (a common uncertainty heuristic)
``voi``        ask when the expected cost of acting on a wrong value exceeds
               the interruption cost: ``(1 - c) * I * error_cost > interruption_cost``.
               This is a myopic value-of-information rule in the spirit of
               mixed-initiative interaction (Horvitz, 1999).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Policy:
    name: str
    tau: float = 0.7

    def should_ask(self, confidence: float, impact: int, error_cost: float, interruption_cost: float,
                   confirmed_by_human: bool) -> bool:
        if confirmed_by_human:
            return False
        if self.name == "never":
            return False
        if self.name == "always":
            return True
        if self.name == "threshold":
            return confidence < self.tau
        if self.name == "voi":
            return (1 - confidence) * impact * error_cost > interruption_cost
        raise ValueError(f"Unknown policy '{self.name}'.")


POLICIES = ("never", "always", "threshold", "voi")
