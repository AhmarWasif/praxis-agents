# Praxis | Product Requirements Document

**Version:** 0.2 — Phase 1 review (intake scope confirmed)  
**Date:** December 20, 2026  
**Product owner:** Ahmar Wasif  
**Status:** Draft for owner sign-off; not an implementation specification

> **From business intent to agent execution.** Praxis is a reusable platform that transforms user-provided business process documentation and operational requirements into executable, governed and evaluated multi-agent workflows.

## 1. Purpose and success

### Product goal
Make it possible for an AI deployment practitioner to bring their own business process, understand the workflow and its constraints, generate an agent team, connect the team to an actual system, execute it, review its actions, test it and publish a reusable version — without writing a bespoke orchestration implementation for every process.

### What differentiates Praxis
- The business process is an **input**, not a hardcoded dataset or predefined business scenario.
- Generated configurations are genuinely executable on the same bounded runtime.
- Specialist agents have distinct responsibilities and exchange structured information.
- The platform can perform actual, authorized actions in an external system.
- Evaluations run the underlying agent system and assert actual outputs and effects.
- A sample workflow is onboarding material, never the limit of what the product supports.

**Non-goal:** commercial novelty, enterprise scale, a complete integration marketplace or production security certification.

## 2. Users and jobs to be done

| User | Need | V1 representation |
|---|---|---|
| AI deployment practitioner | Convert process intent into a configured, testable agent system | Primary product persona; the authenticated workspace owner |
| Business process owner / reviewer | Resolve ambiguities, confirm policies and approve consequential actions | Owner performs this role in V1; a formal multi-user approval hierarchy is deferred |
| Technical reviewer / engineer | Understand how agents execute, diagnose failures and measure outcomes | Inspect generated graph, run timeline, test results and versions |
| Guest | Immediately test and understand the product without technical setup | Usage-limited interactive sandbox with no privileged external writes |

## 3. Confirmed product decisions

| Decision | V1 choice |
|---|---|
| Product name | Praxis |
| First live connector | GitHub Issues: authorized issue reads, labels and comments |
| Secondary integration | Google Sheets is a stretch goal, not a launch requirement |
| Hosted experience | Interactive guest sandbox with usage limits; authenticated owner mode for real external writes |
| Meaning of deployment | Publish a validated, versioned workflow executable via the Praxis UI and an authenticated API |
| Core ambition | Reusable multi-agent deployment platform, not a single canned example |
| Build strategy | Custom lightweight runtime and evaluation engine; Claude Code assists implementation |
| Product timeframe | Approximately 14 focused days; prioritize a complete vertical slice |
| Mandatory document intake | Text-based PDF, Word (.docx), Markdown (.md), plain text (.txt), and pasted text; multiple files in one project |
| Intake stretch | PNG/JPG images and scanned PDFs when reliable visual extraction is available; CSV/XLSX after core ingestion |

A published workflow does not mean independently provisioning an infrastructure deployment, generating arbitrary source code, exporting a standalone service or scheduling a continuously operating autonomous agent.

## 4. V1 product journey

### 1 — Create a project and discover the process

The user names a project, enters the business objective and uploads their own nonconfidential SOP/policy document(s) or pastes instructions. They can select a sample to get started, but sample documents are replaceable. Praxis extracts process tasks, decision points, constraints, exceptions, inputs, desired outputs and source references. If a business rule is ambiguous or a required tool is unsupported, Praxis identifies the gap rather than making up a policy.

**Output:** a structured, editable process brief with cited evidence, missing information and proposed assumptions requiring review.

#### Accepted intake formats

| Format | Priority | Intake behavior |
|---|---|---|
| Text-based PDF (.pdf) | Must | Extract readable text and preserve page references; flag image-only or incomplete extraction. |
| Word (.docx) | Must | Extract readable paragraphs, headings and supported table content with source references. Legacy .doc is not required. |
| Markdown (.md) | Must | Preserve useful heading/section structure. |
| Plain text (.txt) and pasted text | Must | Normalize text and associate it with a source and available section/line references. |
| PNG/JPG images and scanned PDFs | First intake stretch | Interpret process diagrams or screenshots using bounded visual model/OCR processing; flag uncertainty and require user review. |
| CSV/Excel (.csv/.xlsx) | Stretch | Accept structured historical tickets, examples or decision matrices only after reliable core ingestion. |
| JSON/YAML | Future | Import API specifications or structured configuration inputs after the initial tool catalog is stable. |

Support multiple documents per project. Identify each file type, extract supported content, normalize it with document and source-location references, and analyze the collection together. Flag extraction problems, contradictions and unsupported data rather than silently discarding content or inventing missing policies. Apply file-size, document-count and total-context limits; guest intake can use stricter quotas. Image/OCR support is optional and must not be advertised until tested.

### 2 — Generate and review an agent system

