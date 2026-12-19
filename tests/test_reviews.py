import io
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from examples.mock_tool_demo import demo
from jch.cli import main
from jch.reviews import PersistentITService, ReviewError, ReviewStore


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "review.sqlite"
        self.store = ReviewStore(self.path)

    def prepare(self):
        draft, created = self.store.create()
        self.assertTrue(created)
        self.assertEqual(draft["state"], "pending_review")
        return draft

    def decide(self, snapshot, decision="approve"):
        return self.store.decide(version=snapshot["version"], digest=snapshot["digest"],
                                 decision=decision, reviewer="operator")

    def test_native_tool_loop_persists_draft_across_restart(self):
        result = demo(PersistentITService(self.store))
        self.assertEqual(result["status"], "finished")
        persisted = ReviewStore(self.path).get()
        self.assertEqual(result["draft"], persisted)
        self.assertEqual(persisted["version"], 1)
        self.assertEqual(persisted["state"], "pending_review")
        self.assertEqual(len(self.store.audit()), 1)
        self.assertEqual(self.decide(persisted)["state"], "approved")

    def test_model_cannot_decide_or_revise(self):
        service = PersistentITService(self.store)
        draft = self.prepare()
        for tool in ("approve", "review_decide", "grant_access", "revise"):
            result = service.execute(tool, json.dumps(draft))
            self.assertEqual(result["reason"], "unknown_tool")
        self.assertEqual(self.store.get(), draft)
        self.assertEqual(len(self.store.audit()), 1)

    def test_revision_invalidates_previous_digest_and_audit_retains_both_versions(self):
        old = self.prepare()
        new = self.store.revise(version=old["version"], digest=old["digest"],
                                justification="New scope", reviewer="operator")
        self.assertEqual(new["version"], old["version"] + 1)
        self.assertNotEqual(old["digest"], new["digest"])
        with self.assertRaisesRegex(ReviewError, "Stale"):
            self.decide(old)
        with self.assertRaisesRegex(ReviewError, "Stale"):
            self.store.decide(version=new["version"], digest=old["digest"],
                              decision="approve", reviewer="operator")
        self.assertEqual(self.decide(new)["state"], "approved")
        snapshots = [event["snapshot"] for event in self.store.audit()]
        self.assertEqual([s["version"] for s in snapshots], [1, 2, 2])
        self.assertEqual([s["state"] for s in snapshots], ["pending_review", "pending_review", "approved"])

    def test_repeated_decision_and_reopening_rejected(self):
        draft = self.prepare()
        rejected = self.decide(draft, "reject")
        with self.assertRaisesRegex(ReviewError, "already decided"):
            self.decide(draft)
        with self.assertRaisesRegex(ReviewError, "already decided"):
            self.store.revise(version=draft["version"], digest=draft["digest"],
                              justification="New", reviewer="operator")
        self.assertEqual(self.store.create(), (rejected, False))
        self.assertEqual([e["event"] for e in self.store.audit()], ["created", "rejected"])

    def test_concurrent_decisions_commit_only_one_transition(self):
        draft = self.prepare()

        def attempt(decision):
            try:
                return ReviewStore(self.path).decide(version=draft["version"], digest=draft["digest"],
                                                      decision=decision, reviewer=decision)["state"]
            except ReviewError:
                return "blocked"

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(attempt, ("approve", "reject")))
        self.assertEqual(outcomes.count("blocked"), 1)
        self.assertEqual(len(self.store.audit()), 2)
        self.assertIn(self.store.get()["state"], ("approved", "rejected"))

    def test_audit_failure_rolls_back_state_change(self):
        draft = self.prepare()
        with patch.object(ReviewStore, "_event", side_effect=sqlite3.OperationalError("simulated failure")):
            with self.assertRaises(sqlite3.Error):
                self.decide(draft)
        self.assertEqual(self.store.get(), draft)
        self.assertEqual(len(self.store.audit()), 1)

    def test_cli_operator_uses_exact_reviewed_payload(self):
        def invoke(*args):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main([*args, "--db", str(self.path)])
            return code, json.loads(out.getvalue()) if out.getvalue() else None, err.getvalue()

        code, result, _ = invoke("review-prepare")
        self.assertEqual(code, 0)
        code, draft, _ = invoke("review-show")
        self.assertEqual(code, 0)
        self.assertEqual(draft, result["request"])
        arguments = ["review-decide", "--version", str(draft["version"]), "--digest", draft["digest"],
                     "--reviewer", "local-operator", "--decision", "approve"]
        code, result, _ = invoke(*arguments)
        self.assertEqual((code, result["state"]), (0, "approved"))
        code, _, error = invoke(*arguments)
        self.assertEqual(code, 1)
        self.assertIn("already decided", error)
        code, events, _ = invoke("review-audit")
        self.assertEqual(code, 0)
        self.assertEqual([e["event"] for e in events], ["created", "approved"])


if __name__ == "__main__":
    unittest.main()
