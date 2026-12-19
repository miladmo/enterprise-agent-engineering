"""Run one episode: a team of agents works through a scenario's steps.

For every fact a step needs, the acting agent first looks into its context
(the shared ledger or its private memory). If the fact is not there, the agent
forms a belief from documents or guesses. The escalation policy then decides
whether to ask the simulated human, who always answers correctly. A step is
correct only if every fact it used is correct; its derived output is then
correct as well, otherwise later steps inherit a wrong value.

All randomness comes from hashes of the episode seed, so different conditions
of a paired comparison face the same scenarios, guesses and handoff losses.
"""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass

from .agents import ScriptedAgent
from .context import Entry, make_context
from .policies import Policy
from .world import OPTIONS, Scenario, WorldConfig


@dataclass(frozen=True)
class Condition:
    context: str = "ledger"
    policy: str = "voi"
    tau: float = 0.7
    overconfidence: float = 0.0
    keep_p: float = 0.7
    interruption_cost: float = 1.0
    error_cost: float = 3.0
    success_reward: float = 10.0
    step_reward: float = 1.0

    @property
    def label(self) -> str:
        oc = "calibrated" if self.overconfidence == 0 else f"overconfident{self.overconfidence:g}"
        return f"{self.context}/{self.policy}/{oc}"


def _wrong(value: str, seed: int, key: str) -> str:
    return random.Random(f"wrong:{seed}:{key}").choice([o for o in OPTIONS if o != value])


def run_episode(scenario: Scenario, condition: Condition, seed: int, world: WorldConfig | None = None,
                agent_factory=None, *, trace: bool = False) -> dict:
    world = world or WorldConfig()
    if agent_factory is None:
        def agent_factory(role: str):
            return ScriptedAgent(role, world, condition.overconfidence)
    agents = {role: agent_factory(role) for role in {s.role for s in scenario.steps}}
    ctx = make_context(condition.context, condition.keep_p)
    policy = Policy(condition.policy, condition.tau)
    truth = {fid: fact.true_value for fid, fact in scenario.facts.items()}

    asked: set[str] = set()
    questions = duplicates = context_losses = dropped = 0
    wrong_beliefs = wrong_beliefs_asked = 0
    calibration: list[tuple[float, int]] = []
    parse_errors = 0
    step_results = []
    previous = None
    events: list[dict] = []

    for step in scenario.steps:
        agent = agents[step.role]
        if previous is not None:
            handoff_drops = ctx.handoff(previous, agent.name, step.index, seed)
            dropped += handoff_drops
            if trace:
                events.append({"type": "handoff", "step": step.index, "sender": previous,
                               "receiver": agent.name, "dropped": handoff_drops})
        impact = scenario.impact(step)
        all_correct = True
        joint_confidence = 1.0
        for fid in step.needs:
            fact = scenario.facts[fid]
            entry = ctx.read(agent.name, fid)
            context_hit = entry is not None
            context_loss = not context_hit and ctx.known_anywhere(fid)
            if entry is None:
                if context_loss:
                    context_losses += 1
                belief = agent.believe(fact, step, scenario, ctx.visible(agent.name), seed)
                parse_errors += int(getattr(belief, "parse_error", False))
                entry = Entry(fid, belief.value, belief.confidence, belief.source, agent.name, step.index)
            correct_before = entry.value == truth[fid]
            if entry.source != "human":
                calibration.append((entry.confidence, int(correct_before)))
                if not correct_before:
                    wrong_beliefs += 1
            ask = policy.should_ask(entry.confidence, impact, condition.error_cost,
                                    condition.interruption_cost, entry.source == "human")
            if trace:
                events.append({
                    "type": "decision", "step": step.index, "role": step.role, "fact": fid,
                    "context": "hit" if context_hit else "lost" if context_loss else "new",
                    "belief": asdict(entry), "policy": condition.policy, "tau": condition.tau,
                    "impact": impact, "expected_error_cost": (1 - entry.confidence) * impact * condition.error_cost,
                    "interruption_cost": condition.interruption_cost, "ask": ask,
                    "duplicate": ask and fid in asked,
                    "evaluation": {"correct_before": correct_before,
                                   "correct_after": ask or correct_before},
                })
            if ask:
                questions += 1
                duplicates += int(fid in asked)
                asked.add(fid)
                wrong_beliefs_asked += int(not correct_before)
                entry = Entry(fid, truth[fid], 1.0, "human", agent.name, step.index)
            ctx.write(agent.name, entry)
            all_correct &= entry.value == truth[fid]
            joint_confidence *= entry.confidence
        produced = truth[step.produces] if all_correct else _wrong(truth[step.produces], seed, step.produces)
        ctx.write(agent.name, Entry(step.produces, produced, joint_confidence, "derived", agent.name,
                                    step.index))
        step_results.append({"step": step.index, "role": step.role, "impact": impact, "correct": all_correct})
        previous = agent.name

    steps_correct = sum(r["correct"] for r in step_results)
    success = steps_correct == len(scenario.steps)
    utility = (condition.success_reward * success + condition.step_reward * steps_correct
               - condition.interruption_cost * questions)
    record = {
        "seed": seed, "scenario": scenario.scenario_id, "domain": scenario.domain,
        "condition": condition.label, "settings": asdict(condition),
        "success": int(success), "steps_correct": steps_correct, "n_steps": len(scenario.steps),
        "questions": questions, "duplicate_questions": duplicates,
        "wrong_beliefs": wrong_beliefs, "wrong_beliefs_asked": wrong_beliefs_asked,
        "context_losses": context_losses, "handoff_drops": dropped,
        "utility": utility, "calibration": calibration, "parse_errors": parse_errors,
        "steps": step_results,
    }
    if trace:
        record["trace"] = {"schema_version": 1, "events": events}
    return record
