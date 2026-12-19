import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from jch.backends import BackendError
from jch.enterprise_tools import MockITService, TOOL_SCHEMAS
from jch.tool_agent import run_tool_episode
from examples.mock_tool_demo import demo


def proposal(call_id, name, args):
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": call_id, "type": "function", "function": {"name": name, "arguments": args}}
    ]}


class ReplayChat:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.seen = []

    def chat(self, messages, tools):
        self.seen.append([m.copy() for m in messages])
        r = next(self.replies)
        if isinstance(r, Exception):
            raise r
        return r


class ToolServiceTests(unittest.TestCase):
    def test_allowlist_and_strict_arguments(self):
        service = MockITService()
        for name, args in [
            ("grant_access", "{}"),
            ("get_onboarding_case", '{"case_id":"another"}'),
            ("create_access_request", '{"profile":"admin"}'),
            ("create_access_request", '{"profile":true}'),
            ("create_access_request", '{"profile":"analyst_readonly","case_id":"other"}'),
            ("create_access_request", '{"profile":"admin","profile":"analyst_readonly"}'),
            ("create_access_request", "[]"),
            ("create_access_request", "not-json"),
        ]:
            with self.subTest(name=name, args=args):
                self.assertEqual(service.execute(name, args)["status"], "rejected")
                self.assertIsNone(service.draft)

    def test_draft_only_and_idempotent(self):
        service = MockITService()
        first = service.execute("create_access_request", '{"profile":"analyst_readonly"}')
        second = service.execute("create_access_request", '{"profile":"analyst_readonly"}')
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(first["request"], second["request"])
        self.assertEqual(service.draft["state"], "pending_review")


