import io
import json
import unittest
from contextlib import redirect_stdout

from jch.cli import main
from jch.runner import Condition, run_episode
from jch.world import generate_scenario


class TraceTests(unittest.TestCase):
    def test_trace_does_not_change_results_and_reconciles_metrics(self):
        for seed in range(10):
            scenario = generate_scenario(seed)
            for context in ("ledger", "message"):
                for policy in ("never", "always", "threshold", "voi"):
                    condition = Condition(context=context, policy=policy)
                    plain = run_episode(scenario, condition, seed)
                    traced = run_episode(scenario, condition, seed, trace=True)
                    trace = traced.pop("trace")
                    self.assertEqual(plain, traced)
                    self.assertEqual(trace["schema_version"], 1)
                    decisions = [e for e in trace["events"] if e["type"] == "decision"]
                    handoffs = [e for e in trace["events"] if e["type"] == "handoff"]
                    self.assertEqual(len(decisions), sum(len(s.needs) for s in scenario.steps))
                    self.assertEqual(sum(e["ask"] for e in decisions), plain["questions"])
                    self.assertEqual(sum(e["duplicate"] for e in decisions), plain["duplicate_questions"])
                    self.assertEqual(sum(e["context"] == "lost" for e in decisions), plain["context_losses"])
                    self.assertEqual(sum(e["dropped"] for e in handoffs), plain["handoff_drops"])
                    if policy == "voi":
                        for e in decisions:
                            self.assertEqual(e["ask"], e["belief"]["source"] != "human"
                                             and e["expected_error_cost"] > e["interruption_cost"])

    def test_cli_json_and_markdown(self):
        for fmt in ("json", "markdown"):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["trace", "--seed", "7", "--format", fmt]), 0)
            if fmt == "json":
                records = json.loads(out.getvalue())
                self.assertEqual([r["settings"]["context"] for r in records], ["message", "ledger"])
            else:
                self.assertIn("Scripted simulation only", out.getvalue())
                self.assertIn("Expected loss", out.getvalue())


if __name__ == "__main__":
    unittest.main()
