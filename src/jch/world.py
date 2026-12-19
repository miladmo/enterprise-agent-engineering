"""Synthetic enterprise scenarios with documented, stale, tacit and derived facts.

A scenario is a chain of steps that a team of agents must complete. Each step
needs some facts and produces one derived fact that later steps depend on.
Facts differ in where their correct value can be found:

``documented``  a document states the current value
``stale``       a document states an outdated, wrong value; only the human knows the truth
``tacit``       no document exists; only the human knows the value
``derived``     produced by an earlier step; correct only if that step was correct

Documents carry an age label (``recent`` or ``old``). Old documents are stale
with a higher probability, which gives calibrated agents a usable signal.
All names are fictional. Generation is fully determined by the seed.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

DOMAINS = {
    "supplier_onboarding": {
        "facts": ["payment_terms", "approval_limit", "tax_region", "contract_owner",
                  "data_protection_class", "preferred_currency", "audit_cycle", "escalation_contact",
                  "delivery_incoterm", "framework_agreement"],
        "steps": ["scope request", "check compliance", "draft contract", "set up payment", "final review"],
    },
    "employee_onboarding": {
        "facts": ["start_date", "cost_center", "equipment_profile", "access_level", "buddy",
                  "probation_goals", "training_track", "home_office_policy", "team_channel", "manager"],
        "steps": ["plan first week", "order equipment", "grant access", "schedule training", "welcome review"],
    },
    "project_staffing": {
        "facts": ["budget_code", "client_priority", "required_clearance", "billing_model", "lead_role",
                  "delivery_location", "start_window", "quality_gate", "reporting_line", "risk_class"],
        "steps": ["clarify demand", "match profiles", "check budget", "confirm staffing", "steering review"],
    },
}
OPTIONS = ("A", "B", "C", "D")


@dataclass(frozen=True)
class Fact:
    fact_id: str
    kind: str  # documented | stale | tacit | derived
    true_value: str
    doc_value: str | None = None  # what a document says (None if no document)
    doc_age: str | None = None  # recent | old
    produced_by: int | None = None  # step index for derived facts


@dataclass(frozen=True)
class Step:
    index: int
    name: str
    role: str
    needs: tuple[str, ...]
    produces: str

    def downstream(self, steps: tuple[Step, ...]) -> int:
        """Number of later steps that depend, directly or indirectly, on this step."""
        reach = {self.produces}
        count = 0
        for later in steps[self.index + 1:]:
            if reach & set(later.needs):
                count += 1
                reach.add(later.produces)
        return count


@dataclass(frozen=True)
class Scenario:
    scenario_id: str
    domain: str
    facts: dict[str, Fact]
    steps: tuple[Step, ...]

    def impact(self, step: Step) -> int:
        """Steps affected if this step is wrong: itself plus all dependents."""
        return 1 + step.downstream(self.steps)


@dataclass
class WorldConfig:
    n_base_facts: int = 8
    needs_per_step: tuple[int, int] = (2, 3)
    share_tacit: float = 0.3  # the other base facts have a document, which may be stale
    p_old: float = 0.4
    p_stale_given_old: float = 0.5
    p_stale_given_recent: float = 0.05
    roles: tuple[str, ...] = ("planner", "researcher", "executor", "reviewer")
    domains: tuple[str, ...] = field(default_factory=lambda: tuple(DOMAINS))


def _other(value: str, rng: random.Random) -> str:
    return rng.choice([o for o in OPTIONS if o != value])


def generate_scenario(seed: int, config: WorldConfig | None = None) -> Scenario:
    cfg = config or WorldConfig()
    rng = random.Random(seed)
    domain = rng.choice(list(cfg.domains))
    names = rng.sample(DOMAINS[domain]["facts"], cfg.n_base_facts)
    facts: dict[str, Fact] = {}
    for name in names:
        truth = rng.choice(OPTIONS)
        if rng.random() < cfg.share_tacit:
            facts[name] = Fact(name, "tacit", truth)
            continue
        age = "old" if rng.random() < cfg.p_old else "recent"
        p_stale = cfg.p_stale_given_old if age == "old" else cfg.p_stale_given_recent
        if rng.random() < p_stale:
            facts[name] = Fact(name, "stale", truth, doc_value=_other(truth, rng), doc_age=age)
        else:
            facts[name] = Fact(name, "documented", truth, doc_value=truth, doc_age=age)
    steps: list[Step] = []
    base = list(facts)
    for i, step_name in enumerate(DOMAINS[domain]["steps"]):
        k = rng.randint(*cfg.needs_per_step)
        pool = list(base)
        needs = rng.sample(pool, min(k, len(pool)))
        if i > 0:
            # every later step depends on at least one earlier derived fact
            needs.append(steps[rng.randrange(i)].produces)
        produced = f"outcome_{i + 1}"
        facts[produced] = Fact(produced, "derived", rng.choice(OPTIONS), produced_by=i)
        steps.append(Step(i, step_name, cfg.roles[i % len(cfg.roles)], tuple(dict.fromkeys(needs)),
                          produced))
    return Scenario(f"{domain}-{seed}", domain, facts, tuple(steps))
