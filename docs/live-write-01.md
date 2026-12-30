# Live GitHub write demonstration 01 (Milestone 5.3)

**Date:** 2026-12-29 (UTC times below). **Code:** commit `939a636`. **Result:** all four scenarios ended as expected, with three live write attempts in total.

This was a demonstration with scripted replies and a handwritten workflow. It is not an evaluation of agents, and one success per scenario is not a measure of reliability.

## Setup

- **Target:** issue 1 of a private repository made for this purpose. Allowed label: `praxis-test`. The target was fixed before the first scenario.
- **Used:** the real worker loop, approval API, PostgreSQL and GitHub. Schema `praxis_live_01`; the main `praxis` schema was not used.
- **Decisions:** Ahmar saw the exact action and its hash each time, and approved or rejected it in the conversation. Claude passed the decision on and ran the commands.
- **Costs:** none. No model was called.

## Results

| # | Scenario | Decision | Attempts | Issue before → after |
|---|---|---|---|---|
| 1 | Comment, with a new worker process after the pause | Approved | 1 | 0 → 1 comments |
| 2 | Label `praxis-test` | Approved | 1 | no label → `praxis-test`; still 1 comment |
| 3 | Comment | Rejected | 0 | unchanged |
| 4 | Comment; worker killed after GitHub's answer | Approved | 1 | 1 → 2 comments |

| # | Action ID | SHA256 of the action | GitHub result |
|---|---|---|---|
| 1 | `4b47e7e8-9898-466b-9698-a13cc03274cc` | `5537605ccd39db09daf67e5faf06157aec3bffe334b27612a879c4d81f77d7a7` | comment 8200305179 |
| 2 | `37a16952-99dd-4912-bedf-1b2b6a8a1719` | `e378e9fb209654152a97f75cf64e2859f9da3406b22f83ad5c35103acb53212b` | label present |
| 3 | `e70ba368-b7e4-4ff7-86d4-cbde1957b27e` | `1eab5e7dd6c011ce5fba2d4fe58e7ea9375d401d3b6c157fcdd2c11e16a9cd01` | nothing sent |
| 4 | `6bc261aa-d6f5-4929-a5f5-ebffbc84f8ea` | `e3f53c5b2dae52a24ec1f65d90c25a30882538b50257352fde85b39410d27538` | comment 8200627566 |

Both comments have exactly the approved text, and each marker appears once.

**Decisions are final.** After every scenario, deciding about the same action again was refused with `already_decided`. The rejected action was also refused by the product's API when the tool's own block was bypassed.

**The crash (scenario 4), in order:**

1. The worker sent the comment, GitHub answered, and the worker killed itself before saving (exit by SIGKILL).
2. The action's record said `sending`. The operating system confirmed that the process was gone.
3. Starting a worker again was refused, and so was `resume`. Neither sent anything.
4. After `interrupt --force` the outcome was `uncertain`. `reconcile`, with live writes off, found the comment by its marker and recorded `performed`.
5. A new worker finished the run without sending. The history is `sending`, `uncertain`, `sender_gone`, `performed`.

The full log is [not published](public-release.md), because it links to the private repository.

## What this does not show

- **A model choosing a write,** or a generated workflow proposing one. The Architect is still not offered the write tools. Required before Praxis is presented as a complete governed automation product.
- **A write in the product itself.** The server and the worker still cannot write to GitHub; only the demonstration tool can.
- **Unclear answers from the real GitHub,** such as timeouts, server errors and rate limits, expired approvals and the fourth attempt. These were tested only with a made-up GitHub.
- **The 15-minute path.** The comment was found at once, so `not_observed` was not needed.
- **Repeated success.** Each scenario ran once, on one issue.

## Remaining limitations

- A worker suspended exactly between its last check and the write still sends when it wakes up. Nobody can settle that write before, and it is recorded afterwards.
- Whether a sending process is gone can only be checked on macOS, on the same computer. To be solved for hosting.
- For labels, "performed" means that the label is there, not who set it.
- There is no login: whoever holds the local API token is the owner.
- The token's permission also covers editing, closing and deleting in that repository. **Revoke it now that the demonstration is over.**
- The count of attempts comes from Praxis's own records, one before each request, and agrees with what is on the issue. GitHub's own request log was not checked.
