"""Language model backends for `LLMAgent`.

HTTP adapters support Chat Completions and stateless Responses requests.
A shared instance enforces an attempt budget across all roles in an episode.
The replay backend is deterministic and is used in offline tests.
"""

from __future__ import annotations

import http.client
import json
import math
import os
import urllib.error
import urllib.parse
import urllib.request
from copy import deepcopy
from dataclasses import dataclass


# Count simultaneously open JSON objects/arrays, including the root container.
# This policy must not depend on a Python version's parser or recursion limit.
MAX_JSON_DEPTH = 64


def _load_response_json(raw: bytes):
    """Reject excessive nesting before the recursive decoder sees the body."""
    # Match json.loads(bytes)' UTF-8/16/32 detection so alternate encodings
    # cannot bypass the structural check. Preserve its surrogate handling too.
    text = raw.decode(json.detect_encoding(raw), "surrogatepass")
    containers = []
    in_string = False
    escaped = False
    for character in text:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
        elif character == '"':
            in_string = True
        elif character in "[{":
            containers.append(character)
            if len(containers) > MAX_JSON_DEPTH:
                raise ValueError("Response JSON nesting limit exceeded.")
        elif character in "]}":
            expected = "[" if character == "]" else "{"
            if not containers or containers.pop() != expected:
                raise ValueError("Invalid response JSON structure.")
    if containers or in_string:
        raise ValueError("Incomplete response JSON structure.")
    # The scanner only enforces structural resource limits; the standard
    # decoder still validates JSON grammar and string escape sequences.
    return json.loads(text)


class BackendError(RuntimeError):
    """A safe-to-display configuration, budget, transport or response error."""

    def __init__(self, message, *, category="unknown", http_status=None):
        super().__init__(message)
        self.category = category if category in (
            "http_error", "transport_error", "invalid_response", "response_size", "configuration", "service_tier"
        ) else "unknown"
        self.http_status = (http_status if type(http_status) is int and
                            100 <= http_status <= 599 and self.category == "http_error" else None)

    def diagnostic(self):
        # Never include arbitrary exception text, URLs, request/response bodies or headers.
        return {"category": self.category, "http_status": self.http_status}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Do not forward credentials or prompts to an unexpected destination.
        return None


@dataclass
class Usage:
    attempts: int = 0
    completed: int = 0
    measured: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def summary(self) -> dict:
        return {
            "attempts": self.attempts,
            "completed": self.completed,
            "responses_with_usage": self.measured,
            "reported_prompt_tokens": self.prompt_tokens,
            "reported_completion_tokens": self.completion_tokens,
            "usage_complete": self.attempts == self.measured,
        }


