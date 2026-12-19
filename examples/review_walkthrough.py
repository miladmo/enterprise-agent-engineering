"""Offline demonstration, with explicitly scripted operator actions."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from mock_tool_demo import demo
from jch.reviews import PersistentITService, ReviewError, ReviewStore


def walkthrough() -> dict:
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "review.sqlite"
        result = demo(PersistentITService(ReviewStore(path)))
        # Reopen from disk: review occurs after the agent has finished.
        store = ReviewStore(path)
        v1 = store.get()
        v2 = store.revise(version=v1["version"], digest=v1["digest"],
                          justification="Read-only onboarding; access limited to analyst workspace.",
                          reviewer="scripted-demo-operator")
        try:
            store.decide(version=v1["version"], digest=v1["digest"], decision="approve",
                         reviewer="scripted-demo-operator")
        except ReviewError:
            stale_blocked = True
        else:
            stale_blocked = False
        approved = store.decide(version=v2["version"], digest=v2["digest"], decision="approve",
                                reviewer="scripted-demo-operator")
        try:
            store.decide(version=v2["version"], digest=v2["digest"], decision="approve",
                         reviewer="scripted-demo-operator")
        except ReviewError:
            duplicate_blocked = True
        else:
            duplicate_blocked = False
        return {"agent_status": result["status"], "initial_state": v1["state"],
                "initial_version": v1["version"], "revised_version": v2["version"],
                "stale_approval_blocked": stale_blocked, "duplicate_approval_blocked": duplicate_blocked,
                "final_state": approved["state"],
                "actual_access_granted": False,
                "audit_events": [e["event"] for e in ReviewStore(path).audit()]}


if __name__ == "__main__":
    print("LOCAL MOCK — synthetic model and scripted operator; no real person reviewed or access granted.")
    output = walkthrough()
    print(json.dumps(output, indent=2))
    raise SystemExit(0 if output["agent_status"] == "finished" and output["stale_approval_blocked"]
                     and output["duplicate_approval_blocked"] and output["final_state"] == "approved" else 1)
