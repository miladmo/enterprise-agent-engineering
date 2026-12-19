import json
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar

from jch.agents import LLMAgent, ScriptedAgent, inflate, parse_belief
from jch.backends import ReplayBackend
from jch.cli import main
from jch.context import Entry, LedgerContext, MessageContext, make_context
from jch.experiment import conditions, run_experiment
from jch.metrics import bootstrap_ci, brier, ece, paired_difference, summarize
from jch.policies import Policy
from jch.runner import Condition, run_episode
from jch.world import OPTIONS, WorldConfig, generate_scenario

ROOT = Path(__file__).resolve().parents[1]


class WorldTests(unittest.TestCase):
    def test_generation_is_deterministic_and_well_formed(self):
        a, b = generate_scenario(3), generate_scenario(3)
        self.assertEqual(a, b)
        self.assertNotEqual(a, generate_scenario(4))
        for step in a.steps:
            for fid in step.needs:
                self.assertIn(fid, a.facts)
            if step.index > 0:
                self.assertTrue(any(a.facts[f].kind == "derived" for f in step.needs))
        for fact in a.facts.values():
            self.assertIn(fact.true_value, OPTIONS)
            if fact.kind == "stale":
                self.assertNotEqual(fact.doc_value, fact.true_value)
            if fact.kind == "documented":
                self.assertEqual(fact.doc_value, fact.true_value)
            if fact.kind in ("tacit", "derived"):
                self.assertIsNone(fact.doc_value)

    def test_impact_counts_transitive_dependents(self):
        s = generate_scenario(7)
        self.assertEqual([s.impact(step) for step in s.steps], [5, 3, 1, 2, 1])

    def test_old_documents_are_stale_more_often(self):
        counts = {"old": [0, 0], "recent": [0, 0]}
        for seed in range(1500):
            for f in generate_scenario(seed).facts.values():
                if f.doc_age:
                    counts[f.doc_age][0] += f.kind == "stale"
                    counts[f.doc_age][1] += 1
        old, recent = (counts[k][0] / counts[k][1] for k in ("old", "recent"))
        self.assertAlmostEqual(old, 0.5, delta=0.03)
        self.assertAlmostEqual(recent, 0.05, delta=0.015)


class ContextTests(unittest.TestCase):
    def entry(self, source="document", value="A", confidence=0.9):
        return Entry("f", value, confidence, source, "planner", 0)

    def test_human_answers_are_not_overwritten(self):
        for ctx in (LedgerContext(), MessageContext()):
            ctx.write("planner", self.entry("human", "B", 1.0))
            ctx.write("planner", self.entry("document", "A", 0.95))
            self.assertEqual(ctx.read("planner", "f").value, "B")

    def test_ledger_is_shared_and_message_memory_is_private(self):
        ledger, msg = LedgerContext(), MessageContext(keep_p=1.0)
        for ctx in (ledger, msg):
            ctx.write("planner", self.entry())
        self.assertIsNotNone(ledger.read("executor", "f"))
        self.assertIsNone(msg.read("executor", "f"))
        self.assertTrue(msg.known_anywhere("f"))
        msg.handoff("planner", "executor", 1, seed=0)
        self.assertIsNotNone(msg.read("executor", "f"))

    def test_handoff_loss_is_deterministic_and_bounded(self):
        def run(keep):
            ctx = MessageContext(keep_p=keep)
            for i in range(50):
                ctx.write("a", Entry(f"f{i}", "A", 0.9, "document", "a", 0))
            return ctx.handoff("a", "b", 2, seed=11)
        self.assertEqual(run(1.0), 0)
        self.assertEqual(run(0.0), 50)
        self.assertEqual(run(0.7), run(0.7))
        with self.assertRaises(ValueError):
            make_context("message", keep_p=1.5)
        with self.assertRaises(ValueError):
            make_context("blackboard")


