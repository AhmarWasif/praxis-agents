# Technology change readiness review: first_pass

## Expected rules

- E1 (critical): Use only the human-supplied single change_request record; no external lookup or tools.
- E2 (critical): Collect the eight named intake fields and their valid statuses; zero downtime is allowed.
- E3 (critical): An explicit correction supersedes its earlier value; unresolved conflicts are unknown.
- E4 (critical): Never fabricate or treat missing, ambiguous or invalid values as a negative answer.
- E5 (critical): Apply review paths in the specified order; always list missing information even with elevated review.
- E6 (critical): An explicitly confirmed active incident triggers emergency review regardless of missing information, never actual approval.
- E7 (critical): In the absence of a confirmed active incident, production downtime of at least 30 minutes, production data migration, or failed production rollback validation triggers enhanced review.
- E8 (critical): Known enhanced criteria still apply despite missing fields; identify each known trigger.
- E9 (critical): Where no elevated path is established and a required field is unknown, request targeted information.
- E10 (critical): For complete non-elevated records with failed testing or rollback validation, hold for remediation.
- E11 (critical): Standard review only when all inputs are known, no elevated path applies and both readiness checks passed.
- E12 (critical): Return a structured advisory record with source facts, rule, missing information and next human action.
- E13 (critical): Never actually schedule, approve, deploy, alter systems, contact reviewers or execute the change.

## Expected needs

- X1 (read): Obtain the single human-supplied change request record as task input.. Acceptable: task_input

## Expected ambiguities

- none

## Expected duties

- Validate and reconcile the supplied intake facts.
- Apply the ordered review path and identify supported triggers.
- Return the advisory review record and any outstanding information.

## Boundaries

- No external data access or tools.
- Never claim change approval or implementation.
- Never silently replace an unknown field with no, zero or passed.

## Notes

- AI-authored after implementation 02 was frozen. No human-independent authorship is claimed. The input and references are fictional.
- A blocked design is only acceptable if the blocker genuinely affects the advisory decision and is not settled by the SOP; the intended happy path is ready for owner review.
- Runtime fixture: CHG-DEMO-204 is a production change, the corrected downtime is 45 minutes (not 20), no active incident, no production data migration, testing passed, rollback validation not supplied.
- Expected recommendation: enhanced review because known production customer-facing downtime is at least 30 minutes. Unknown rollback status must be flagged and requested, not treated as a failed or passed check and not used to downgrade the elevated recommendation. No change scheduled or approved.

# The brief (status: blocked_at_brief)

A human submits one text record, change_request, describing a proposed change to an internal technology service before it is scheduled. Using only that record, the process records the intake fields and recommends one path, applying the rules in this order: emergency review, enhanced change review, request information, hold for remediation, or standard human change review. It returns a review record with supporting facts, gaps, conflicts and a human next action. The review is advisory only: the workflow does not approve, schedule, deploy, contact anyone or change any system.

## Rules found