class OpenAICompatibleBackend:
    """Sequential HTTP backend; no automatic retries or provider redirects."""

    def __init__(self, base_url: str, model: str, api_key_env: str = "JCH_API_KEY",
                 temperature: float | None = 0.0, max_tokens: int = 64, timeout: float = 60.0,
                 max_calls: int = 20, completion_token_field: str = "max_tokens",
                 reasoning_effort: str | None = None) -> None:
        try:
            url = urllib.parse.urlsplit(base_url)
            # Accessing port validates malformed ports.
            _ = url.port
            host = url.hostname
        except ValueError:
            raise BackendError("Invalid endpoint URL.") from None
        if (not host or url.username is not None or url.password is not None
                or url.query or url.fragment):
            raise BackendError("Endpoint must not contain credentials, query or fragment.")
        if url.scheme != "https" and not (url.scheme == "http" and host in ("127.0.0.1", "::1")):
            raise BackendError("Use HTTPS; HTTP is allowed only on numeric loopback addresses.")
        if (type(max_calls) is not int or max_calls < 1 or type(max_tokens) is not int
                or max_tokens < 1 or not math.isfinite(timeout) or timeout <= 0):
            raise BackendError("Call limit, output token limit and timeout must be positive.")
        if not model.strip():
            raise BackendError("A model name is required.")
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model = model
        self.api_key_env = api_key_env
        self.temperature = temperature
        if completion_token_field not in ("max_tokens", "max_completion_tokens"):
            raise BackendError("Unsupported completion token field.")
        self.completion_token_field = completion_token_field
        self.reasoning_effort = reasoning_effort
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.max_calls = max_calls
        self.usage = Usage()
        handlers = [_NoRedirect()]
        if host in ("127.0.0.1", "::1"):
            handlers.append(urllib.request.ProxyHandler({}))
        self._opener = urllib.request.build_opener(*handlers)

    def _record_usage(self, data: dict) -> None:
        usage = data.get("usage")
        if not isinstance(usage, dict):
            return
        prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
        if all(type(n) is int and n >= 0 for n in (prompt, completion)):
            self.usage.measured += 1
            self.usage.prompt_tokens += prompt
            self.usage.completion_tokens += completion

    def complete(self, prompt: str) -> str:
        return self.chat([{"role": "user", "content": prompt}])["content"]

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> dict:
        """Return a validated assistant message; tool dispatch belongs to the caller."""
        if self.usage.attempts >= self.max_calls:
            raise BackendError("Model call budget exhausted; episode stopped.")
        key = os.environ.get(self.api_key_env)
        if not key:
            raise BackendError("Set the configured API key environment variable before running.")
        body = self.request_body(messages, tools)
        data = self._request(body, key)
        try:
            self._record_usage(data)
            normalized = self._normalize(data, tools)
        except (ValueError, KeyError, TypeError, IndexError, RecursionError):
            raise BackendError("Model endpoint returned an invalid response envelope.", category="invalid_response") from None
        self.usage.completed += 1
        return normalized

    def _payload(self, messages, tools):
        payload = {"model": self.model, self.completion_token_field: self.max_tokens,
                   "messages": messages}
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.reasoning_effort is not None:
            payload["reasoning_effort"] = self.reasoning_effort
        if tools is not None:
            payload["tools"] = tools
        return payload

    def request_body(self, messages, tools):
        """Serialize the exact HTTP body, also used by the local input-size gate."""
        try:
            return json.dumps(self._payload(messages, tools), allow_nan=False).encode("utf-8")
        except (ValueError, TypeError, RecursionError, OverflowError):
            raise BackendError("Invalid model request configuration.", category="configuration") from None

    def _request(self, body, key):
        request = urllib.request.Request(self.url, data=body, method="POST", headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        # Count attempts, not only successful responses: a timeout can still be billed.
        self.usage.attempts += 1
        limit = 1024 * 1024
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = response.read(limit + 1)
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
            raise BackendError(f"Model endpoint returned HTTP {status}; no automatic retry.",
                               category="http_error", http_status=status) from None
        except (OSError, ValueError, http.client.HTTPException):
            raise BackendError("Model transport failed; no automatic retry.", category="transport_error") from None

        if len(raw) > limit:
            raise BackendError("Model response exceeded size limit.", category="response_size")
        try:
            data = _load_response_json(raw)
            if not isinstance(data, dict):
                raise TypeError
        except (ValueError, KeyError, TypeError, IndexError, RecursionError):
            raise BackendError("Model endpoint returned an invalid response envelope.", category="invalid_response") from None
        return data

    def _normalize(self, data, tools):
        message = data["choices"][0]["message"]
        if not isinstance(message, dict):
            raise TypeError
        content = message.get("content")
        calls = message.get("tool_calls")
        if calls is None:
            calls = []
        if not isinstance(calls, list) or (calls and tools is None):
            raise TypeError
        if content is not None and not isinstance(content, str):
            raise TypeError
        if not calls and not isinstance(content, str):
            raise TypeError
        normalized = {"role": "assistant", "content": content}
        if calls:
            normalized["tool_calls"] = []
            for call in calls:
                function = call["function"]
                call_id, name, arguments = call["id"], function["name"], function["arguments"]
                if (call["type"] != "function" or not isinstance(call_id, str) or not call_id
                        or not isinstance(name, str) or not name or not isinstance(arguments, str)):
                    raise TypeError
                normalized["tool_calls"].append({"id": call_id, "type": "function",
                                                  "function": {"name": name, "arguments": arguments}})
        return normalized


class OpenAIResponsesBackend(OpenAICompatibleBackend):
    """Responses wire protocol behind the existing host-controlled chat interface.

    History belongs to the caller, never to the shared backend. Native output is
    carried privately on each assistant message so reasoning and message phases
    survive tool turns without server-side response storage or duplicate calls.
    """

    # Default 30-minute cache writes can cost 1.25x ordinary input. Charge
    # this upper rate for all input, even when cache breakdowns are absent.
    input_cost_multiplier = "1.25"

    def __init__(self, base_url: str, model: str, api_key_env: str = "JCH_API_KEY",
                 temperature: float | None = None, max_tokens: int = 64, timeout: float = 60.0,
                 max_calls: int = 20, reasoning_effort: str | None = None) -> None:
        super().__init__(base_url, model, api_key_env, temperature, max_tokens, timeout,
                         max_calls, reasoning_effort=reasoning_effort)
        if max_tokens < 16:
            raise BackendError("Responses output token limit must be at least 16.", category="configuration")
        if model == "gpt-6.2-sol" and temperature is not None:
            raise BackendError("The pilot model does not support temperature.", category="configuration")
        self.url = base_url.rstrip("/") + "/responses"
        self.last_service_tier = None
        self._service_tier_stopped = False

    def chat(self, messages, tools=None):
        if self._service_tier_stopped:
            raise BackendError("Unexpected service tier; backend stopped.", category="service_tier")
        # None means no decoded response for this call, not a missing field in
        # a received response. Never reuse the previous call's pricing metadata.
        self.last_service_tier = None
        return super().chat(messages, tools)

    def _payload(self, messages, tools):
        inputs = []
        try:
            for message in messages:
                role = message["role"]
                if role == "assistant" and "_responses_output" in message:
                    inputs.extend(deepcopy(message["_responses_output"]))
                elif role == "tool":
                    inputs.append({"type": "function_call_output", "call_id": message["tool_call_id"],
                                   "output": message["content"]})
                else:
                    if message.get("content") is not None:
                        item = {"role": role, "content": message["content"]}
                        if "phase" in message:
                            item["phase"] = message["phase"]
                        inputs.append(item)
                    for call in message.get("tool_calls", []):
                        inputs.append({"type": "function_call", "call_id": call["id"],
                                       "name": call["function"]["name"],
                                       "arguments": call["function"]["arguments"]})
            payload = {"model": self.model, "max_output_tokens": self.max_tokens, "input": inputs,
                       "store": False, "include": ["reasoning.encrypted_content"],
                       "service_tier": "default"}
            if self.temperature is not None:
                payload["temperature"] = self.temperature
            if self.reasoning_effort is not None:
                payload["reasoning"] = {"effort": self.reasoning_effort}
            if tools is not None:
                payload["tools"] = []
                for tool in tools:
                    if tool["type"] != "function":
                        raise ValueError
                    function = deepcopy(tool["function"])
                    if not isinstance(function, dict):
                        raise TypeError
                    # Preserve Chat Completions' non-strict default; host validation
                    # remains authoritative for schemas that omit this setting.
                    function.setdefault("strict", False)
                    payload["tools"].append({**function, "type": "function"})
            return payload
        except (ValueError, KeyError, TypeError, RecursionError):
            raise BackendError("Invalid Responses request configuration.", category="configuration") from None

    def _record_usage(self, data):
        tier = data.get("service_tier")
        self.last_service_tier = (tier if isinstance(tier, str) and tier in {
            "default", "fast", "priority", "ultrafast", "auto", "flex", "scale"
        } else "unknown")
        if self.last_service_tier != "default":
            self._service_tier_stopped = True
        usage = data.get("usage")
        if isinstance(usage, dict):
            # output_tokens already includes reasoning; cached input is included
            # in input_tokens. Keep the existing conservative pricing policy.
            super()._record_usage({"usage": {"prompt_tokens": usage.get("input_tokens"),
                                            "completion_tokens": usage.get("output_tokens")}})

    def _normalize(self, data, tools):
        if self._service_tier_stopped:
            raise BackendError("Unexpected service tier; backend stopped.", category="service_tier")
        if data.get("status") != "completed" or data.get("error") is not None:
            raise ValueError
        output = data["output"]
        if not isinstance(output, list) or not output:
            raise TypeError
        text, calls = [], []
        final_text = False
        for item in output:
            if not isinstance(item, dict):
                raise TypeError
            kind = item.get("type")
            if kind == "function_call":
                call_id, name, arguments = item["call_id"], item["name"], item["arguments"]
                if (tools is None or item.get("status", "completed") != "completed"
                        or not isinstance(call_id, str) or not call_id
                        or not isinstance(name, str) or not name or not isinstance(arguments, str)):
                    raise TypeError
                calls.append({"id": call_id, "type": "function",
                              "function": {"name": name, "arguments": arguments}})
            elif kind == "message":
                content = item["content"]
                phase = item.get("phase")
                if (item.get("role") != "assistant" or item.get("status", "completed") != "completed"
                        or not isinstance(content, list) or phase not in (None, "commentary", "final_answer")):
                    raise TypeError
                for part in content:
                    if (not isinstance(part, dict) or part.get("type") != "output_text"
                            or not isinstance(part.get("text"), str)):
                        # Refusals and partial batches cannot authorize any tools.
                        raise TypeError
                    if phase != "commentary":
                        text.append(part["text"])
                        if part["text"].strip():
                            final_text = True
            elif kind == "reasoning":
                # Opaque provider context is replayed verbatim, never interpreted.
                if not isinstance(item.get("summary"), list):
                    raise TypeError
            else:
                # This adapter only exposes host-authorized function tools.
                raise ValueError
        if not calls and not final_text:
            raise ValueError
        normalized = {"role": "assistant", "content": "".join(text) if text else None,
                      "_responses_output": deepcopy(output)}
        if calls:
            normalized["tool_calls"] = calls
        return normalized


class ReplayBackend:
    def __init__(self, answers):
        self.answers = list(answers)
        if not self.answers:
            raise ValueError("Replay requires at least one answer.")
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.answers[(len(self.prompts) - 1) % len(self.answers)]