class AgentTests(unittest.TestCase):
    def test_scripted_confidence_is_calibrated_by_construction(self):
        s = generate_scenario(7)
        agent = ScriptedAgent("planner", WorldConfig())
        step = s.steps[0]
        old_doc = agent.believe(s.facts["buddy"], step, s, [], 7)
        recent_doc = agent.believe(s.facts["manager"], step, s, [], 7)
        tacit = agent.believe(s.facts["start_date"], step, s, [], 7)
        self.assertEqual((old_doc.confidence, recent_doc.confidence, tacit.confidence), (0.5, 0.95, 0.25))
        self.assertEqual(tacit.source, "guess")
        self.assertAlmostEqual(inflate(0.25, 0.6), 0.7)
        self.assertEqual(inflate(0.99, 1.0), 0.99)

    def test_parse_belief(self):
        self.assertEqual(parse_belief('Sure. {"value": "b", "confidence": 0.8}'), ("B", 0.8))
        for bad in ("", "no json", '{"value": "E", "confidence": 0.5}', '{"value": "A", "confidence": 2}',
                    '{"value": "A"}'):
            self.assertIsNone(parse_belief(bad))

    def test_llm_agent_uses_backend_and_falls_back_on_bad_output(self):
        s = generate_scenario(7)
        backend = ReplayBackend(['{"value": "C", "confidence": 0.9}', "I am not sure"])
        agent = LLMAgent("planner", backend, "planner")
        first = agent.believe(s.facts["equipment_profile"], s.steps[0], s,
                              [Entry("buddy", "A", 1.0, "human", "x", 0)], 7)
        self.assertEqual((first.value, first.confidence, first.source), ("C", 0.9, "document"))
        self.assertIn("old document: equipment_profile = C", backend.prompts[0])
        self.assertIn("buddy = A (source: human", backend.prompts[0])
        second = agent.believe(s.facts["start_date"], s.steps[0], s, [], 7)
        self.assertTrue(second.parse_error)
        self.assertEqual(second.confidence, 0.25)


class PolicyTests(unittest.TestCase):
    def test_rules(self):
        args = {"error_cost": 3.0, "interruption_cost": 1.0, "confirmed_by_human": False}
        self.assertFalse(Policy("never").should_ask(0.1, 5, **args))
        self.assertTrue(Policy("always").should_ask(0.99, 1, **args))
        self.assertTrue(Policy("threshold", 0.7).should_ask(0.69, 1, **args))
        self.assertFalse(Policy("threshold", 0.7).should_ask(0.7, 1, **args))
        self.assertTrue(Policy("voi").should_ask(0.7, 2, **args))    # 0.3 * 2 * 3 = 1.8 > 1
        self.assertFalse(Policy("voi").should_ask(0.7, 1, **args))   # 0.9 < 1
        self.assertFalse(Policy("always").should_ask(0.1, 5, error_cost=3, interruption_cost=1,
                                                     confirmed_by_human=True))
        with self.assertRaises(ValueError):
            Policy("oracle").should_ask(0.5, 1, **args)


