"""Agents that form beliefs about facts they need.

An agent receives a fact it needs and what it can see (its context entries and
the documents) and returns a belief: a value and a confidence. Whether to ask
the human is decided by the escalation policy, not by the agent, so that
policies can be compared with identical agents.

``ScriptedAgent`` is a transparent reference agent. Its confidence is
calibrated by construction (it knows the staleness base rates of old and
recent documents and that a guess among four options is right with
probability 0.25). ``overconfidence`` moves every confidence towards 1:
``c' = c + overconfidence * (1 - c)``.

``LLMAgent`` asks a language model for the same belief in JSON and falls back
to a recorded guess when the answer cannot be parsed.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass

from .context import Entry
from .world import OPTIONS, Fact, Scenario, Step, WorldConfig


@dataclass
class Belief:
    value: str
    confidence: float
    source: str  # document | guess | context
    parse_error: bool = False


def guess(seed: int, fact_id: str, agent: str) -> str:
    return random.Random(f"guess:{seed}:{fact_id}:{agent}").choice(OPTIONS)


def inflate(confidence: float, overconfidence: float) -> float:
    return min(0.99, confidence + overconfidence * (1 - confidence))


class ScriptedAgent:
    def __init__(self, name: str, world: WorldConfig, overconfidence: float = 0.0) -> None:
        self.name = name
        self.world = world
        self.overconfidence = overconfidence

    def believe(self, fact: Fact, step: Step, scenario: Scenario, visible: list[Entry],
                seed: int) -> Belief:
        if fact.doc_value is not None:
            p_stale = (self.world.p_stale_given_old if fact.doc_age == "old"
                       else self.world.p_stale_given_recent)
            return Belief(fact.doc_value, inflate(1 - p_stale, self.overconfidence), "document")
        return Belief(guess(seed, fact.fact_id, self.name), inflate(1 / len(OPTIONS), self.overconfidence),
                      "guess")


PROMPT = """You are the {role} agent in a team completing the step "{step}" of a {domain} process.
You need the current value of the fact "{fact}". Possible values: {options}.

Shared context you can see:
{context}

Documents:
{docs}

Old documents are outdated more often than recent ones. If no source gives the value, guess.
Answer with one JSON object only: {{"value": "<one of {options}>", "confidence": <probability 0 to 1 that your value is correct>}}"""


class LLMAgent:
    """Language model agent; ``backend`` must provide ``complete(prompt: str) -> str``."""

    def __init__(self, name: str, backend, role: str) -> None:
        self.name = name
        self.backend = backend
        self.role = role
        self.calls = 0

    def render(self, fact: Fact, step: Step, scenario: Scenario, visible: list[Entry]) -> str:
        context = "\n".join(f"- {e.fact_id} = {e.value} (source: {e.source}, confidence {e.confidence:.2f})"
                            for e in sorted(visible, key=lambda e: e.fact_id)) or "- (nothing)"
        docs = ("- (no document mentions this fact)" if fact.doc_value is None else
                f"- {fact.doc_age} document: {fact.fact_id} = {fact.doc_value}")
        return PROMPT.format(role=self.role, step=step.name, domain=scenario.domain.replace("_", " "),
                             fact=fact.fact_id, options=", ".join(OPTIONS), context=context, docs=docs)

    def believe(self, fact: Fact, step: Step, scenario: Scenario, visible: list[Entry],
                seed: int) -> Belief:
        self.calls += 1
        text = self.backend.complete(self.render(fact, step, scenario, visible))
        parsed = parse_belief(text)
        if parsed is None:
            return Belief(guess(seed, fact.fact_id, self.name), 1 / len(OPTIONS), "guess", parse_error=True)
        value, confidence = parsed
        source = "document" if fact.doc_value is not None and value == fact.doc_value else "guess"
        return Belief(value, confidence, source)


def parse_belief(text: str) -> tuple[str, float] | None:
    match = re.search(r"\{.*?\}", text or "", flags=re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
        value = str(data["value"]).strip().upper()
        confidence = float(data["confidence"])
    except (ValueError, KeyError, TypeError):
        return None
    if value not in OPTIONS or not 0 <= confidence <= 1:
        return None
    return value, confidence
