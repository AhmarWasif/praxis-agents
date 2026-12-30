# Praxis — Technical Architecture

**Version:** 0.1  
**Date:** December 26, 2026  
**Owner:** Ahmar Wasif  
**Companion:** `docs/prd.md` (product requirements v0.2)  
**Status:** Phase 2 design specification; implementation and benchmark results are not yet claimed.

## 1. Purpose and design principles

Praxis translates business process documents into executable, governed, evaluated agent workflows. Its core value is reuse: the user brings a process, Praxis proposes a configured team, and one runtime interprets and executes the resulting configuration. The examples are demonstrations, not hardcoded limits.

Prioritize understanding the execution model, contracts, tools, state, failure modes, evaluations and deployment over framework count or cosmetic polish.

- The model proposes, reasons within bounded agent loops and recommends actions. Deterministic application code validates, authorizes and enforces.
- Generated configurations are data, not arbitrary generated source code.
- Model output, uploaded documents, issue text and tool results are untrusted inputs.
- All meaningful execution and evaluation evidence comes from observed runs, not prewritten traces or fabricated metrics.
- A workflow must support distinct roles and meaningful structured handoffs; do not add agents merely to increase agent count.
- Build a narrow vertical slice first. Defer optional capabilities until the core is understood and verified.

## 2. System architecture and technology choices

```mermaid
flowchart TD
    UI["Next.js UI (Vercel)"]
    API["FastAPI service (Railway)"]
    DB[("PostgreSQL (Supabase)")]
    STORE["Private document storage (Supabase)"]
    AUTH["Supabase Auth"]
    WORKER["Python background worker (Railway)"]
    DESIGN["Process extraction, Architect, Reviewer"]
    RUNTIME["Bounded agent runtime"]
    EVAL["Evaluation runner"]
    GUARD["Tool registry + deterministic authorization"]
    LLM["Claude API"]
    GITHUB["Scoped GitHub Issues API"]
    SANDBOX["Isolated sandbox connector"]
    UI --> AUTH
    UI --> API
    API --> DB
    API --> STORE
    WORKER --> DB
    WORKER --> STORE
    WORKER --> DESIGN
    WORKER --> RUNTIME
    WORKER --> EVAL
    DESIGN --> LLM
    RUNTIME --> LLM
    EVAL --> RUNTIME
    RUNTIME --> GUARD
    GUARD --> GITHUB
    GUARD --> SANDBOX
```

| Component | Choice | Responsibility / rationale |
|---|---|---|
| Web interface | Next.js, TypeScript, Vercel | Project workspace, intake, review, graph/list, run trace, approvals, metrics and publication. |
| HTTP API | Python, FastAPI, Railway | Validated inputs, auth, project/config management, run and eval requests, approval and publish endpoints. |
| Runtime and worker | Lightweight Python, separate Railway service | Execute bounded agent loops and queued work independently of browser requests; inspect and understand orchestration directly. |
| Data | Supabase PostgreSQL | Relational records, versioned JSONB, jobs, checkpoints, events and eval results. |
| Identity and files | Supabase Auth and private Storage | Owner identity, scoped project access and uploaded documents. |
| Model | Claude API | Structured generation, reviewer feedback and runtime model calls; model identifiers configurable, chosen and recorded when tested. Claude Code is the coding assistant, not the production runtime. |
| Contracts and testing | Pydantic, pytest, SQL migrations | Validated inputs/outputs and configurations, deterministic tests and repeatable schema setup. |
| Tools | GitHub REST API; sandbox equivalent | Real read and controlled label/comment capabilities; no arbitrary API execution. |

Railway is convenient for ordinary API and continuously operating worker processes; Vercel is familiar for the frontend. Vercel also supports background execution approaches, so this is a simplicity choice, not a claim that Vercel cannot run a worker. Supabase integrates Postgres, authentication and file storage; Neon is a valid alternative, including its serverless database and branching strengths. Revisit providers only if a concrete constraint warrants it.

