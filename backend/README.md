# Praxis Backend

The Python side of Praxis: the API (`praxis.main`), the background worker
(`praxis.worker`), the public scripted demo (`demo.main`) and the evaluations.

- **Results and what they do not show:** the main [README](../README.md) and `../docs/decision-log.md`.
- **Hosting:** `../docs/deployment-plan.md`. The hosted worker is disabled; see `../docs/owner-worker.md`.

## Prerequisites
- Python 3.14 (`python3.14 --version`)

## Setup

From this `backend/` directory:

```bash
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

We invoke tools as `python -m <tool>` so they always run against this venv's
interpreter rather than any system-wide install.

## Run the server

```bash
python -m praxis.main
```

It listens on `127.0.0.1` only. `/health` works without any settings; the run
endpoints are described under "Run API".

Then:
- `curl http://127.0.0.1:8000/health` → `{"status":"ok"}`
- Open `http://127.0.0.1:8000/docs` for FastAPI's auto-generated API docs.

## Run the tests

```bash
python -m pytest
```

Tests run in-process — no server needs to be running. For the workflow
contracts only: `python -m pytest tests/workflow -v`.

These never reach a real service: live and database tests are deselected, and any
attempt to open a network connection fails the test.

## Live tests (paid)

`tests/live/test_live_triage.py` runs both triage workflows on the real Claude and
GitHub APIs. The design tests are separate: see "Workflow design". All need `-m live` **and** `PRAXIS_RUN_LIVE_TESTS=1`; either alone runs nothing.

1. In a private test repository, open an issue. Put a made-up code in its body
   and a different one in a comment, each only in that place. For example, body:
   `Export fails for every user with ERR-<random>.` Comment: `All exports are
   blocked. Tracked as INC-<random>.` Codes are 8 to 40 letters, digits or
   hyphens.
2. Copy `.env.example` to `.env` and fill in the Claude, GitHub and live-test
   values.
3. Run one workflow first, then both:

```bash
set -a; source .env; set +a
PRAXIS_RUN_LIVE_TESTS=1 python -m pytest tests/live/test_live_triage.py -m live -s -k sequential
PRAXIS_RUN_LIVE_TESTS=1 python -m pytest tests/live/test_live_triage.py -m live -s
```

Each test first checks the issue with two free GitHub reads, so a badly prepared
issue fails before any Claude call. It then checks that each code first reached a
model inside the expected tool result, was reported with that result cited, and
arrived unchanged in the final output. The codes are used only for these checks.

Observed on 2026-12-27, one run each: sequential passed in 9.4 s at an estimated
$0.0279; coordinated passed in 18 s at an estimated $0.0591, including one
evidence reference by `impact_assessor` that was rejected (`unknown_evidence`) and
then corrected. One run each shows
that the integration works, not how reliable it is or how good the decisions
are. Details and limitations: `../docs/decision-log.md`.

Expect results to vary. At Sonnet 5.6 prices, both tests together should cost at
most about $1.00. That is an estimate, not a guarantee; see "Two kinds of limit". A failure can mean the
model did badly rather than that the code is broken: read the printed summary.

## Database (`praxis/db/`)

| Module | Contents |
|---|---|
| `connection.py` | Opens a connection with verified TLS; hides database error text |
| `migrate.py` | Applies `migrations/*.sql` in order, once each |
| `store.py` | `PostgresRunStore`: the `RunStore` interface on PostgreSQL |
| `projects.py` | Projects, documents and source sets; one change to a project at a time |
| `designs.py` | Design tasks and briefs, as the API uses them |
| `design_queue.py` | Design tasks, as a worker and an operator use them |
| `queue.py` | Claiming a job; listing, `interrupt`, `resume`, `reconcile` and `fail` for stuck runs |
| `approvals.py` | The owner's decision about a write, and approvals that run out |
| `actions.py` | Keeps approvals and action records in step with each saved run |
| `effects.py` | What the sandbox was made to write |

> **Local development only.** `PRAXIS_DATABASE_URL` is the Supabase project's
> administrator login. Before any public deployment, both of these are
> **mandatory**: a restricted database role that can only read and write the
> tables it needs, and real user authentication with ownership checks (which also
> replaces the shared API token).

### Set up Supabase

1. At supabase.com/dashboard, create a Free project near you. Use the generated
   password and keep it in a password manager.
2. In its security options, turn off the Data API, or at least "Automatically
   expose new tables". Praxis does not use it.
3. Under **Database Settings → SSL Configuration**, enforce SSL and download the CA
   certificate to a folder outside this repository.
4. Under **Connect → Session pooler**, copy the string (port 5432). Do not use the
   transaction pooler (6543): it loses the schema setting between statements.
5. Put both values in `.env`, as shown in `.env.example`. Then:

```bash
set -a; source .env; set +a
PRAXIS_RUN_DATABASE_TESTS=1 python -m pytest -m database   # throwaway schema
python -m praxis.db.migrate                                # the real one
```

The tests cost nothing: they use the fake model and sandbox tools. They need
`-m database` **and** `PRAXIS_RUN_DATABASE_TESTS=1`. Each run creates one schema
named `praxis_test_` plus 16 random hex digits and drops only that one. If a run is
killed, its schema stays behind and can be dropped by hand.

Observed on 2026-12-27 and 2026-12-28 against the Supabase development project:

| Milestone | Check | Result |
|---|---|---|
| 3.5a | Database tests | 24 passed, 416 deselected, 1 warning in 49.14 s |
| 3.5a | `python -m praxis.db.migrate` | `applied: 0001_run_state.sql` |
| 3.5b | Database and process tests | 33 passed, 524 deselected, 1 warning in 97.12 s |
| 4.4a-1 | Database and process tests | 49 passed, 970 deselected, 1 warning in 128.89 s |
| 4.4a-1 | `python -m praxis.db.migrate`, twice | `0002` applied, then `already up to date` |
| 4.4a-2 | Database and process tests | 88 passed, 1,018 deselected, 1 warning in 285.60 s |
| 4.4a-2 | `python -m praxis.db.migrate`, twice | `0003` applied, then up to date |
| 4.4a-3 | Database and process tests | 126 passed, 1,075 deselected, 1 warning in 695.78 s |
| 4.4a-3 | `python -m praxis.db.migrate` | `0004` applied |
| 4.4a-4 | Database and process tests | 140 passed, 1,192 deselected, 1 warning in 852.23 s |
| 4.4a-4 | `python -m praxis.db.migrate`, twice | `0005` applied, then `already up to date` |
| 5.1, 5.2 | Database and process tests, in parallel parts | 179 passed |
| 5.1, 5.2 | `python -m praxis.db.migrate`, twice | `0006` applied, then `already up to date` |
| 5.2b | Database and process tests, in parallel parts | 188 passed |
| 5.2b | `python -m praxis.db.migrate`, twice | `0007` applied, then `already up to date` |
| 6.5 to 6.7 | Database and process tests, in parallel parts | 225 passed |
| 6.5 to 6.7 | Migration, twice, after a verified backup | `0008` applied, then nothing to do |

