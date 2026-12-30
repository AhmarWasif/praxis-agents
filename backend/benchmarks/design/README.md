# Design benchmark

Eight processes, each designed once by the real product. `RULES.md` holds the frozen rules: read it first. All commands run from `backend/` with the virtual environment active.

| Path | Contents |
|---|---|
| `cases/` | Frozen inputs, expected outcomes and prepared answers |
| `template/` | How to prepare a held-out case |
| `freeze/` | Two manifests for each benchmark |
| `results/02/` | Log, saved replies, assessments and report. Never replaced |
| `results/01/` | The first benchmark. Its code is at the tag `benchmark-01`: use a separate checkout to score it or to rebuild its report |

## Before anything is paid

```bash
python -m benchmarks.design.freeze check            # the cases that exist
python -m benchmarks.design.freeze implementation   # then commit freeze/
# now add cases/held_out_1/ and held_out_2/ (see template/README.md); commit
python -m benchmarks.design.freeze check
python -m benchmarks.design.freeze dataset          # then commit freeze/
```

Any later change to `praxis/`, the migrations, the benchmark code, the rules or the cases stops every paid step.

## Running (needs credentials, costs money)

Stop the normal API and workers first, so that nothing else spends at the same time.

```bash
set -a; source .env; set +a
python -m benchmarks.design.run setup               # free: its own schema
python -m benchmarks.design.run extract triage      # PAID
python -m benchmarks.design.run resolve triage [decisions.json]
python -m benchmarks.design.run design triage       # PAID
python -m benchmarks.design.run run triage input.json   # PAID, only if ready
python -m benchmarks.design.run close triage "Reason"
python -m benchmarks.design.run status              # free, any time
```

- **The brief to answer** is in the newest file of `results/02/steps/`, under `brief`.
- **`decisions.json`** holds the prepared words and the numbers this brief happens to use:

  ```json
  [{"answer": "W1", "decision": {"text": "exactly the prepared text", "withdraws": ["N3"]}}]
  ```

  In an owner round, leave out `answer` and write freely. If one decision settles several questions, name the others: `"question_id": "Q1", "also_answers": ["Q4"]`.
- **`input.json`** uses the design's own field names: `{"issue_number": 31}`.
- **Rebuilding the report later:** `report` needs the frozen code. Once `praxis/` has changed, check out the commit of the benchmark first.
- **After a crash:** `run recover`. It ends the step and repeats no model call. Only a job that no worker had started is carried out.

## Scoring and report (free)

```bash
python -m benchmarks.design.assess sheet triage first_pass
# read results/02/sheets/triage-first_pass.md, fill in the .json beside it
python -m benchmarks.design.assess submit benchmarks/design/results/02/sheets/triage-first_pass.json
python -m benchmarks.design.run reconcile           # needs the database
python -m benchmarks.design.report
```

**Score a blocked first pass before the first owner round.** A ready design is scored after its run, once the case is closed.

**The opinion of a model** has its own command and folder, `submit-model` and `model_assessments/`. The file holds `case`, `phase`, `model`, `scores` and `observations`. It counts in no verdict.

In an owner-assisted sheet, a finding of an earlier round is named with its round, and needs a word on whether it is settled:

```json
"ambiguities": {"A1": ["round-0:F1"]},
"resolutions": {"A1": {"resolved": true, "reason": "Rule R21 covers it."}}
```

## Isolation

- **Own schema:** `praxis_benchmark_02`. The `praxis` schema is never selected.
- **No server:** the API runs inside the command, without a port and with a random token.
- **Sandbox only:** the GitHub connector is never built and its token never read. Live mode is refused, and there is no tool that writes.
- **One job:** the worker stops if any other job is open in the schema.

It uses the same database login as the product. The separation is by schema, not by permission.
