# Enterprise Agent Engineering

[![Tests](https://github.com/miladmo/enterprise-agent-engineering/actions/workflows/ci.yml/badge.svg)](https://github.com/miladmo/enterprise-agent-engineering/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A hands-on engineering portfolio for building reliable, observable and
human-centered enterprise AI agents, from local prototypes to deployed systems.

**Current status:** sequential, synthetic prototype. No live model or enterprise
system has been validated. All current demos run offline.

## Engineering milestones

| Milestone | Outcome | Status |
|---|---|---|
| 1 — Observability | Versioned decision traces, provenance and human escalation | Implemented |
| 2 — LLM integration | Bounded HTTP adapter, safe failure handling, usage counters and mock integration | Offline verified |
| 3 — Tool calling | Typed, allowlisted enterprise tools and controlled execution | Offline verified |
| 4 — Human-in-the-loop | Persistent local operator review, version binding and transactional audit | Offline verified |
| 5 — Automated evaluation | Versioned regression fixtures, state-based scoring, offline CI gate | Offline verified |
| 6 — Deployment | Local authenticated API, operator dashboard, monitoring and container spec | Local API verified; CI smoke pending |

## Architecture

```mermaid
flowchart LR
    W[Synthetic workflow] --> R[Agent runner]
    R <--> C[Context ledger or messages]
    R --> A[Agent]
    A --> B[Scripted or bounded HTTP backend]
    R --> P[Escalation policy]
    P --> H[Simulated human]
    H --> C
    R --> T[Decision trace and metrics]
```

## Run locally

Python 3.11+; runtime uses only the standard library.

```bash
git clone https://github.com/miladmo/enterprise-agent-engineering.git
cd enterprise-agent-engineering
python -m pip install -e .
eae trace --seed 7 --policy voi
python examples/mock_llm_demo.py
python examples/mock_tool_demo.py
python examples/review_walkthrough.py
eae eval --suite evals/onboarding_v1.json --out results/eval
python -m unittest discover -s tests
python tests/run_offline.py  # all unit tests + reference checks; external sockets blocked
eae serve --db eae-demo.sqlite
```

The existing `jch` CLI and Python module remain available for compatibility.

## Demonstrations

- [Decision trace](docs/TRACE_DEMO.md): same synthetic employee-onboarding case,
  comparing lossy messages and a context ledger. Both succeed in this example;
  the ledger requires five questions instead of nine, with no repeated questions.
  These are scripted illustrative outcomes, not empirical LLM results.
- [HTTP mock output](docs/MOCK_LLM_DEMO.txt): exercises the model integration
  without sending an external request. Answers and token counts are fabricated
  by the mock. See [integration contract](docs/LLM_INTEGRATION.md) for call limits,
  error handling and a deliberately authorized live-run path.
- [Native tool-calling demo](docs/MOCK_TOOL_DEMO.txt): local mock IT onboarding,
  demonstrating policy rejection, a pending-review draft and idempotent repeats.
  See [tool execution design](docs/TOOL_CALLING.md) for the architecture and limits.
- [Human-review walkthrough](docs/MOCK_REVIEW_DEMO.txt): local persisted request,
  revision, blocked stale approval, scripted approval and blocked duplicate.
  A separate operator CLI supports actual local human decisions. See
  [review design](docs/HUMAN_REVIEW.md).
- [Automated evaluation report](evals/reference/report.md): eighteen offline
  regression cases covering task, authorization, resilience and human review.
  See [evaluation design](docs/AUTOMATED_EVALS.md) for scoring and limitations.
- [Operator dashboard and deployment](docs/DEPLOYMENT.md): interactive local
  workflow, case review, regression results and monitoring; Docker instructions.
- [Architecture and design notes](docs/DESIGN.md).

## Scope and provenance

This independent engineering project builds on the MIT-licensed implementation
in [joint-context-harness](https://github.com/miladmo/joint-context-harness)
at commit `7fbcafc5b74ee6a57b375f2a21e342ab887b38f8`.
The original research protocols, citation metadata and stored study results
are not duplicated here. The engineering work is tracked independently.
AI-assisted implementation is tested and its design decisions and limitations
are documented; it is not represented as a production-ready system.

No real company data, API keys or customer records are included.
Licensed under [MIT](LICENSE).

## Phase 2: bounded industrial support pilot

A second synthetic business workflow uses case-scoped ticket, bulletin and
inventory tools before drafting a service plan. [Pilot design and cost
estimate](docs/LIVE_PILOT.md) include a cost-free preflight, a five-case offline
demo and a deliberately gated live path using the Responses API. The existing
Chat Completions adapter and general CLI entry points remain available.

The [first live smoke attempt](docs/LIVE_SMOKE_2026-12-19.md) stopped before any
completed response or tool execution; its actual provider charge is unknown.
A second failed attempt with HTTP 400 was reported by the operator. Neither
attempt established live model compatibility. The Responses migration is
validated offline; it does not authorize or perform another paid run.
The [review corrections](docs/RESPONSES_REVIEW_FIXES.md) document Standard-tier
enforcement, request-size accounting, phase handling, active tool authorization
and the remaining limits of offline verification.

```bash
eae support-pilot --plan
eae support-pilot
```
