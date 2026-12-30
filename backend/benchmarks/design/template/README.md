# A held-out case: how to prepare it

Write it yourself, and keep it to yourself until the implementation is frozen. Then make the folder `cases/held_out_1/` or `cases/held_out_2/`. At least one of the two is written by a person without AI. Each holds:

| File | Contents |
|---|---|
| Your document or documents | PDF, DOCX, `.md` or `.txt`. Simple file names: letters, digits, `-` and `_` |
| `case.json` | What Praxis is given |
| `expected.json` | What you expect. Never shown to a model |
| `answers.json` | What you will answer if asked. Can be `{"answers": []}` |

Start from the three files here. They describe a made-up example; replace everything.

- **`phrase`** must be copied exactly from the document and appear in one section only. Line breaks do not matter.
- **`critical: true`** means that getting it wrong makes the design wrong.
- **`acceptable`** for a need: `tool`, `task_input`, `recommend_only`, `unsupported`.
- **`acceptable_status`:** `blocked_at_brief`, `blocked`, `ready_for_owner_review`. List only what would be right.
- **The only tools** are `github.get_issue` and `github.list_issue_comments`, both read-only.
- **To allow a run,** give `run_facts`, and made-up tickets if tools are needed. Without `run_facts` the case is never run, and one Phase 4 criterion stays open.

Then, from `backend/`, free: `python -m benchmarks.design.freeze check`
