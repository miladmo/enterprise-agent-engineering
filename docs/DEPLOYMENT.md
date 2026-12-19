# Milestone 6 — Local application and deployable container

The engineering prototype now has a browser operator console, an HTTP API,
a persistent review store and a local monitoring view. It runs the existing
scripted model, native tool loop, review store and regression evaluator.

```mermaid
flowchart LR
    UI[Operator console] --> API[Authenticated local HTTP API]
    API --> A[Scripted agent loop]
    A --> T[Case-scoped tool service]
    T --> DB[(SQLite request and audit)]
    API --> DB
    API --> E[Isolated regression evaluator]
    API --> M[Process counters and timing]
```

## Run from the repository

Python 3.11+:

```bash
python -m pip install -e .
eae serve --db eae-demo.sqlite
```

Open http://127.0.0.1:8080/ in your browser and enter the operator token printed
in the terminal. The token can alternatively be configured with the
`EAE_OPERATOR_TOKEN` environment variable (at least 24 non-whitespace ASCII
characters). Do not publish the token or commit database files. The browser
keeps it in memory only, not a URL, cookie or persistent storage.

1. Run the scripted agent and inspect five tool calls, including one blocked
   administrator-profile request and one deduplicated write.
2. Review the displayed payload. Optionally revise the justification to produce
   a new version, then approve or reject that exact version.
3. Run the regression suite and inspect the family-level breakdown.
4. Inspect the audit history and request counters.

A request's state and event history survive server restart. Agent trace,
evaluation result and service counters are **process-local** and reset on
restart. Each database stores one synthetic onboarding case: to repeat a full
demonstration, start with a new database file. There is deliberately no wipe
endpoint. Approval is not an access grant.

## Container deployment

A Dockerfile is included with a non-root runtime user, health check, and named
data-volume path. Build and bind to host loopback only:

```bash
docker build -t eae-demo .
docker run --rm --name eae-demo -p 127.0.0.1:8080:8080 -v eae-data:/data eae-demo
```

The service binds all interfaces **inside** the container, while the port
mapping restricts exposure to the local host. Retrieve the generated token
from the terminal. Do not mount the public internet or a shared network to
this demo. A public deployment needs a genuine HTTPS service and identity
boundary rather than port forwarding.

The local implementation has no third-party runtime dependencies. The Docker
build and browser automation have dedicated CI smoke jobs; building the base
image and installing the CI browser do require CI network access.

## API contract

All API routes require `Authorization: Bearer <operator-token>`. Static
assets and a basic liveness endpoint are accessible without a token.
Requests with a nonlocal Host or cross-origin Origin are rejected; there is
no cross-origin resource sharing. JSON bodies are size bounded and typed.

| Method | Route | Effect |
|---|---|---|
| GET | /healthz | Liveness only, no request data |
| GET | /api/state | Request, audit, last run/eval, process metrics |
| GET | /api/metrics | Local request counts and mean request duration |
| POST | /api/run | Run fixed synthetic agent, empty JSON object |
| POST | /api/eval | Run isolated offline regressions, empty JSON object |
| POST | /api/review/revise | Exact version, digest, justification, reviewer |
| POST | /api/review/decide | Exact version, digest, decision, reviewer |

Write operations and dashboard reads are serialized in-process; SQLite
transactions independently enforce version and audit consistency. Invalid
payloads return errors; stale/terminal state and repeated run attempts return
409. The UI sends the version and digest it actually displayed, not a freshly
fetched value at decision time.

Request durations are local HTTP handling times (including evaluation/storage
work), not provider latency. Metrics are in-process and include prior requests
at the time of the snapshot. They are not a durable observability stack.

## Verification and limitations

Local API integration tests cover token enforcement, host and origin checks,
request validation, case creation, isolation of evaluation, review revision,
stale and repeated decisions, and persistence across restart. The browser
smoke test covers the same workflow through UI controls at desktop and mobile
width. It and the container build are run by separate GitHub Actions jobs.

This is a **deployable local demonstration**, not production-ready or a
publicly hosted service. The shared operator token is not verified individual
identity; operator labels remain unverified. It has no HTTPS termination,
user management, role-based authorization, rate limiting, durable external
monitoring, multi-tenant isolation, real enterprise connector or live-model
validation. Its synthetic agents never grant access. Protect the local
database using OS permissions. No model fees are incurred by the dashboard.

Before production, replace the local HTTP server with a hardened application
service, integrate SSO and authorization, configure TLS and secure secrets,
add persistent telemetry and operational health checks, conduct live-model
evals, and run security and load testing.
