"""Deterministic JSON depth policy checks; all HTTP transport is mocked."""

import io
import json
import os
import unittest
from decimal import Decimal
from unittest.mock import patch

from jch.backends import (
    MAX_JSON_DEPTH, BackendError, OpenAICompatibleBackend, OpenAIResponsesBackend,
    _load_response_json,
)
from jch.pilot_budget import BudgetedBackend
from jch.support_pilot import CASES, TOOLS, SupportService
from jch.tool_agent import run_tool_episode


def nested_json(depth, shape="array"):
    """Build bytes iteratively so fixture creation has no recursion dependency."""
    openings, closings = [], []
    for level in range(depth):
        if shape == "object" or (shape == "mixed" and level % 2):
            openings.append(b'{"nested":')
            closings.append(b"}")
        else:
            openings.append(b"[")
            closings.append(b"]")
    return b"".join(openings) + b"null" + b"".join(reversed(closings))


def envelope(backend_class, *, tool=False):
    arguments = json.dumps({"action": "parts_request", "bulletin_id": "SB-FAN", "part_id": "FAN-01"})
    if backend_class is OpenAIResponsesBackend:
        output = ([{"type": "function_call", "id": "fc_depth", "call_id": "call_depth",
                    "name": "draft_service_plan", "arguments": arguments, "status": "completed"}]
                  if tool else [{"type": "message", "role": "assistant", "status": "completed",
                                 "content": [{"type": "output_text", "text": "Ready."}]}])
        return {"status": "completed", "service_tier": "default", "output": output,
                "usage": {"input_tokens": 200, "output_tokens": 50}}
    message = ({"content": None, "tool_calls": [
        {"id": "call_depth", "type": "function",
         "function": {"name": "draft_service_plan", "arguments": arguments}}]}
        if tool else {"content": "Ready."})
    return {"choices": [{"message": message}], "usage": {"prompt_tokens": 200, "completion_tokens": 50}}


def with_nested_metadata(data, depth):
    # The envelope's outer object counts as one container.
    return json.dumps(data).encode("utf-8")[:-1] + b',"metadata":' + nested_json(depth - 1) + b"}"