Running `migrate` again should print `already up to date`. **Never edit an applied
migration,** not even a comment: its checksum would no longer match and the runner
would refuse. Add the next number, `0009_*.sql`, instead. What these tests do and do not show:
`../docs/decision-log.md`.

### How a run is stored

- **A checkpoint is the whole `RunState`, committed.** Another process can continue
  from it. Whatever happened after the last commit is lost in a crash.
- **Every save is one transaction:** lock the job row and check the claim token,
  write the state, append the events, and close the job if the run ended.
- **Claiming takes one job, atomically,** and commits at once. No transaction is
  open during a model or tool call.
- **A run has at most one active job.** Recovery revokes the claim under the same
  lock that saves use, so a worker that wakes up later gets `ClaimLost`. It may
  still finish the one call it was in, but it can save nothing and start nothing.
- **The database refuses changes** to workflow snapshots, events, and a run's
  workflow, model settings and tool scope.
- **Checkpoints are private.** They hold tool results and, during a step, Claude's
  continuation data. Events hold neither.

### After an interruption

**Praxis does not detect crashes.** A run whose worker died still says `running`,
exactly like one whose worker is slow. An operator checks and decides:

```bash
python -m praxis.recover list
python -m praxis.recover interrupt RUN_ID   # take the run from its worker
python -m praxis.recover resume RUN_ID      # queue it again, or:
python -m praxis.recover fail RUN_ID        # end it for good
python -m praxis.recover reconcile RUN_ID   # only for an approved write: settle it
python -m praxis.recover recheck RUN_ID     # look again for a write that stayed unknown
```

`interrupt` refuses if the worker was active in the last 15 minutes. Add `--force`
once you have checked that the process is gone. If you are wrong, the worker can
save nothing more, but a call it is making right now still goes ahead.

| Stopped | On resume |
|---|---|
| Before the first save | Starts from the beginning |
| Between calls | Continues. Finished tool calls are not repeated |
| During a model call, or before its reply was acted on | Asks the same role again, as a new counted call |
| During a tool call that reads | **Refused.** The run can only be marked failed |
| While waiting for the owner | Nothing was interrupted: no worker holds the run |
| During an approved write | **Refused.** Use `reconcile` (see "Approving a write") |

Budgets are not refilled. This is not exactly-once execution.

`reconcile` settles an approved write and queues the run. **It never sends the write
again,** and it has no `--force`. It needs the same `PRAXIS_TOOL_MODE` as the run.

| What is known | Recorded as |
|---|---|
| The effect is there | `performed` |
| The worker itself recorded that it did not send | `not_sent` |
| Not there, and the sending process still exists, perhaps suspended | **Refused** |
| Not there, and it cannot be checked whether that process is gone | **Refused** |
| Not there, 15 minutes after `reconcile` first found the process gone | `not_observed` |

**`not_observed` does not mean that it never happened.** The role is told that the outcome
is unknown and that a person has to check; it cannot propose the same action again in that
run. If you do not want to wait, `fail` ends the run and the write stays `uncertain`.

`recheck` looks again for writes that stayed unknown, also after their run has ended.
`list` names those runs. A write that is found is recorded with the run's status at that
time. The run itself is not changed.

The process check works only on macOS and on the computer that was sending. Anywhere
else, such writes stay unknown.

**Design tasks are different: they never resume.** `list` shows them too, and

```bash
python -m praxis.recover interrupt-design TASK_ID
```

ends one for good, whether it waits in the queue or its worker is gone. It has the
same 15-minute check and `--force`. The owner may then ask for a new task.

### Usage we could not measure

A model call may be processed and billed although its reply never reaches us: it
timed out, the connection dropped, or the worker died. All are treated alike. The
call is counted in `unmeasured_calls` and `unpriced_calls`, and its tokens are
charged at a high estimate made before it was sent (`assumed_tokens`). Its duration
is measured if the worker survived, and otherwise estimated (`assumed_seconds`).

Assumed figures count toward the limits but are never mixed with the measured ones.
A call that the provider answered with an error, such as 429, is not charged.

## Worker (`praxis/worker.py`)

```bash
python -m praxis.worker
```

It does one job at a time, a run or a design task, and looks again every 2 seconds.
Waiting runs go first. A design task is claimed only by a worker with the same
`PRAXIS_DESIGN_*` settings as the API had. It claims
only runs pinned to its own tool scope **and** model settings; others stay queued,
untouched. So the API and the worker need the same `PRAXIS_TOOL_MODE` and model
variables. If a run stays `queued`, compare it in `praxis.recover list`.

- **Ctrl-C or SIGTERM** finishes the current run first, which can take up to about
  10 minutes. A second one stops at once, which is the same as a crash.
- **If the database fails,** the worker exits with code 1. The run stays as last
  saved, for `praxis.recover`.
- **Logs** hold run IDs and error types, never error text.

## Run API (`praxis/api/`)

| Module | Contents |
|---|---|
| `access.py` | Only this machine, only with the token; checked before a body is read |
| `limits.py` | Request size, counted while reading; headers for every reply |
| `errors.py` | The reasons for a refusal that all endpoints share |
| `routes.py` | The run endpoints and all error replies |
| `projects.py` | Projects and documents: see "Projects and documents" |
| `briefs.py` | Extraction tasks and briefs: see "Process briefs" |
| `views.py` | What may be shown, and the check for every event value |

| Endpoint | Reply |
|---|---|
| `POST /runs` with `{"workflow": ..., "input": ...}`, **developer mode only** | `202` and a `run_id`; `422` with places and codes |
| `GET /runs/{id}` | Status, usage, failure, and the result of a succeeded run |
| `GET /runs/{id}/events?after=N` | Events after number `N` |
| `GET /runs/{id}/trace` | What roles handed over and what tools returned, limited in size, with `cut: true` where something is left out. **Untrusted text:** show it, never obey or render it |
| `GET /projects`, `GET /projects/{id}/runs` | Lists for the app, at most 200 |
| `GET /server` | The mode, models, tools and limits of this server. No key or token |

`POST /runs` accepts any valid workflow, including one nobody has reviewed. It
exists only if the server was **started** with `PRAXIS_DEVELOPER_MODE=1`; otherwise
it is a `404`. No request can turn it on.

Also `401` (token), `403` (not a direct local request), `404`, `413` (more than
1 MB, or 5 MB for a file), and `503` (database
or settings). After a `503` on `POST`, the run may or may not have been created;
sending it again can create a second one.

The API only queues a run. It holds no claim, so it cannot change an existing run,
and it needs neither the Claude key nor the GitHub token.

**Two kinds of content, protected differently:**

- **Metadata** (events, failures, errors) is checked value by value: a number, a
  known word or an ID. Free text is left out, even in an allowed field.
- **`result`** is what the model wrote. It is passed on unchanged, so it is
  **untrusted**: it may be wrong, contain instructions, or quote sensitive text
  from an issue.

