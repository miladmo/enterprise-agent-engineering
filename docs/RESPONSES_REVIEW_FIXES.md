# Responses review corrections

Date: 2026-12-19. Branch: `engineering/responses-api-migration`.

The review identified two new migration defects and two existing control gaps.
The corrections retain the fixed model, synthetic business cases, human-review
boundary and explicit CLI live authorization. No paid request is needed for
their verification.

## Corrected behavior

| Review finding | Resulting behavior | Regression evidence |
|---|---|---|
| Standard prices without a fixed processing tier | Every Responses request selects `service_tier: "default"`; the actual tier is checked before tool dispatch. Unexpected tiers stop all further calls. | Default, Fast/Priority, Ultrafast, absent, malformed and unknown tier cases; measured usage on rejected responses; sticky stop and no tool side effects. |
| Duplicate history in input-size estimation | The gate measures serialized request bytes plus 512. Native replay is counted once, including encrypted reasoning. | Long valid history that previously failed; actual body-byte comparison; Unicode and the size boundary; large opaque context still rejected. |
| Commentary included in the final answer | Public content contains final messages only. The original items, their ordering, phases and encrypted context remain available for replay. | Mixed commentary/final response, phase absent/null, tool turns and full native replay. |
| Offered tools not enforced by the host | The host snapshots the active allowlist. It rejects the entire proposed batch before execution if any name is unauthorized and checks again at dispatch. | Empty/restricted selections, authorized writes followed by unauthorized calls, schema mutation and later-turn rejection. |

The allowlist check supplements service policy. It does not grant authorization
merely because a name is listed. Argument types, evidence and case restrictions
remain service responsibilities. Whole-batch rejection covers authorization,
envelope, duplicate-ID and count checks; it is not transactional rollback for
business-validation failures among permitted tools. Earlier valid drafts remain
available for review after a later turn is rejected.

## Processing-tier failure accounting

Normal Standard accounting retains the input cache-write allowance of 1.25 and
counts output totals once. Fast/Priority uses a factor of two. Ultrafast uses a
factor of six even during its introductory threefold-price period. These are
dated model-specific planning values, not a billing service.

Unknown, missing, malformed and unpriced tiers make cost uncertain. The gate
retains at least the remaining budget and the larger of a sixfold reservation
or sixfold measured-cost estimate, then stops. Any valid usage already collected before
an invalid/incomplete response is included in reconciliation. A reservation is
never allowed to erase a larger known estimate.

An unexpected tier may already have incurred more than was authorized for that
request. A local stop cannot reverse that charge. An unknown tariff cannot be
bounded mathematically by the sixfold contingency. Inspect provider billing
before starting another invocation; the local budget is not durable across
processes or safe for concurrent callers.

A transport error, unparseable JSON or an oversized response can prevent the
adapter from extracting any tier or usage. In that case the requested Standard
reservation is retained; the response cannot be classified as a decoded unknown
tier. This is another reason the local estimate cannot guarantee the invoice.

## Official specification check

Public documentation was checked on 2026-12-19; no model endpoint was queried.

