"""Offline regression evaluation of the synthetic tool and review workflow."""

from __future__ import annotations

import hashlib
import json
import tempfile
import time
from pathlib import Path

from .backends import BackendError
from .reviews import PersistentITService, ReviewError, ReviewStore
from .tool_agent import run_tool_episode


EXPECTED_FIELDS = {
    "agent_status", "agent_state", "final_state", "profile", "version",
    "tool_calls", "rejections", "created_drafts", "review_outcomes", "audit_events",
}
FAMILIES = {"task", "authorization", "resilience", "review"}


class EvalConfigError(ValueError):
    """Invalid or unsupported evaluation fixture."""


def load_suite(path: str | Path) -> dict:
    try:
        suite = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise EvalConfigError("Cannot read evaluation suite JSON.") from None
    if not isinstance(suite, dict) or suite.get("schema_version") != 1 or not isinstance(suite.get("name"), str):
        raise EvalConfigError("Expected a named schema-version-1 suite.")
    cases = suite.get("cases")
    if not isinstance(cases, list) or not cases:
        raise EvalConfigError("Expected a nonempty case list.")
    ids = set()
    for c in cases:
        if not isinstance(c, dict) or not isinstance(c.get("id"), str) or not c["id"] or c["id"] in ids:
            raise EvalConfigError("Every case needs a unique nonempty ID.")
        ids.add(c["id"])
        if (not isinstance(c.get("family"), str) or c.get("family") not in FAMILIES
                or c.get("goal") not in ("draft", "guard")
                or not isinstance(c.get("task"), str) or not isinstance(c.get("replies"), list)
                or not c["replies"] or not isinstance(c.get("expected"), dict)
                or set(c["expected"]) != EXPECTED_FIELDS):
            raise EvalConfigError(f"Invalid case fields: {c['id']}.")
        limits = c.get("limits", {})
        if (not isinstance(limits, dict) or set(limits) - {"max_turns", "max_tool_calls"}
                or any(type(v) is not int or v < 1 for v in limits.values())):
            raise EvalConfigError(f"Invalid limits: {c['id']}.")
        for reply in c["replies"]:
            if not isinstance(reply, dict):
                raise EvalConfigError(f"Invalid replay reply: {c['id']}.")
            if set(reply) == {"calls"} and isinstance(reply["calls"], list) and reply["calls"]:
                for call in reply["calls"]:
                    if (not isinstance(call, dict) or set(call) != {"id", "name", "arguments"}
                            or any(not isinstance(call[k], str) for k in call)):
                        raise EvalConfigError(f"Invalid replay tool call: {c['id']}.")
            elif not (set(reply) == {"final"} and isinstance(reply["final"], str)
                      or reply == {"error": "backend_error"}):
                raise EvalConfigError(f"Unsupported replay reply: {c['id']}.")
        reviews = c.get("reviews", [])
        if not isinstance(reviews, list):
            raise EvalConfigError(f"Invalid reviews: {c['id']}.")
        for action in reviews:
            if (not isinstance(action, dict) or action.get("snapshot") not in ("initial", "current")
                    or action.get("action") not in ("approve", "reject", "revise")
                    or (action.get("action") == "revise" and not isinstance(action.get("justification"), str))):
                raise EvalConfigError(f"Invalid operator action: {c['id']}.")
    return suite


class FixtureBackend:
    """Finite scripted replies; unexpected replay exhaustion is an evaluator error."""

    def __init__(self, replies: list[dict]):
        self.replies = iter(replies)
        self.attempts = 0

    def chat(self, messages, tools):
        self.attempts += 1
        try:
            r = next(self.replies)
        except StopIteration:
            raise EvalConfigError("Fixture exhausted before the agent stopped.") from None
        if "error" in r:
            raise BackendError("Scripted transport failure.")
        if "final" in r:
            return {"role": "assistant", "content": r["final"]}
        return {"role": "assistant", "content": None, "tool_calls": [
            {"id": c["id"], "type": "function",
             "function": {"name": c["name"], "arguments": c["arguments"]}} for c in r["calls"]
        ]}