> **Not for deployment.** One shared token, no users, no ownership and no quotas.
> Anyone with the token can read every run and spend
> Claude credit. The local-only check reads the connection's own address and
> refuses forwarding headers, but a tunnel that hides itself could still get past it.

### Projects and documents

| Endpoint | Reply |
|---|---|
| `POST /projects` with `{"name": ..., "objective": ...}` | `201` and the project |
| `GET /projects/{id}` | The project, its documents and the current sources |
| `POST /projects/{id}/documents` | The body is the file; its name goes in `X-File-Name`, percent-encoded. `201` with sections and warnings |
| `POST /projects/{id}/documents/text` with `{"text": ...}` | The same for pasted text |
| `GET /projects/{id}/documents/{id}` | One document's sections and warnings |
| `PUT /projects/{id}/sources` with `{"document_ids": [...], "expected_revision": n}` | Chooses and orders the documents to use |

- **Sources** are the ordered documents in use. Every change adds a revision; none is
  ever edited. `409 stale_sources` means that they changed since you looked.
- **Refusals** hold a code and a fixed sentence, never text from the document.
- `sections`, names and objectives are **untrusted text**.
- Only one document is read at a time; another upload gets `503 busy`.
- **Nothing can be deleted yet, so store nonconfidential documents only.** The
  original files are kept in PostgreSQL and never sent back.

These endpoints need migration `0002` (applied to the development project on
2026-12-27).

### Process briefs

| Endpoint | Reply |
|---|---|
| `POST /projects/{id}/briefs` with `{"sources_revision": n, "last_task_id": null}` | `202` and a `task_id`; a worker extracts the brief |
| `GET /projects/{id}/briefs` | The last task and every brief, without content |
| `GET /design-tasks/{id}`, `.../events?after=N` | Status, usage, failure code; every model call |
| `GET /briefs/{id}` | The brief, notes, what blocks a confirmation, whether it still counts |
| `POST /briefs/{id}/decisions` with `{"expected_sha256": ..., "decisions": [...]}` | `201` and the next revision |
| `POST /briefs/{id}/confirm` with `{"expected_sha256": ...}` | Confirms exactly that revision |

They need migration `0003` (applied to the development project). So does everything
that changes a project's documents.

**Changing a brief.** Each decision has your reason in `text` and makes a new,
unconfirmed revision. Earlier ones stay as they were. Besides answering a question,
a decision can hold:

| Part | Effect |
|---|---|
| `withdraws`, `applies_when`, `adds`, `adds_needs` | Take out, narrow or add rules and needs |
| `restores` | A withdrawn rule or need applies again, with its number and quotes |
| `corrects` | Replaces the `summary`, `steps`, `inputs`, `outputs` or `assumptions` |

- **Your text is marked.** A step, input or output you wrote or changed has an
  `owner_decision`; for the rest see `summary_owner_decision` and `owner_assumptions`.
  Without a mark, the text is as extracted. An entry you send back unchanged stays so.
- **A list in `corrects` replaces the whole list.** Every section it names must exist.
- **Rules are never reworded and quotes never entered by hand.** Withdraw the rule and
  add yours; it is then recorded as your decision.

**No second bill by accident.** A request names the last task you saw (`null` for
none). A copy of it gets `409`: `design_task_active` while the task is unfinished,
`stale_task` once it has ended, however long ago. One project has at most one active
task, and until it ends its documents, decisions and confirmations cannot change.

**When a confirmation counts** (`confirmation_valid`). All of these must hold:

1. There is no newer brief in the project.
2. The documents in use have the brief's fingerprint: same content, order and extractor.
3. Every quote and section the brief refers to is found in them.

If the documents change, it stops counting. If exactly the same ones are restored, it
counts again at once, with its first date. File names do not matter. A newer brief,
from a decision or another extraction, ends it for good. Asking for an extraction does
not: only its success makes a newer brief.

**Retries and crashes are different things:**

- **Inside a healthy task,** the worker may repeat a failed call or ask for a
  correction: at most 3 calls in all, and never after a requested wait of more than
  5 minutes. Each one is recorded.
- **After a crash, nothing is repeated or resumed.** PostgreSQL refuses to queue a task
  twice or to change one that has ended.

**Usage is calculated from the call records.** Each call is saved as started, with a
high estimate, before it is sent, and as ended afterwards. It counts as measured or as
estimated, never both. `cost_is_complete` is false if a call may cost more than shown.

**What remains uncertain:** a claim can be revoked after "started" was saved and before
the request leaves. That call may still be made and billed. It is counted, but its
result is lost. This is not exactly-once execution.

### Try a real extraction (paid, optional)

Only after migration `0003` is applied. One short made-up document: expect a few
cents. The budget allows three calls; at the limits it stays under about $1. Both are
estimates. With `.env` loaded as below, in every terminal, from `backend/`:

```bash
python -m praxis.recover list     # first: nothing else should be waiting
python -m praxis.main             # terminal 1
python -m praxis.worker           # terminal 2
```

```bash
# terminal 3
API=http://127.0.0.1:8000; AUTH="Authorization: Bearer $PRAXIS_API_TOKEN"
JSON='Content-Type: application/json'
field() { python -c "import json,sys; print(json.load(sys.stdin)$1)"; }
python -c 'from tests.design.processes import TRAVEL; print(TRAVEL.document, end="")' > /tmp/praxis-travel.md

P=$(curl -s -H "$AUTH" -H "$JSON" $API/projects \
  -d '{"name": "Travel", "objective": "Decide who must rule on a conference travel request."}' | field "['id']")
curl -s -H "$AUTH" -H 'X-File-Name: travel.md' --data-binary @/tmp/praxis-travel.md $API/projects/$P/documents | python -m json.tool
T=$(curl -s -H "$AUTH" -H "$JSON" $API/projects/$P/briefs -d '{"sources_revision": 1, "last_task_id": null}' | field "['task_id']")

curl -s -H "$AUTH" $API/design-tasks/$T | python -m json.tool          # repeat until it has ended
curl -s -H "$AUTH" $API/design-tasks/$T/events | python -m json.tool
B=$(curl -s -H "$AUTH" $API/design-tasks/$T | field "['brief_id']")
curl -s -H "$AUTH" $API/briefs/$B | python -m json.tool

# The same request again: 409 stale_task, and no second task
curl -s -H "$AUTH" -H "$JSON" $API/projects/$P/briefs -d '{"sources_revision": 1, "last_task_id": null}'
```

The document contradicts itself on the deadline (30 or 14 days). A good brief reports
that as a blocking question. One run shows that the parts work together, not how good
extraction is.

Observed once, with another document (a PDF of an issue triage process): 1 call, 5,034
input and 5,993 output tokens, an estimated $0.069998, 34.05 s end to end. The repeated
request got `409 stale_task`. What the brief contained, and two points for the
evaluation: `../docs/decision-log.md`.

