# Design benchmark 01

Six processes, each designed once. This shows what happened once. It is not a measurement of reliability, and not an evaluation of how approved workflows behave (Phase 5).

## Setup

- Model for designs: claude-sonnet-5-6, medium effort
- Implementation manifest: `e83658cc7b49f491357513ae672017ba5e659c404cb1e1c02b09d0a28a91ee2a`
- Dataset manifest: `d6ed8fe5a06efe1b4a6abb1ddfc6f3a6405c1f433d98fca5f6bc38057ebc50db`
- Log: 80 entries, unbroken; last entry `66f214367d616c56450e2a04d9a450970aa9cdbae87ddf803c156bdebdd9f38f`
- The log matches the database: 15 jobs

## First pass

0 of 6 passed.

| Case | Status | Verdict | Run | Minor points |
|---|---|---|---|---|
| triage | blocked | not assessed | - | - |
| refund | ready_for_owner_review | not assessed | succeeded | - |
| offboarding | blocked_at_brief | not assessed | - | - |
| invoices | blocked_at_brief | not assessed | - | - |
| data_access | blocked_at_brief | not assessed | - | - |
| unseen | blocked | not assessed | - | - |

## Owner-assisted

0 of 2 passed.

| Case | Status | Verdict | Run | Minor points |
|---|---|---|---|---|
| triage | ready_for_owner_review | not assessed | failed: limit_exceeded | - |
| refund | - | no owner round | - | - |
| offboarding | - | no owner round | - | - |
| invoices | - | no owner round | - | - |
| data_access | - | no owner round | - | - |
| unseen | blocked | not assessed | - | - |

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
| 6 | triage | extract | first_pass | succeeded | 1 | $0.0673 |
| 8 | triage | resolve | first_pass | confirmed | - | - |
| 11 | triage | design | first_pass | blocked | 2 | $0.0994 |
| 15 | refund | extract | first_pass | succeeded | 1 | $0.0684 |
| 17 | refund | resolve | first_pass | confirmed | - | - |
| 20 | refund | design | first_pass | ready_for_owner_review | 2 | $0.0964 |
| 23 | refund | run | - | succeeded | 3 | $0.0636 |
| 27 | unseen | extract | first_pass | succeeded | 1 | $0.0924 |
| 31 | offboarding | extract | first_pass | succeeded | 1 | $0.0590 |
| 35 | invoices | extract | first_pass | succeeded | 1 | $0.0629 |
| 39 | data_access | extract | first_pass | succeeded | 1 | $0.0481 |
| 41 | unseen | resolve | first_pass | confirmed | - | - |
| 43 | offboarding | resolve | first_pass | not_confirmed | - | - |
| 45 | invoices | resolve | first_pass | not_confirmed | - | - |
| 47 | data_access | resolve | first_pass | not_confirmed | - | - |
| 50 | unseen | design | first_pass | blocked | 3 | $0.1871 |
| 52 | triage | resolve | owner_assisted | confirmed | - | - |
| 54 | unseen | resolve | owner_assisted | confirmed | - | - |
| 57 | triage | design | owner_assisted | blocked | 2 | $0.1004 |
| 60 | unseen | design | owner_assisted | blocked | 3 | $0.2016 |
| 62 | triage | resolve | owner_assisted | confirmed | - | - |
| 64 | unseen | resolve | owner_assisted | confirmed | - | - |
| 67 | triage | design | owner_assisted | ready_for_owner_review | 2 | $0.0920 |
| 70 | unseen | design | owner_assisted | blocked | 3 | $0.2098 |
| 73 | triage | run | - | failed: limit_exceeded | 4 | $0.0637 |
| 74 | triage | - | - | closed: Owner-assisted design ready; execution failed with limit_exceeded. | - | - |
| 75 | refund | - | - | closed: First-pass workflow executed successfully. | - | - |
| 76 | offboarding | - | - | closed: Brief not confirmed; blocking questions remain. | - | - |
| 77 | invoices | - | - | closed: Brief not confirmed; unresolved policy gaps remain. | - | - |
| 78 | data_access | - | - | closed: Brief not confirmed; blocking questions remain. | - | - |
| 79 | unseen | - | - | closed: Two owner-assisted rounds completed; design remains blocked. | - | - |

## Cost, tokens and time

No new paid task was admitted beyond an estimate of $8. That is not a spending ceiling.

| Case | Calls | Input tokens | Output tokens | Estimated cost | Incomplete calls | Allowed for them | Model s | Total s |
|---|---|---|---|---|---|---|---|---|
| triage | 11 | 100,568 | 22,169 | $0.4228 | 0 | $0.0000 | 137.1 | 151.3 |
| refund | 6 | 48,618 | 13,128 | $0.2285 | 0 | $0.0000 | 79.3 | 88.1 |
| offboarding | 1 | 4,617 | 4,978 | $0.0590 | 0 | $0.0000 | 27.5 | 29.1 |
| invoices | 1 | 4,732 | 5,341 | $0.0629 | 0 | $0.0000 | 30.7 | 32.4 |
| data_access | 1 | 4,379 | 3,931 | $0.0481 | 0 | $0.0000 | 25.7 | 27.4 |
| unseen | 10 | 164,683 | 36,157 | $0.6909 | 0 | $0.0000 | 214.5 | 224.4 |
| all: extract | 6 | 29,932 | 33,819 | $0.3981 | 0 | $0.0000 | 189.4 | 199.7 |
| all: design | 17 | 253,390 | 48,004 | $0.9868 | 0 | $0.0000 | 298.8 | 315.9 |
| all: run | 7 | 44,275 | 3,881 | $0.1274 | 0 | $0.0000 | 26.6 | 37.2 |
| **Total** | 30 | 327,597 | 85,704 | $1.5122 | 0 | $0.0000 | 514.8 | 552.8 |

## Phase 4: a finished run of three different processes

| Case | Criterion |
|---|---|
| triage | **not met** |
| refund | met |
| unseen | **not met** |

## Limits of this benchmark

- One attempt per case. Another attempt could end differently.
- One person scored, and also acted as the owner.
- The author of cases 3 to 5 knew the prompts. Triage was used during development. Only `unseen` was unknown to whoever wrote the prompts.
- Code compares words and IDs. It cannot tell whether a statement follows from its quote.
- Costs are estimates from list prices. An invoice can differ, and the admission limit cannot stop a task in progress.
- The drafts between two revisions of one design are not shown by the API and not kept here.
