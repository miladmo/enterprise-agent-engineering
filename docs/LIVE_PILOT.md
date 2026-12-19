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
input tokens and $10 per million output tokens. No cache discount is assumed;
taxes, changing provider pricing, nonstandard billing and extra fees are
not included.

| Pilot configuration | Value |
|---|---:|
| Synthetic cases | 5 |
| Repeats | 2 |
| Max model attempts per case | 8 |
| Max total attempts across the run | 80 |
| Local input-size estimate ceiling per call | 12,000 |
| Requested completion limit per call (incl. reasoning) | 1,024 |
| Nominal full-envelope estimate | $2.7392 |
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
```

All five case paths run through the native tool-calling loop with fixture
responses and in-memory system adapters. No API key, external endpoint
or paid tokens are used. The recorded result is not live LLM quality.

## Authorized live path

Only after the user authorizes the amount, and after setting up separate
provider-side spend controls and an API key in the `JCH_API_KEY` environment
variable, the following deliberately explicit command is available:

```bash
eae support-pilot --live --authorize-live --budget-usd 0.50 --cases 1 --repeats 1
```

The live path targets the fixed OpenAI HTTPS endpoint, GPT-6.2 Sol with low
reasoning effort and the `max_completion_tokens` field. It omits temperature.
The full pilot is capped to 5 cases, 2 repeats, and 80 sequential calls; budget
values greater than $5 are rejected. Nothing is sent without both the
live authorization flag and an explicit budget. The user must authorize
the amount independently before invoking the command. Do not commit keys.

### Cost guard

A preflight rejects a proposed run if the full planning envelope exceeds
the selected budget. Each request reserves the full estimated ceiling
(including margin) before attempting it, checks a local UTF-8 byte proxy
for input size, and reconciles the provider-reported token deltas afterward.
Missing usage or a provider error records the reservation and stops the
entire paid run; reported usage beyond the envelope also stops it.
There are no automatic retries. A successful response receives the normal
uncached input/output rate for accounting; reserved cost is not necessarily
actual billed cost.

This is **not a hard financial cap**: byte size is a conservative proxy,
not the provider tokenizer; providers may bill amounts not reflected by
returned usage, change pricing, or charge failed calls. Keep provider-side
spend/credit controls, use a dedicated project and check its actual invoice.
The in-process accounting belongs to one sequential invocation, not a
durable cross-run budget or concurrent multi-user service. No successful live call
has yet verified model compatibility, actual reasoning token usage,
latency, quality or billing. See [first smoke-test attempt](LIVE_SMOKE_2026-12-19.md). Anthropic integration is not implemented.

## Review and next step

After the one-case smoke test, confirm that the model returns valid native
tool call envelopes, uses grounded evidence, stays within expected token
usage and does not make unsupported completion claims. Only then authorize
the rest of the small pilot. The next engineering milestone is to replace
the in-memory system adapters with authorized sandbox integrations and connect
service plans to the persisted human review workflow.