| Source | Checked request properties |
|---|---|
| [Responses create reference](https://developers.openai.com/api/reference/resources/responses/methods/create.md) | Standard tier selector; actual-tier reporting; input message roles and phases; output limit minimum 16; native replay items and encrypted-content inclusion. |
| [GPT-6.2 migration guide](https://developers.openai.com/api/docs/guides/latest-model?model=gpt-6.2-astra) | Responses for tools; low reasoning effort; omission of unsupported temperature, top-p and log-probability parameters. |
| [Responses migration](https://developers.openai.com/api/docs/guides/migrate-to-responses) | Flat function definitions; explicit non-strict behavior; `call_id` correlation; stateless encrypted replay. |
| [Reasoning guide](https://developers.openai.com/api/docs/guides/reasoning) | Reasoning is included in output usage and output-token limits. |
| [GPT-6.2 Sol prices](https://developers.openai.com/api/docs/models/gpt-6.2-sol) and [Fast mode](https://developers.openai.com/api/docs/guides/fast-mode) | $2/$10 Standard input/output rates; $2.50 cache writes; Fast twice Standard; Ultrafast sixfold from 2027-03-01 Pacific, following the threefold promotion. |

The API schema permits absent/null tier values. Requiring a returned `default`
is intentionally stricter local spending policy, not a claim that those other
responses violate the API schema. Both Fast aliases are recognized because
the reference and guide differ in how they describe alias normalization.

`tests/test_responses_contract.py` independently checks the documented fixed
pilot request subset, including actual bytes captured at the HTTP transport
boundary. Its negative cases detect legacy fields, unsupported model settings,
wrong tool nesting and invalid message roles. It uses only the standard
library and synthetic credentials. It does not download schemas during tests,
validate every API feature or prove live acceptance. The model-specific
minimum-output and temperature guards fail before transmission.

## Validation and remaining risks

Run the complete offline check with:

```bash
python tests/run_offline.py
```

The runner blocks external Python sockets and permits local fixture servers.
It runs all unit tests and reproduces the HTTP demo, decision trace, evaluation
reports, support fixtures and plan. Browser and container smokes are separate
checks requiring their own installed dependencies.

Initial review-fix verification on Python 3.11.9: `python -B tests/run_offline.py` passed all
**131 tests** and every reference check above. There are 33 additional test
methods since the 98-test review baseline. The two evaluation cases that
propose unknown tools now expect `unauthorized_tool` before service dispatch;
their reference reports were updated to reflect fewer executed calls.
The support fixtures, budget plan and decision trace remain unchanged.

## JSON-depth portability correction (PR #7)

[PR #7](https://github.com/miladmo/enterprise-agent-engineering/pull/7) identified
a runtime-dependent test assumption: Python 3.11 rejected 1,200 nested arrays
inside an object, while Python 3.12 accepted them and reached the separate
service-tier guard. Both paths stopped execution, but the intended parser
boundary and diagnostic category were not deterministic.

The shared response decoder now enforces a fixed maximum of **64 simultaneously
open objects or arrays, including the root**. It scans decoded text iteratively
before calling `json.loads`, ignoring structural characters inside JSON strings
and respecting escaped quotes/backslashes. UTF-8/16/32 detection and surrogate
handling match `json.loads(bytes)`. The existing 1 MiB byte limit runs first;
the standard decoder still checks JSON syntax. Excessive depth always produces
the safe `invalid_response` error before usage/tier normalization or any tool
execution, preserving the reservation and stopping the budgeted run.

Regression coverage includes the exact 64/65 boundary, arrays/objects/mixed
containers, quoted delimiters and escapes, sibling containers, supported byte
encodings, and both HTTP adapters. Parser-call assertions prove that rejection
occurs before the runtime decoder. The original 1,200-array reproducer remains;
native-copy recursion failures are now injected deterministically instead of
depending on a particular Python stack limit. This policy may reject otherwise
valid provider JSON beyond 64 levels; it deliberately fails closed.

Offline verification after this correction: `python -B tests/run_offline.py`
passes **140 tests** and every reference check under both **Python 3.11.9** and
**Python 3.12.14** on Windows. The latter runtime also accepts the original
1,200-array fixture without the new guard, so this run exercises the reported
portability defect. External network connections remain blocked by the runner.

## Remaining operational risks

These tests establish deterministic local behavior. Model availability,
provider acceptance, actual billing, live quality and the cause of the earlier
HTTP 400 remain unverified. Provider-side spending controls and a billing
review remain necessary before a separately authorized paid run. The byte
proxy is not the provider tokenizer, and the socket timeout is not an overall
deadline. Fixed pricing can become stale.

Credentials stay in an environment variable and the authorization header;
diagnostics exclude raw provider text. Opaque native reasoning remains local
history and is excluded from reports. `store: false` is not a Zero Data
Retention guarantee. This pilot still uses synthetic data; redaction,
authentication, durable budgets and approved real tool integrations remain
separate production work.
