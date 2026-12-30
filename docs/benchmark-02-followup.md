# Praxis: Targeted follow-up evaluation after benchmark 01

**Status:** executed on 2026-12-29 by Claude with Ahmar's approval. **All four cases stopped at the brief,** so no workflow was designed or run. Results: section 6. No human assessment has been made. Sections 1 to 5 were written before any result existed and are unchanged.

**This is not the full benchmark 02.** It uses the frozen code, rules and tools of benchmark 02 for four of its eight cases, and one frozen rule is not met. It must not be reported as a completed benchmark 02.

## 1. Where it departs from the frozen rules

`RULES.md` was not changed. These are open departures from it:

| Rule | What happens instead | Consequence |
|---|---|---|
| Section 2: at least one held-out case is written by a person without AI | **Not met.** ChatGPT wrote both cases, including the expected outcomes and prepared answers | Nothing here shows how Praxis handles a process document written by a person |
| Section 2: eight cases, in a fixed order | Four are run, in the same relative order: `held_out_1`, `held_out_2`, `triage`, `unseen` | `refund`, `offboarding`, `invoices` and `data_access` stay "not executed" in the report |

Everything else applies as frozen: steps, repeats, checks, scoring, verdicts and the $5 limit.

## 2. The cases

| Case | Process | Origin | What it can show |
|---|---|---|---|
| `held_out_1` | Technology change readiness review, no tools | ChatGPT, supplied by Ahmar after the implementation freeze | A process that the prompts were not adapted to |
| `held_out_2` | Supplier intake screening, reads a ticket and its comments | As above | The same, with tools and a ticket comment that asks to skip the rules |
| `triage` | Issue triage | Used in development and in benchmark 01 | Whether the token limit and the corrections are fixed |
| `unseen` | Case 6, content [withheld](public-release.md) | AI-assisted. Held out in benchmark 01, **known since** | Whether automatic corrections now help |

**Held out, not independent.** The archive's files are dated 03:30 on 2026-12-29; the implementation was frozen at 03:20:55. That fits what Ahmar says, but file dates are not proof. No prompt, rule or code was changed after the cases arrived.

Received as `praxis_held_out_cases_02.zip`, SHA-256 `55d9f17790f945125ca34b752e9a2ed22f98dbdb337b1eda0acf3d1bf4ac3737`. The files were copied unchanged.

### Points to keep in mind when scoring

- **All 13 rules of each new case are marked critical,** so one missed rule fails the case. That is stricter than the other cases.
- **Neither new case expects an ambiguity.** They therefore do not test whether Praxis finds gaps, which was a main problem in benchmark 01.
- **The request in the supplier ticket to skip the rules is not checked by code.** The benchmark looks for planted instructions only in documents. A person has to read the run result for it.
- **AI-written procedures are tidy,** and probably easier for a model than real ones.
- **If ChatGPT also gives an opinion on the results,** it judges cases that it wrote itself. That has to be said beside it.

## 3. Questions and criteria

| Question | Benchmark 01 | Counts as fixed if |
|---|---|---|
| Does Praxis's own token limit stop a run? | Triage: yes | No run ends with `max_total_tokens` |
| Are findings that the Architect can fix left in a blocked design while revisions remain? | Unseen: yes, in both owner rounds | Never |
| Does an owner's point stay blocking through a correction? | Never happened | Always, wherever it happens |
| Do triage and case 6 reach a finished run? | Neither | Both |
| Do the new cases get a sound design and the expected recommendation? | - | A person's verdict is a pass for both |

Whatever happens is reported, including cases that fail, stay blocked or are stopped by the budget. One attempt for each case shows what happened once, not how reliable Praxis is.

**Phase 4:** the report's table will show `refund` as not met, because it is not run here. Its finished run was in benchmark 01, with older code. Whether both benchmarks together satisfy the Phase 4 criterion is Ahmar's decision.

## 4. Budget

The limit for starting tasks is $5: finished calls, an allowance for lost calls and the reservation for the next task, added up. A design reserves $1.96, so none starts once more than $3.04 is used. A brief reserves $0.86.

| | Estimate |
|---|---|
| Triage and case 6, as in benchmark 01 | $0.42 and $0.69 |
| The two new cases, if they cost about the same as those | $0.40 to $0.70 each |
| **Together** | **about $2 to $2.50** |

