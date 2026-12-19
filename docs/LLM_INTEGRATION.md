# LLM integration: bounded execution

## Engineering problem

An evaluation harness must distinguish an agent's substantive mistakes from
integration failures. A provider timeout or an unexpected response envelope is
not evidence that the underlying model made a bad business decision.

## Integration architecture

```mermaid
flowchart LR
    R[Episode runner] --> A[LLM agent]
    A --> B[Shared HTTP backend]
    B --> G{Attempt budget}
    G -->|available| P[Model endpoint]
    G -->|exhausted| E[Abort episode]
    P -->|valid envelope| A
    P -->|transport or envelope error| E
    A --> D[Belief or flagged parse fallback]
    D --> R
    B --> U[Usage counters]
```

The orchestration, context handling and escalation logic stay deterministic.
Only newly required beliefs go through the model; all roles share one backend
instance and one request-attempt budget. A valid envelope with unparseable
model text remains an agent-level parse error with a flagged guess. A transport
or envelope failure instead aborts the episode with a nonzero exit code.
An aborted episode produces no task-success assessment.

## Reproduce the offline demonstration

Install the package, then run:

```bash
python -m pip install -e .
python examples/mock_llm_demo.py
python -m unittest discover -s tests
```

The demo starts an ephemeral IPv4 loopback server and exercises the same HTTP
adapter used with live providers. It returns a fixed belief and fabricated token
counts; thus neither task success nor the usage numbers measure a real model.
The tests additionally cover HTTP errors, redirect rejection, invalid response
envelopes, missing usage, missing credentials and request-budget exhaustion.

## Run on a real model only after authorization

Set the API key via an environment variable (never commit it). Substitute your
approved HTTPS endpoint and compatible model identifier:

```bash
jch llm-episode --base-url https://api.example.org/v1 --model some-model --seed 7 --max-calls 20 --max-tokens 64 --timeout 60
```

The endpoint must support the existing chat-completions request shape. Not all
model providers interpret temperature or max_tokens identically. HTTP is
permitted for numeric loopback addresses only, e.g. a local inference server.
A key is required, even for an unauthenticated local server (use a dummy value).
Configure real API secrets outside the repository. Only use trusted endpoints.

## Attempt budget and telemetry

| Field | Meaning |
|---|---|
| attempts | Requests attempted, including transport errors. |
| completed | Responses with a valid text envelope. |
| responses_with_usage | Responses reporting nonnegative integer prompt/completion usage. |
| reported_prompt_tokens / reported_completion_tokens | Sum of provider-reported counts; possibly incomplete. |
| usage_complete | Whether every attempted request supplied valid usage. |

The default 20-attempt limit is enforced before sending each request, with no
automatic retries. The requested output-token ceiling is not a financial cap:
input tokens, provider billing, hidden/reasoning tokens and failed requests
can still incur charges. Use provider-side spending controls for real runs.
The socket timeout is not a guaranteed wall-clock deadline. No prompts, keys
or raw provider error bodies are printed in the usage summary.

The CLI reports confidence as model-reported, not calibrated. No real-model
calibration, effectiveness, cost or latency results exist from this milestone.

## Design review exercise

1. Why should a timeout abort the episode, while malformed model text may be
   counted as an agent parse failure?
2. Why is the budget shared across roles rather than scoped to each agent?
3. What needs to change when requests run concurrently or the harness is
   deployed as a multi-tenant service?

## Next steps

Before a live comparative study: choose approved model snapshots, validate a
pilot schema and evidence handling, preregister missingness/failure handling,
set provider-side spending limits, and record latency and usage in an
experiment manifest. Before production: introduce real tool integrations,
authentication/authorization, redacted structured logs, retry/idempotency
policy and concurrency-safe budgets. This is a sequential research adapter,
not a production service.