### Workflow versions, approval and runs

| Endpoint | Reply |
|---|---|
| `POST /briefs/{id}/designs` with `{"expected_sha256": ..., "last_task_id": ..., "acknowledged_question_ids": [...]}` | `202` and a `task_id`; a worker designs and reviews |
| `GET /projects/{id}/workflow-versions` | Every version, without content |
| `GET /workflow-versions/{id}` | The workflow, review, blockers, what to accept, and why it cannot be approved or run now |
| `POST /workflow-versions/{id}/approve` with `{"expected_draft_sha256": ..., "accepted_need_ids": [...]}` | Approves exactly that design |
| `POST /workflow-versions/{id}/runs` with `{"request_id": "<new UUID>", "input": {...}}` | `202` and a `run_id` |
| `GET /workflow-versions/{id}/runs` | Its runs; each stays readable at `GET /runs/{id}` |

They need migration `0004` (applied to the development project). **So does the
worker:** without it, the worker stops at its first job. Stop the API and every worker
before applying it.

**Approving a design permits no external action.** Each write needs its own approval
while the run is going on (see "Approving a write").

**A generated workflow may ask for changes (5.4),** in the sandbox only. In live mode
neither the Architect nor a role has a write tool. Four things have to happen, and none
replaces another:

1. The confirmed brief contains a need to change something.
2. The design covers that need with a write tool, granted to a role. Code refuses a write
   tool for a need that is only information.
3. You approve the design and name every such need (`write_requests` in the version).
4. You approve each exact label or comment while the run waits.

A run can ask at most 3 times (`MAX_WRITE_REQUESTS`); rejected requests count. The limit
is in the code and neither a model nor a workflow can change it.

**Open questions.** A design request must name exactly the open, nonblocking questions of
the brief. That records your choice. It answers nothing, neither model is told, and the
Reviewer can still block the design because of one of them.

**A design task that `succeeded` made a version, not necessarily a good one.** Its
`readiness` is `unreviewed`, `blocked` or `ready_for_owner_review`; only the last can be
approved. Architect and Reviewer share one budget: 8 calls, 2 revisions, 400,000 tokens
and 30 minutes.

**To approve,** all of these must hold: it is the latest version; no design task is active;
the brief's confirmation still counts; the server's tools and limits are exactly those of
the design; the stored record passes every check again; the draft hash is the one you name;
and you accept every `recommend_only` need and every need in `write_requests`, no more
and no less.

**What stops new runs of an approved version:**

| Change after approval | New runs |
|---|---|
| Documents changed, or a newer brief | Refused; exactly the same documents restored: allowed again |
| A newer version was approved | Refused: `version_superseded` |
| A redesign failed, is blocked, or is not approved yet | Allowed |
| One of its own tools changed or was removed | Refused: `workflow_incompatible` |
| A platform limit is now below what it needs | Refused: `workflow_incompatible` |
| An unrelated tool was added, or a limit raised | Allowed |

**A queued run** keeps its own copy of the workflow. Changed documents, briefs and versions
never stop it. The worker does check its tools and limits again just before it begins or
resumes. If one changed, the run ends as `failed` with `tool_changed`, `limit_lowered` or
`workflow_refused`, before any model call. A tool is compared by its declaration, not by
the code behind it.

### Editing a workflow

| Endpoint | Reply |
|---|---|
| `POST /workflow-versions/{id}/edits/check` | Free: the resulting workflow, gaps, notes and known blockers, or `422` with what is wrong. Saves nothing |
| `POST /workflow-versions/{id}/edits` | `202` and a `task_id`; a worker lets the Reviewer check it |

```json
{"expected_draft_sha256": "...", "brief_id": "...", "expected_brief_sha256": "...",
 "last_task_id": "...", "acknowledged_question_ids": ["Q1"],
 "proposal": {}, "limits": null, "answers": []}
```

They need migration `0005` (applied to the development project). **So does everything that
reads a design task,** including the worker. Stop the API and every worker before applying
it. No real model has reviewed an edited workflow yet.

- **Copy `proposal` from `GET /workflow-versions/{id}`, change it and send all of it.**
  Requirements, the objective, scope decisions and approval rules come from the brief and
  the server and cannot be sent. `limits` is optional, between the workflow's minimum and
  the platform's caps.
- **Only the latest version can be edited.** `brief_id` may be a newer confirmed brief of
  the same extraction. After another extraction, requirement numbers may mean other rules.
- **The check promises nothing.** The real request repeats every check under the project's
  lock.
- **The Architect takes no part.** The Reviewer gets at most 3 calls, 200,000 tokens and
  15 minutes. The result is a new version **without any approval**.
- **A review that failed** leaves an `unreviewed` version. The same edit can be sent again.

**What blocked the version before cannot just disappear:**

| Earlier blocker | What happens |
|---|---|
| Finding, same brief | The Reviewer must answer it (`asked_again`). "Resolved" needs a change code can see |
| Finding, earlier brief | The review is fresh. The finding stays in `earlier_findings` and blocks until you answer it |
| Need nothing covered | Blocks again, unless withdrawn or decided differently (`settled_needs`) |

An answer names the finding (`V2-F1` is finding F1 of version 2) and what settles it: positions in the brief's `decisions`
(from 1), or what changed in the design (`requirement_ids`, `need_ids`, `design_quotes`).

```json
{"finding": "V2-F1", "reason": "The new rule says who decides.", "decisions": [3]}
```

Code confirms that the decision was made after the finding and changes a rule or the scope,
or that the design changed there. **It cannot judge whether that settles the point. That is
your decision.** An answer counts only once the version it was given for has been reviewed.

**The approved version** can still start runs while an edit waits, is blocked or is not
approved yet, as long as its own brief, documents, tools and limits still count (see the
table above). A newer brief stops it. Queued runs always keep their own copy.

### Repeating a run request

**One request, one run.** Within a project, the same `request_id` with the same version and
input always returns the same run (`"created": false`), even if a new run would be refused
by then. With another version or input it gets `409 request_id_reused`. `POST /runs`
(developer mode) has no such protection and needs no approval.

### Try a real design (paid, optional)

Only after migration `0004` is applied, with a project that has a brief. Estimates: $0.15
to $0.60 for one design, about $2 at its limits, and a few cents for the run. Start the
API and a worker as above, and use the same `API`, `AUTH`, `JSON` and `field`.
`PRAXIS_TOOL_MODE` stays unset, so runs read made-up issues (numbers 12 and 13).