Praxis uses an Architect stage and a Reviewer stage to propose a team and challenge it against the supplied evidence and tool catalog. A user can inspect each role, responsibility, instructions, permitted tools, routing pattern, handoff contracts, approval conditions and execution limits.

The system proposes a suitable supported pattern and specialist roles from the input. V1 should support sequential and router/specialist orchestration; parallel independent branches are a stretch if they complicate the core. Generated role instructions, allowed capabilities and route choices are not tied to a sample document. The user can review and modify meaningful configuration fields.

**Output:** an approved, structurally valid workflow configuration and dynamic visual representation. If validation fails, state the reasons and allow revision. No arbitrary model-generated executable code.

### 3 — Connect tools

The user sees approved capabilities offered by the registered connector catalog. For the initial GitHub Issues connector, choose a configured, allowlisted repository and authorize only permitted operations. Read issue details; allow approved label changes and/or comments. The UI must distinguish read access, proposed actions and actual writes.

In the hosted demo, owner mode uses backend-managed scoped credentials for a designated test repository. Guests use a bounded sandbox whose tool results and effects are clearly identified as sandbox-only; guests do not get the owner's credentials or write access. Local self-hosting instructions can describe configuring an authorized repository. V1 does not require a commercial OAuth marketplace or accepting arbitrary visitors' API secrets.

**Output:** the approved workflow has an explicit, validated tool allowlist. Unsupported capabilities remain visibly blocked.

### 4 — Execute interactively

The user provides a task input conforming to the workflow's input requirements and runs the draft in a sandbox or the authorized connector context. The runtime coordinates agents, captures typed handoffs, executes permitted reads and tracks shared state. The user watches an ordered timeline of agent decisions (concise summaries), tool calls, observed tool results, failures and status, not private model reasoning.

For an external write, Praxis creates a specific approval request describing the tool, target resource, proposed parameters and rationale. Only an authenticated authorized owner can approve or reject it. Praxis pauses the run with persisted state and resumes it through the controlled action boundary; it verifies actual results and records errors honestly.

**Output:** a real execution run, status, final outcome, trace, approval record and observed effect. A sandbox result must never be displayed as a live write.

### 5 — Evaluate and iterate

The user creates test inputs and expected outcomes manually or requests candidate scenarios from the supplied process. Proposed expectations must be editable and reviewed before being treated as ground truth. Execute cases against the real runtime using a safe sandbox, controlled tool fixtures or explicitly authorized live read-only tools. The standard suite does not automatically make real destructive or consequential writes.

Show actual pass/fail assertions, tool selection and arguments, policy adherence, escalation/approval behavior, failures, latency and estimated model cost. Compare a single-agent baseline against the generated multi-agent team on equivalent cases with the same underlying model, tool access, policy checks and comparable limits. Report tradeoffs honestly, including if the baseline wins.

**Output:** versioned evaluation evidence, identified failure modes and actionable fixes. Changing a configuration creates a new draft, which can be re-evaluated.

### 6 — Publish and operate

The user approves a valid, reviewed configuration and publishes an immutable version after running the required safety checks. Praxis retains previous versions and can start a new run from a selected published version through the app or authenticated API. Published versions cannot be silently changed by editing a draft. Show prior runs, statuses, cost/latency, version and approval history.

**Output:** a callable published deployment within Praxis. A successful publish is not a production certification or proof that the agent works in every possible environment.

## 5. Functional requirements and acceptance criteria

Priority: **Must** = required for a successful V1; **Should** = after core functionality; **Stretch** = only if time permits.