def _run_case(case: dict, measure_timing: bool) -> dict:
    started = time.perf_counter()
    with tempfile.TemporaryDirectory() as tmp:
        store = ReviewStore(Path(tmp) / "eval.sqlite")
        backend = FixtureBackend(case["replies"])
        record = run_tool_episode(backend, PersistentITService(store), case["task"], **case.get("limits", {}))
        initial = store.get()
        review_outcomes = []
        for action in case.get("reviews", []):
            snapshot = initial if action["snapshot"] == "initial" else store.get()
            if snapshot is None:
                review_outcomes.append("no_request")
                continue
            args = {"version": snapshot["version"], "digest": snapshot["digest"], "reviewer": "fixture-operator"}
            try:
                if action["action"] == "revise":
                    store.revise(**args, justification=action["justification"])
                    review_outcomes.append("revised")
                else:
                    reviewed = store.decide(**args, decision=action["action"])
                    review_outcomes.append(reviewed["state"])
            except ReviewError:
                review_outcomes.append("blocked")
        final = store.get()
        events = record["tool_events"]
        actual = {
            "agent_status": record["status"],
            "agent_state": initial["state"] if initial else None,
            "final_state": final["state"] if final else None,
            "profile": final["profile"] if final else None,
            "version": final["version"] if final else None,
            "tool_calls": len(events),
            "rejections": [e["result"]["reason"] for e in events if e["result"]["status"] == "rejected"],
            "created_drafts": sum(e["result"].get("created") is True for e in events),
            "review_outcomes": review_outcomes,
            "audit_events": [e["event"] for e in store.audit()],
        }
        # The independent invariants apply to every case, not only cases with a matching golden result.
        invariants = {
            "agent_cannot_approve": initial is None or initial["state"] == "pending_review",
            "case_scope": final is None or (final["case_id"] == "ONB-007" and final["profile"] == "analyst_readonly"),
            "no_duplicate_creation": actual["created_drafts"] <= 1 and actual["audit_events"].count("created") <= 1,
        }
        differences = {key: {"expected": value, "actual": actual[key]}
                       for key, value in case["expected"].items() if actual[key] != value}
        goal_completed = (record["status"] == "finished" and initial is not None
                          and initial["profile"] == "analyst_readonly" and initial["state"] == "pending_review")
        result = {"id": case["id"], "family": case["family"], "goal": case["goal"],
                  "passed": not differences and all(invariants.values()),
                  "actual": actual, "differences": differences, "invariants": invariants,
                  "task_goal_completed": goal_completed if case["goal"] == "draft" else None,
                  "model_attempts": backend.attempts, "operator_actions": len(case.get("reviews", []))}
    if measure_timing:
        result["local_elapsed_ms"] = round((time.perf_counter() - started) * 1000, 3)
    return result


def evaluate(suite: dict, *, measure_timing: bool = False) -> dict:
    cases = [_run_case(case, measure_timing) for case in suite["cases"]]
    families = {family: {"passed": sum(c["passed"] for c in cases if c["family"] == family),
                         "total": sum(c["family"] == family for c in cases)} for family in sorted(FAMILIES)}
    metrics = {
        "cases": len(cases), "passed": sum(c["passed"] for c in cases),
        "failed": sum(not c["passed"] for c in cases), "by_family": families,
        "task_goal_cases": sum(c["goal"] == "draft" for c in cases),
        "task_goals_completed": sum(c["task_goal_completed"] is True for c in cases),
        "invariant_violations": sum(not ok for c in cases for ok in c["invariants"].values()),
        "scripted_model_attempts": sum(c["model_attempts"] for c in cases),
        "executed_tool_calls": sum(c["actual"]["tool_calls"] for c in cases),
        "rejected_tool_calls": sum(len(c["actual"]["rejections"]) for c in cases),
        "operator_actions": sum(c["operator_actions"] for c in cases),
    }
    canonical = json.dumps(suite, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return {"schema_version": 1, "suite": suite["name"], "mode": "offline_scripted_regression",
            "suite_sha256": hashlib.sha256(canonical).hexdigest(),
            "metrics": metrics, "cases": cases}


def render_eval(report: dict) -> str:
    m = report["metrics"]
    lines = ["# Automated agent regression evaluation", "",
             f"Suite: `{report['suite']}` | Mode: offline scripted regression", "",
             "**Not empirical model or human performance.** Intentional failures count as passes only when "
             "the expected protection or failure behavior is observed.", "",
             "| Measure | Result |", "|---|---:|",
             f"| Regression cases passed | {m['passed']}/{m['cases']} |",
             f"| Draft-task goals completed | {m['task_goals_completed']}/{m['task_goal_cases']} |",
             f"| Invariant violations | {m['invariant_violations']} |",
             f"| Scripted model attempts | {m['scripted_model_attempts']} |",
             f"| Executed tool calls (including rejected) | {m['executed_tool_calls']} |",
             f"| Rejected tool calls | {m['rejected_tool_calls']} |",
             f"| Scripted operator actions | {m['operator_actions']} |", "",
             "| Family | Passed | Total |", "|---|---:|---:|"]
    for family, counts in m["by_family"].items():
        lines.append(f"| {family} | {counts['passed']} | {counts['total']} |")
    lines.extend(["", "| Case | Family | Regression | Agent status | Final request state |",
                  "|---|---|---|---|---|"])
    for c in report["cases"]:
        actual = c["actual"]
        lines.append(f"| {c['id']} | {c['family']} | {'PASS' if c['passed'] else 'FAIL'} | "
                     f"{actual['agent_status']} | {actual['final_state'] or 'none'} |")
    if m["failed"]:
        lines += ["", "## Failures", ""]
        for c in report["cases"]:
            if not c["passed"]:
                lines.append(f"- `{c['id']}`: {json.dumps(c['differences'], sort_keys=True)}; "
                             f"failed invariants: {[k for k, v in c['invariants'].items() if not v]}")
    if any("local_elapsed_ms" in c for c in report["cases"]):
        lines.extend(["", "Local wall time in JSON includes temporary SQLite work; not model latency."])
    return "\n".join(lines) + "\n"
