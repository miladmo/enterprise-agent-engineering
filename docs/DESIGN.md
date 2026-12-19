# Design

```
             +--------------------+
             |  Scenario (world)  |  facts: documented, stale, tacit, derived
             +---------+----------+  steps: needs -> produces, impact
                       |
     +-----------------v-----------------+
     |              Runner               |  one episode, step by step
     |  for each needed fact:            |
     |    1. read context                |---- Context: ledger | lossy messages
     |    2. otherwise form a belief     |---- Agent: scripted | LLM (backend)
     |    3. escalation policy decides   |---- Policy: never | always | threshold | voi
     |    4. ask simulated human?        |---- Human: always correct, costs 1 per question
     |    5. write to context            |
     +-----------------+-----------------+
                       |
             +---------v----------+
             |  Metrics, bootstrap |  success, utility, escalation precision and recall,
             |  paired contrasts   |  context losses, duplicates, Brier, ECE
             +--------------------+
```

## Principles

* **Agent and policy are separate.** Agents report a value and a confidence;
  policies decide whether to ask. Policies can thus be compared with identical
  agents, and agents with identical policies.
* **Paired by construction.** Scenario generation, guesses and handoff losses
  are drawn from hashes of the episode seed, so every condition faces the same
  random events and differences are attributable to the condition.
* **Exact reproducibility.** No dependencies beyond the Python standard
  library; `jch check` reruns an experiment and compares the stored summary.
* **Costs are explicit.** Interruptions, step errors and success are priced in
  the configuration, and utility is reported next to task metrics, so that a
  policy cannot look good by interrupting the human more.

## Extending

* **New agent:** implement `believe(fact, step, scenario, visible, seed)` that
  returns a `Belief(value, confidence, source)`, and pass a factory to
  `run_episode(..., agent_factory=...)`.
* **New policy:** add a rule to `Policy.should_ask`.
* **New context mechanism:** implement `read`, `write`, `handoff`,
  `known_anywhere` and `visible` (see `context.py`).

## Language model agents

`LLMAgent` renders the step, the visible context and the documents into a
prompt and expects `{"value": ..., "confidence": ...}`. Unparseable answers are
counted (`parse_errors`) and replaced by a recorded guess. The
`OpenAICompatibleBackend` uses the OpenAI-compatible Chat Completions
endpoint and reads the API key from an environment variable (default
`JCH_API_KEY`), never from files:

```bash
export JCH_API_KEY=...        # PowerShell: $env:JCH_API_KEY = "..."
jch llm-episode --base-url https://api.example.org/v1 --model some-model --seed 7 --max-calls 20
```

Use a separate, deliberately authorized workflow for paid runs; the ordinary
test suite uses a local mock only. The backend shares an attempt limit across
all agent roles, rejects redirects, reports provider token usage and stops on
transport/envelope errors rather than silently replacing them with guesses.
See [LLM integration](LLM_INTEGRATION.md) for the contract and limits.

The industrial support pilot uses `OpenAIResponsesBackend` through the same
`chat(messages, tools)` contract. The adapter translates messages, function
schemas and tool results to the Responses API, then normalizes validated
output for the existing tool loop. Complete native output items are carried
in private conversation metadata for stateless replay, preserving opaque
encrypted reasoning, message phases and function-call identifiers.
Requests use `store: false`; no server-side conversation chain is introduced.

The host snapshots the active tool allowlist and rejects unauthorized batches
before execution, in addition to duplicate-call and turn limits, case scope
and draft authorization. `BudgetedBackend` measures the serialized request
body and reconciles usage with the actual returned service tier. Responses
requests explicitly select Standard processing; tier deviations stop the run.
Commentary remains in native replay but is excluded from final answer text. Service plans
remain in-memory `pending_review` drafts; the separate persisted IT review
workflow is unchanged. See [industrial support pilot](LIVE_PILOT.md).

## Known simplifications

The human always answers correctly and immediately; interruption cost is
constant; agents ask about single facts; steps run sequentially; one agent per
role. Each of these is a deliberate starting point and a candidate for later
protocols.

## Decision traces

`run_episode(..., trace=True)` returns a versioned `trace` object with ordered
handoff and decision events. The default output remains unchanged, so existing experiment records remain compatible. A decision stores the pre-escalation belief,
its provenance and author, whether it was visible or lost, policy inputs,
whether the human was asked and whether the question was repeated. Ground-truth
correctness is a separate evaluation annotation, not an input to the policy.

The displayed expected error cost is the VOI heuristic, not a prediction of
actual business losses. The threshold policy instead compares confidence with
tau; already human-confirmed facts bypass escalation under all policies.

`jch trace` compares the same generated scenario under two context mechanisms
using scripted agents only. Trace JSON contains fact values; it is intended for
synthetic data, not for unredacted enterprise logs. Real deployments need a
data-retention and access-control design before logging such values.