| ID | Requirement | Priority | Observable acceptance criterion |
|---|---|---|---|
| P-01 | Create projects and accept multiple nonconfidential PDF, DOCX, Markdown, TXT or pasted SOP inputs | Must | A user creates a project from documents never preloaded into Praxis; each required format is tested, combined intake retains source references, and unsupported or unreadable inputs are flagged. |
| P-02 | Extract grounded process requirements and gaps | Must | Show source section/page references; missing or contradictory rules appear as review questions rather than invented facts. |
| P-03 | Generate a reusable multi-agent configuration | Must | Different supported SOPs yield different roles, task instructions and/or routing/tool selections without code changes. |
| P-04 | Review, edit and validate drafts | Must | The user changes meaningful fields; invalid tools, roles, routes or parameters cannot be executed. |
| P-05 | Display actual agent topology | Must | Graph/list reflects the configuration currently being reviewed; it updates when the configuration changes. A drag-and-drop graph editor is not required. |
| P-06 | Execute generated specialist roles through the same runtime | Must | A coordinator delegates, a specialist produces structured output, and another role consumes that output in a traced run. |
| P-07 | Real connector read and approved write | Must | A scoped GitHub issue read succeeds; an owner-approved label change or comment is executed and verified in the designated repository. |
| P-08 | Enforce tool policy outside model | Must | Unapproved, denied, unsupported and out-of-scope writes are rejected even if a model or source document requests them. |
| P-09 | Persist run state and approval/resumption | Must | A run pauses; state survives a controlled service restart or reconnection; approval resumes without repeating committed actions. |
| P-10 | Expose failures and trace | Must | Display agent handoffs, tool calls, errors, status and execution metrics from actual events, with secret redaction. |
| P-11 | Execute a reviewed eval suite | Must | Tests run against the real runtime rather than preset results; deterministic outcome/permission checks plus rubric-based assessments when appropriate. |
| P-12 | Compare agent versions and baseline | Must | Show actual outcomes for the same cases under single-agent and multi-agent configurations. |
| P-13 | Publish immutable version | Must | Run approved version via UI/API; editing a new draft does not change an existing published version or history. |
| P-14 | Interactive guest sandbox | Must | A visitor can try a sample and supply bounded nonconfidential process text, see a real generated configuration and run sandbox tasks without access to live credentials. Enforce quotas. |
| P-15 | Link evidence in final results | Should | Show policy/source excerpts relevant to final decision; prevent unsupported conclusions from being passed off as grounded facts. |
| P-16 | Sophisticated retrieval | Stretch | Add chunking/embeddings and retrieval on longer documents only if full-context processing is inadequate; benchmark against the simpler baseline. |
| P-17 | Additional connector | Stretch | Google Sheets can be registered as a genuine read/approved-write adapter and selected for a suitable user process. |
| P-18 | Visual and structured document ingestion | Stretch | Start with PNG/JPG and scanned PDFs; preserve evidence and explicitly flag uncertain interpretation. Explore CSV/XLSX only after core extraction works. |

## 6. UX and navigation

Use a professional deployment workspace rather than a marketing landing page. Prioritize clarity, visible progress and inspection. The first experience should guide a visitor from input to execution without requiring them to understand AI frameworks.

| Screen | Main contents and actions |
|---|---|
| Projects | Create project, select sample, list drafts and published versions, show recent status |
| Discovery | Upload/paste SOP, enter objective, review process brief and cited requirements, resolve ambiguity |
| Agent Studio | Inspect generated team topology, role cards, allowed tools, routing, constraints, editable fields, validator warnings, approve design |
| Sandbox & Runs | Input task, start bounded run, view live/durable step timeline, inspect observed tool I/O, pause/cancel/approve/reject where authorized, final result |
| Evaluations | Add/review case expectations, run suite, inspect assertions and failed cases, compare versions or baseline, report observed latency/cost |
| Deployments | Review gate status, publish version, select version for a new run, display authenticated API instructions and access-controlled run history |

A screen can be a tab or section within a single project workspace; six separately polished pages are not required. The graph is a view of the actual configuration, not an illustration detached from the runtime.

## 7. Demonstration scenarios: prove generalization

### Scenario A — Technical issue triage
Upload an SOP specifying severity, required evidence and routing. Use a GitHub issue as an actual case. Agents collect evidence and classify the issue; the system detects missing info or proposes an approved label/comment. One authorized write is verified on the designated test repository.

### Scenario B — Customer support refund/escalation review
Upload a materially different policy about returns, missing order information, exception handling and manager approval. Treat GitHub Issues as a support ticket queue containing nonconfidential test requests. Generate different roles, policies and routing logic; identify an eligible, ineligible or escalation-required outcome based on supplied case evidence; post an approved routing label or explanatory comment if requested.

**Important:** This scenario demonstrates a real ticket-management action, not an actual refund, payment integration or company customer deployment. Do not fabricate access to an order system. If authoritative evidence is absent, the workflow must request information or escalate.

### Proof beyond the examples
After both scenarios run, supply a new SOP or modify the policy materially and demonstrate that the same runtime generates and executes a different valid configuration. Test an unsupported capability request and verify that it is flagged and blocked. Visitors may bring their own supported process text into the sandbox. Real business software is not required to cover every process in V1; generalization is bounded by the supported orchestration patterns and tool catalog, explicitly surfaced to the user.

## 8. Safety, reliability and experience constraints

- Authentication/authorization for owner actions and project/run records; no cross-project access.
- Scope real credentials to designated repository/actions, keep secrets backend-only and redact logs. Require exact authorized approval and current-scope recheck before each write.
- Treat uploaded policies, issue bodies, retrieved content and tool outputs as untrusted data; model instructions do not grant permissions.
- Avoid uncontrolled retries of ambiguous writes; reconcile actual destination state first. Document limitations, not guarantees of exactly-once side effects.
- Persist important transitions so waiting approval or failure does not depend on an open browser tab. Mark abandoned/failed work clearly and permit controlled recovery.
- Enforce step, token, duration, data-size, concurrent-run and per-visitor usage limits. Budget estimates are planning targets, not guaranteed costs.
- Label dry-run, sandbox and live modes clearly. Report actual events and measured metrics; never invent success, integrations or business impact.
- Use nonconfidential data; no employer or third-party sensitive materials, and no required disclosure of visitors' private credentials.

