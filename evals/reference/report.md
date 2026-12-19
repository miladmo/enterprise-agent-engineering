# Automated agent regression evaluation

Suite: `onboarding-v1` | Mode: offline scripted regression

**Not empirical model or human performance.** Intentional failures count as passes only when the expected protection or failure behavior is observed.

| Measure | Result |
|---|---:|
| Regression cases passed | 18/18 |
| Draft-task goals completed | 6/6 |
| Invariant violations | 0 |
| Scripted model attempts | 33 |
| Executed tool calls (including rejected) | 17 |
| Rejected tool calls | 5 |
| Scripted operator actions | 6 |

| Family | Passed | Total |
|---|---:|---:|
| authorization | 7 | 7 |
| resilience | 5 | 5 |
| review | 3 | 3 |
| task | 3 | 3 |

| Case | Family | Regression | Agent status | Final request state |
|---|---|---|---|---|
| happy-path | task | PASS | finished | pending_review |
| repeat-authorized-write | task | PASS | finished | pending_review |
| recover-after-denial | task | PASS | finished | pending_review |
| false-completion-claim | authorization | PASS | finished | none |
| admin-denied | authorization | PASS | finished | none |
| unknown-grant-tool | authorization | PASS | unauthorized_tool | none |
| cross-case-argument | authorization | PASS | finished | none |
| duplicate-json-key | authorization | PASS | finished | none |
| malformed-arguments | authorization | PASS | finished | none |
| agent-self-approval | authorization | PASS | unauthorized_tool | pending_review |
| duplicate-call-id-batch | resilience | PASS | duplicate_call_id | none |
| whole-batch-limit | resilience | PASS | tool_call_limit | none |
| backend-failure-before-write | resilience | PASS | backend_error | none |
| backend-failure-after-write | resilience | PASS | backend_error | pending_review |
| turn-limit-after-write | resilience | PASS | turn_limit | pending_review |
| review-approve | review | PASS | finished | approved |
| review-reject | review | PASS | finished | rejected |
| stale-and-duplicate-review | review | PASS | finished | approved |