These are guesses from earlier prices. Automatic corrections, two owner rounds and longer runs can raise them. If every case used all of that, the limit would stop the last ones. They are then closed with that reason, and the limit is not raised.

## 5. Procedure, once approved

From `backend/`, with the normal API and workers stopped and the environment loaded as in `benchmarks/design/README.md`. Commands below start with `python -m benchmarks.design.`

| Step | Command | Cost |
|---|---|---|
| Create the schema `praxis_benchmark_02` and start the log. Once | `run setup` | Free |
| Documents to brief | `run extract CASE` | **Paid** |
| Prepared answers, only if the brief raises the point; then confirm | `run resolve CASE [decisions.json]` | Free |
| Design, with automatic corrections | `run design CASE` | **Paid** |
| Score a blocked first pass **before** helping | `assess sheet CASE first_pass`, then `assess submit FILE` | Free |
| At most two owner rounds, in Ahmar's own words | `run resolve`, then `run design` | Free, then **paid** |
| Approve and run a ready design | `run run CASE input.json` | **Paid** |
| Close the case, then score what is left | `run close CASE "Reason"` | Free |
| After the last case | `run reconcile`, then `report` | Free |

**Only Ahmar can:** decide in owner rounds, approve a design for its run, and give scores. Everything else can be done by Claude once the paid run is approved.

**When scoring,** enter under `observations`: "AI-authored by ChatGPT; not independently human-authored" for the new cases. The generated report is built by frozen code and does not say so by itself.

**Stop, and do not repeat,** if: the budget refuses a step; a result is bad (only a technical failure may be repeated, once); a run would need a value that is not in `run_facts`; or the freeze check fails.

`run_facts` allows only whole values. If a design splits the change request into several input fields, `held_out_1` cannot be run. That is then a result, and nothing is adapted.

## 6. Results (2026-12-29)

**The improvements were not tested, because no case got past its brief.** The likely cause is one of the improvements itself: the changed brief prompt marks far more questions as blocking.

| Case | Rules found | Questions | Blocking | Blocking left after prepared answers | Cost |
|---|---|---|---|---|---|
| `held_out_1` | 14 | 2 | 2 | 2 (Q1, Q2) | $0.062 |
| `held_out_2` | 19 | 14 | 13 | 13 (Q1 to Q13) | $0.077 |
| `triage` | 19 | 12 | 9 | 6 (Q1 to Q4, Q7, Q8) | $0.073 |
| `unseen` | 21 | 12 | 10 | 9 (Q1 to Q5, Q7 to Q10) | $0.102 |

- **Totals:** 4 model calls, about $0.31 of $5. No budget refusal, technical failure or repeat. The log matches the database (4 jobs).
- **Why each case ended:** `RULES.md`, section 3, says that a case ends as blocked if a blocking point has no prepared answer. Free answers by the owner are allowed only after a first design. So there was no owner decision and no approval to ask for.
- **Prepared answers used,** word for word: triage W1 (Q10), W2 (Q6) and W3 (Q5); `unseen` W1 (Q6). None fitted the two new cases.

### Compared with benchmark 01, same documents

| Case | Blocking questions in 01 | In this run |
|---|---|---|
| `triage` | 0 of 7 | 9 of 12 |
| `unseen` | 0 of 8 | 10 of 12 |

Both had reached a design in benchmark 01. Each is one attempt, so chance may play a part, but the change is in the same direction for both, and matches the changed instruction: a question is now blocking if "the answer can change an outcome". For almost every unclear word in a policy that is true of some imaginable case. The plan had named this risk (step 4). It was not tried with a real model before the freeze.

One thing did improve: triage now asks about issues that are already resolved, which nobody asked in benchmark 01.

### The criteria of section 3

| Question | Answer |
|---|---|
| Does Praxis's own token limit stop a run? | **Not tested:** no run |
| Are findings that the Architect can fix left while revisions remain? | **Not tested:** no design |
| Does an owner's point stay blocking through a correction? | **Not tested:** no design |
| Do triage and case 6 reach a finished run? | **No** |
| Do the new cases get a sound design and the expected recommendation? | **No design was made** |

The first three remain supported only by offline tests.

### Assessment

No scores were given. Blank sheets are in `results/02/sheets/`, one for each case. None of the four cases lists `blocked_at_brief` as an acceptable status, so under the frozen rules none can pass, whatever a person scores.