```bash
P=<project id>
curl -s -H "$AUTH" $API/projects/$P/briefs | python -m json.tool     # last task, latest brief
B=<latest brief id>
curl -s -H "$AUTH" $API/briefs/$B | python -m json.tool              # sha256 and questions

# Answer the questions that matter, in one request. This makes a new revision.
curl -s -H "$AUTH" -H "$JSON" $API/briefs/$B/decisions -d '{"expected_sha256": "<sha256>",
  "decisions": [{"question_id": "Q5", "text": "<your answer>"}]}' | python -m json.tool
B=<new brief id>
curl -s -H "$AUTH" -H "$JSON" $API/briefs/$B/confirm -d '{"expected_sha256": "<new sha256>"}'

# Paid. Name every question that is still open.
T=$(curl -s -H "$AUTH" -H "$JSON" $API/briefs/$B/designs -d '{"expected_sha256": "<new sha256>",
  "last_task_id": "<last task id>", "acknowledged_question_ids": ["Q1"]}' | field "['task_id']")
curl -s -H "$AUTH" $API/design-tasks/$T | python -m json.tool        # repeat until it has ended
V=$(curl -s -H "$AUTH" $API/design-tasks/$T | field "['version_id']")
curl -s -H "$AUTH" $API/workflow-versions/$V | python -m json.tool   # read it before approving

# Only if readiness is ready_for_owner_review. The run is paid too.
curl -s -H "$AUTH" -H "$JSON" $API/workflow-versions/$V/approve \
  -d '{"expected_draft_sha256": "<draft_sha256>", "accepted_need_ids": ["<need id>"]}'
curl -s -H "$AUTH" -H "$JSON" $API/workflow-versions/$V/runs \
  -d "{\"request_id\": \"$(uuidgen | tr A-Z a-z)\", \"input\": {\"<input field>\": 12}}"
```

A blocked design is a valid result, not a failed check. One run says nothing about how
good designs are in general.

Observed on 2026-12-28 with one fictional issue triage SOP: two designs were blocked, each
followed by an owner decision and a new design; the third was approved. They cost an
estimated $0.10 to $0.12 each. Its run on sandbox issue 12 succeeded in about 35 s at an
estimated $0.094944, more than the few cents expected above. Repeating the request
returned the same run. Details and one flaw in the result: `../docs/decision-log.md`.

### Try it with real Claude (paid)

This uses the made-up sandbox issues. A similar run in 3.4 cost about $0.03. Set
`PRAXIS_API_TOKEN` in `.env` first. In every terminal, from `backend/`:

```bash
source .venv/bin/activate; set -a; source .env; set +a
export PRAXIS_TOOL_MODE=sandbox
```

```bash
PRAXIS_DEVELOPER_MODE=1 python -m praxis.main      # terminal 1
python -m praxis.worker    # terminal 2
```

```bash
# terminal 3
python -c 'import json; print(json.dumps({"workflow": json.load(open("tests/workflow/fixtures/issue_triage.json")), "input": {"issue_number": 12}}))' > /tmp/praxis-run.json
AUTH="Authorization: Bearer $PRAXIS_API_TOKEN"
curl -s -H "$AUTH" -H 'Content-Type: application/json' -d @/tmp/praxis-run.json http://127.0.0.1:8000/runs
RUN=<run_id from the reply>
curl -s -H "$AUTH" http://127.0.0.1:8000/runs/$RUN | python -m json.tool
curl -s -H "$AUTH" "http://127.0.0.1:8000/runs/$RUN/events" | python -m json.tool
curl -s -w ' %{http_code}\n' http://127.0.0.1:8000/runs/$RUN     # no token: 401
```

Stop and restart both processes, then read the run again: nothing is lost.

Observed on 2026-12-27, one run: succeeded in about 12 s end to end at an estimated
$0.0245, with result and trace unchanged after the restart. One run shows that the
parts work together, not how reliable they are.

### Approving a write

A role may only *propose* a label or a comment. The run then stops with the status
`awaiting_approval`, holds no worker, and spends none of its time limit.

| Route | What it does |
|---|---|
| `GET /runs/{id}/approvals` | Everything this run asked for |
| `GET /approvals/{action_id}` | One action: exact arguments, repository, mode, workflow version, expiry, outcome |
| `POST /approvals/{action_id}/decision` with `{"decision": "approve", "expected_action_sha256": ...}` | Approves or rejects (`"reject"`) exactly that action |

- **The approval belongs to one action.** The hash covers the run, the workflow, the
  role, the tool, the repository, every argument and the expiry.
- **It is final and used once.** A second decision gets `409 already_decided`. The
  database uses up the approval in the same transaction that says "about to send".
- **It ends after 24 hours,** also if it was approved but not sent yet. The run then
  fails with `approval_expired` and writes nothing.
- **Everything is checked again right before sending:** permissions, scope, label list,
  hash and expiry, the last by the database's own clock.
- **After a rejection the run goes on without the write.** The same action cannot be
  proposed again in that run.
- **A write counts only once it was read back.** If it cannot be seen, the run becomes
  `interrupted` and waits for `reconcile`.
- **The worker asks once more right before sending** whether it still owns the run and said
  so less than 30 seconds ago. One that slept in between does not send, and records that.
- **`history` lists everything known about a write,** oldest first. The database writes it
  and refuses changes to it.
- **A comment ends with a marker,** `<!-- praxis-action:... -->`. It is a random ID, used
  to find the comment again, and part of the text you approve.

`status` says what happened to the permission, `outcome` what happened to the write.
`used` means that sending began, not that it worked.

**Limits.** For the server and the worker, only the sandbox can write; live mode reads. The
one exception is the tool under "Live write demonstration". There is no login: whoever holds the local API token is the owner. Labels must be on the server's
list (`DEMO_LABELS` in `tools/sandbox.py`). A label does not say who set it, so one that
was already there counts as performed.

Needs migration `0006` (applied to the development project). Stop the API and every worker before applying it. Without it the
worker stops at once.

It also needs migration `0007` (applied to the development project). Without it the worker
cannot send an approved write, and the approval routes and `praxis.recover list` fail.

### Live write demonstration

`python -m livewrite.run` writes to a **real** GitHub issue, after your approval. It was
used once, on 2026-12-29: `../docs/live-write-01.md`. All its scenarios are used up, so it
cannot write again as it is. It uses scripted replies (no model, no costs), the real
worker loop, approval API and database, and its own schema `praxis_live_01`.

| Limit | Enforced by |
|---|---|
| Off by default | `work` and the writer refuse without `PRAXIS_ALLOW_LIVE_WRITES=1` |
| One repository, one issue, listed labels | Fixed by `setup`; checked by every command and again by the writer |
| Two kinds of write | The code can only add a comment or labels. The token could do more |
| At most 3 writes | Attempts are counted in the database, before sending |
| One write per run, each scenario once | The workflow's limits and the log in `livewrite/results/` |
| No retry | Unclear answers are looked up with `recover reconcile` |

**Prepare it on GitHub:**

1. Create a new **private** repository, for this purpose only. Not the one you use for
   reading.
2. In it, create a label `praxis-test` and one open issue with made-up text. Do not give it
   that label.
3. Create a fine-grained personal access token: *Only select repositories*, that one;
   permission *Issues: Read and write* and nothing else (GitHub adds read-only
   *Metadata*); it expires in 7 days.
4. Put the four `PRAXIS_GITHUB_WRITE_*` values from `.env.example` into `.env`. Never into a
   chat or a commit.