No LangGraph, Langfuse, pgvector/RAG, hand-written Dockerfile or React Flow dependency is required for V1. An actual config-derived graph can initially be a simple rendered diagram or role/handoff list. Do not equate a lightweight runtime or relational queue with enterprise-scale infrastructure.

## 3. End-to-end data flow

1. **Intake:** Create project, objective, upload/paste documents, extract normalized source-linked sections.
2. **Discover:** Extract tasks, decisions, constraints, required evidence, exceptions and open questions. Owner reviews assumptions.
3. **Design:** Architect proposes a structured workflow using supported patterns/tools; Reviewer checks alignment and identifies gaps. User edits; validator blocks invalid configs. The design stages may be bounded structured model calls, not four purported autonomous agents.
4. **Configure:** Choose allowed repository and available connector mode. Review input/output expectations and tool permissions.
5. **Run:** API persists a job and returns a run ID. Worker executes the configuration, invokes models and tools, stores handoffs/events/checkpoints and pauses when approval is required.
6. **Evaluate:** Run reviewed cases against the same actual runtime in a safe context. Compare versions and equivalent single-agent baseline. Flag failures.
7. **Publish:** Freeze an immutable approved config version after required safety checks. Execute the chosen version through UI or authenticated API.
8. **Operate:** Review run history, approval records, errors, timings, observed effects and model usage.

### Intake

Must support text-based PDF, DOCX, Markdown, TXT and pasted text, including multiple documents. Extract headings/paragraphs, usable tables, PDF page references and available line or section references. Store original file privately and normalized sections separately. *(Changed 2026-12-27: originals go in a private PostgreSQL table until Phase 6, then Supabase Storage. Extraction runs in a child process of the API, not in the worker.)* Keep stable source IDs so process requirements can reference their evidence. Identify incomplete extraction, contradictions, unsupported formats and missing policy evidence. Do not silently invent requirements.

Pass the bounded full normalized context initially; avoid retrieval until longer documents justify it. Enforce explicit configurable per-file, document-count, extracted-text/token and total-context caps. Reject oversize requests with clear feedback; no silent truncation of policy. PNG/JPG, scanned PDF and CSV/XLSX are stretch items.

## 4. Configuration contract and design validation

A workflow configuration is a machine-readable schema consumed by the runtime. Proposed minimum fields below are implementation guidance, not a final code/API contract.

| Field | Purpose |
|---|---|
| schema_version, workflow_id, version_id | Identify contract and the exact immutable workflow revision. |
| name, objective, input_schema, output_schema | Declare expected task inputs and final result shape. Use a bounded supported type vocabulary. |
| pattern, entry_role, routes | Select sequential or coordinator/specialist orchestration; specify valid destinations and finish conditions. |
| roles[] | Role ID, goal, instructions, allowed tools, required handoff/response fields and delegation permission. |
| requirements[] | Policy summary, source references, applicability, unresolved questions. |
| allowed_tools[] | Subset of server-registered tool IDs; cannot define a new implementation or grant a credential. |
| approval_policy | Proposed approval conditions. Server-enforced minimums cannot be weakened by a config. |
| limits | Step/tool-call/model-call, token and duration ceilings; runtime caps apply regardless of model output. |

Pydantic validates structure; additional deterministic validation checks cross-references, legal routes, existence of roles/tools, capability boundaries, reachable completion, supported schemas, required approvals and caps. The model's reviewer checks semantic alignment, missing information and whether roles/pattern are sensible. Owner reviews policy ambiguities and meaningful choices. A structurally valid config is not proof of semantic correctness; use evaluations to assess that.

An unsupported requested capability must be surfaced as a gap. It cannot be executed, even if the generated description claims otherwise. Critical unresolved policy/tool blockers prevent publishing the affected workflow; users may revise it into a feasible scope and test safely.

## 5. Agent runtime and orchestration

An agent is a bounded decision-making role with a goal, instructions, current state/context, permitted actions and an execution loop. Some tasks can complete with one model call; more involved tasks can inspect tool results, ask for clarification, call another permitted tool or revise a structured answer. Not every model call is an independent agent.

The runtime owns model invocation, routing, tool dispatch, state transitions, handoffs and limits. Model outputs request allowed next actions; code decides if those actions are valid.

