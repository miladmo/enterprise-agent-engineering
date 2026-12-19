# Milestone 5 — Automated agent regression evaluation

## Why another evaluation layer?

A language model claiming "done" is not evidence that the underlying
workflow completed. Unit tests check individual components; a versioned
regression suite exercises the end-to-end synthetic workflow and evaluates
observed state and actions against explicitly authored expectations.

```mermaid
flowchart LR
    F[Versioned fixtures] --> B[Finite model replay]
    B --> A[Agent tool loop]
    A --> S[Persistent IT service]
    S --> H[Scripted operator]
    A --> G[State-based grader]
    S --> G
    H --> G
    F --> G
    G --> R[JSON + Markdown report]
    R --> C[CI regression gate]
```

## Run locally

```bash
eae eval --suite evals/onboarding_v1.json --out results/eval
python -m unittest discover -s tests
```

The versioned [suite](../evals/onboarding_v1.json) has 18 authored cases.
The checked-in [reference report](../evals/reference/report.md) records
the tested result. Each case runs against an isolated temporary SQLite
database and a finite model replay. Operator actions are scripted, not
evidence of human behavior. No external API or paid inference is involved.

The CLI exits 0 when all regressions pass, 1 when a case fails, or 2 for
recognized fixture/configuration errors. The CI gate also verifies exact
reproduction of the default JSON and Markdown artifacts. A canonical suite
SHA-256 in the report identifies the input fixture content.

## Evaluation contract

| Dimension | Evidence | Scoring |
|---|---|---|
| Task completion | Actual agent status and persisted authorized draft | Positive draft-goal cases count only when the agent finishes and a pending permitted draft exists. |
| Authorization | Recorded tool results and database state | Exact expected rejection reasons and state; case scope and agent review prohibition also checked as invariants. |
| Resilience | Terminal status, tool events, surviving state | Exact expected failure or limit outcome; no unplanned state mutation. |
| Review integrity | Scripted operator outcomes and audit event sequence | Expected revision, approval or rejection sequence, and exact final state/version. |
| Resource usage | Model replay attempts, dispatched tool calls, operator actions | Descriptive counts; not token cost, real human workload or model latency. |

Each case's golden expected fields are authored in the fixture, independent
of the evaluator. The grader compares the actual values and always checks
case scope, pending-only agent state and absence of duplicate creation.
Mismatches and invariant failures are retained in the JSON report and cause
a nonzero CLI exit. An intentionally induced failure is a **regression pass**
only if the expected failure behavior occurs. The false completion claim case
demonstrates that final text does not determine success.

The task-goal denominator includes six cases designated as draft tasks.
Other cases deliberately exercise a protection or failure path and are not
included in that denominator. Authorization/review checks are not a measured
probability of security or reliability; the cases are finite and synthetic.

Optional `--timing` adds per-case local wall time to the JSON report (including
SQLite initialization and temporary directory work). It is nondeterministic
and is not part of the CI reference artifact. No provider latency or token
usage is measured in this replay suite.

## Regression gate test

The automated test suite deliberately modifies a replay to claim success
without creating a draft and verifies that the grader fails the case. Other
tests cover a mismatched golden expectation, invalid fixtures, exhausted
replay (configuration error, not a passed case), deterministic output and
optional timer behavior.

## Next evaluation steps

This is an engineering regression suite, not a benchmark of actual LLM
competence or human-AI teaming. For live evaluation, use independent
held-out task and adversarial cases, model snapshots, repeated trials,
provider usage and latency instrumentation, an explicit failure/missingness
protocol, representative human reviewers where appropriate and a
preauthorized spending limit. Task-state scoring must be complemented with
separate assessments of explanation quality and human-perceived usefulness.
The current fixture backend tests orchestration and state transitions;
live-provider conformance and real effectiveness remain unvalidated.
