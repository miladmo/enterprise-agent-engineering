# Milestone 3 — Controlled enterprise tool calling

## Scenario

An IT onboarding assistant prepares an access request for an assigned analyst.
Rather than generating an answer and claiming that it acted, it reads a mock
case, consults a mock access policy and creates a **pending-review draft**.
No tool grants permissions. All data and effects are synthetic and in memory.

## Architecture and responsibility

```mermaid
sequenceDiagram
    participant M as Model (proposes)
    participant R as Orchestrator (bounds)
    participant T as Tool service (authorizes)
    R->>M: Task, messages, published schemas
    M-->>R: Native tool_calls
    R->>R: Check budget and unique call IDs
    R->>T: Allowlisted tool + untrusted JSON arguments
    T->>T: Validate schema, case scope, policy
    T-->>R: Structured result / rejection
    R->>M: role: tool, matching call ID
    M-->>R: Final text (untrusted)
    R->>T: Inspect actual draft state
```

The OpenAI-compatible adapter handles native tool-call message envelopes. The
workflow runner performs the loop, verifies whole-batch limits and tracks
events. The service enforces authorization independently of the prompt. A
schema tells the model what it should propose; it is **not** a security boundary.

| Tool | Effect |
|---|---|
| get_onboarding_case | Read only; case identity is host-bound. |
| get_access_policy | Read only; allowed profile is analyst_readonly. |
| create_access_request | Create a case-scoped pending-review draft; repeat returns the same draft. |

Invalid profiles, unknown tools, extra or duplicate argument keys and malformed
arguments are rejected. There is no grant-access tool. The model cannot change
case identity, and successful writes are checked against service state rather
than the model's final text.

## Run the offline demo

```bash
python -m pip install -e .
python examples/mock_tool_demo.py
python -m unittest discover -s tests
```

The mock HTTP endpoint proposes two reads, then intentionally requests admin
access (rejected), then creates a permitted draft and repeats the write.
The original draft is returned, not duplicated. The final state is pending
review. See [the recorded output](MOCK_TOOL_DEMO.txt).

Mock outputs are intentionally scripted; this demonstrates native tool message
exchange and host control, not real-model behavior.

## Optional live-model entry point

Only after a deliberate authorization of paid requests, configure the provider
key as an environment variable and supply an approved tool-capable
chat-completions endpoint and model:

```bash
eae tool-episode --base-url https://api.example.org/v1 --model some-model --max-calls 6
```

This still uses an in-memory synthetic tool service. The endpoint must support
native tool schemas and tool result messages. The default loop has six model
turns, eight tool proposals, and a model-attempt limit of six. In a failed or
exhausted run, any draft already created is reported; it is not rolled back.
These limits are not a monetary cap. See [LLM integration](LLM_INTEGRATION.md).
No live-model runs were performed.

## Testable design properties

- Host checks not model confidence determine tool execution eligibility.
- Model-generated text is not proof of a successful action.
- Exceeding the tool budget rejects the whole proposed batch before execution.
- Repeated call IDs abort before new effects in that batch.
- Repeated authorized draft requests return the same ID within the instance.
- Backend failures after a draft has been created preserve and report its state.

## Limitations and next design review

The mock has one case, a single process, no durable state, no real identity,
and no external service connector. Idempotency is instance-local and not
concurrency-safe. It does not implement a human approval action, production
auth, audit-log storage, transactions or prompt-injection defense in depth.
Model prose remains untrusted.

The subsequent [human-review milestone](HUMAN_REVIEW.md) introduces an optional
SQLite-backed state store and a separate local operator workflow. This
tool-calling demonstration retains its original in-memory behavior.