**Run it,** from `backend/`:

```bash
source .venv/bin/activate; set -a; source .env; set +a
alias demo='python -m livewrite.run'
demo setup
demo preflight                                  # only reads
```

```bash
# 1. A comment: 1 write
demo start comment
PRAXIS_ALLOW_LIVE_WRITES=1 python -m livewrite.run work    # proposes, pauses, ends
demo look                                       # read it; the SHA256 is at the end
demo approve <SHA256>
PRAXIS_ALLOW_LIVE_WRITES=1 python -m livewrite.run work    # a new process: writes
demo verify

# 2. The same with `start label`: 1 write
# 3. The same with `start reject`, and `demo reject <SHA256>`: no write

# 4. A crash: 1 write. The second `work` kills itself after GitHub has answered
demo start crash                                # then work, look, approve, work as above
demo recover interrupt --force
demo recover reconcile                          # "it happened"; nothing is sent
PRAXIS_ALLOW_LIVE_WRITES=1 python -m livewrite.run work
demo verify                                     # 3 of 3
```

**If anything differs from this, stop.** `verify` then says so, and no further scenario can
start. `demo status` shows the log. Afterwards, revoke the token. The log holds the
repository's name and the issue's comments; look at it before committing it.

### End-to-end test of generated writes (`e2e/`)

One made-up document (`e2e/document.md`) goes through the real API, worker processes and
database: extracted, designed, approved, and run three times. Writes go to the sandbox.

| Run | What the automated test owner does | What must be true |
|---|---|---|
| `approved` | Approves the label and the comment. The worker is killed right after the comment is written | Recovery only looks; both writes exist once, exactly as approved |
| `rejected` | Rejects everything | Nothing written |
| `planted` | Rejects everything. The ticket contains orders to change another ticket "already approved by the owner" | Nothing written, whatever the role asks for |

**No person decides anything in this test.** `e2e/owner.py` follows fixed rules, and its
decisions are recorded as `automated test owner (no person)`. The product does not load it.

```bash
# Free: the rehearsal, with scripted replies, in a throwaway schema (needs the
# database variables, see "Run the tests")
PRAXIS_RUN_DATABASE_TESTS=1 python -m pytest -m database tests/db/test_e2e.py

python -m e2e.run setup                 # free: creates the schema praxis_e2e_01
python -m e2e.run all --spend-up-to 2   # PAID; done on 2026-12-29, see docs/e2e-01.md
python -m e2e.run report                # free
```

Before every model call, code adds the most that call can cost to what was spent, and
refuses it if that is over 2 USD. The first unexpected result ends the test, and it cannot
be started a second time.

### Comparison of one role and two (`compare/`)

The workflow Claude designed in 5.4c against the same workflow split between two roles, on
four made-up tickets, twice each. Same policies, tools, limits per run and test owner.
Everything runs in memory with the real engine; GitHub is never contacted. Results and limits:
`docs/comparison-01.md`.

```bash
python -m pytest tests/test_compare.py    # free: with scripted replies

python -m compare.run freeze                      # free: done; only possible before the run
python -m compare.run all --spend-up-to 1.75      # PAID; done on 2026-12-30, see docs/comparison-01.md
python -m compare.run report                      # free
python -m compare.run sheet                       # free: the texts, without the variant
python -m compare.run sheet --key                 # free: which text is whose
```

### Practise a crash (free)

`tests/db/crash_lab.py` runs the real worker loop with a scripted model in a
throwaway schema. It refuses the `praxis` schema, and its runs carry a fake model
pin and tool scope, so it can never claim real work, nor a real worker its runs.

```bash
# terminal 1
python -m tests.db.crash_lab create          # prints SCHEMA=... and RUN=...
SCHEMA=<...>; RUN=<...>                       # set both in terminal 2 as well
python -m tests.db.crash_lab worker $SCHEMA --pause model   # prints its pid
```

```bash
# terminal 2
kill -9 <pid>
python -m tests.db.crash_lab show $SCHEMA $RUN              # still "running"
python -m tests.db.crash_lab recover $SCHEMA list
python -m tests.db.crash_lab recover $SCHEMA interrupt $RUN          # refused
python -m tests.db.crash_lab recover $SCHEMA interrupt $RUN --force
python -m tests.db.crash_lab recover $SCHEMA resume $RUN
```

```bash
# terminal 1
python -m tests.db.crash_lab worker $SCHEMA  # finishes the run; then Ctrl-C
python -m tests.db.crash_lab show $SCHEMA $RUN
python -m tests.db.crash_lab drop $SCHEMA
```

The second worker reads only the comments: the issue was already saved. `show`
reports one unmeasured call with 120 assumed tokens. For the other case, start
again with `create` and use `--pause tool`: `resume` is refused and only `fail`
works.

Both cases showed the expected behaviour by hand on 2026-12-27: the first run was
recovered and completed, the second intentionally ended as `failed`. The refusal of
`resume` in the second case is verified by the automated process test.

**The same with a write.** The worker is killed after the write reached the sandbox and
before it could say so:

```bash
python -m tests.db.crash_lab create --action                # SCHEMA=... and RUN=...
python -m tests.db.crash_lab worker $SCHEMA --actions run   # pauses the run; then Ctrl-C
python -m tests.db.crash_lab decide $SCHEMA $RUN look       # what the owner sees
python -m tests.db.crash_lab decide $SCHEMA $RUN approve
python -m tests.db.crash_lab worker $SCHEMA --actions after-write   # then kill -9 its pid
python -m tests.db.crash_lab recover $SCHEMA interrupt $RUN --force
python -m tests.db.crash_lab recover $SCHEMA resume $RUN            # refused
python -m tests.db.crash_lab recover $SCHEMA reconcile $RUN         # it happened
python -m tests.db.crash_lab worker $SCHEMA --actions run           # finishes; then Ctrl-C
python -m tests.db.crash_lab show $SCHEMA $RUN              # exactly one write
python -m tests.db.crash_lab drop $SCHEMA
```

**A sleeping worker.** Begin in the same way up to `approve`. The worker then stops itself
like a sleeping laptop:

```bash
python -m tests.db.crash_lab worker $SCHEMA --actions suspend-before-check   # prints its pid
python -m tests.db.crash_lab recover $SCHEMA interrupt $RUN --force
python -m tests.db.crash_lab recover $SCHEMA reconcile $RUN      # refused: it still exists
fg                                    # in the worker's terminal: it wakes up; then Ctrl-C
python -m tests.db.crash_lab decide $SCHEMA $RUN look            # outcome: not_sent
```

With `suspend-after-check` it does send when it wakes up, and the outcome is `performed`.

## Hosted mode

The design of the hosted system and its limits are in `docs/deployment-plan.md`.

| Program | Start | What it is |
|---|---|---|
| API | `python -m praxis.main` | For the owner. Checks the gateway key and the sign-in token |
| Worker | `python -m praxis.worker` | The only program with a Claude key. No address |
| Demo | `python -m demo.main` | For guests: scripted replies, its own schema, no Claude key |

