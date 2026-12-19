import http.client
from contextlib import closing
import json
import tempfile
import unittest
from pathlib import Path
from threading import Thread

from jch.demo_server import DemoApplication, create_server


ROOT = Path(__file__).resolve().parents[1]
TOKEN = "test-operator-token-0123456789"


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "demo.sqlite"
        self.app = DemoApplication(self.db, ROOT / "evals/onboarding_v1.json", TOKEN)
        self.server = create_server(self.app, port=0)
        self.thread = Thread(target=self.server.serve_forever)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, auth=True, headers=None):
        headers = dict(headers or {})
        if auth:
            headers["Authorization"] = "Bearer " + TOKEN
        if body is not None:
            headers.setdefault("Content-Type", "application/json")
            body = json.dumps(body).encode()
        with closing(http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)) as conn:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            raw = response.read().decode()
            return response.status, json.loads(raw) if response.getheader("Content-Type").startswith("application/json") else raw, dict(response.getheaders())

    def test_api_security_boundary(self):
        status, _, headers = self.request("GET", "/", auth=False)
        self.assertEqual(status, 200)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(self.request("GET", "/healthz", auth=False)[0], 200)
        self.assertEqual(self.request("GET", "/api/state", auth=False)[0], 401)
        self.assertEqual(self.request("POST", "/api/run", {}, auth=False)[0], 401)
        self.assertEqual(self.request("POST", "/api/run", {}, headers={"Origin": "https://example.org"})[0], 403)
        self.assertEqual(self.request("POST", "/api/run", {}, headers={"Host": "example.org"})[0], 421)
        self.assertEqual(self.request("POST", "/api/run", {}, headers={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.request("POST", "/api/run", {"extra": True})[0], 400)
        self.assertIsNone(self.app.store.get())

    def test_full_workflow_and_version_binding(self):
        self.assertIsNone(self.request("GET", "/api/state")[1]["request"])
        status, result, _ = self.request("POST", "/api/run", {})
        self.assertEqual(status, 200)
        self.assertEqual(result["status"], "finished")
        self.assertEqual(len(result["tool_events"]), 5)
        self.assertEqual(result["tool_events"][2]["result"]["reason"], "profile_not_authorized")
        self.assertEqual(self.request("POST", "/api/run", {})[0], 409)
        v1 = self.request("GET", "/api/state")[1]["request"]
        fields = {"version": v1["version"], "digest": v1["digest"], "reviewer": "local"}
        status, v2, _ = self.request("POST", "/api/review/revise", {**fields, "justification": "Updated scope"})
        self.assertEqual((status, v2["version"]), (200, 2))
        self.assertEqual(self.request("POST", "/api/review/decide", {**fields, "decision": "approve"})[0], 409)
        new = {**fields, "version": v2["version"], "digest": v2["digest"], "decision": "approve"}
        status, approved, _ = self.request("POST", "/api/review/decide", new)
        self.assertEqual((status, approved["state"]), (200, "approved"))
        self.assertEqual(self.request("POST", "/api/review/decide", new)[0], 409)
        self.assertEqual([e["event"] for e in self.request("GET", "/api/state")[1]["audit"]], ["created", "revised", "approved"])
        restarted = DemoApplication(self.db, ROOT / "evals/onboarding_v1.json", TOKEN)
        self.assertEqual(restarted.store.get()["state"], "approved")
        self.assertIsNone(restarted.last_run)

    def test_eval_isolated_from_active_review_and_metrics(self):
        status, report, _ = self.request("POST", "/api/eval", {})
        self.assertEqual(status, 200)
        self.assertEqual(report["metrics"]["passed"], 18)
        self.assertIsNone(self.app.store.get())
        monitor = self.request("GET", "/api/metrics")[1]
        self.assertEqual(monitor["eval_runs"], 1)
        self.assertGreaterEqual(monitor["requests"], 1)


if __name__ == "__main__":
    unittest.main()
