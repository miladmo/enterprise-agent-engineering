"""Offline demo of the real HTTP adapter. No external model or provider key.

Run from the repository after installing the package:
    python examples/mock_llm_demo.py
"""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from unittest.mock import patch

from jch.cli import main


class MockModel(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path != "/v1/chat/completions" or request["model"] != "local-mock":
            self.send_error(400)
            return
        # A fixed answer exercises the protocol, not the intelligence of an LLM.
        payload = json.dumps({
            "choices": [{"message": {"content": '{"value":"A","confidence":0.5}'}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_):
        pass


def demo() -> int:
    with HTTPServer(("127.0.0.1", 0), MockModel) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            print("LOCAL MOCK — synthetic responses and usage, no real model or API charges.")
            with patch.dict(os.environ, {"JCH_MOCK_KEY": "local-demo-not-a-secret"}):
                return main(["llm-episode", "--base-url", f"http://127.0.0.1:{server.server_port}/v1",
                             "--model", "local-mock", "--api-key-env", "JCH_MOCK_KEY", "--seed", "7",
                             "--max-calls", "20"])
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    raise SystemExit(demo())
