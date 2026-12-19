# Milestone 4 — Version-bound human review

## Design goal

The IT agent can prepare a request, but it must stop at a review boundary.
A local operator can inspect the exact proposed access profile and justification,
then approve or reject that version. Approval records a decision only; no
permission is actually granted by this prototype.

```mermaid
stateDiagram-v2
    [*] --> pending_review: Agent creates draft
    pending_review --> pending_review: Operator revises / version + 1
    pending_review --> approved: Operator approves exact version + digest
    pending_review --> rejected: Operator rejects exact version + digest
    approved --> [*]
    rejected --> [*]
```

A stale version, different digest, terminal state or repeated decision cannot
transition the request. The agent's tool registry contains no review or grant
capability. The separate operator CLI is not passed to the model.

## Architecture

| Layer | Responsibility |
|---|---|
| Agent loop | Propose allowlisted tool calls; no review authority. |
| PersistentITService | Validate case-scoped inputs and create a pending request, idempotently. |
| ReviewStore (SQLite) | Store versioned payload, enforce transitions, append event snapshot in the same transaction. |
| Local operator CLI | Show the review payload and submit explicit approve/reject or revision decisions. |

The SHA-256 digest covers request ID, case ID, profile, justification and version,
using canonical JSON serialization. It is an equality check that binds the
operator's decision to the inspected content, **not** a signature, credential,
or proof of who reviewed it. State is checked separately. Revisions increment
the version, preventing old approvals from applying to modified requests.

Every write uses a SQLite immediate transaction. Competing local decisions are
serialized and only the first valid terminal transition is accepted. Event
snapshots preserve earlier review versions. If an event write fails, the state
transition rolls back. The normal application API only appends events; the
database is not a tamper-proof ledger.

## Reproduce the offline demonstration

```bash
python -m pip install -e .
python examples/review_walkthrough.py
python -m unittest discover -s tests
```

The walkthrough runs the native tool-calling HTTP mock with a persistent service,
reopens the database, revises the request, attempts a stale approval (rejected),
approves the new version and attempts the approval again (rejected). The
operator decisions in this walkthrough are deliberately scripted. Its output
does not represent a real human review or any real access grant.

[Recorded walkthrough output](MOCK_REVIEW_DEMO.txt).

## Try a real local human review (no model needed)

Create a synthetic request via the same tool interface, then inspect it:

```bash
eae review-prepare --db review.sqlite
eae review-show --db review.sqlite
```

A human operator should read the emitted case, profile, justification, state,
version and digest. Substitute the actual values shown below (do not reuse a
digest from an earlier review):

```bash
eae review-decide --db review.sqlite --version VERSION --digest DIGEST --decision approve --reviewer local-operator
eae review-audit --db review.sqlite
```

For rejection use `--decision reject`. A pending request may instead be revised
with `eae review-revise --db review.sqlite --version VERSION --digest DIGEST
--justification "Updated synthetic scope" --reviewer local-operator`. Reopen
the updated version before deciding. Each command runs separately and the
file persists between invocations. Use a new database file for a fresh case;
decided requests are terminal.

For the optional live tool-capable-model pathway, the existing
`eae tool-episode` accepts `--review-db review.sqlite`. Do not run that pathway
without explicit model cost authorization and a trusted endpoint. The operator
commands do not call a model. No paid model calls were used for this milestone.

## Tested properties

- A draft persists after application restart.
- The model cannot invoke the operator review methods through its tool registry.
- Stale content and duplicated transitions are rejected.
- Concurrent local decisions commit only one terminal transition.
- A failed audit write rolls back the state change.
- Approval is not execution: no granting action exists.

## Boundaries still to build

This is a local synthetic prototype, not an authenticated enterprise approval
service. The reviewer field is an operator-entered label, not a verified
identity. A process with direct access to the database can alter it. The model
boundary is the application tool registry, not an OS-level sandbox.
Production needs authenticated reviewer identity, server-side authorization
and separation of duties, durable external audit storage and retention
controls, timeout/revocation policy, real access management and a distinct
post-approval execution step. It also needs empirical evaluation with actual
human reviewers and models; this milestone demonstrates mechanics only.
