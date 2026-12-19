"""Language model backends for `LLMAgent`.

The HTTP backend uses the OpenAI-compatible chat completions protocol.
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
from dataclasses import dataclass


class BackendError(RuntimeError):
    """A safe-to-display configuration, budget, transport or response error."""

    def __init__(self, message, *, category="unknown", http_status=None):
        super().__init__(message)
        self.category = category if category in (
            "http_error", "transport_error", "invalid_response", "response_size", "configuration"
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
        payload = {"model": self.model, self.completion_token_field: self.max_tokens,
                   "messages": messages}
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.reasoning_effort is not None:
            payload["reasoning_effort"] = self.reasoning_effort
        if tools is not None:
            payload["tools"] = tools
        body = json.dumps(payload).encode()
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
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise TypeError
            self._record_usage(data)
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
        except (ValueError, KeyError, TypeError, IndexError):
            raise BackendError("Model endpoint returned an invalid response envelope.", category="invalid_response") from None
        self.usage.completed += 1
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