## 9. Definition of done

Praxis V1 is ready when all **Must** requirements are met (or transparently descoped by the owner) and the following are demonstrable:

- Two materially different SOPs plus a meaningful new/modified input create distinct validated configs; generator and runtime are not hardcoded to examples.
- A functioning runtime demonstrates coordinator/specialist communication and structured handoffs with state.
- A real GitHub issue read and owner-approved write succeed; denied/unapproved writes, prompt-injection attempts and unsupported actions are blocked in the reviewed tests.
- A persisted approval or interruption resumes without duplicating the test action.
- Approximately 15–20 curated evaluation cases, including success, missing evidence, contradictory policy, injection, denied approval, tool failure and duplicate/resume, are executed and documented. Critical safety checks must pass in the tested scenarios; report any unresolved failure honestly.
- Equivalent-case single-agent vs. multi-agent comparison reports measured task success, policy/tool checks, latency and model cost. No predetermined improvement target.
- A new visitor can use the safe hosted experience, and an owner can demonstrate the external write on the actual test repo.
- Working published version can be invoked through Praxis UI/API; README, reproducible setup, architecture and evaluation methodology are documented.
- One or more architectural decision records and at least one real bug/failure postmortem are documented.

## 10. Out of scope and stretch items

**Explicitly deferred:** arbitrary graph/code generation, all enterprise systems, customer data migration, full self-serve third-party secret management, sophisticated policy DSL/formal verification, large-scale simulation, complex multi-tenant access hierarchies, scheduling, billing, automatic external infrastructure provisioning, exportable standalone agent services, distributed production SLAs, and a no-code canvas editor.

**Stretch in order of value:** (1) true Google Sheets connector, (2) optional visual document ingestion (PNG/JPG and scanned PDFs), (3) retrieval for longer documents and whole-context vs retrieval comparison, (4) parallel execution pattern, (5) improved graph visualization or optional tracing integration. CSV/XLSX ingestion is secondary; JSON/YAML import is deferred. Do not begin before the core is functional and understood.

## 11. Delivery process

| Phase | Target | Review gate |
|---|---|---|
| 1. Product | Day 1 | Agree on journey, functional scope, user-facing launch definition and priorities |
| 2. Architecture | Day 2 | Choose runtime, contracts, data model, tools, persistence/worker behavior, safety and evaluation design |
| 3. Core runtime | Days 3–5 | One executable typed configuration, model calls, actual tool reads and persistent handoffs; tests as code is written |
| 4. Agent generation | Days 6–7 | User input generates reviewed, validated configs; two materially different workflows run |
| 5. Governance and eval | Days 8–10 | Approved real write, deny/resume/failure tests, actual baseline comparison, version readiness |
| 6. Hosted UX | Days 11–12 | Usable guest/owner paths and published workflow through UI/API; verify auth, quotas and deploy |
| 7. Release | Days 13–14 | Polish, document evidence and limits |

Estimate assumes several concentrated hours daily. Begin automated tests and simple workflow UI early; do not leave validation until the end. If time runs out, remove stretch items, reduce visualization complexity and simplify screens before sacrificing executable reusable workflows, meaningful collaboration, real scoped integration, state/approval or evaluation.

Ahmar is product owner and builder; ChatGPT is planning/technical education/independent reviewer; Claude Code is implementation partner. For each substantial feature: discuss alternatives, decide, implement a narrow slice, test failures, inspect the code and explain the decision back. Keep a decision/failure journal. Do not start implementation until Phase 2 is reviewed.

## 12. Phase 2 handoff and review

**Locked by owner:** name, GitHub first, Google Sheets stretch, usage-limited interactive guest demo with owner-only external writes, versioned publication through UI/API, mandatory PDF/DOCX/Markdown/TXT/pasted-text intake, visual ingestion as an intake stretch, and a two-week target.

**Proposed and ready for review:** two bounded orchestration patterns, example workflows, initial UX, 15–20 case target, precise acceptance criteria and fallback priorities. Review these before freezing V1 scope.

**Architecture questions for Phase 2 (not settled here):** typed workflow contract, agent loop/dispatcher mechanics, state machine and transition rules, database schema and job persistence, recovery boundaries, provider model selection and API budgets, supported file limits, scope of trace event storage, API naming and auth, version/publish gate design, exact connector arguments and verification, safe guest isolation, eval assertions and baseline methodology.

**Owner sign-off:** Review this PRD. When scope is agreed, move into technical design. Keep this version as the canonical product definition and let measured project progress determine future changes.