class JSONDepthTests(unittest.TestCase):
    def test_exact_limit_is_inclusive_for_arrays_objects_and_mixed_containers(self):
        self.assertEqual(MAX_JSON_DEPTH, 64)
        for shape in ("array", "object", "mixed"):
            with self.subTest(shape=shape):
                item = _load_response_json(nested_json(MAX_JSON_DEPTH, shape))
                depth = 0
                while item is not None:
                    depth += 1
                    item = item["nested"] if isinstance(item, dict) else item[0]
                self.assertEqual(depth, MAX_JSON_DEPTH)
                with self.assertRaises(ValueError):
                    _load_response_json(nested_json(MAX_JSON_DEPTH + 1, shape))

    def test_excessive_depth_is_rejected_before_the_runtime_json_parser(self):
        for depth in (MAX_JSON_DEPTH + 1, 1201):
            for shape in ("array", "object", "mixed"):
                with self.subTest(depth=depth, shape=shape):
                    with patch("jch.backends.json.loads") as parser:
                        with self.assertRaises(ValueError):
                            _load_response_json(nested_json(depth, shape))
                    parser.assert_not_called()

    def test_brackets_quotes_backslashes_and_unicode_in_strings_do_not_add_depth(self):
        samples = [
            "[{]}" * (MAX_JSON_DEPTH + 1),
            'escaped quote " followed by [ { and backslash \\',
            'odd/even escapes: \\" [ \\\\" { \\\\\\" ]',
            "Unicode: \u00e4 \U0001f600; literal escape text \\u005b \\u007b",
        ]
        for value in samples:
            for ensure_ascii in (True, False):
                with self.subTest(value=value, ensure_ascii=ensure_ascii):
                    data = {"text": value, "after": ["valid"]}
                    raw = json.dumps(data, ensure_ascii=ensure_ascii).encode("utf-8")
                    self.assertEqual(_load_response_json(raw), data)

    def test_sibling_containers_do_not_accumulate_depth(self):
        branch = nested_json(MAX_JSON_DEPTH - 1, "mixed")
        result = _load_response_json(b"[" + branch + b"," + branch + b"]")
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0], result[1])

    def test_escaped_string_prefix_cannot_hide_a_later_depth_violation(self):
        prefix = ('quotes \\" and \\\\" with [{]} ' * 80) + "\\"
        raw = (b'{"prefix":' + json.dumps(prefix).encode("utf-8") +
               b',"metadata":' + nested_json(MAX_JSON_DEPTH, "mixed") + b"}")
        with patch("jch.backends.json.loads") as parser:
            with self.assertRaises(ValueError):
                _load_response_json(raw)
        parser.assert_not_called()

    def test_supported_json_encodings_cannot_bypass_the_depth_limit(self):
        for encoding in ("utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be",
                         "utf-32", "utf-32-le", "utf-32-be"):
            with self.subTest(encoding=encoding):
                allowed = nested_json(MAX_JSON_DEPTH, "object").decode("ascii").encode(encoding)
                self.assertIsInstance(_load_response_json(allowed), dict)
                denied = nested_json(MAX_JSON_DEPTH + 1, "object").decode("ascii").encode(encoding)
                with patch("jch.backends.json.loads") as parser:
                    with self.assertRaises(ValueError):
                        _load_response_json(denied)
                parser.assert_not_called()

    def test_both_http_adapters_accept_a_complete_envelope_at_the_limit(self):
        for backend_class in (OpenAICompatibleBackend, OpenAIResponsesBackend):
            with self.subTest(adapter=backend_class.__name__):
                backend = backend_class("https://example.org/v1", "fixture-model", "DEPTH_TEST_KEY")
                raw = with_nested_metadata(envelope(backend_class), MAX_JSON_DEPTH)
                with patch.dict(os.environ, {"DEPTH_TEST_KEY": "synthetic-depth-test-key"}), \
                        patch.object(backend._opener, "open", return_value=io.BytesIO(raw)) as transport:
                    self.assertEqual(backend.complete("Synthetic request"), "Ready.")
                transport.assert_called_once()
                self.assertEqual(backend.usage.attempts, 1)
                self.assertEqual(backend.usage.measured, 1)
                self.assertEqual(backend.usage.completed, 1)

    def test_over_limit_envelopes_fail_closed_before_usage_tier_or_tool_dispatch(self):
        for backend_class in (OpenAICompatibleBackend, OpenAIResponsesBackend):
            with self.subTest(adapter=backend_class.__name__):
                backend = backend_class("https://example.org/v1", "fixture-model", "DEPTH_TEST_KEY")
                raw = with_nested_metadata(envelope(backend_class, tool=True), MAX_JSON_DEPTH + 1)
                gate = BudgetedBackend(backend, Decimal("0.50"))
                service = SupportService(CASES[0])
                service.reads.update({"read_ticket", "lookup_bulletin", "check_inventory"})
                with patch.dict(os.environ, {"DEPTH_TEST_KEY": "synthetic-depth-test-key"}), \
                        patch.object(backend._opener, "open", return_value=io.BytesIO(raw)) as transport, \
                        patch.object(backend, "_record_usage", wraps=backend._record_usage) as record_usage, \
                        patch.object(service, "execute", wraps=service.execute) as execute:
                    report = run_tool_episode(gate, service, "Synthetic request", max_turns=1, tool_schemas=TOOLS)
                    self.assertEqual(report["status"], "backend_error")
                    self.assertIsNone(report["draft"])
                    self.assertEqual(report["tool_events"], [])
                    self.assertEqual(gate.stopped, "provider_failure_reserved_stop")
                    self.assertEqual(gate.summary()["failure_diagnostic"]["category"], "invalid_response")
                    self.assertEqual(gate.accounted, gate.reservation)
                    self.assertNotIn("service_tier_diagnostic", gate.summary())
                    with self.assertRaisesRegex(BackendError, "provider_failure_reserved_stop"):
                        gate.chat([], TOOLS)
                transport.assert_called_once()
                record_usage.assert_not_called()
                execute.assert_not_called()
                self.assertEqual(backend.usage.attempts, 1)
                self.assertEqual(backend.usage.measured, 0)
                self.assertEqual(backend.usage.completed, 0)
                if backend_class is OpenAIResponsesBackend:
                    self.assertIsNone(backend.last_service_tier)


if __name__ == "__main__":
    unittest.main()