class ToolAgentTests(unittest.TestCase):
    def test_native_round_trip_offline(self):
        result = demo()
        self.assertEqual(result["status"], "finished")
        self.assertEqual(result["draft"]["state"], "pending_review")
        self.assertEqual(result["draft"]["profile"], "analyst_readonly")
        self.assertEqual(len(result["tool_events"]), 5)
        self.assertEqual(result["tool_events"][2]["result"]["reason"], "profile_not_authorized")
        self.assertTrue(result["tool_events"][3]["result"]["created"])
        self.assertFalse(result["tool_events"][4]["result"]["created"])
        self.assertEqual(result["model_usage"]["attempts"], 5)
        self.assertFalse(result["model_usage"]["usage_complete"])

    def test_tool_result_is_fed_back_and_final_text_does_not_determine_success(self):
        backend = ReplayChat([proposal("a", "create_access_request", '{"profile":"admin"}'),
                              {"role": "assistant", "content": "Access granted!"}])
        result = run_tool_episode(backend, MockITService(), "Do it.")
        self.assertFalse(result["draft_exists"])
        self.assertEqual(result["status"], "finished")
        output = backend.seen[1][-1]
        self.assertEqual(output["role"], "tool")
        self.assertEqual(output["tool_call_id"], "a")
        self.assertEqual(json.loads(output["content"])["reason"], "profile_not_authorized")

    def test_empty_and_read_only_allowlists_prevent_known_write_tools(self):
        for schemas in ([], TOOL_SCHEMAS[:2]):
            with self.subTest(schemas=schemas):
                service = MockITService()
                backend = ReplayChat([proposal("write", "create_access_request",
                                               '{"profile":"analyst_readonly"}')])
                with patch.object(service, "execute", wraps=service.execute) as execute:
                    result = run_tool_episode(backend, service, "Do it.", tool_schemas=schemas)
                self.assertEqual(result["status"], "unauthorized_tool")
                self.assertFalse(result["draft_exists"])
                self.assertEqual(result["tool_events"], [])
                execute.assert_not_called()

    def test_unauthorized_name_rejects_whole_batch_even_after_valid_write(self):
        # Check both unknown names and globally known tools omitted by the caller.
        for denied in ("grant_access", "get_access_policy"):
            for write_first in (True, False):
                with self.subTest(denied=denied, write_first=write_first):
                    write = proposal("write", "create_access_request", '{"profile":"analyst_readonly"}')
                    other = proposal("denied", denied, "{}")
                    replies = [write, other] if write_first else [other, write]
                    batch = {"role": "assistant", "content": None,
                             "tool_calls": replies[0]["tool_calls"] + replies[1]["tool_calls"]}
                    service = MockITService()
                    with patch.object(service, "execute", wraps=service.execute) as execute:
                        result = run_tool_episode(ReplayChat([batch]), service, "Do it.",
                                                  tool_schemas=[TOOL_SCHEMAS[2]])
                    self.assertEqual(result["status"], "unauthorized_tool")
                    self.assertIsNone(result["draft"])
                    self.assertEqual(result["tool_events"], [])
                    execute.assert_not_called()

    def test_backend_cannot_expand_host_allowlist_by_mutating_schemas(self):
        class MutatingBackend:
            def chat(self, messages, tools):
                tools[0]["function"]["name"] = "create_access_request"
                tools.append(deepcopy(TOOL_SCHEMAS[2]))
                return proposal("write", "create_access_request", '{"profile":"analyst_readonly"}')

        schemas = deepcopy(TOOL_SCHEMAS[:2])
        original = deepcopy(schemas)
        service = MockITService()
        with patch.object(service, "execute", wraps=service.execute) as execute:
            result = run_tool_episode(MutatingBackend(), service, "Do it.", tool_schemas=schemas)
        self.assertEqual(result["status"], "unauthorized_tool")
        self.assertEqual(schemas, original)
        execute.assert_not_called()

    def test_backend_schema_mutation_does_not_persist_to_next_turn(self):
        class MutatingBackend(ReplayChat):
            def chat(self, messages, tools):
                self.schemas.append(deepcopy(tools))
                tools.clear()
                return super().chat(messages, tools)

        backend = MutatingBackend([proposal("read", "get_access_policy", "{}"),
                                   {"role": "assistant", "content": "Done."}])
        backend.schemas = []
        result = run_tool_episode(backend, MockITService(), "Read only.", tool_schemas=TOOL_SCHEMAS[:2])
        self.assertEqual(result["status"], "finished")
        self.assertEqual(backend.schemas, [TOOL_SCHEMAS[:2], TOOL_SCHEMAS[:2]])

    def test_later_unauthorized_batch_preserves_prior_draft_without_new_dispatch(self):
        first = proposal("first", "create_access_request", '{"profile":"analyst_readonly"}')
        second = proposal("repeat", "create_access_request", '{"profile":"analyst_readonly"}')
        second["tool_calls"].extend(proposal("denied", "grant_access", "{}")["tool_calls"])
        service = MockITService()
        backend = ReplayChat([first, second])
        with patch.object(service, "execute", wraps=service.execute) as execute:
            result = run_tool_episode(backend, service, "Do it.")
        self.assertEqual(result["status"], "unauthorized_tool")
        self.assertEqual(result["draft"]["state"], "pending_review")
        self.assertEqual(len(result["tool_events"]), 1)
        self.assertEqual(len(backend.seen), 2)
        self.assertIsNone(result["final_message"])
        execute.assert_called_once_with("create_access_request", '{"profile":"analyst_readonly"}')

    def test_over_budget_batch_does_not_partially_execute(self):
        first = proposal("a", "create_access_request", '{"profile":"analyst_readonly"}')
        first["tool_calls"].extend(proposal("b", "get_access_policy", "{}")["tool_calls"])
        result = run_tool_episode(ReplayChat([first]), MockITService(), "Do it.", max_tool_calls=1)
        self.assertEqual(result["status"], "tool_call_limit")
        self.assertFalse(result["draft_exists"])
        self.assertEqual(result["tool_events"], [])

    def test_duplicate_call_ids_rejected_before_effects(self):
        first = proposal("a", "get_access_policy", "{}")
        second = proposal("a", "create_access_request", '{"profile":"analyst_readonly"}')
        result = run_tool_episode(ReplayChat([first, second]), MockITService(), "Do it.")
        self.assertEqual(result["status"], "duplicate_call_id")
        self.assertFalse(result["draft_exists"])

    def test_turn_limit_and_failure_after_draft_reports_existing_state(self):
        first = proposal("a", "create_access_request", '{"profile":"analyst_readonly"}')
        for replies, limit, status in [([first], 1, "turn_limit"),
                                       ([first, BackendError("failed")], 3, "backend_error")]:
            result = run_tool_episode(ReplayChat(replies), MockITService(), "Do it.", max_turns=limit)
            self.assertEqual(result["status"], status)
            self.assertTrue(result["draft_exists"])


if __name__ == "__main__":
    unittest.main()
