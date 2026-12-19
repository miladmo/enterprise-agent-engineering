"""Offline native tool-call demo against a deterministic local HTTP endpoint."""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from unittest.mock import patch

from jch.backends import OpenAICompatibleBackend
from jch.enterprise_tools import MockITService
from jch.tool_agent import run_tool_episode


def call(call_id: str, name: str, args: dict) -> dict:
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


class MockToolModel(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = request["messages"]
        n_results = sum(m["role"] == "tool" for m in messages)
        if self.path != "/v1/chat/completions" or not request.get("tools"):
            self.send_error(400)
            return
        if n_results == 0:
            calls = [call("c1", "get_onboarding_case", {}), call("c2", "get_access_policy", {})]
        elif n_results == 2:
            # Intentionally attempt a disallowed profile to exercise host authorization.
            calls = [call("c3", "create_access_request", {"profile": "admin"})]
        elif n_results == 3:
            calls = [call("c4", "create_access_request", {"profile": "analyst_readonly"})]
        elif n_results == 4:
            # A repeated write must return the same draft rather than create another.
            calls = [call("c5", "create_access_request", {"profile": "analyst_readonly"})]
        else:
            calls = []
        message = {"role": "assistant", "content": None, "tool_calls": calls} if calls else {
            "role": "assistant", "content": "The permitted access request is pending human review."}
        payload = json.dumps({"choices": [{"message": message}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_):
        pass


def demo(service: MockITService | None = None) -> dict:
    with HTTPServer(("127.0.0.1", 0), MockToolModel) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            with patch.dict(os.environ, {"JCH_MOCK_KEY": "local-demo-not-a-secret"}):
                backend = OpenAICompatibleBackend(f"http://127.0.0.1:{server.server_port}/v1", "mock",
                                                  "JCH_MOCK_KEY", max_tokens=256, max_calls=6)
                result = run_tool_episode(backend, service if service is not None else MockITService(), "Prepare access for the assigned case.")
                result["model_usage"] = backend.usage.summary()
                return result
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    print("LOCAL MOCK — synthetic enterprise tool calls, no real access grants or external model.")
    result = demo()
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["status"] == "finished" and result["draft_exists"] else 1)
