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

## Responses API adapter

The industrial support pilot uses `OpenAIResponsesBackend`; the existing
`OpenAICompatibleBackend`, `llm-episode` and `tool-episode` continue to use Chat
Completions. Both adapters expose `complete(prompt)`, `chat(messages, tools)`
and the same usage summary. Runtime dependencies remain limited to the Python
standard library.

The Responses adapter sends `POST /v1/responses`, translating the internal
message history to `input`, nested Chat function schemas to flat Responses
function definitions, and tool results to `function_call_output` items.
Tool-call correlation uses `call_id`, not the output item's `id`. The output
ceiling is sent as `max_output_tokens`, and reasoning effort as
`reasoning.effort`. Responses requests explicitly select `service_tier: "default"`.
The adapter rejects output limits below the API minimum of 16 and rejects
temperature for the fixed GPT-6.2 Sol pilot model before sending a request.

Each request includes the locally owned conversation history, `store: false`
and `include: ["reasoning.encrypted_content"]`. Complete native output items
are preserved in private `_responses_output` message metadata and replayed in
order; opaque encrypted reasoning and message phases are not reconstructed
from text. System instructions remain in the history. This does not establish
an organization-level Zero Data Retention guarantee.

Public answer text contains only final messages (including messages with no
phase or a null phase). Commentary remains in native history for follow-up
requests but is not concatenated into the final answer. The input gate measures
the serialized HTTP request body plus its framing allowance. Native reasoning
context is included once; the normalized convenience fields are not counted
again when native output is replayed.

Only validated, completed output reaches tool dispatch. Failed, incomplete,
refused or malformed responses abort the call; no partial tool batch executes.
The host snapshots the active tool names for the episode and rejects an entire
batch containing any name outside that allowlist before executing any of it.
Names are checked again at dispatch. Empty and read-only tool selections cannot
authorize omitted writes. This does not replace the service's argument and
business-policy checks or roll back valid operations from earlier turns.
HTTP failures retain only a bounded diagnostic category and numeric status.
There are no automatic retries or fallback calls to Chat Completions.

Both HTTP adapters reject response bodies larger than 1 MiB or deeper than
64 simultaneously open JSON objects/arrays, counting the root container.
An iterative check runs before `json.loads`; the limit does not depend on the
Python version's parser or recursion limit. Quoted and escaped brackets do not
count, and UTF-8/16/32 decoding matches the standard decoder. An over-depth body
fails as `invalid_response` before usage, service-tier or tool processing. The
budget wrapper retains the failure reservation and prevents another request.

The implementation follows OpenAI's [Responses migration guide](https://developers.openai.com/api/docs/guides/migrate-to-responses)
and [function-calling guide](https://developers.openai.com/api/docs/guides/function-calling).
Its automated checks use local or mocked transport; they do not establish live
model availability, model quality or actual billing. See the
[pilot documentation](LIVE_PILOT.md) for the unchanged authorization gate and
[review fixes](RESPONSES_REVIEW_FIXES.md) for the documented request-contract
checks, regression coverage and remaining risks.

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
| completed | Responses with a valid assistant text or tool-call envelope. |
| responses_with_usage | Responses reporting nonnegative integer prompt/completion usage. |
| reported_prompt_tokens / reported_completion_tokens | Sum of provider-reported counts; possibly incomplete. |
| usage_complete | Whether every attempted request supplied valid usage. |

The default 20-attempt limit is enforced before sending each request, with no
automatic retries. The requested output-token ceiling is not a financial cap:
input tokens, provider billing, hidden/reasoning tokens and failed requests
can still incur charges. Use provider-side spending controls for real runs.
The socket timeout is not a guaranteed wall-clock deadline. No prompts, keys
or raw provider error bodies are printed in the usage summary.

For Responses, `input_tokens` maps to the existing `reported_prompt_tokens`
field and `output_tokens` to `reported_completion_tokens`. Output usage already
includes reasoning tokens and is counted once. Existing reports retain their
field names. For the Responses adapter, the pilot conservatively accounts for
all measured input tokens at 1.25 times the input base rate. This bounds the
cache-write surcharge for the default 30-minute policy even when the provider
omits the cache breakdown, and deliberately ignores cached-read discounts.
Output tokens retain the existing output rate. The original 25% reservation
margin covers this input surcharge within the token ceilings.
The model and base input/output rates are unchanged. See OpenAI's
[prompt-caching guidance](https://developers.openai.com/api/docs/guides/prompt-caching).
Accounted cost is a conservative local estimate, not the provider invoice.
The pilot also verifies the returned processing tier. Only `default` permits
continuation. Unexpected `fast`/`priority` is charged at twice Standard;
`ultrafast` uses a conservative sixfold multiplier. Every nondefault tier stops
before tool dispatch and prevents further requests. Unknown or absent tiers
mark cost as uncertain and retain a contingency of at least the unspent budget
and six times the larger of the reservation or known measured cost, whichever is greater.
That contingency cannot bound an unknown tariff. Missing usage or a failed
response stops the pilot; any already reported cost above the failure
reservation is retained rather than discarded.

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
