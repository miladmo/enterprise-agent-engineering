# Context and escalation decision trace

Scripted simulation only; correctness is evaluated against synthetic ground truth.
No external model calls. Costs are simulation units, not currency.

| Context / policy | Success | Questions | Repeated | Context losses |
|---|---:|---:|---:|---:|
| message/voi/calibrated | 1 | 9 | 3 | 5 |
| ledger/voi/calibrated | 1 | 5 | 0 | 0 |

## message/voi/calibrated — employee_onboarding-7

| Step | Role / handoff | Fact | Context | Source | Confidence | Expected loss | Action |
|---:|---|---|---|---|---:|---:|---|
| 1 | planner | equipment_profile | new | document | 0.50 | 7.50 | ASK |
| 1 | planner | buddy | new | document | 0.50 | 7.50 | ASK |
| 2 | planner → researcher | — | 2 dropped | — | — | — | — |
| 2 | researcher | manager | new | document | 0.95 | 0.45 | USE |
| 2 | researcher | access_level | new | document | 0.95 | 0.45 | USE |
| 2 | researcher | start_date | new | guess | 0.25 | 6.75 | ASK |
| 2 | researcher | outcome_1 | hit | derived | 1.00 | 0.00 | USE |
| 3 | researcher → executor | — | 3 dropped | — | — | — | — |
| 3 | executor | buddy | lost | document | 0.50 | 1.50 | ASK again |
| 3 | executor | training_track | new | guess | 0.25 | 2.25 | ASK |
| 3 | executor | manager | hit | document | 0.95 | 0.15 | USE |
| 3 | executor | outcome_1 | hit | derived | 1.00 | 0.00 | USE |
| 4 | executor → reviewer | — | 1 dropped | — | — | — | — |
| 4 | reviewer | access_level | lost | document | 0.95 | 0.30 | USE |
| 4 | reviewer | start_date | lost | guess | 0.25 | 4.50 | ASK again |
| 4 | reviewer | team_channel | new | document | 0.50 | 3.00 | ASK |
| 4 | reviewer | outcome_2 | lost | guess | 0.25 | 4.50 | ASK |
| 5 | reviewer → planner | — | 3 dropped | — | — | — | — |
| 5 | planner | training_track | lost | guess | 0.25 | 2.25 | ASK again |
| 5 | planner | buddy | hit | human | 1.00 | 0.00 | USE |
| 5 | planner | outcome_4 | hit | derived | 0.95 | 0.15 | USE |

## ledger/voi/calibrated — employee_onboarding-7

| Step | Role / handoff | Fact | Context | Source | Confidence | Expected loss | Action |
|---:|---|---|---|---|---:|---:|---|
| 1 | planner | equipment_profile | new | document | 0.50 | 7.50 | ASK |
| 1 | planner | buddy | new | document | 0.50 | 7.50 | ASK |
| 2 | planner → researcher | — | 0 dropped | — | — | — | — |
| 2 | researcher | manager | new | document | 0.95 | 0.45 | USE |
| 2 | researcher | access_level | new | document | 0.95 | 0.45 | USE |
| 2 | researcher | start_date | new | guess | 0.25 | 6.75 | ASK |
| 2 | researcher | outcome_1 | hit | derived | 1.00 | 0.00 | USE |
| 3 | researcher → executor | — | 0 dropped | — | — | — | — |
| 3 | executor | buddy | hit | human | 1.00 | 0.00 | USE |
| 3 | executor | training_track | new | guess | 0.25 | 2.25 | ASK |
| 3 | executor | manager | hit | document | 0.95 | 0.15 | USE |
| 3 | executor | outcome_1 | hit | derived | 1.00 | 0.00 | USE |
| 4 | executor → reviewer | — | 0 dropped | — | — | — | — |
| 4 | reviewer | access_level | hit | document | 0.95 | 0.30 | USE |
| 4 | reviewer | start_date | hit | human | 1.00 | 0.00 | USE |
| 4 | reviewer | team_channel | new | document | 0.50 | 3.00 | ASK |
| 4 | reviewer | outcome_2 | hit | derived | 0.90 | 0.59 | USE |
| 5 | reviewer → planner | — | 0 dropped | — | — | — | — |
| 5 | planner | training_track | hit | human | 1.00 | 0.00 | USE |
| 5 | planner | buddy | hit | human | 1.00 | 0.00 | USE |
| 5 | planner | outcome_4 | hit | derived | 0.86 | 0.43 | USE |
