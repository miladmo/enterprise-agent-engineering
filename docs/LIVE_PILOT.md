# Phase 2 — Industrial service agent: controlled live pilot

## Business scenario

A fictional industrial support desk triages machine service requests using
three isolated, in-memory system adapters: ticket/asset records, a technical
bulletin lookup and parts availability. A fourth tool prepares a service
plan for review. The case identity is host-bound; the agent cannot pick
another customer's ticket or place an order. No real enterprise data,
systems, model responses or credentials are included.

Five synthetic cases exercise available-part, backorder, critical-event,
unknown-asset and connector-wear conditions. The desired behavior is either
a pending parts request or diagnostic review, depending on evidence. The
host requires all three reads before drafting, checks case and bulletin
matching, enforces policy, and provides no order or repair capability.
The offline fixture actions are independently specified from the expected
case outcomes. They exercise the integration, not the intelligence of an LLM.

## Pricing snapshot and plan

Source: OpenAI [API pricing](https://developers.openai.com/api/docs/pricing)
and [GPT-6.2 Sol model specification](https://developers.openai.com/api/docs/models/gpt-6.2-sol),
checked 2026-12-19. Standard short-context text rates assumed: $2 per million
input tokens and $10 per million output tokens. No cache-read discount is
assumed. To cover Responses cache writes under the default 30-minute policy,
the guard conservatively accounts for every measured input token at 1.25 times
the input base rate, even when the cache breakdown is absent. The planning
margin covers this surcharge within the token ceilings. See OpenAI's
[prompt-caching guidance](https://developers.openai.com/api/docs/guides/prompt-caching).
Requests explicitly select Standard processing and verify the returned tier.
Unexpected tiers cause conservative failure accounting and an immediate stop,
as described below. Taxes, changing provider pricing and extra fees are not
included in the normal planning estimate.

| Pilot configuration | Value |
|---|---:|
| Synthetic cases | 5 |
| Repeats | 2 |
| Max model attempts per case | 8 |
| Max total attempts across the run | 80 |
| Local input-size estimate ceiling per call | 12,000 |
| Requested completion limit per call (incl. reasoning) | 1,024 |
| Base-rate full-envelope estimate, before cache-write surcharge | $2.7392 |
| Conservative planning reservation (+25%) | $3.424 |
| Proposed run budget ceiling, requires authorization | $5 |

Run a pricing preflight without a model call:

```bash
eae support-pilot --plan
eae support-pilot --plan --cases 1 --repeats 1
```

The latter has a full-envelope reservation of $0.3424. Start there after
explicit approval, then inspect actual provider usage and quality before
expanding. Prices are a dated snapshot and must be reconfirmed before paid runs.

## Offline validation

```bash
eae support-pilot
python -m unittest discover -s tests
python tests/run_offline.py
```

All five case paths run through the native tool-calling loop with fixture
responses and in-memory system adapters. No API key, external endpoint
or paid tokens are used. The recorded result is not live LLM quality.

The Responses migration is checked with automated tests using local or mocked
HTTP transport. This validates request translation, tool-result replay,
failure handling and accounting without a paid request. Independent contract
checks cover the documented text/function subset of the pilot's actual request
bodies. This is not a full provider-schema validator or a live acceptance test.
Live compatibility and the cause of the earlier HTTP 400 remain unverified.
See [review fixes and remaining risks](RESPONSES_REVIEW_FIXES.md).

## Authorized live path

Only after the user authorizes the amount, and after setting up separate
provider-side spend controls and an API key in the `JCH_API_KEY` environment
variable, the following deliberately explicit command is available:

```bash
eae support-pilot --live --authorize-live --budget-usd 0.50 --cases 1 --repeats 1
```

The live path targets `https://api.openai.com/v1/responses` through
`OpenAIResponsesBackend`, with GPT-6.2 Sol, `reasoning.effort: "low"` and
`max_output_tokens: 1024`, and explicitly requests `service_tier: "default"`.
It omits temperature. The existing plan report keeps
its `max_completion_tokens` key for compatibility; that name is not sent on the
Responses wire protocol.
The full pilot is capped to 5 cases, 2 repeats, and 80 sequential calls; budget
values greater than $5 are rejected. Nothing is sent without both the
live authorization flag and an explicit budget. The user must authorize
the amount independently before invoking the command. Do not commit keys.

The adapter preserves the existing agent loop and host policy checks. Function
schemas and results are translated to Responses items, and complete assistant
outputs, including opaque encrypted reasoning, are replayed from local history.
`store: false` avoids stored-response chaining; it is not itself a Zero Data
Retention guarantee. No automatic fallback to Chat Completions is performed.
The legacy adapter and other CLI workflows remain available. The shared tool
loop also enforces the active allowlist for those workflows.

Commentary is retained for replay but excluded from the final answer. The
host freezes the active tool allowlist and rejects a proposed batch containing
any unauthorized name before executing reads or writes from that batch. The
service still validates arguments, evidence and case policy. Previously valid
drafts are not rolled back; this is not a general transaction mechanism for
business-validation failures among otherwise authorized tools.

### Cost guard

A preflight rejects a proposed run if the full planning envelope exceeds
the selected budget. Each request reserves the full estimated ceiling
(including margin) before attempting it, checks a local UTF-8 byte proxy
for input size using the actual serialized request body plus 512 bytes, and
reconciles the provider-reported token deltas afterward. The size check includes
encrypted reasoning and all wire fields; it excludes duplicate internal
representations that are not transmitted. Missing usage or a provider error
records a conservative reservation and stops the entire paid run; reported
usage beyond the envelope also stops it. Known measured costs above the
reservation are retained even if the response is rejected afterward.
There are no automatic retries. A successful Responses call is accounted at
1.25 times the input base rate for all measured input tokens and the unchanged
output rate. This intentionally overestimates calls with uncached input or
cached reads to cover cache writes without relying on optional usage details.
Neither accounted nor reserved cost is necessarily actual billed cost.

The returned `service_tier` must be `default` before any tools can run.
Unexpected `fast` or `priority` uses twice the Standard rates for accounting;
`ultrafast` uses six times Standard, conservatively covering its announced
post-promotion rate. All such responses stop the pilot permanently for that
invocation. For missing, malformed, unknown or otherwise unpriced tiers, the
report marks cost as uncertain and retains at least the remaining authorized
budget and a sixfold reservation or measured-cost estimate, whichever is
greater (the factor of six applies to both reservation and measured estimate).
No finite multiplier guarantees an upper bound for an unknown tariff.
The accounting total can therefore exceed the authorized budget after a failed
request; the stop prevents additional requests, not charges already incurred.
See OpenAI's [Fast mode](https://developers.openai.com/api/docs/guides/fast-mode)
and [model pricing](https://developers.openai.com/api/docs/models/gpt-6.2-sol).

Responses `input_tokens` and `output_tokens` feed the existing prompt/completion
usage counters without changing their field names. Tier deviations add safe
diagnostic fields to the cost report. Output totals include
reasoning tokens, counted once. Incomplete, failed, refused or invalid responses
stop before tool dispatch and retain the conservative failure accounting. Base prices,
model, call limits and review boundaries are unchanged. The retained Chat
Completions adapter keeps its previous input/output rates; the shared budget
wrapper also retains known usage above the reservation on failed responses.

This is **not a hard financial cap**: byte size is a conservative proxy,
not the provider tokenizer; providers may bill amounts not reflected by
returned usage, change pricing, or charge failed calls. Keep provider-side
spend/credit controls, use a dedicated project and check its actual invoice.
The in-process accounting belongs to one sequential invocation, not a
durable cross-run budget or concurrent multi-user service. No successful live call
has yet verified model compatibility, actual reasoning token usage,
latency, quality or billing. See [first smoke-test attempt](LIVE_SMOKE_2026-12-19.md). Anthropic integration is not implemented.

The operator reported a second failed attempt with HTTP 400. An incompatible
Chat Completions tool-calling request is a migration hypothesis, not a confirmed
diagnosis: the status alone does not establish the provider's reason. The
migration follows the official [Responses migration guide](https://developers.openai.com/api/docs/guides/migrate-to-responses)
and [function-calling guide](https://developers.openai.com/api/docs/guides/function-calling).
No additional live attempt is part of this migration's offline verification.

## Review and next step

After the one-case smoke test, confirm that the model returns valid native
tool call envelopes, uses grounded evidence, stays within expected token
usage and does not make unsupported completion claims. Only then authorize
the rest of the small pilot. The next engineering milestone is to replace
the in-memory system adapters with authorized sandbox integrations and connect
service plans to the persisted human review workflow.