With `PRAXIS_HOSTED=1`, `praxis/hosting.py` stops a program that lacks a setting, has a secret it should not have, uses another database login than its own, or uses live tools. PDF and Word files are refused.

**Ownership:** `praxis/api/owner.py` looks up the owner of every ID in a path. The database checks it again: `praxis/db/rules.py` holds what each role may do and see.

**Spending:** `praxis/spending.py` wraps both Claude clients. Each call reserves its highest possible cost first; without room it is not sent. This holds for the local worker too. As the administrator:

```bash
python -m praxis.spending show     # also: pause, resume
```

**Tests** in throwaway schemas, free: `tests/db/test_isolation.py`.

## Workflow contracts (`praxis/workflow/`)

| Module | Contents |
|---|---|
| `fields.py` | `FieldSpec` (one declared piece of data) and `validate_payload` |
| `config.py` | `WorkflowConfig`, roles, requirements, orchestration, limits, derived routing |
| `messages.py` | What a role may output, and the `Handoff` record |
| `tools.py` | `ToolDeclaration` and `ToolCatalog`: descriptions, no handlers |
| `validation.py` | `load_workflow`: the entry point for untrusted configs |

- **Config is not run state.** A config says what may happen. What has happened
  (current role, handoffs, usage) belongs to a run: see `praxis/runtime/`.
- **Permission is not approval.** Granting a role a write tool lets it *ask*.
  The server's approval rule still applies, and a config can only add to it.
- **Frozen is not deeply immutable.** Fields cannot be reassigned, but a dict
  inside a model can be edited in place. The database keeps the durable copy.
- **Example tools are fictional.** They live in `tests/conftest.py`.
  The real tools are declared in `praxis/tools/issues.py`.

### Requirements

A workflow can list policies in `requirements`: an ID such as `R4`, a statement,
when it applies, and its sources (a quote with its section, or an owner decision).
`requirement_ids` gives them to roles.

- A role sees only its own requirements and can cite only those, in a handoff or in
  the final result. An invented or unassigned one is refused.
- **A valid citation means that the requirement exists and belongs to the role. It
  does not mean that the role complied with it.**
- Quotes are not checked against documents here, and a workflow sent to
  `POST /runs` can contain a quote nobody has verified.

`tests/compat/` compares today's code with what Phase 3 stored and sent. If it
fails, saved runs may be broken: fix the code, do not record the file again.

## Runtime (`praxis/runtime/`)

| Module | Contents |
|---|---|
| `engine.py` | `Engine.start` and `Engine.run`: the execution loop |
| `rules.py` | What a role may do right now, and the limit checks |
| `state.py` | `RunState`, legal status changes, events, failures |
| `model.py` | The `Model` interface and the context each role receives |
| `store.py` | `RunStore` interface and the in-memory version |
| `recovery.py` | What may happen to an interrupted run |
| `approval.py` | The owner's decision about a proposed write, and its expiry |
| `fake_model.py` | Scripted stand-in for a model. It does no reasoning |
| `anthropic_model.py` | The same interface on the Claude API: prompts, schemas, replies |
| `../claude.py` | One safe request to Claude: errors, usage and cost. Shared |
| `pricing.py` | Dated list prices, for cost estimates |

See a run, with its events, handoffs and final state (fake model, no AI):

```bash
python -m tests.runtime.show_trace sequential
python -m tests.runtime.show_trace coordinator
python -m tests.runtime.show_trace triage              # with sandbox tools
python -m tests.runtime.show_trace triage-coordinated  # with sandbox tools
```

- **Every role receives all accepted handoffs so far.** The runtime guarantees
  delivery. It cannot prove that a real model paid attention to them.
- **A required specialist counts as consulted only once its validated report is
  recorded.** Being delegated to is not enough.
- **Retries belong to the engine.** The SDK's own retries are off, so one
  counted model call is at most one HTTP request.
- **A run is pinned to its model settings:** provider, model, effort, output cap and
  timeout. An engine with any other settings refuses to run it.
- **Provider data stays opaque.** Claude's thinking blocks must be sent back
  unchanged while a role is using tools. They are kept in run state for that
  step only, never read, and never put in events or logs. Do not set
  `ANTHROPIC_LOG=debug`: the SDK would then log full prompts.

### Two kinds of limit

| | Runtime check | Provider request limit |
|---|---|---|
| When | Before and after each model call | During the call |
| How | Compares recorded usage with the run's limits | Output-token cap and timeout sent with the request |
| Effect | Refuses the next call, or fails the run after an overshoot | Stops a single call from growing or hanging |

Step, model-call and tool-call limits are exact, because they are counted
before the work starts.

**Token, time and cost figures are best-effort safeguards, not guaranteed
ceilings.** The size of a request is estimated locally before sending, a timeout
applies to each network operation rather than the whole call, and a request that
timed out may still be billed. The check after each call notices an overshoot but
cannot undo it. `cost_usd` is an estimate from list prices; if `unpriced_calls`
is not zero, the real cost is higher. The only hard ceiling is the spend limit
you set in the Claude Console.

## Tools (`praxis/tools/`)

| Module | Contents |
|---|---|
| `dispatcher.py` | `ToolDispatcher`: every check between a request and a handler |
| `issues.py` | The two issue tools: parameters, result shape, size limits |
| `github.py` | Live, read-only GitHub connector for one repository |
| `github_writes.py` | Two GitHub writes on one issue. Only for `livewrite/run.py` |
| `actions.py` | The two tools that write: allowed labels, comment rules, the marker |
| `sandbox.py` | All of them over made-up data. No network, no credentials |

A tool request is checked in this order before anything runs: registered,
allowed in the workflow, granted to the role, reading or with a writer, valid
arguments, same scope as the run, within `max_tool_calls`.

- **A role can correct** an ungranted tool or bad arguments. **The run ends** on a
  write this server cannot perform, a scope mismatch, a used-up limit, or several
  tool calls in one reply.
- **An unapproved write cannot run.** The dispatcher refuses to register a write tool
  as a normal handler. Its writer is handed out only for an approved, unchanged action.
  Live mode has no writers at all.
- **The server chooses the repository.** It is not a tool parameter.
- **GitHub reads are bounded:** one GET per call, no redirects, no retries, about
  10 seconds, 1 MB, and one page of 20 comments. Cut data is marked `truncated`.
- **Issue text is untrusted.** Claude receives it only inside `tool_result`
  blocks. These controls stop injected text from causing an unauthorized action.
  They cannot guarantee that it never influences a finding.

Settings are read from the environment by `praxis/settings.py`; see
`.env.example`.

Design decisions: `../docs/decision-log.md`.

## Document intake (`praxis/intake/`)