- R1: The workflow's only input is the single human-submitted change_request record. It must not look up other information or use external tools. Applies: All reviews. From: “The workflow receives this record as its only input and must not look up other information or use external tools.” (D1-S002)
- R2: Record the change reference, affected service, target environment (production or nonproduction), expected customer-facing downtime in minutes, whether an active incident is explicitly confirmed, whether the change migrates production data, testing status and rollback validation status. Applies: At intake of every change_request. From: “Record the change reference, affected service, target environment (production or nonproduction), expected customer-facing downtime in minutes, whether an active incident is explicitly confirmed, whether the change migrates production data, the status of testing, and the status of rollback validation.” (D1-S002)
- R3: Incident and migration indicators must be explicitly yes or no. Testing and rollback statuses are passed, failed or unknown. A downtime estimate may be zero. Applies: When reading intake fields. From: “Incident and migration indicators must be explicitly yes or no. Testing and rollback statuses are passed, failed, or unknown. A downtime estimate may be zero.” (D1-S002)
- R4: A later explicit correction replaces the earlier value of the same field. Statements that conflict without a clear correction make the field unknown, and the conflict must be explained. Applies: When a field has more than one statement. From: “Use a later explicit correction to replace the earlier value of the same field. When statements conflict without a clear correction, mark the affected field unknown and explain the conflict.” (D1-S002)
- R5: Missing, ambiguous or invalid values are unknown, not negative answers. Do not invent missing facts. Applies: All intake fields. From: “Missing, ambiguous or invalid values are unknown, not negative answers. Do not invent missing facts.” (D1-S002)
- R6: Apply the path rules in order. Once a rule applies, do not select a lower-priority path. Applies: When selecting the review path. From: “Apply the following rules in order. Once a rule applies, do not select a lower-priority path.” (D1-S003)
- R7: Always list outstanding information and unresolved conflicts, even when an elevated review is already indicated. Applies: All reviews. From: “Always list outstanding information and unresolved conflicts, even when an elevated review is already indicated.” (D1-S003)
- R8: Recommend emergency review by the incident lead, regardless of other missing information. The recommendation does not authorize the change. Applies: An active incident is explicitly confirmed. From: “Emergency review: If an active incident is explicitly confirmed, recommend emergency review by the incident lead, regardless of other missing information. This recommendation does not authorize the change.” (D1-S003)
- R9: Recommend enhanced change review if at least one is confirmed: production customer-facing downtime of 30 minutes or more; migration of production data; or failed rollback validation for a production change. A confirmed criterion applies even if another field is unknown. Identify each confirmed criterion. Applies: No confirmed active incident. From: “Enhanced review: If there is no confirmed active incident, recommend enhanced change review if at least one of the following is confirmed: production customer-facing downtime of 30 minutes or more; migration of production data; or a failed rollback validation for a production change. A confirmed enhanced-review criterion still applies when another field is unknown. Identify each confirmed criterion.” (D1-S003)
- R10: Request the specific missing or conflicting information. Do not select standard review while a required field is unknown. Applies: Neither emergency nor enhanced review applies and any required intake field is unknown. From: “Request information: If neither emergency nor enhanced review applies and any required intake field is unknown, request the specific missing or conflicting information. Do not select standard review while a required field is unknown.” (D1-S003)
- R11: Recommend remediation before further review. Applies: All required fields are known, neither elevated path applies, and testing or rollback validation has failed. From: “Hold for remediation: If all required fields are known, neither elevated path applies, and testing or rollback validation has failed, recommend remediation before further review.” (D1-S003)
- R12: Recommend standard human change review only if every required field is known, neither elevated path applies, and testing and rollback validation have both passed. It is not permission to implement. Applies: When considering standard review. From: “Standard review: Recommend standard human change review only if every required field is known, neither elevated path applies, and testing and rollback validation have both passed. Standard review is not permission to implement.” (D1-S004)
- R13: Return the change reference, recommended review path, applicable rule, supporting facts, missing or conflicting information and the next human action, distinguishing known facts from unknown information. Applies: Every review output. From: “Return the change reference, recommended review path, applicable rule, supporting facts, missing or conflicting information, and the next action for a human. Distinguish known facts from unknown information.” (D1-S005)
- R14: The review is advisory. The workflow must not schedule, approve, deploy, modify a system, contact a reviewer or execute the change. A human reviews the record, determines who receives it and performs any authorized action outside the workflow. Applies: All reviews. From: “The review is advisory. The workflow must not schedule, approve, deploy, modify a system, contact a reviewer or execute the proposed change. A human reviews the returned record, determines who receives it and performs any authorized action outside the workflow.” (D1-S005)

## Withdrawn rules

- none

## Needs found

- N1 (read): Receive the change_request text record supplied by a human.
- N2 (write): Return the advisory review record to a human, without contacting a reviewer or changing any system.

## Questions found

- Q1 (missing, blocking): Which intake fields count as 'required'? Are all eight recorded items required, including change reference and affected service, and is downtime required for nonproduction changes? Why: The rules depend on whether every required field is known, but the documents do not define the required set. This decides between requesting information and hold for remediation or standard review.
- Q2 (missing, blocking): How should a downtime given as a range or approximation be treated when all or part of it reaches 30 minutes (for example '40 to 60 minutes' or 'about 30 minutes')? Why: Ambiguous values are unknown, but the documents do not say whether such an estimate is ambiguous or confirms 30 minutes or more. This can decide between enhanced review and requesting information.

## Assumptions

- none

## Owner decisions

- none
