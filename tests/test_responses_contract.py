"""Independent checks of the documented, text/function-only pilot request profile.

Sources checked 2026-12-19:
https://developers.openai.com/api/reference/resources/responses/methods/create.md
https://developers.openai.com/api/docs/guides/latest-model?model=gpt-6.2-astra

This is a deliberately bounded contract check, not a complete OpenAPI validator
or evidence of live provider acceptance. No HTTP connection is opened.
"""

import copy
import io
import json
import os
import re
import unittest
from unittest.mock import patch

from jch.backends import OpenAIResponsesBackend
from jch.support_pilot import SYSTEM, TOOLS


class ResponsesContractTests(unittest.TestCase):
    def assert_pilot_request(self, body):
        """Check the supported wire subset against documented API constraints."""
        payload = json.loads(body)
        self.assertEqual(set(payload), {
            "model", "input", "max_output_tokens", "reasoning", "store", "include",
            "service_tier", "tools",
        })
        self.assertEqual(payload["model"], "gpt-6.2-sol")
        self.assertIs(type(payload["max_output_tokens"]), int)
        self.assertGreaterEqual(payload["max_output_tokens"], 16)
        self.assertLessEqual(payload["max_output_tokens"], 128000)
        self.assertEqual(payload["reasoning"], {"effort": "low"})
        self.assertIs(payload["store"], False)
        self.assertEqual(payload["include"], ["reasoning.encrypted_content"])
        self.assertEqual(payload["service_tier"], "default")
        self.assertIsInstance(payload["tools"], list)
        for tool in payload["tools"]:
            self.assertEqual(set(tool), {"type", "name", "description", "parameters", "strict"})
            self.assertEqual(tool["type"], "function")
            self.assertRegex(tool["name"], re.compile(r"^[a-zA-Z0-9_-]+$"))
            self.assertIsInstance(tool["description"], str)
            self.assertIs(type(tool["strict"]), bool)
            schema = tool["parameters"]
            self.assertEqual(schema["type"], "object")
            self.assertIsInstance(schema["properties"], dict)
            self.assertEqual(set(schema["required"]), set(schema["properties"]))
            self.assertIs(schema["additionalProperties"], False)

        self.assertIsInstance(payload["input"], list)
        calls, outputs = set(), set()
        for item in payload["input"]:
            kind = item.get("type", "message")
            if kind == "message":
                self.assertIn(item["role"], ("system", "developer", "user", "assistant"))
                self.assertIn(item.get("phase"), (None, "commentary", "final_answer"))
                if item["role"] != "assistant":
                    self.assertNotIn("phase", item)
                if isinstance(item["content"], list):
                    self.assertEqual(item["role"], "assistant")
                    self.assertIsInstance(item["id"], str)
                    self.assertEqual(item["status"], "completed")
                    for part in item["content"]:
                        self.assertEqual(part["type"], "output_text")
                        self.assertIsInstance(part["text"], str)
                        self.assertIsInstance(part["annotations"], list)
                        self.assertIsInstance(part["logprobs"], list)
                else:
                    self.assertIsInstance(item["content"], str)
            elif kind == "reasoning":
                self.assertIsInstance(item["id"], str)
                self.assertIsInstance(item["summary"], list)
                self.assertIsInstance(item["encrypted_content"], str)
            elif kind == "function_call":
                self.assertIsInstance(item["call_id"], str)
                self.assertNotIn(item["call_id"], calls)
                calls.add(item["call_id"])
                self.assertIsInstance(item["name"], str)
                self.assertIsInstance(item["arguments"], str)
                self.assertIsInstance(json.loads(item["arguments"]), dict)
            elif kind == "function_call_output":
                self.assertIn(item["call_id"], calls)
                self.assertNotIn(item["call_id"], outputs)
                outputs.add(item["call_id"])
                self.assertIsInstance(item["output"], str)
            else:
                self.fail("Unsupported item in the fixed pilot request profile")
            self.assertNotIn("_responses_output", item)
            self.assertNotIn("tool_calls", item)
        self.assertEqual(calls, outputs)
        return payload

    def backend(self):
        return OpenAIResponsesBackend("https://api.openai.com/v1", "gpt-6.2-sol",
                                      "CONTRACT_TEST_KEY", max_tokens=1024, reasoning_effort="low")

    def test_initial_serialized_request_matches_documented_pilot_profile(self):
        body = self.backend().request_body([
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": "Triage the assigned service ticket."},
        ], TOOLS)
        payload = self.assert_pilot_request(body)
        self.assertEqual(payload["input"][0]["role"], "system")
        self.assertEqual(len(payload["tools"]), 4)

    def test_actual_http_bodies_preserve_documented_replay_items(self):
        native = [
            {"type": "reasoning", "id": "rs_contract", "summary": [],
             "encrypted_content": "synthetic-opaque-context"},
            {"type": "message", "id": "msg_commentary", "role": "assistant", "status": "completed",
             "phase": "commentary", "content": [
                 {"type": "output_text", "text": "Reading the ticket.", "annotations": [], "logprobs": []}]},
            {"type": "function_call", "id": "fc_contract", "call_id": "call_contract",
             "name": "read_ticket", "arguments": "{}", "status": "completed"},
        ]
        final = [{"type": "message", "id": "msg_final", "role": "assistant", "status": "completed",
                  "phase": "final_answer", "content": [
                      {"type": "output_text", "text": "Awaiting review.", "annotations": [], "logprobs": []}]}]
        replies = [{"status": "completed", "service_tier": "default", "output": output,
                    "usage": {"input_tokens": 200, "output_tokens": 100}}
                   for output in (native, final)]
        bodies = []

        def transport(request, **_):
            self.assertEqual(request.full_url, "https://api.openai.com/v1/responses")
            self.assertEqual(request.method, "POST")
            self.assert_pilot_request(request.data)
            bodies.append(request.data)
            return io.BytesIO(json.dumps(replies.pop(0)).encode("utf-8"))

        backend = self.backend()
        messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": "Test"}]
        with patch.dict(os.environ, {"CONTRACT_TEST_KEY": "synthetic-contract-key"}), \
                patch.object(backend._opener, "open", side_effect=transport):
            reply = backend.chat(messages, TOOLS)
            self.assertIsNone(reply["content"])
            messages.extend([reply, {"role": "tool", "tool_call_id": "call_contract", "content": "{}"}])
            self.assertEqual(backend.chat(messages, TOOLS)["content"], "Awaiting review.")
        second = json.loads(bodies[1])
        self.assertEqual(second["input"][2:5], native)
        self.assertEqual(second["input"][-1], {
            "type": "function_call_output", "call_id": "call_contract", "output": "{}",
        })

    def test_profile_check_rejects_legacy_and_model_incompatible_requests(self):
        valid = json.loads(self.backend().request_body([{"role": "user", "content": "Test"}], TOOLS))
        variants = [
            {**valid, "temperature": 0.25}, {**valid, "messages": []},
            {**valid, "max_output_tokens": 15}, {**valid, "service_tier": "auto"},
            {**valid, "tools": copy.deepcopy(TOOLS)},
            {**valid, "input": [{"role": "tool", "content": "{}"}]},
        ]
        for invalid in variants:
            with self.subTest(fields=list(invalid)), self.assertRaises((AssertionError, KeyError)):
                self.assert_pilot_request(json.dumps(invalid).encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
