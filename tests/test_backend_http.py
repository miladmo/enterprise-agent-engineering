import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from decimal import Decimal
from unittest.mock import patch

from jch.backends import BackendError, OpenAICompatibleBackend
from jch.cli import main
from jch.pilot_budget import BudgetedBackend


class HTTPBackendTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.status = 200
        self.payload = {"choices": [{"message": {"content": '{"value":"A","confidence":0.5}'}}],
                        "usage": {"prompt_tokens": 12, "completion_tokens": 4}}
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                test.requests.append((self.path, self.headers["Authorization"], json.loads(raw)))
                payload = json.dumps(test.payload).encode()
                self.send_response(test.status)
                if test.status == 307:
                    self.send_header("Location", "/unexpected")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *_):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = Thread(target=self.server.serve_forever)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)
        self.env = patch.dict(os.environ, {"TEST_KEY": "test-key-not-real"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"

    def backend(self, **kw):
        return OpenAICompatibleBackend(self.url, "mock-model", "TEST_KEY", **kw)

    def test_wire_protocol_usage_and_budget(self):
        backend = self.backend(max_calls=1, max_tokens=50)
        self.assertIn('"value":"A"', backend.complete("synthetic prompt"))
        path, auth, body = self.requests[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(auth, "Bearer test-key-not-real")
        self.assertEqual(body["model"], "mock-model")
        self.assertEqual(body["max_tokens"], 50)
        self.assertEqual(body["messages"], [{"role": "user", "content": "synthetic prompt"}])
        with self.assertRaisesRegex(BackendError, "budget"):
            backend.complete("never sent")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(backend.usage.summary(), {
            "attempts": 1, "completed": 1, "responses_with_usage": 1,
            "reported_prompt_tokens": 12, "reported_completion_tokens": 4, "usage_complete": True,
        })

    def test_modern_completion_token_field_and_reasoning_effort(self):
        backend = self.backend(max_tokens=1024, temperature=None,
                               completion_token_field="max_completion_tokens", reasoning_effort="low")
        backend.complete("synthetic prompt")
        body = self.requests[0][2]
        self.assertEqual(body["max_completion_tokens"], 1024)
        self.assertEqual(body["reasoning_effort"], "low")
        self.assertNotIn("max_tokens", body)
        self.assertNotIn("temperature", body)

    def test_provider_errors_not_retried_or_leaked(self):
        self.status = 429
        self.payload = {"error": "secret provider message"}
        backend = self.backend(max_calls=1)
        with self.assertRaisesRegex(BackendError, "HTTP 429") as error:
            backend.complete("synthetic prompt")
        self.assertNotIn("secret", str(error.exception))
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(backend.usage.attempts, 1)
        self.assertFalse(backend.usage.summary()["usage_complete"])

    def test_budget_guard_retains_only_safe_http_diagnostic(self):
        self.status = 429
        self.payload = {"error": "secret provider message"}
        gate = BudgetedBackend(self.backend(), Decimal("0.50"))
        with self.assertRaisesRegex(BackendError, "provider_failure_reserved_stop"):
            gate.chat([], [])
        report = gate.summary()
        self.assertEqual(report["failure_diagnostic"], {"category": "http_error", "http_status": 429})
        self.assertNotIn("secret", json.dumps(report))
        self.assertEqual(report["accounted_usd"], "0.0428000")
        with self.assertRaises(BackendError):
            gate.chat([], [])
        self.assertEqual(len(self.requests), 1)

    def test_redirect_is_not_followed(self):
        self.status = 307
        with self.assertRaisesRegex(BackendError, "HTTP 307"):
            self.backend().complete("synthetic prompt")
        self.assertEqual(len(self.requests), 1)

    def test_bad_envelope_is_not_a_valid_agent_response(self):
        self.payload = {"choices": []}
        backend = self.backend()
        with self.assertRaisesRegex(BackendError, "invalid response envelope"):
            backend.complete("synthetic prompt")
        self.assertEqual(backend.usage.completed, 0)
        self.assertEqual(backend.usage.attempts, 1)

    def test_tool_envelope_and_plain_completion_separation(self):
        message = {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "read", "arguments": "{}"}}]}
        self.payload = {"choices": [{"message": message}]}
        backend = self.backend()
        self.assertEqual(backend.chat([{"role": "user", "content": "test"}], []), message)
        with self.assertRaisesRegex(BackendError, "invalid response envelope"):
            backend.complete("no tools")
        self.assertEqual(backend.usage.completed, 1)
        message["tool_calls"][0]["function"]["arguments"] = {}
        with self.assertRaisesRegex(BackendError, "invalid response envelope"):
            backend.chat([], [])
        message["tool_calls"] = None
        message["content"] = "plain text"
        self.assertEqual(backend.complete("test"), "plain text")

    def test_missing_usage_is_explicit(self):
        del self.payload["usage"]
        backend = self.backend()
        backend.complete("synthetic prompt")
        self.assertEqual(backend.usage.completed, 1)
        self.assertFalse(backend.usage.summary()["usage_complete"])

    def test_cli_aborts_without_partial_success_claim(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["llm-episode", "--base-url", self.url, "--model", "mock-model",
                         "--api-key-env", "TEST_KEY", "--seed", "7", "--max-calls", "1"])
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("Episode aborted", err.getvalue())
        self.assertEqual(len(self.requests), 1)
        self.assertNotIn("test-key-not-real", err.getvalue())


class BackendConfigTests(unittest.TestCase):
    def test_rejects_plaintext_remote_and_urls_with_credentials(self):
        for url in ("http://example.org/v1", "https://u:pw@example.org/v1",
                    "https://example.org/v1?key=x", "https://example.org/v1#x"):
            with self.assertRaises(BackendError):
                OpenAICompatibleBackend(url, "model")

    def test_invalid_budget_or_missing_key_fails_before_network(self):
        with self.assertRaises(BackendError):
            OpenAICompatibleBackend("https://example.org/v1", "model", max_calls=0)
        backend = OpenAICompatibleBackend("https://example.org/v1", "model", api_key_env="MISSING_TEST_KEY")
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(BackendError):
            backend.complete("not sent")
        self.assertEqual(backend.usage.attempts, 0)


if __name__ == "__main__":
    unittest.main()
