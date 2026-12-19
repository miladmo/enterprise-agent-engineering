# First live smoke-test attempt — 19 December 2026

**Outcome: stopped on the first provider call; agent behavior not evaluated.**

| Observed | Result |
|---|---|
| Model requested | GPT-6.2 Sol |
| Scenario | ST-001 (synthetic industrial support) |
| Requested cases / repeats | 1 / 1 |
| Authorized local budget | USD 0.50 |
| Model attempts / completed responses | 1 / 0 |
| Responses with measured token usage | 0 |
| Tool events / drafts | 0 / 0 |
| Stop reason | provider_failure_reserved_stop |
| Local reservation retained | USD 0.0428 |
| Actual provider charge | Unknown; check billing dashboard |

The run stayed fail-closed and made no automatic retry. No evidence of
live model quality, correct tool calling, or service task completion was
obtained. The first run's implementation discarded the underlying error
category; the exact cause cannot be recovered from its result. The
subsequent change retains only a bounded diagnostic category and numeric
HTTP status, if available, without provider bodies, prompts or credentials.
Offline tests exercise the error path without paid API calls. A separate
authorization is required for a subsequent live attempt.
