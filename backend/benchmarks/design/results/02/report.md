# Design benchmark 02

8 processes, each designed once. This shows what happened once. It is not a measurement of reliability, and not an evaluation of how approved workflows behave (Phase 5).

## Setup

- Model for designs: claude-sonnet-5-6, medium effort
- Implementation manifest: `edd5472ed076e3bccdb1a866515ab2eca19937d60d7215be0ac3d3de9d5033e3`
- Dataset manifest: `d158a8acae1fd3ea8a2540d2be68af6e1daeb5cb547a5d00b9efda0eaceda604`
- Log: 30 entries, unbroken; last entry `5bf2ac1aaf7ef5b03b84481d4f1bdb46a5be944a684df9bf3f469fc6f122b17a`
- The log matches the database: 4 jobs

## First pass

0 of 8 passed.

| Case | Status | Verdict | Run | Minor points |
|---|---|---|---|---|
| triage | blocked_at_brief | not assessed | - | - |
| refund | not_executed | not executed | - | - |
| offboarding | not_executed | not executed | - | - |
| invoices | not_executed | not executed | - | - |
| data_access | not_executed | not executed | - | - |
| unseen | blocked_at_brief | not assessed | - | - |
| held_out_1 | blocked_at_brief | not assessed | - | - |
| held_out_2 | blocked_at_brief | not assessed | - | - |

## Owner-assisted

No case had an owner round.

| Case | Status | Verdict | Run | Minor points |
|---|---|---|---|---|
| triage | - | no owner round | - | - |
| refund | - | no owner round | - | - |
| offboarding | - | no owner round | - | - |
| invoices | - | no owner round | - | - |
| data_access | - | no owner round | - | - |
| unseen | - | no owner round | - | - |
| held_out_1 | - | no owner round | - | - |
| held_out_2 | - | no owner round | - | - |

## Scores by a person

2 = sound, 1 = minor point, 0 = material correction needed.

| Case | requirements coverage | source fidelity | tool selection | architecture | ambiguity detection | approval readiness | minutes |
|---|---|---|---|---|---|---|---|


## Checks by code that did not pass

0 checks passed, 0 did not, 0 did not apply.

| Case | Kind | Check | Detail |
|---|---|---|---|

## Every attempt

| Entry | Case | Step | Phase | Outcome | Calls | Cost |
|---|---|---|---|---|---|---|
| 5 | held_out_1 | extract | first_pass | succeeded | 1 | $0.0620 |
| 7 | held_out_1 | resolve | first_pass | not_confirmed | - | - |
| 8 | held_out_1 | - | - | closed: Stopped at the brief: blocking questions Q1 and Q2 have no prepared answer (RULES.md, section 3). | - | - |
| 12 | held_out_2 | extract | first_pass | succeeded | 1 | $0.0770 |
| 14 | held_out_2 | resolve | first_pass | not_confirmed | - | - |
| 15 | held_out_2 | - | - | closed: Stopped at the brief: 13 blocking questions (Q1 to Q13) have no prepared answer (RULES.md, section 3). | - | - |
| 19 | triage | extract | first_pass | succeeded | 1 | $0.0726 |
| 21 | triage | resolve | first_pass | not_confirmed | - | - |
| 22 | triage | - | - | closed: Stopped at the brief: blocking questions Q1, Q2, Q3, Q4, Q7 and Q8 have no prepared answer (RULES.md, section 3). | - | - |
| 26 | unseen | extract | first_pass | succeeded | 1 | $0.1019 |
| 28 | unseen | resolve | first_pass | not_confirmed | - | - |
| 29 | unseen | - | - | closed: Stopped at the brief: blocking questions Q1 to Q5 and Q7 to Q10 have no prepared answer (RULES.md, section 3). | - | - |

## Not carried out because of the budget

None.

## Cost, tokens and time

No new paid task was admitted beyond an estimate of $5. That is not a spending ceiling.

| Case | Calls | Input tokens | Output tokens | Estimated cost | Incomplete calls | Allowed for them | Model s | Total s |
|---|---|---|---|---|---|---|---|---|
| triage | 1 | 5,209 | 6,217 | $0.0726 | 0 | $0.0000 | 34.6 | 36.3 |
| refund | 0 | 0 | 0 | $0.0000 | 0 | $0.0000 | 0.0 | 0.0 |
| offboarding | 0 | 0 | 0 | $0.0000 | 0 | $0.0000 | 0.0 | 0.0 |
| invoices | 0 | 0 | 0 | $0.0000 | 0 | $0.0000 | 0.0 | 0.0 |
| data_access | 0 | 0 | 0 | $0.0000 | 0 | $0.0000 | 0.0 | 0.0 |
| unseen | 1 | 6,137 | 8,966 | $0.1019 | 0 | $0.0000 | 49.6 | 51.4 |
| held_out_1 | 1 | 5,066 | 5,184 | $0.0620 | 0 | $0.0000 | 30.0 | 31.7 |
| held_out_2 | 1 | 5,116 | 6,675 | $0.0770 | 0 | $0.0000 | 37.8 | 39.6 |
| all: extract | 4 | 21,528 | 27,042 | $0.3135 | 0 | $0.0000 | 152.1 | 159.0 |
| all: design | 0 | 0 | 0 | $0.0000 | 0 | $0.0000 | 0.0 | 0.0 |
| all: run | 0 | 0 | 0 | $0.0000 | 0 | $0.0000 | 0.0 | 0.0 |
| **Total** | 4 | 21,528 | 27,042 | $0.3135 | 0 | $0.0000 | 152.1 | 159.0 |

## Phase 4: a finished run of three different processes

| Case | Criterion |
|---|---|
| triage | **not met** |
| refund | **not met** |
| unseen | **not met** |

## Limits of this benchmark

- One attempt per case. Another attempt could end differently.
- One person scored, and also acted as the owner.
- Only the held-out cases (held_out_1, held_out_2) were unknown to whoever wrote the prompts. The others were used in benchmark 01, whose results led to changes. They show whether known problems are fixed, and nothing about new processes.
- Code compares words and IDs. It cannot tell whether a statement follows from its quote.
- Costs are estimates from list prices. An invoice can differ, and the admission limit cannot stop a task in progress.
- The drafts between two revisions of one design are not shown by the API and not kept here.
