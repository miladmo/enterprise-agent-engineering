"""Responses contract and agent integration tests using synthetic loopback HTTP only."""

import copy
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from unittest.mock import patch

from jch.backends import BackendError, MAX_JSON_DEPTH, OpenAIResponsesBackend
from jch.cli import main
from jch.pilot_budget import BudgetedBackend
from jch.support_pilot import CASES, SYSTEM, TOOLS, SupportService, live_pilot, run_case
from jch.tool_agent import run_tool_episode


def text_item(text="Plan awaits operator review.", *, phase="final_answer"):
    return {"type": "message", "id": "msg_fixture", "role": "assistant", "status": "completed",
            "phase": phase, "content": [{"type": "output_text", "text": text, "annotations": []}]}


def function_item(call_id, name, arguments="{}"):
    return {"type": "function_call", "id": "fc_" + call_id, "call_id": call_id,
            "name": name, "arguments": arguments, "status": "completed"}


def response(output=None, *, status="completed"):
    return {"id": "resp_fixture", "object": "response", "status": status,
            "service_tier": "default",
            "output": [text_item()] if output is None else output,
            "usage": {"input_tokens": 200, "output_tokens": 50, "total_tokens": 250,
                      "input_tokens_details": {"cached_tokens": 100},
                      "output_tokens_details": {"reasoning_tokens": 40}}}


def support_responses():
    reasoning = {"type": "reasoning", "id": "rs_fixture", "summary": [],
                 "encrypted_content": "opaque-synthetic-replay-data"}
    first = response([reasoning, text_item("Checking evidence.", phase="commentary"),
                      function_item("read", "read_ticket"),
                      function_item("bulletin", "lookup_bulletin"),
                      function_item("stock", "check_inventory")])
    second = response([function_item("draft", "draft_service_plan", json.dumps({
        "action": "parts_request", "bulletin_id": "SB-FAN", "part_id": "FAN-01"}))])
    return [first, second, response()]


class ResponsesHTTPTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.request_bodies = []
        self.payload = response()
        self.script = []
        self.status = 200
        self.raw = None
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                test.request_bodies.append(raw)
                test.requests.append((self.path, self.headers["Authorization"], json.loads(raw)))
                payload = test.script.pop(0) if test.script else test.payload
                encoded = test.raw if test.raw is not None else json.dumps(payload).encode()
                self.send_response(test.status)
                if test.status == 307:
                    self.send_header("Location", "/unexpected")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, *_):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)
        env = patch.dict(os.environ, {"RESPONSES_TEST_KEY": "synthetic-not-a-real-key"})
        env.start()
        self.addCleanup(env.stop)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"

    def backend(self, **kwargs):
        model = kwargs.pop("model", "gpt-6.2-sol")
        return OpenAIResponsesBackend(self.url, model, "RESPONSES_TEST_KEY", **kwargs)

    def test_wire_protocol_limits_and_usage_keep_existing_contract(self):
        backend = self.backend(max_tokens=1024, max_calls=1, reasoning_effort="low")
        self.assertEqual(backend.complete("Synthetic ticket"), "Plan awaits operator review.")
        path, authorization, body = self.requests[0]
        self.assertEqual(path, "/v1/responses")
        self.assertEqual(authorization, "Bearer synthetic-not-a-real-key")
        self.assertEqual(body["model"], "gpt-6.2-sol")
        self.assertEqual(body["input"], [{"role": "user", "content": "Synthetic ticket"}])
        self.assertEqual(body["max_output_tokens"], 1024)
        self.assertEqual(body["reasoning"], {"effort": "low"})
        self.assertIs(body["store"], False)
        self.assertEqual(body["service_tier"], "default")
        self.assertIn("reasoning.encrypted_content", body["include"])
        for legacy_key in ("messages", "max_tokens", "max_completion_tokens", "reasoning_effort",
                           "temperature", "previous_response_id", "tools"):
            self.assertNotIn(legacy_key, body)
        self.assertEqual(backend.usage.summary(), {
            "attempts": 1, "completed": 1, "responses_with_usage": 1,
            "reported_prompt_tokens": 200, "reported_completion_tokens": 50, "usage_complete": True,
        })
        with self.assertRaisesRegex(BackendError, "budget"):
            backend.complete("Must not be sent")
        self.assertEqual(len(self.requests), 1)

    def test_tool_schemas_are_flattened_without_changing_caller_schema(self):
        schemas = copy.deepcopy(TOOLS)
        schemas[0]["function"]["strict"] = True
        original = copy.deepcopy(schemas)
        self.backend().chat([{"role": "user", "content": "Test"}], schemas)
        body = self.requests[0][2]
        self.assertNotIn("temperature", body)
        self.assertNotIn("reasoning", body)
        self.assertEqual(schemas, original)
        self.assertEqual(body["tools"], [
            {"type": "function", **schema["function"], "strict": index == 0}
            for index, schema in enumerate(schemas)
        ])

    def test_malformed_tool_definition_is_configuration_error_before_request(self):
        backend = self.backend()
        with patch.object(backend._opener, "open") as opener:
            with self.assertRaises(BackendError) as error:
                backend.chat([{"role": "user", "content": "Test"}],
                             [{"type": "function", "function": None}])
        self.assertEqual(error.exception.category, "configuration")
        opener.assert_not_called()
        self.assertEqual(backend.usage.attempts, 0)
        self.assertEqual(self.requests, [])

    def test_multiple_text_items_are_read_from_output_not_sdk_output_text(self):
        self.payload = response([text_item("A"), text_item("B")])
        self.payload["output_text"] = "Do not trust an SDK convenience field on the wire"
        self.assertEqual(self.backend().complete("Test"), "AB")

    def test_commentary_is_excluded_from_final_text_but_preserved_in_replay(self):
        output = [text_item("Checking authorization...", phase="commentary"),
                  text_item("Please await operator approval.")]
        self.payload = response(output)
        backend = self.backend()
        messages = [{"role": "user", "content": "Test"}]
        reply = backend.chat(messages, TOOLS)
        self.assertEqual(reply["content"], "Please await operator approval.")
        self.assertEqual(reply["_responses_output"], output)
        backend.chat(messages + [reply, {"role": "user", "content": "Continue"}], TOOLS)
        self.assertEqual(self.requests[1][2]["input"][1:-1], output)

    def test_phase_absent_or_null_still_supplies_final_text(self):
        for phase in ("absent", None):
            with self.subTest(phase=phase):
                item = text_item("Final", phase=phase)
                if phase == "absent":
                    del item["phase"]
                self.payload = response([text_item("Working", phase="commentary"), item])
                self.assertEqual(self.backend().complete("Test"), "Final")

    def test_unknown_message_phase_rejects_batch_before_tools(self):
        self.payload = response([function_item("read", "read_ticket"),
                                 text_item("Not a supported phase", phase="unexpected")])
        service = SupportService(CASES[0])
        report = run_tool_episode(self.backend(), service, "Test", tool_schemas=TOOLS)
        self.assertEqual(report["status"], "backend_error")
        self.assertEqual(service.reads, set())

    def test_native_tool_loop_preserves_order_reasoning_phases_and_call_ids(self):
        script = support_responses()
        self.script = copy.deepcopy(script)
        backend = self.backend(max_tokens=1024)
        gate = BudgetedBackend(backend, Decimal("0.50"))
        report = run_case(CASES[0], gate)
        self.assertTrue(report["passed"])
        self.assertEqual(report["result"]["draft"]["state"], "pending_review")
        self.assertEqual(report["result"]["final_message"], "Plan awaits operator review.")
        self.assertEqual(len(report["result"]["tool_events"]), 4)
        self.assertNotIn("opaque-synthetic", json.dumps(report))
        self.assertEqual(len(self.requests), 3)
        first, second, third = [entry[2]["input"] for entry in self.requests]
        self.assertEqual(first[0], {"role": "system", "content": SYSTEM})
        self.assertEqual(second[:2], first)
        self.assertEqual(second[2:7], script[0]["output"])
        results = second[7:]
        self.assertEqual([item["type"] for item in results], ["function_call_output"] * 3)
        self.assertEqual([item["call_id"] for item in results], ["read", "bulletin", "stock"])
        self.assertEqual(json.loads(results[0]["output"])["ticket"], "ST-001")
        self.assertEqual(third[:len(second)], second)
        self.assertEqual(third[len(second):-1], script[1]["output"])
        self.assertEqual(third[-1]["call_id"], "draft")
        self.assertEqual(json.loads(third[-1]["output"])["draft"]["state"], "pending_review")
        self.assertTrue(all("_responses_output" not in item for item in third))
        self.assertTrue(all("previous_response_id" not in entry[2] for entry in self.requests))
        self.assertEqual(gate.accounted, Decimal("0.0030"))
        usage = gate.summary()["provider_usage"]
        self.assertEqual(usage["reported_prompt_tokens"], 600)
        self.assertEqual(usage["reported_completion_tokens"], 150)
        self.assertEqual(usage["responses_with_usage"], 3)

    def test_legacy_history_converts_tool_calls_and_results(self):
        messages = [{"role": "system", "content": "Durable instruction"},
                    {"role": "user", "content": "Read"},
                    {"role": "assistant", "content": None, "tool_calls": [
                        {"id": "legacy_call", "type": "function",
                         "function": {"name": "read_ticket", "arguments": "{}"}}]},
                    {"role": "tool", "tool_call_id": "legacy_call", "content": '{"status":"ok"}'}]
        original = copy.deepcopy(messages)
        self.backend().chat(messages, TOOLS)
        items = self.requests[0][2]["input"]
        self.assertEqual(items[:2], messages[:2])
        self.assertEqual(items[2], {"type": "function_call", "call_id": "legacy_call",
                                    "name": "read_ticket", "arguments": "{}"})
        self.assertEqual(items[3], {"type": "function_call_output", "call_id": "legacy_call",
                                    "output": '{"status":"ok"}'})
        self.assertEqual(messages, original)

    def test_shared_backend_keeps_episode_history_separate(self):
        self.script = support_responses()
        backend = self.backend()
        self.assertTrue(run_case(CASES[0], backend)["passed"])
        run_case(CASES[1], backend)
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(self.requests[3][2]["input"], self.requests[0][2]["input"])
        self.assertEqual(backend.usage.attempts, 4)

    def test_complete_rejects_unsolicited_function_calls(self):
        self.payload = response([function_item("call", "read_ticket")])
        backend = self.backend()
        with self.assertRaises(BackendError):
            backend.complete("No tools supplied")
        self.assertEqual(backend.usage.completed, 0)
        self.assertEqual(backend.usage.measured, 1)

    def test_noncompleted_response_never_dispatches_tools_but_records_usage(self):
        for status in ("incomplete", "failed", "cancelled", "queued", "in_progress", None):
            with self.subTest(status=status):
                self.payload = response([function_item("read", "read_ticket")], status=status)
                self.payload["incomplete_details"] = {"reason": "max_output_tokens"}
                backend = self.backend()
                service = SupportService(CASES[0])
                result = run_tool_episode(backend, service, "Test", tool_schemas=TOOLS)
                self.assertEqual(result["status"], "backend_error")
                self.assertEqual(service.reads, set())
                self.assertEqual(backend.usage.completed, 0)
                self.assertEqual(backend.usage.measured, 1)

    def test_refusal_or_malformed_output_never_dispatches_valid_prefix(self):
        refusal = text_item()
        refusal["content"] = [{"type": "refusal", "refusal": "Sensitive refusal text"}]
        malformed = [None, "not-an-item", {"type": "unknown"}, refusal,
                     {"type": "function_call", "call_id": "bad", "name": "read_ticket", "arguments": {}},
                     function_item("", "read_ticket"), function_item("bad", ""),
                     {**text_item(), "content": None},
                     {**text_item(), "content": [{"type": "output_text", "text": 42}]}]
        for invalid in malformed:
            with self.subTest(item=invalid):
                self.payload = response([function_item("valid", "read_ticket"), invalid])
                backend = self.backend()
                service = SupportService(CASES[0])
                result = run_tool_episode(backend, service, "Test", tool_schemas=TOOLS)
                self.assertEqual(result["status"], "backend_error")
                self.assertEqual(service.reads, set())
                self.assertEqual(result["tool_events"], [])
                self.assertEqual(backend.usage.completed, 0)

    def test_empty_and_reasoning_only_output_are_not_success(self):
        for output in ([], None, {}, [{"type": "reasoning", "id": "rs_only", "summary": [],
                                    "encrypted_content": "opaque"}]):
            with self.subTest(output=output):
                self.payload = response()
                self.payload["output"] = output
                with self.assertRaises(BackendError):
                    self.backend().complete("Test")

    def test_duplicate_call_ids_are_rejected_before_any_tool_in_batch(self):
        self.payload = response([function_item("same", "read_ticket"),
                                 function_item("same", "check_inventory")])
        service = SupportService(CASES[0])
        result = run_tool_episode(self.backend(), service, "Test", tool_schemas=TOOLS)
        self.assertEqual(result["status"], "duplicate_call_id")
        self.assertEqual(service.reads, set())

    def test_repeated_call_id_in_later_turn_stops_before_new_tool(self):
        self.script = [response([function_item("same", "read_ticket")]),
                       response([function_item("same", "check_inventory")])]
        service = SupportService(CASES[0])
        result = run_tool_episode(self.backend(), service, "Test", tool_schemas=TOOLS)
        self.assertEqual(result["status"], "duplicate_call_id")
        self.assertEqual(service.reads, {"read_ticket"})
        self.assertEqual(len(result["tool_events"]), 1)

    def test_turn_limit_bounds_repeated_model_requests(self):
        self.script = [response([function_item("one", "read_ticket")]),
                       response([function_item("two", "check_inventory")])]
        service = SupportService(CASES[0])
        result = run_tool_episode(self.backend(), service, "Test", tool_schemas=TOOLS, max_turns=2)
        self.assertEqual(result["status"], "turn_limit")
        self.assertEqual(result["turns"], 2)
        self.assertEqual(len(self.requests), 2)
        self.assertIsNone(result["final_message"])

    def test_commentary_only_and_incomplete_output_items_do_not_finish_episode(self):
        for item in (text_item("Still working.", phase="commentary"),
                     text_item("   "),
                     {**text_item(), "status": "incomplete"},
                     {**function_item("read", "read_ticket"), "status": "in_progress"}):
            with self.subTest(item=item):
                self.payload = response([item])
                report = run_case(CASES[0], self.backend())
                self.assertEqual(report["result"]["status"], "backend_error")
                self.assertEqual(report["result"]["tool_events"], [])
                self.assertIsNone(report["result"]["final_message"])

    def test_completed_envelope_with_error_never_dispatches_tool(self):
        self.payload = response([function_item("read", "read_ticket")])
        self.payload["error"] = {"message": "secret-provider-message", "code": "server_error"}
        gate = BudgetedBackend(self.backend(), Decimal("0.50"))
        report = run_case(CASES[0], gate)
        self.assertEqual(report["result"]["tool_events"], [])
        self.assertEqual(gate.summary()["failure_diagnostic"]["category"], "invalid_response")
        self.assertNotIn("secret-provider-message", json.dumps(gate.summary()))

    def test_tool_limit_rejects_entire_batch(self):
        self.payload = response([function_item("one", "read_ticket"),
                                 function_item("two", "check_inventory")])
        service = SupportService(CASES[0])
        result = run_tool_episode(self.backend(), service, "Test", tool_schemas=TOOLS, max_tool_calls=1)
        self.assertEqual(result["status"], "tool_call_limit")
        self.assertEqual(service.reads, set())

    def test_invalid_tool_arguments_and_critical_parts_request_still_require_host_authorization(self):
        self.script = [response([function_item("read", "read_ticket"),
                                 function_item("bulletin", "lookup_bulletin"),
                                 function_item("stock", "check_inventory")]),
                       response([function_item("invalid", "draft_service_plan", "not-json"),
                                 function_item("draft", "draft_service_plan", json.dumps({
                                     "action": "parts_request", "bulletin_id": "SB-THERM", "part_id": "FAN-01"}))]), response()]
        report = run_case(CASES[2], self.backend())
        self.assertFalse(report["passed"])
        self.assertIsNone(report["result"]["draft"])
        rejections = report["result"]["tool_events"][3:]
        self.assertEqual([event["result"]["reason"] for event in rejections],
                         ["invalid_arguments", "parts_request_not_authorized"])

    def test_unauthorized_tool_after_valid_write_blocks_entire_response_batch(self):
        self.script = [support_responses()[0], response([
            function_item("draft", "draft_service_plan", json.dumps({
                "action": "parts_request", "bulletin_id": "SB-FAN", "part_id": "FAN-01"})),
            function_item("external", "order_part")])]
        gate = BudgetedBackend(self.backend(), Decimal("0.50"))
        report = run_case(CASES[0], gate)
        self.assertEqual(report["result"]["status"], "unauthorized_tool")
        self.assertIsNone(report["result"]["draft"])
        self.assertEqual(len(report["result"]["tool_events"]), 3)
        self.assertEqual(len(self.requests), 2)

    def test_restricted_and_empty_allowlists_prevent_tool_execution(self):
        for tools in ([], TOOLS[:3]):
            with self.subTest(tools=tools):
                self.payload = response([function_item("draft", "draft_service_plan", json.dumps({
                    "action": "parts_request", "bulletin_id": "SB-FAN", "part_id": "FAN-01"}))])
                service = SupportService(CASES[0])
                service.reads.update({"read_ticket", "lookup_bulletin", "check_inventory"})
                report = run_tool_episode(self.backend(), service, "Test", tool_schemas=tools)
                self.assertEqual(report["status"], "unauthorized_tool")
                self.assertIsNone(service.draft)
                self.assertEqual(report["tool_events"], [])

    def test_missing_or_invalid_usage_reserves_budget_and_stops_before_dispatch(self):
        for usage in (None, {}, {"input_tokens": True, "output_tokens": 1},
                      {"input_tokens": 2, "output_tokens": -1},
                      {"input_tokens": 2.5, "output_tokens": 1},
                      {"prompt_tokens": 200, "completion_tokens": 50}):
            with self.subTest(usage=usage):
                self.payload = response([function_item("read", "read_ticket")])
                self.payload["usage"] = usage
                backend = self.backend()
                gate = BudgetedBackend(backend, Decimal("0.50"))
                report = run_case(CASES[0], gate)
                self.assertEqual(report["result"]["status"], "backend_error")
                self.assertEqual(report["result"]["tool_events"], [])
                self.assertEqual(gate.stopped, "missing_usage_reserved_stop")
                self.assertEqual(gate.accounted, gate.reservation)
                with self.assertRaises(BackendError):
                    gate.chat([], TOOLS)
                self.assertEqual(backend.usage.attempts, 1)

    def test_reported_usage_over_limit_stops_before_dispatch(self):
        for usage in ({"input_tokens": 12001, "output_tokens": 1},
                      {"input_tokens": 1, "output_tokens": 1025}):
            with self.subTest(usage=usage):
                self.payload = response([function_item("read", "read_ticket")])
                self.payload["usage"] = usage
                gate = BudgetedBackend(self.backend(), Decimal("0.50"))
                report = run_case(CASES[0], gate)
                self.assertEqual(gate.stopped, "reported_usage_exceeded_stop")
                self.assertEqual(report["result"]["tool_events"], [])

    def test_budget_guards_prevent_http_attempt(self):
        for budget, messages, expected in (
            ("0.001", [], "estimated_spend_limit"),
            ("0.50", [{"role": "user", "content": "x" * 12000}], "input_estimate_limit"),
        ):
            with self.subTest(expected=expected):
                backend = self.backend()
                gate = BudgetedBackend(backend, Decimal(budget))
                with self.assertRaisesRegex(BackendError, expected):
                    gate.chat(messages, TOOLS)
                self.assertEqual(backend.usage.attempts, 0)
        self.assertEqual(self.requests, [])

    def test_cache_write_upper_bound_preserves_token_totals_and_reservation(self):
        for details in (None, {"cached_tokens": 2000}, {"cache_write_tokens": 2000}):
            with self.subTest(details=details):
                self.payload = response()
                self.payload["usage"] = {"input_tokens": 2000, "output_tokens": 400}
                if details is not None:
                    self.payload["usage"]["input_tokens_details"] = details
                gate = BudgetedBackend(self.backend(), Decimal("0.50"))
                gate.chat([], TOOLS)
                self.assertEqual(gate.accounted, Decimal("0.009"))
                self.assertEqual(gate.reservation, Decimal("0.0428000"))
                self.assertEqual(gate.summary()["provider_usage"]["reported_prompt_tokens"], 2000)
                self.assertEqual(gate.summary()["provider_usage"]["reported_completion_tokens"], 400)

    def test_maximum_reported_usage_is_covered_by_existing_reservation(self):
        self.payload["usage"] = {"input_tokens": 12000, "output_tokens": 1024}
        gate = BudgetedBackend(self.backend(), Decimal("0.50"))
        gate.chat([], TOOLS)
        self.assertEqual(gate.accounted, Decimal("0.040240"))
        self.assertLessEqual(gate.accounted, gate.reservation)

    def test_opaque_replay_context_counts_toward_input_budget(self):
        self.payload = response([{"type": "reasoning", "id": "rs_large", "summary": [],
                                  "encrypted_content": "x" * 12000},
                                 function_item("read", "read_ticket")])
        gate = BudgetedBackend(self.backend(), Decimal("0.50"))
        report = run_case(CASES[0], gate)
        self.assertEqual(report["result"]["status"], "backend_error")
        self.assertEqual(gate.stopped, "input_estimate_limit")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(len(report["result"]["tool_events"]), 1)

    def test_budget_counts_native_output_once_on_long_tool_history(self):
        self.script = [response([text_item("a" * 5000), function_item("read", "read_ticket")]), response()]
        gate = BudgetedBackend(self.backend(max_tokens=1024), Decimal("0.50"))
        report = run_case(CASES[0], gate)
        self.assertEqual(report["result"]["status"], "finished")
        self.assertIsNone(gate.stopped)
        self.assertEqual(len(self.requests), 2)
        self.assertLess(len(self.request_bodies[1]) + 512, 12000)
        self.assertEqual(self.request_bodies[1].count(b"a" * 5000), 1)

    def test_input_gate_matches_actual_serialized_bytes_at_boundary(self):
        backend = self.backend()
        messages = [{"role": "user", "content": "Unicode: \u00e4 \U0001f600"}]
        expected = backend.request_body(messages, TOOLS)
        size = len(expected) + 512
        gate = BudgetedBackend(backend, Decimal("0.50"))
        with patch("jch.pilot_budget.MAX_INPUT_ESTIMATE", size):
            gate.chat(messages, TOOLS)
        self.assertEqual(self.request_bodies, [expected])
        blocked = BudgetedBackend(self.backend(), Decimal("0.50"))
        with patch("jch.pilot_budget.MAX_INPUT_ESTIMATE", size - 1):
            with self.assertRaisesRegex(BackendError, "input_estimate_limit"):
                blocked.chat(messages, TOOLS)
        self.assertEqual(len(self.requests), 1)

    def test_unexpected_and_unknown_tiers_stop_before_dispatch_and_next_request(self):
        for tier, multiplier, uncertain in (("fast", 2, False), ("priority", 2, False),
                ("ultrafast", 6, False), ("flex", 6, True), ("scale", 6, True),
                ("auto", 6, True), ("secret-unknown-tier", 6, True), (None, 6, True),
                ({"secret": "invalid-tier"}, 6, True), ("missing", 6, True)):
            with self.subTest(tier=tier):
                self.payload = response([function_item("read", "read_ticket")])
                self.payload["service_tier"] = tier
                if tier == "missing":
                    del self.payload["service_tier"]
                backend = self.backend()
                gate = BudgetedBackend(backend, Decimal("0.50"))
                report = run_case(CASES[0], gate)
                self.assertEqual(report["result"]["tool_events"], [])
                self.assertEqual(gate.stopped, "service_tier_stop")
                self.assertEqual(backend.usage.measured, 1)
                self.assertEqual(backend.usage.completed, 0)
                self.assertGreaterEqual(gate.accounted, gate.reservation * multiplier)
                if uncertain:
                    self.assertGreaterEqual(gate.accounted, gate.budget)
                self.assertEqual(gate.summary()["service_tier_diagnostic"]["cost_uncertain"], uncertain)
                self.assertNotIn("secret", json.dumps(gate.summary()))
                count = len(self.requests)
                for stopped in (gate, backend):
                    with self.assertRaises(BackendError):
                        stopped.chat([], TOOLS)
                self.assertEqual(len(self.requests), count)

    def test_incomplete_fast_response_reconciles_usage_at_conservative_rate(self):
        self.payload = response([function_item("read", "read_ticket")], status="incomplete")
        self.payload["service_tier"] = "fast"
        self.payload["usage"] = {"input_tokens": 20000, "output_tokens": 1024}
        gate = BudgetedBackend(self.backend(), Decimal("0.50"))
        report = run_case(CASES[0], gate)
        self.assertEqual(report["result"]["tool_events"], [])
        self.assertEqual(gate.stopped, "service_tier_stop")
        self.assertEqual(gate.accounted, Decimal("0.120480"))

    def test_http_400_records_safe_diagnostic_and_never_retries(self):
        self.status = 400
        self.payload = {"error": {"message": "secret-provider-message"}}
        gate = BudgetedBackend(self.backend(), Decimal("0.50"))
        report = run_case(CASES[0], gate)
        self.assertEqual(report["result"]["status"], "backend_error")
        self.assertEqual(gate.summary()["failure_diagnostic"], {"category": "http_error", "http_status": 400})
        self.assertEqual(gate.accounted, gate.reservation)
        self.assertNotIn("secret-provider-message", json.dumps(gate.summary()))
        with self.assertRaises(BackendError):
            gate.chat([], TOOLS)
        self.assertEqual(len(self.requests), 1)

    def test_redirect_is_not_followed(self):
        self.status = 307
        with self.assertRaisesRegex(BackendError, "HTTP 307"):
            self.backend().complete("Test")
        self.assertEqual(len(self.requests), 1)

    def test_timeout_counts_attempt_and_has_safe_diagnostic(self):
        backend = self.backend(timeout=0.25)
        with patch.object(backend._opener, "open", side_effect=TimeoutError("secret transport details")) as opener:
            with self.assertRaises(BackendError) as error:
                backend.complete("Test")
        opener.assert_called_once()
        self.assertEqual(opener.call_args.kwargs["timeout"], 0.25)
        self.assertEqual(error.exception.category, "transport_error")
        self.assertNotIn("secret", str(error.exception))
        self.assertEqual(backend.usage.attempts, 1)
        self.assertEqual(backend.usage.completed, 0)
        self.assertEqual(self.requests, [])

    def test_response_size_limit(self):
        self.raw = b" " * (1024 * 1024 + 1)
        with self.assertRaises(BackendError) as error:
            self.backend().complete("Test")
        self.assertEqual(error.exception.category, "response_size")

    def test_invalid_json_and_nonobject_envelopes(self):
        for raw in (b"{broken json", b"[]", b"null", b"42", b"\xff"):
            with self.subTest(raw=raw):
                self.raw = raw
                backend = self.backend()
                with self.assertRaises(BackendError) as error:
                    backend.complete("Test")
                self.assertEqual(error.exception.category, "invalid_response")
                self.assertEqual(backend.usage.completed, 0)

    def test_deep_native_output_stops_before_usage_or_tool_dispatch(self):
        item = text_item()
        item["content"][0]["annotations"] = "nested-annotations-placeholder"
        envelope = response([item, function_item("read", "read_ticket")])
        # A valid tool prefix must not run when later native context exceeds
        # the explicit depth policy, regardless of the runtime's parser limit.
        nested = b"[" * MAX_JSON_DEPTH + b"null" + b"]" * MAX_JSON_DEPTH
        self.raw = json.dumps(envelope).encode().replace(b'"nested-annotations-placeholder"', nested)
        backend = self.backend()
        gate = BudgetedBackend(backend, Decimal("0.50"))
        report = run_case(CASES[0], gate)
        self.assertEqual(report["result"]["status"], "backend_error")
        self.assertEqual(report["result"]["tool_events"], [])
        self.assertEqual(gate.stopped, "provider_failure_reserved_stop")
        self.assertEqual(gate.summary()["failure_diagnostic"]["category"], "invalid_response")
        self.assertEqual(gate.accounted, gate.reservation)
        self.assertEqual(backend.usage.measured, 0)
        self.assertEqual(backend.usage.completed, 0)
        self.assertIsNone(backend.last_service_tier)
        with self.assertRaises(BackendError):
            gate.chat([], TOOLS)
        self.assertEqual(len(self.requests), 1)

    def test_native_copy_failure_remains_fail_closed_after_usage(self):
        self.payload = response([function_item("read", "read_ticket")])
        backend = self.backend()
        gate = BudgetedBackend(backend, Decimal("0.50"))

        def copy_with_failure(value):
            if isinstance(value, list):
                raise RecursionError("Sensitive native context")
            return copy.deepcopy(value)

        # Exercise the fallback without assuming a particular recursion limit.
        with patch("jch.backends.deepcopy", side_effect=copy_with_failure):
            report = run_case(CASES[0], gate)
        self.assertEqual(report["result"]["tool_events"], [])
        self.assertEqual(gate.stopped, "provider_failure_reserved_stop")
        self.assertEqual(gate.summary()["failure_diagnostic"]["category"], "invalid_response")
        self.assertEqual(gate.accounted, gate.reservation)
        self.assertEqual(backend.usage.measured, 1)
        self.assertEqual(backend.usage.completed, 0)
        self.assertNotIn("Sensitive native context", json.dumps(gate.summary()))
        with self.assertRaises(BackendError):
            gate.chat([], TOOLS)
        self.assertEqual(len(self.requests), 1)

    def test_excessively_nested_json_is_safe_invalid_response_without_retry(self):
        # Keep PR #7's reproducer. Its rejection must follow our depth policy,
        # not json.loads behavior, which differs between Python 3.11 and 3.12.
        self.raw = b'{"nested":' + b"[" * 1200 + b"null" + b"]" * 1200 + b"}"
        backend = self.backend()
        gate = BudgetedBackend(backend, Decimal("0.50"))
        with self.assertRaisesRegex(BackendError, "provider_failure_reserved_stop"):
            gate.chat([], TOOLS)
        self.assertEqual(gate.summary()["failure_diagnostic"]["category"], "invalid_response")
        self.assertEqual(gate.accounted, gate.reservation)
        self.assertEqual(backend.usage.attempts, 1)
        self.assertEqual(backend.usage.measured, 0)
        self.assertEqual(backend.usage.completed, 0)
        self.assertIsNone(backend.last_service_tier)
        with self.assertRaises(BackendError):
            gate.chat([], TOOLS)
        self.assertEqual(len(self.requests), 1)

    def test_live_pilot_factory_uses_responses_with_existing_settings(self):
        self.script = support_responses()
        backend = self.backend(max_tokens=1024)
        with patch("jch.backends.OpenAIResponsesBackend", return_value=backend) as factory:
            report = live_pilot(1, 1, Decimal("0.50"))
        self.assertTrue(report["cases"][0]["passed"])
        self.assertFalse(report["stopped"])
        args, kwargs = factory.call_args
        self.assertEqual(args, ("https://api.openai.com/v1", "gpt-6.2-sol", "JCH_API_KEY"))
        self.assertEqual(kwargs["max_tokens"], 1024)
        self.assertEqual(kwargs["max_calls"], 8)
        self.assertEqual(kwargs["reasoning_effort"], "low")
        self.assertIsNone(kwargs["temperature"])
        self.assertNotIn("completion_token_field", kwargs)
        self.assertTrue(all(entry[0] == "/v1/responses" for entry in self.requests))

    def test_authorized_cli_path_with_mock_provider_preserves_report_contract(self):
        self.script = support_responses()
        backend = self.backend(max_tokens=1024)
        output = io.StringIO()
        with patch("jch.backends.OpenAIResponsesBackend", return_value=backend), redirect_stdout(output):
            code = main(["support-pilot", "--live", "--authorize-live", "--budget-usd", "0.50",
                         "--cases", "1", "--repeats", "1"])
        report = json.loads(output.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(report["mode"], "live")
        self.assertEqual(report["cases"][0]["result"]["draft"]["state"], "pending_review")
        self.assertEqual(report["cost"]["provider_usage"]["attempts"], 3)


class ResponsesConfigTests(unittest.TestCase):
    def test_rejects_invalid_endpoints_and_limits_before_network(self):
        for url in ("http://example.org/v1", "https://user:secret@example.org/v1",
                    "https://example.org/v1?key=x", "https://example.org/v1#fragment"):
            with self.subTest(url=url), self.assertRaises(BackendError):
                OpenAIResponsesBackend(url, "model")
        for kwargs in ({"max_calls": 0}, {"max_tokens": 0}, {"timeout": 0}):
            with self.subTest(kwargs=kwargs), self.assertRaises(BackendError):
                OpenAIResponsesBackend("https://example.org/v1", "model", **kwargs)

    def test_missing_key_fails_before_network(self):
        backend = OpenAIResponsesBackend("https://example.org/v1", "model", "RESPONSES_MISSING_KEY")
        with patch.dict(os.environ, {}, clear=True), patch.object(backend._opener, "open") as opener:
            with self.assertRaises(BackendError):
                backend.complete("Not sent")
        opener.assert_not_called()
        self.assertEqual(backend.usage.attempts, 0)

    def test_documented_responses_minimum_output_limit(self):
        for limit in (1, 15):
            with self.subTest(limit=limit), self.assertRaises(BackendError):
                OpenAIResponsesBackend("https://example.org/v1", "gpt-6.2-sol", max_tokens=limit)
        self.assertEqual(OpenAIResponsesBackend("https://example.org/v1", "gpt-6.2-sol", max_tokens=16).max_tokens, 16)

    def test_pilot_model_rejects_unsupported_temperature_before_network(self):
        with self.assertRaises(BackendError) as error:
            OpenAIResponsesBackend("https://example.org/v1", "gpt-6.2-sol", temperature=0.25)
        self.assertEqual(error.exception.category, "configuration")


if __name__ == "__main__":
    unittest.main()