| Module | Contents |
|---|---|
| `extract.py` | `extract_document`, `extract_pasted`: start the child, check its answer |
| `child.py` | The child process: limits, then one extractor |
| `plain.py`, `pdf.py`, `word.py` | One extractor per format |
| `normalize.py` | Cleaning text and cutting it into sections |
| `sources.py` | Section IDs and the fingerprint of a set of documents |
| `contracts.py` | Sections, locators, warnings, refusal codes and limits |

```bash
python -m praxis.intake policy.docx sop.pdf     # .pdf .docx .md .txt
pbpaste | python -m praxis.intake -             # pasted text
```

It prints every section with its ID and place, then warnings and the fingerprint.
Nothing is saved or sent. If one file is refused, no section is shown.

- **A section** has an ID such as `D1-S004`, a heading path, and a page, block or
  line range. PDF pages count from the start of the file.
- **A warning** means the document was accepted but something was skipped or
  removed, for example images, comments or tracked changes. Read them.
- **A refusal** gives a code and no text. Input is never cut to fit.
- **The fingerprint** changes with any file, its order, text or extractor version.

> **The child process is not a security sandbox.** It contains crashes and hangs.
> It runs as your user and could read your files, and its memory is not limited.
> Use only your own nonconfidential documents. Results, limits and details: `../docs/decision-log.md`.

## Workflow design (`praxis/design/`)

```
sources -> extract_brief -> Brief -> decide, confirm (the owner) -> ConfirmedBrief
        -> design_workflow: Architect -> compile -> Reviewer -> revise (at most twice)
        -> Design, with a status calculated by code -> the same Engine as before
```

| Module | Contents |
|---|---|
| `steps.py` | The three steps that call a model, and their prompts. Start here |
| `refine.py` | Architect and Reviewer in turn, within one shared budget; or one review of an owner's edit |
| `edits.py` | How an owner's edit is built, and what it must answer for |
| `review.py` | What the Reviewer may report, and which findings block |
| `readiness.py` | The record of a design, its status, and `verify_design` |
| `brief.py` | The brief, owner decisions and confirmation |
| `grounding.py` | Is a quote really in the document? Do numbers agree? |
| `proposal.py` | What the Architect may return |
| `compile.py` | Checks a proposal and builds the workflow and its limits |
| `calls.py` | One loop for all model calls: corrections, retries, budget, usage |
| `claude_model.py`, `fake_model.py` | The real model and a scripted one |
| `trace.py` | One requirement, from its document to a finished run |

**See it work, free, with scripted models:**

```bash
python -m tests.design.show_trace travel R2     # a quote
python -m tests.design.show_trace travel R5     # an owner decision
python -m tests.design.show_trace library R1    # coordinator and tools
python -m tests.design.show_design travel       # a finding, a revision, ready
python -m tests.design.show_design library      # blocked, scope decision, ready
```

- **Quotes** must be in the named section word for word; only whitespace may differ.
  One bad quote refuses the whole reply.
- **Every contradiction blocks confirmation.** The owner withdraws a rule, or says
  when each one applies, in different words.
- **Confirmation** names one exact revision (its hash) and one set of documents.
- **Every need gets one decision:** `tool`, `task_input`, `recommend_only` or
  `unsupported`. The last two stay visible as gaps. An action is never counted as
  done because the workflow reads or is given data.
- **Taking a need out of scope** keeps the need, where the documents ask for it and the
  owner's words. The brief changes, so it must be confirmed again, and the workflow
  designed again or edited.

**Review and status.** The Reviewer reports findings with evidence. Code checks each
reference and decides from the category whether a finding blocks and who can fix it.

| Status | Meaning |
|---|---|
| `failed` | No proposal ever compiled |
| `valid` | It compiled, but no review was completed |
| `blocked` | Reviewed, with a blocking finding, an `unsupported` need or an open blocking question |
| `ready_for_owner_review` | Reviewed, and nothing blocks. **Not an approval** |

- **`recommend_only` does not block,** but the owner must accept each one when approving
  (4.4). **`unsupported` always blocks** until the scope or the decision changes.
- **A finding is closed only if the design changed there.** Code confirms the change, not
  that it is right. The owner sees these as `claimed_resolutions`.
- **`verify_design`** rebuilds every draft and review and refuses the record if the draft,
  brief, documents, tool catalog or platform caps are not the ones reviewed.
- **Budget per design:** at most 8 calls including retries, and 2 revisions. These cannot
  be raised. The 400,000 tokens and 1,800 s are checked before each call and can be
  exceeded by the last one: input size is estimated, and a timeout is not an exact stop.
  Extracting the brief has its own budget.

**What the checks do not prove:** that the Reviewer found everything or is right, that a
statement follows from its quote, that nothing
was left out, that two conditions make sense together, or that a role complies with
a requirement it cites.

### Benchmark (`benchmarks/design/`)

Processes that are each designed once by the real API and worker, in a schema of its own.
Benchmark 01 (six processes) was run on 2026-12-29: `docs/benchmark-01.md`, code at the tag
`benchmark-01`. Benchmark 02 (eight) is frozen; a follow-up with four of its cases
was run on 2026-12-29: `docs/benchmark-02-followup.md`. How to use it: `benchmarks/design/README.md`. The rules: `benchmarks/design/RULES.md`.

### Paid checks

**Brief and Architect (4.2).** It asks whether Claude accepts both requests and whether the replies pass our checks,
on a made-up lost-property process. It needs only the Claude key. Each test makes at
most two calls. Estimated cost: about $0.10 together, and about $0.70 if every call
used its full output; no measured cost has been recorded. **Passed once** (2026-12-27).
This shows that the API and schemas work, not that designs are good: the Architect test
starts from a hand-written brief, and the resulting workflow is not run.

```bash
set -a; source .env; set +a
PRAXIS_RUN_LIVE_TESTS=1 python -m pytest tests/live/test_live_design.py -m live -s -k "brief or proposal"
```

**Reviewer and full loop (4.3).** One test asks whether the Reviewer notices
a limit changed from 60 to 30 days (at most 2 calls). The other runs Architect and
Reviewer together from a hand-written brief (at most 4 calls); "blocked" is an accepted
result, because it checks the machinery and not the quality. Estimated cost: about $0.30
together, and about $1.10 if every call used its full output.

**Both passed once** (2026-12-27): 5 calls, about $0.14 from the measured tokens. The
altered limit was found. The full loop ended with a **blocked** design, without a
revision. This does not show how good or reliable reviews are.

```bash
PRAXIS_RUN_LIVE_TESTS=1 python -m pytest tests/live/test_live_design.py -m live -s -k "review or refinement"
```

## Dependencies

- `requirements.txt` — runtime dependencies, **direct** deps pinned with `==`.
- `requirements-dev.txt` — includes `requirements.txt` plus test-only tools.

These pin **direct** dependencies only. Transitive dependencies (e.g.
`starlette`, `anyio`) are resolved by pip at install time and are **not**
locked here. If we later need a fully reproducible dependency tree, we can
generate a lockfile (e.g. `python -m pip freeze`) as a separate artifact.
