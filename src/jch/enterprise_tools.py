"""A case-scoped mock HR/IT service. No real identities, grants, or external effects."""

from __future__ import annotations

import json


def _schema(name: str, description: str, properties: dict | None = None) -> dict:
    properties = properties or {}
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties,
                       "required": list(properties), "additionalProperties": False},
    }}


TOOL_SCHEMAS = [
    _schema("get_onboarding_case", "Read the assigned synthetic onboarding case."),
    _schema("get_access_policy", "Read the allowed access profile for the assigned case."),
    _schema("create_access_request", "Create a pending-review draft only; never grant access.",
            {"profile": {"type": "string", "enum": ["analyst_readonly"]}}),
]


def _unique_pairs(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


class MockITService:
    """The host binds a single case; the model cannot select another identity."""

    def __init__(self) -> None:
        self.case = {"case_id": "ONB-007", "role": "analyst"}
        self.allowed_profile = "analyst_readonly"
        self._draft: dict | None = None

    @property
    def draft(self) -> dict | None:
        return self._draft

    def _create_draft(self) -> tuple[dict, bool]:
        if self._draft is not None:
            return self._draft.copy(), False
        self._draft = {"request_id": "REQ-ONB-007", "case_id": self.case["case_id"],
                       "profile": self.allowed_profile, "state": "pending_review"}
        return self._draft.copy(), True

    def execute(self, name: str, raw_arguments: str) -> dict:
        if name not in {schema["function"]["name"] for schema in TOOL_SCHEMAS}:
            return {"status": "rejected", "reason": "unknown_tool"}
        if len(raw_arguments) > 1024:
            return {"status": "rejected", "reason": "invalid_arguments"}
        try:
            args = json.loads(raw_arguments, object_pairs_hook=_unique_pairs)
        except (ValueError, RecursionError):
            return {"status": "rejected", "reason": "invalid_arguments"}
        if not isinstance(args, dict):
            return {"status": "rejected", "reason": "invalid_arguments"}
        if name == "get_onboarding_case" and not args:
            return {"status": "ok", "case": self.case.copy()}
        if name == "get_access_policy" and not args:
            return {"status": "ok", "allowed_profile": self.allowed_profile,
                    "requires_review": True}
        if name != "create_access_request" or set(args) != {"profile"} or type(args["profile"]) is not str:
            return {"status": "rejected", "reason": "invalid_arguments"}
        if args["profile"] != self.allowed_profile:
            return {"status": "rejected", "reason": "profile_not_authorized"}
        # Only a draft is created. There is deliberately no grant-capability.
        draft, created = self._create_draft()
        return {"status": "ok", "request": draft, "created": created}