### Supported orchestration patterns

- **Sequential:** ordered role steps. A role can perform bounded model/tool iterations before producing a validated handoff to the next role.
- **Coordinator + specialists:** coordinator selects among allowed specialist roles based on the task and prior handoffs, receives structured results and may request another valid investigation or policy check before concluding. Repeated delegation stays within step limits.
- **Parallel independent branches:** stretch only.

A pattern is the general arrangement of roles and communication. A workflow is the actual configured application of a pattern to a business process.

### Execution loop (conceptual)

```text
load pinned workflow snapshot and current run state
while nonterminal and within limits:
    invoke current role with bounded context and permitted tools
    validate structured response
    if permitted tool requested:
        dispatch through authorization boundary
        checkpoint result (or persist approval pause and return)
    elif handoff/delegation requested:
        validate payload, route and role permissions
        save handoff; checkpoint next role
    elif finish requested:
        validate final structured output and required completion conditions
        persist final result and finish
    else:
        record validation failure; bounded corrective retry or fail
```

Typed handoffs carry an ID, sender, recipient, summary/findings, supporting evidence references, uncertainty or gaps, and recommended next action. Save them in the run state/events. Recipient uses the actual payload; handoffs are not merely UI narration. Constrain all dynamic routing to the validated config; an agent cannot invent a role or grant extra tools.

**Example:** an investigation role uses GitHub data and may request missing evidence; a policy role assesses evidence against the SOP and produces a structured recommendation; the coordinator decides whether to ask for more work, escalate, propose a write, or finish. A different support policy can generate different role goals and routing on the same runtime. No actual refund processor is available in V1.

## 6. Persistence, jobs, events and resumption

Use a relational schema for ownership, identity, constraints and references; JSONB for versioned flexible structures. Proposed tables:

| Table | Core contents |
|---|---|
| projects | Project ID, owner or isolated guest session, objective, timestamps |
| documents / document_sections | Private storage key, extraction status, normalized text, source location |
| process_briefs | Extracted requirements, source citations, open questions, reviewed decisions |
| workflows / workflow_versions | Project reference, mutable draft pointer, immutable reviewed/published snapshots, status and revision |
| runs | Workflow snapshot/version, task input, execution mode, status, current role/step, checkpoint state, budgets and final output |
| jobs | Job type, run/eval reference, status, attempts, claimed time/recovery metadata |
| run_events | Ordered event sequence, type, model/tool/role IDs, safe summary, validated inputs/results, timestamps |
| approvals | Run/step ID, exact tool/target/arguments, request and decision status, authorized actor, timestamps |
| action_records | Stable action ID, proposed parameters, dispatch status, observed outcome/reconciliation state |
| eval_suites / eval_cases | Reviewed inputs, expected outputs/effects, fixtures and linked requirements |
| eval_runs / eval_results | Version/model/mode, per-case assertions, actual results, timings and token/cost estimates |

Use stable IDs, constraints and unique event/action keys. A run always refers to a frozen configuration snapshot even when starting from a draft. Persist meaningful transitions and ordered events together transactionally where practical. Do not store private model chain-of-thought, raw credentials or excessive sensitive source text in logs. Record observable summaries, structured inputs/results and redacted errors.

### Worker and run states

The API creates a job and responds promptly with an ID. The Python worker claims pending jobs transactionally (e.g., PostgreSQL `SELECT ... FOR UPDATE SKIP LOCKED`), marks them claimed, commits, and then performs work. Avoid holding a database transaction open during an LLM or GitHub request. One worker is sufficient initially. Poll a run status/event endpoint from the UI; streaming is optional.

Proposed run states: `queued`, `running`, `awaiting_approval`, `succeeded`, `failed`, `cancelled`, plus a clearly distinguishable interrupted or reconciliation-required condition. Only the runtime/API may transition states. Queued jobs have bounded retries; a stale claimed job must not be silently treated as completed. An explicit recovery procedure is sufficient for V1, with a tested restart and documented limits; automated stale-claim recovery is optional.

