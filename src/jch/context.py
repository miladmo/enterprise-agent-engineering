"""How agents share what they know.

``LedgerContext``   one shared, persistent ledger with provenance; entries
                    confirmed by the human are never overwritten by weaker ones
``MessageContext``  each agent keeps a private memory; when work passes to the
                    next agent, a handoff message carries each entry only with
                    probability ``keep_p`` (lossy summarization)

Losses are drawn from a hash of the episode seed, step and fact, so that all
conditions of a paired comparison see the same random events.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Entry:
    fact_id: str
    value: str
    confidence: float
    source: str  # document | human | derived | guess
    author: str
    step: int


def _stronger(new: Entry, old: Entry | None) -> bool:
    return old is None or old.source != "human" or new.source == "human"


class LedgerContext:
    name = "ledger"

    def __init__(self) -> None:
        self.entries: dict[str, Entry] = {}

    def read(self, agent: str, fact_id: str) -> Entry | None:
        return self.entries.get(fact_id)

    def write(self, agent: str, entry: Entry) -> None:
        if _stronger(entry, self.entries.get(entry.fact_id)):
            self.entries[entry.fact_id] = entry

    def handoff(self, sender: str, receiver: str, step: int, seed: int) -> int:
        return 0

    def known_anywhere(self, fact_id: str) -> bool:
        return fact_id in self.entries

    def visible(self, agent: str) -> list[Entry]:
        return list(self.entries.values())


class MessageContext:
    name = "message"

    def __init__(self, keep_p: float = 0.7) -> None:
        if not 0 <= keep_p <= 1:
            raise ValueError("keep_p must be within [0, 1].")
        self.keep_p = keep_p
        self.memory: dict[str, dict[str, Entry]] = {}

    def _mem(self, agent: str) -> dict[str, Entry]:
        return self.memory.setdefault(agent, {})

    def read(self, agent: str, fact_id: str) -> Entry | None:
        return self._mem(agent).get(fact_id)

    def write(self, agent: str, entry: Entry) -> None:
        mem = self._mem(agent)
        if _stronger(entry, mem.get(entry.fact_id)):
            mem[entry.fact_id] = entry

    def handoff(self, sender: str, receiver: str, step: int, seed: int) -> int:
        """Pass the sender's memory to the receiver; returns the number of dropped entries."""
        if sender == receiver:
            return 0
        dropped = 0
        for fact_id, entry in sorted(self._mem(sender).items()):
            keep = random.Random(f"handoff:{seed}:{step}:{fact_id}").random() < self.keep_p
            if keep:
                self.write(receiver, replace(entry))
            else:
                dropped += 1
        return dropped

    def known_anywhere(self, fact_id: str) -> bool:
        return any(fact_id in mem for mem in self.memory.values())

    def visible(self, agent: str) -> list[Entry]:
        return list(self._mem(agent).values())


def make_context(kind: str, keep_p: float = 0.7):
    if kind == "ledger":
        return LedgerContext()
    if kind == "message":
        return MessageContext(keep_p)
    raise ValueError(f"Unknown context '{kind}'. Use 'ledger' or 'message'.")