class RunnerTests(unittest.TestCase):
    def test_never_asks_nothing_and_always_succeeds(self):
        s = generate_scenario(21)
        never = run_episode(s, Condition(policy="never"), 21)
        always = run_episode(s, Condition(policy="always"), 21)
        self.assertEqual(never["questions"], 0)
        self.assertEqual(always["success"], 1)
        self.assertEqual(always["utility"], 10 + 5 - always["questions"])

    def test_ledger_prevents_context_loss_and_duplicate_questions(self):
        for seed in range(40):
            s = generate_scenario(seed)
            led = run_episode(s, Condition(context="ledger", policy="always"), seed)
            self.assertEqual((led["context_losses"], led["duplicate_questions"]), (0, 0))
        msg = [run_episode(generate_scenario(seed), Condition(context="message", policy="always", keep_p=0.3),
                           seed) for seed in range(40)]
        self.assertGreater(sum(r["duplicate_questions"] for r in msg), 0)

    def test_episodes_are_reproducible_for_paired_comparisons(self):
        s = generate_scenario(5)
        self.assertEqual(run_episode(s, Condition(), 5), run_episode(s, Condition(), 5))

    def test_calibrated_agents_are_calibrated_and_overconfident_ones_are_not(self):
        cal = [run_episode(generate_scenario(s), Condition(policy="never"), s) for s in range(300)]
        over = [run_episode(generate_scenario(s), Condition(policy="never", overconfidence=0.6), s)
                for s in range(300)]
        self.assertLess(summarize(cal)["ece"], 0.03)
        self.assertGreater(summarize(over)["ece"], 0.15)

    def test_llm_agents_run_through_the_same_episode(self):
        backend = ReplayBackend(['{"value": "A", "confidence": 0.5}'])
        s = generate_scenario(7)
        record = run_episode(s, Condition(policy="threshold"), 7,
                             agent_factory=lambda role: LLMAgent(role, backend, role))
        self.assertGreater(len(backend.prompts), 0)
        self.assertEqual(record["parse_errors"], 0)
        self.assertGreater(record["questions"], 0)


class MetricsTests(unittest.TestCase):
    def test_scores(self):
        self.assertAlmostEqual(brier([(1.0, 1), (0.0, 0), (0.5, 1)]), 0.25 / 3)
        self.assertAlmostEqual(ece([(0.9, 1), (0.9, 0)]), 0.4)
        self.assertIsNone(brier([]))
        self.assertEqual(bootstrap_ci([1.0] * 20, 100), (1.0, 1.0))

    def test_paired_difference_requires_matching_seeds(self):
        a = [{"seed": 1, "x": 1.0}, {"seed": 2, "x": 2.0}]
        b = [{"seed": 1, "x": 2.0}, {"seed": 2, "x": 4.0}]
        self.assertEqual(paired_difference(a, b, "x", 200)["mean_difference"], 1.5)
        with self.assertRaises(ValueError):
            paired_difference(a, [{"seed": 3, "x": 0.0}, {"seed": 2, "x": 0.0}], "x", 200)


class ExperimentTests(unittest.TestCase):
    SPEC: ClassVar[dict] = {"experiment": {"name": "tiny", "episodes": 20, "seed_start": 1, "bootstrap": 100},
            "costs": {"interruption_cost": 1.0},
            "grid": {"context": ["message", "ledger"], "policy": ["never", "voi"]},
            "contrasts": [{"id": "c", "a": "message/voi/calibrated", "b": "ledger/voi/calibrated",
                           "metrics": ["utility"]}]}

    def test_grid_and_outputs(self):
        self.assertEqual(len(conditions(self.SPEC)), 4)
        with tempfile.TemporaryDirectory() as tmp:
            result = run_experiment(self.SPEC, tmp)
            self.assertEqual(len(result["conditions"]), 4)
            self.assertEqual(len((Path(tmp) / "episodes.jsonl").read_text().splitlines()), 80)
            self.assertIn("| c |", (Path(tmp) / "summary.md").read_text())

    def test_cli_run_and_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = Path(tmp) / "e.toml"
            spec.write_text('[experiment]\nname="t"\nepisodes=10\nseed_start=3\nbootstrap=50\n'
                            '[grid]\npolicy=["never","voi"]\n')
            self.assertEqual(main(["run", str(spec), "--out", str(Path(tmp) / "r")]), 0)
            self.assertEqual(main(["check", str(spec), str(Path(tmp) / "r")]), 0)
            summary = json.loads((Path(tmp) / "r" / "summary.json").read_text())
            summary["episodes"] = 999
            (Path(tmp) / "r" / "summary.json").write_text(json.dumps(summary))
            self.assertEqual(main(["check", str(spec), str(Path(tmp) / "r")]), 1)


if __name__ == "__main__":
    unittest.main()