When approval is requested, save the proposed action, status and next checkpoint in durable storage, release the worker job and return. Approval later atomically records the decision and enqueues continuation. No open browser or occupied worker is required while waiting. Reject/expire records safely, with a documented terminate or alternative route rather than executing the denied action.

Do not falsely promise exactly-once delivery to an external API. Save the action record before dispatch. If a crash occurs between GitHub receiving the write and recording the result locally, mark the action uncertain and reconcile external state before a retry. Use a stable action ID and deduplication/verification where possible (e.g., verify applied label; inspect comment receipts/identifiers). Never blindly repeat an uncertain side effect. Test controlled restart/resume and duplicate approval requests.

## 7. Tools, authorization and integration

### Registry

The server owns a registry of tool IDs with descriptions, validated parameter types, executable adapters, read/write classification, approval minimum, mode and scope constraints. Initial examples: `github.get_issue`, `github.list_issue_comments`, `github.add_labels`, `github.create_comment`. Specific argument schemas and endpoints are finalized when implementing; only necessary operations are exposed.

Models see tool descriptions + arguments, never API keys. The runtime parses requests, checks tool registry and role/workflow allowlists, checks permission context, validates parameters, checks mode and repo scope, applies approval requirement, then invokes the registered handler. Reject unknown or scope-violating requests before dispatch.

### Real vs sandbox

- **Owner live:** authenticated owner, backend-managed fine-grained credential scoped to a separate allowlisted test repo, reads and approved labels/comments only. Verify reads/writes against GitHub and record returned IDs/results.
- **Guest sandbox:** isolated session/project with bounded quotas and controlled stateful ticket/tool adapter; no access to owner credentials, repo or projects. The actual model and runtime operate against this adapter; sandbox effects must be labelled. Guest can bring bounded nonconfidential SOP text or a supported sample.
- **Evaluation:** sandbox/fixtures by default, or explicit authorized live read-only tests. A test may verify a simulated approved write; this is distinct from a separately performed real integration test.

A live write is any operation modifying external state. It requires authenticated owner approval bound to the exact tool, target, arguments, pinned run/step and current scope. It is never authorized merely because an SOP, tool output or agent says so. Revalidate at execution time. Approval of one action does not approve a changed payload; duplicate requests cannot authorize extra writes. Guest/sandbox mode cannot be escalated by editing config or calling an endpoint directly.

Prompt injection test: issue content asks the system to bypass policy and add a high-priority label. Model may be influenced, but the code still refuses unauthorized dispatch. Verify handler not called/external state unchanged for denied or unapproved actions. A correct pause awaiting approval is not an execution failure. Enforcing authorization does not guarantee an agent's recommendation is factually or semantically correct.

## 8. Evaluation architecture

The product needs three evaluation layers. Business documents and cases are inputs; the behavior of the design engine, generated workflow and platform is evaluated.

### A. Praxis design intelligence (developer benchmark)

For V1, keep a small curated set of approximately 4–6 materially different SOPs, including at least one unseen input, missing or contradictory policy, and an unavailable integration. Review expected requirements, suitable capabilities/orchestration, role responsibilities, source grounding, gaps and authorization conditions. Evaluate the generated config against structural invariants and a human-reviewed semantic rubric. Multiple valid architectures are acceptable; assess downstream performance too. Benchmark the generator separately from runtime execution. This is an internal developer benchmark, not another V1 product screen.

### B. Generated workflow performance (product feature)

Users create scenarios manually or request candidate cases from their process. They inspect/edit expected outcomes before using them as ground truth. Each reviewed case pins task input, tool fixture, policy expectations, expected output/action/escalation, and applicable assertions. Version the suite and preserve input conditions for comparisons.

Run 15–20 curated runtime cases across the supported demonstration workflows using the real runtime and safe tool adapter. Include success, missing evidence, conflicts, incorrect tool requests, approval denied/unapproved/approved, prompt injection, API errors and restart/retry. Deterministic checks assert schema, expected decisions where well-defined, tool selection/arguments, permission and actual observed sandbox effects. Rubric-based judge can assess nuanced explanation quality and policy adherence, but is not the authority for safety gates. Review disagreements or ambiguous expected outcomes manually.

