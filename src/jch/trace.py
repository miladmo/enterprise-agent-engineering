"""Render synthetic episode decisions as a human-readable audit report."""

from __future__ import annotations


def render_report(records: list[dict]) -> str:
    lines = ["# Context and escalation decision trace", "",
             "Scripted simulation only; correctness is evaluated against synthetic ground truth.",
             "No external model calls. Costs are simulation units, not currency.", "",
             "| Context / policy | Success | Questions | Repeated | Context losses |",
             "|---|---:|---:|---:|---:|"]
    for r in records:
        lines.append(f"| {r['condition']} | {r['success']} | {r['questions']} | "
                     f"{r['duplicate_questions']} | {r['context_losses']} |")
    for r in records:
        lines.extend(["", f"## {r['condition']} — {r['scenario']}", "",
                      "| Step | Role / handoff | Fact | Context | Source | Confidence | Expected loss | Action |",
                      "|---:|---|---|---|---|---:|---:|---|"])
        for event in r["trace"]["events"]:
            step = event["step"] + 1
            if event["type"] == "handoff":
                lines.append(f"| {step} | {event['sender']} → {event['receiver']} | — | "
                             f"{event['dropped']} dropped | — | — | — | — |")
                continue
            belief = event["belief"]
            if event["ask"]:
                action = "ASK again" if event["duplicate"] else "ASK"
            else:
                action = "USE"
            lines.append(f"| {step} | {event['role']} | {event['fact']} | {event['context']} | "
                         f"{belief['source']} | {belief['confidence']:.2f} | "
                         f"{event['expected_error_cost']:.2f} | {action} |")
    return "\n".join(lines) + "\n"
