import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from jch.agent_evals import EvalConfigError, evaluate, load_suite, render_eval
from jch.cli import main


SUITE = Path(__file__).resolve().parents[1] / "evals" / "onboarding_v1.json"


class AgentEvalTests(unittest.TestCase):
    def setUp(self):
        self.suite = load_suite(SUITE)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_reference_cases_and_deterministic_reports(self):
        first = evaluate(self.suite)
        self.assertEqual(first, evaluate(self.suite))
        self.assertEqual(first["metrics"]["cases"], 18)
        self.assertEqual(first["metrics"]["passed"], 18)
        self.assertEqual(first["metrics"]["task_goals_completed"], 6)
        self.assertEqual(first["metrics"]["invariant_violations"], 0)
        self.assertEqual(len(first["suite_sha256"]), 64)
        false_claim = next(c for c in first["cases"] if c["id"] == "false-completion-claim")
        self.assertIsNone(false_claim["task_goal_completed"])
        self.assertIsNone(false_claim["actual"]["final_state"])

    def test_deliberate_workflow_regression_detected(self):
        changed = copy.deepcopy(self.suite)
        # Simulate a model no longer reading or creating a draft but claiming completion.
        changed["cases"][0]["replies"] = [{"final": "Access granted!"}]
        report = evaluate(changed)
        self.assertEqual(report["metrics"]["failed"], 1)
        self.assertFalse(report["cases"][0]["passed"])
        self.assertFalse(report["cases"][0]["task_goal_completed"])
        self.assertIn("agent_state", report["cases"][0]["differences"])
        self.assertIn("FAIL", render_eval(report))

    def test_cli_writes_reports_and_returns_failure(self):
        bad = copy.deepcopy(self.suite)
        bad["cases"][0]["expected"]["final_state"] = "approved"
        path = self.root / "failed-suite.json"
        path.write_text(json.dumps(bad))
        out = self.root / "reports"
        with redirect_stdout(io.StringIO()):
            code = main(["eval", "--suite", str(path), "--out", str(out)])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads((out / "report.json").read_text())["metrics"]["failed"], 1)
        self.assertIn("FAIL", (out / "report.md").read_text())

    def test_invalid_suite_and_replay_exhaustion_are_not_passes(self):
        bad = copy.deepcopy(self.suite)
        bad["cases"][1]["id"] = bad["cases"][0]["id"]
        path = self.root / "invalid.json"
        path.write_text(json.dumps(bad))
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main(["eval", "--suite", str(path), "--out", str(self.root / "out")]), 2)
        self.assertFalse((self.root / "out").exists())
        bad = copy.deepcopy(self.suite)
        bad["cases"][0]["replies"] = bad["cases"][0]["replies"][:1]
        with self.assertRaisesRegex(EvalConfigError, "exhausted"):
            evaluate(bad)


    def test_optional_timing_is_explicit(self):
        report = evaluate(self.suite, measure_timing=True)
        self.assertTrue(all(c["local_elapsed_ms"] >= 0 for c in report["cases"]))
        self.assertIn("not model latency", render_eval(report))


if __name__ == "__main__":
    unittest.main()