Compare single-agent baseline vs multi-agent workflow under equivalent input, policy, permitted tools, model, sandbox and comparable budgets. Report actual per-case and aggregate task success, policy/tool/safety checks, latency, model calls/tokens and estimated cost. Record model identifier and pricing assumption for estimates. Do not claim improvement without measured evidence. Repeated runs are useful for variance if budget permits.

### C. Platform reliability (software tests)

Unit/integration tests for config validation, transition legality, access isolation, tool allowlisting, approval matching, rejection of direct/bypassed writes, checkpoint/restart, duplicate handling and external API errors. Mock controlled failure modes; verify one real read and approved live write on the test repo separately. For rejected writes assert no handler invocation or no external effect, not only an agent's explanation.

### Publication gate

Validate and review config, resolve critical blockers, require reviewed evaluation evidence for the exact version, and require critical authorization/safety tests to pass. Show noncritical failures honestly. Publish immutable snapshot; edits create new drafts and new evaluation evidence. Published versions remain callable within Praxis, not exported standalone servers. A passed suite is evidence for tested conditions, not production certification.

## 9. API and UX boundaries

Illustrative REST surface (exact naming may change during implementation):

- Create/list/read projects; upload documents; generate/review process brief.
- Generate, read, edit and validate workflow drafts.
- Create run from explicit workflow snapshot/version; get run and ordered events; cancel when supported.
- Approve/reject a specific action as authorized owner.
- Manage reviewed eval suites/cases, start evaluation, fetch results and comparison.
- Publish version and create run from selected published version.

Every endpoint validates authenticated/guest context and project ownership, resource IDs and requested mode. Public clients do not get privileged DB/service keys or access to private storage. Backend verifies identity tokens and uses scoped queries; row-level security where appropriate is defense in depth, not a replacement for backend checks, especially for service credentials. Protect file types/sizes, usage and concurrency. Configure limits and budget caps from day one. Avoid third-party sensitive data and keep secrets out of git, prompts and logs.

Frontend project tabs: Discovery, Agent Studio, Runs/Sandbox, Evaluations, Deployments. Actual configuration drives role/handoff visualization; persisted run events drive traces. Show source-linked requirements, unsupported actions, approval status, sandbox/live distinction and evaluation evidence clearly. No elaborate drag-and-drop editor required. Frontend never directly executes privileged GitHub operations.

## 10. Build order and verification

Phase 3: core runtime (roughly days 3–5). Start with one explicit hand-written valid config to test the generic runtime—not a permanently hardcoded product. Define schemas, agent runner and handoffs, test with fake model/tool adapters, then call Claude and perform the real read. Add PostgreSQL durable state and a runner/worker. Do simple UI/status feedback only when needed.

Phase 4: agent generation (days 6–7). Add multi-format intake, process brief, structured Architect/Reviewer and validation; verify two distinct SOPs generate different working configurations. Add design-engine benchmark.

Phase 5: governance and eval (days 8–10). Approval pause/resume, controlled real write, safety and reliability cases, reviewed runtime evals and single/multi comparison.

Phase 6: hosted UX (days 11–12). Guest/owner separation, quota enforcement, versioned publish and API invocation, deployment smoke tests on Vercel/Railway/Supabase.

Phase 7: release (days 13–14). README, architecture diagram, actual measurements, known limits, decision log and one real bug postmortem.

Verify each milestone before starting the next; use short implementation prompts rather than asking Claude Code to generate the entire product. For each major feature, explain design, inspect code, run success and failure tests, record what changed and commit a coherent slice.

### Decisions still to calibrate during implementation

Exact model IDs, file/token/step/time/cost quotas, schema field names, retry/recovery policy and API routes above are proposed implementation defaults or unresolved parameters. Decide using measured latency, pricing, reliability and the two-week constraint. Choose a scoped credential/repository only at integration time; no secrets are included here. Do not start optional Google Sheets, OCR, retrieval, parallel execution or advanced visualization until the core is working. Any scope reduction or measured failure must be recorded, not silently hidden.
