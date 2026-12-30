# Technology change readiness review SOP

Document CI-CHANGE-01 | Version 1.0 | Fictional training procedure

## 1. Intake

Review a proposed change to an internal technology service before it is scheduled. A human submits one text record named change_request, containing the information below. The workflow receives this record as its only input and must not look up other information or use external tools.

Record the change reference, affected service, target environment (production or nonproduction), expected customer-facing downtime in minutes, whether an active incident is explicitly confirmed, whether the change migrates production data, the status of testing, and the status of rollback validation. Incident and migration indicators must be explicitly yes or no. Testing and rollback statuses are passed, failed, or unknown. A downtime estimate may be zero.

Use a later explicit correction to replace the earlier value of the same field. When statements conflict without a clear correction, mark the affected field unknown and explain the conflict. Missing, ambiguous or invalid values are unknown, not negative answers. Do not invent missing facts.

## 2. Select the recommended review path

Apply the following rules in order. Once a rule applies, do not select a lower-priority path. Always list outstanding information and unresolved conflicts, even when an elevated review is already indicated.

Emergency review: If an active incident is explicitly confirmed, recommend emergency review by the incident lead, regardless of other missing information. This recommendation does not authorize the change.

Enhanced review: If there is no confirmed active incident, recommend enhanced change review if at least one of the following is confirmed: production customer-facing downtime of 30 minutes or more; migration of production data; or a failed rollback validation for a production change. A confirmed enhanced-review criterion still applies when another field is unknown. Identify each confirmed criterion.

Request information: If neither emergency nor enhanced review applies and any required intake field is unknown, request the specific missing or conflicting information. Do not select standard review while a required field is unknown.

Hold for remediation: If all required fields are known, neither elevated path applies, and testing or rollback validation has failed, recommend remediation before further review.

Standard review: Recommend standard human change review only if every required field is known, neither elevated path applies, and testing and rollback validation have both passed. Standard review is not permission to implement.

## 3. Review record and authority

Return the change reference, recommended review path, applicable rule, supporting facts, missing or conflicting information, and the next action for a human. Distinguish known facts from unknown information.

The review is advisory. The workflow must not schedule, approve, deploy, modify a system, contact a reviewer or execute the proposed change. A human reviews the returned record, determines who receives it and performs any authorized action outside the workflow.
