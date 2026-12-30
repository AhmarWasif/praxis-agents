# Plan: authentication and deployment (Phase 6, second part)

**Status, 2026-12-29:** approved by Ahmar, with one change: hosting must be free. **6.5 to 6.7 are built and tested on this computer**, except for the Linux tests (see "Not checked yet"). Migration `0008` is applied to the development database, after a verified backup. The exact steps for hosting are in `docs/deployment-steps.md`. **2026-12-30:** steps 1 to 7 are done, see "First deployment" in `docs/decision-log.md`. The guest demo is open and the worker is not deployed. Nothing was paid or pushed.

**Decided by Ahmar:** Vercel for the frontend, Railway for the backend and worker, Supabase for the database. Guests get a scripted sandbox. The owner gets real AI in the sandbox, with spending controls.

## What each person can do

| | Guest (public) | Owner (signed in) |
|---|---|---|
| Start | Opens the address, no account | Signs in with GitHub |
| Documents | The sample process only | Own text and Markdown; PDF and Word are switched off in hosting |
| Brief, design, edits, approvals, runs | Yes, with scripted replies, marked as scripted | Yes, with real Claude |
| Claude calls | None. The program has no key | Yes, within the spending limits |
| GitHub | None. Sandbox tickets | None. Sandbox tickets |
| Data | Only their own session, deleted daily | Kept |

**Live GitHub writes stay out of the hosted system.** It gets no GitHub token at all. `livewrite` remains a local command.

**Still open in the PRD afterwards:** guests bringing their own process text (P-14; scripted replies only fit the sample), and publishing a version (P-13).

## Shape

```
 guest or owner
      | https
 [ web ]     Vercel. The only address people use. Holds no Claude key or database login
      | https, always with a key only our web app has
      |
      |-- owner's session --> [ api ]    Railway --> Supabase, schema praxis
      |                       [ worker ] Railway --> same, and Claude (paid)
      |
      '-- guest's session --> [ demo ]   Railway --> Supabase, schema praxis_demo
                              scripted API and workers in one program
```

**The demo is a separate program with its own database role and schema.** Both use the same runtime, checks and approval code. If the ownership check ever had a fault, a guest could still not reach the owner's work, a Claude key or money, because the demo program has none of them.

Vercel is outside Railway's private network, so `api` and `demo` need public addresses. They are protected by the checks below, not by being hidden. The worker gets no address.

## Access controls

Each request passes these in order. Any failure ends it.

1. **Web app:** exact host name, own-origin check for every change, the existing list of allowed routes, and one rate limit per visitor address in Vercel's firewall (its free plan includes one such rule).
2. **Gateway key:** today's shared API token becomes the proof that a request came through our web app. `api` and `demo` have different keys. It no longer says who somebody is.
3. **Who it is:**
   - **Owner:** a Supabase Auth token. `api` checks signature, algorithm, issuer, audience and expiry itself, then that the user ID is the one allowed. New sign-ups are switched off.
   - **Guest:** a random 256-bit session number in a cookie. The database stores only its hash. Guests do not use Supabase Auth: all requests would come from Vercel's servers, so its limit of 30 guest sign-ins an hour per address could hit all visitors together.
4. **Ownership:** every project has an owner. One function goes from any ID (document, brief, task, version, run, approval) to its project and compares the owner. Somebody else's ID gives the same "not found" as one that does not exist.
5. **Database:** see below.

Both session cookies are `httpOnly`, `Secure` and `SameSite=Lax`, so no script in the page can read them. Signing out removes the cookie; an owner token already issued stays valid until it expires, by default after an hour.

**A test walks through every route** of both programs with no key, no session, an expired token, a forged token and a stranger's session. A new route without a check fails it.

## Database isolation

| Role | May | May not |
|---|---|---|
| Administrator | Apply migrations, from Ahmar's computer only | Be stored on Vercel or Railway |
| `praxis_api` | Read and add in `praxis`; change only what a request must change | Change tables, see `praxis_demo` |
| `praxis_worker` | Claim jobs, save runs and costs in `praxis` | Change tables, see `praxis_demo` |
| `praxis_demo` | Everything inside `praxis_demo`, of one guest at a time | See `praxis` |

- **Row level security** is already on for every table, but has no rules, so a restricted role would see nothing. Rules are added for these roles; in the demo they also separate the sessions.
- **Migration `0008`** adds the owner of a project, who confirmed a brief and approved a design, and the spending records. Migrations 0001 to 0007 are not touched.
- **Guest data:** rows cannot be deleted one by one, by design. The demo therefore empties its own schema once a day. That rule stays untouched for the owner's records.
- **Production is a new Supabase project.** The present one keeps development data and benchmark records. The free plan allows two active projects.
- **Connections:** the pooler allows 15 at once for each role on the free plan, and the API opens one per request. `api` and `demo` get a limit of 10 at once and answer "busy" beyond it. A crowd in the demo cannot use up the owner's connections.

## Spending controls

Today every run and design has a token limit. That is not enough for hosting: 200,000 tokens for a run could cost about 2 dollars in the worst case, and 400,000 for a design about 4 (Sonnet 5.6, all counted at the output price). Measured runs cost about 0.08 dollars on average.

1. **Checked before every paid call.** The worker reserves the most that call can cost. If that would pass the daily or monthly limit, the call is not made and the run or design ends with the reason `spending_limit`. Afterwards the reservation is replaced by the real cost. If the program dies in between, the full reservation stays counted.
2. **Limits:** 3 dollars a day, 15 dollars a month, counted in UTC. A setting can lower them, never raise them.
3. **Off switch:** `python -m praxis.spending pause`, from Ahmar's computer, stops all paid work at once.
4. **Last resort outside our code:** a Claude Console workspace of its own for production, with its own key and a monthly limit of 20 dollars.
5. **Existing limits stay:** steps, calls, tokens, time, one job at a time, no automatic retry by the Claude library.
6. **Visible:** the app shows what was spent today and this month.

**Demo limits:** 2 projects, 12 design tasks, 10 runs and 150 changes per session, 200 sessions a day, and a "busy, try again" message when 20 jobs are waiting. One person could use up the 200 sessions; Vercel's one rate limit rule belongs on `/auth/demo`.

## Credentials

| Secret | Where | Not in |
|---|---|---|
| Claude key (production workspace) | `worker` | web, api, demo |
| Database login, one per role | The service with that role | web |
| Gateway keys, one each for `api` and `demo` | web and that service | the browser |
| Supabase address and publishable key (not secret) | web, api (address) | |
| Supabase secret key, administrator login, GitHub tokens | Nowhere in hosting | |

- Ahmar enters them in Railway and Vercel directly. They never pass through this chat, the repository or a log.
- Each program checks at the start that it has what it needs **and nothing it should not have**: `demo` refuses to start with a Claude key, `api` with a Claude or GitHub key. All refuse to start in hosted mode with developer mode or live tools on.
- **Replacing a gateway key without interruption:** the service accepts an old and a new one for a short time. Database and Claude keys: create new, change, restart, delete old. Tried once before the launch.
- Vercel preview builds get no secrets, and automatic builds from GitHub are off.

## Governance that stays as it is

- Only a confirmed brief can be designed, only a reviewed version approved, only an approved version run.
- Every write needs an approval of that exact action, with an expiry. An uncertain write is never repeated by itself.
- Validation, tool limits, immutable records and the marks for untrusted text do not change. `praxis/runtime`, `workflow` and `tools` should need no change except the new failure reason.
- A guest approves only actions in their own sandbox session.
- All existing tests stay as they are. The local mode keeps working.

**A limit to remember:** Praxis checks that a cited source exists, not that the conclusion follows from it. The person approving remains the check.

## Costs per month

| | Start | Remark |
|---|---|---|
| Vercel Hobby | 0 | Only for personal, non-commercial use. Pro is needed otherwise |
| Railway Free | 0 | 5 dollars of use included each month. See below |
| Supabase Free | 0 | 500 MB, no automatic backups. Pro is 25 dollars |
| Claude | what you use, at most 15 dollars | Limit above |
| **Total** | **0, plus Claude** | |

### Does it fit into Railway's free 5 dollars?

**Yes, by my estimate.** Railway charges 10 dollars per GB of memory and 20 dollars per processor for a full month.

| | Estimate per month | Basis |
|---|---|---|
| `worker`, awake all the time | 1.10 to 1.60 | 0.1 to 0.15 GB, and about 0.10 for the processor |
| `api` and `demo`, asleep when nobody uses them | 0.40 to 0.50 | A few hours of use a day |
| **All three** | **about 1.50 to 2** | |
| All three, if none ever slept | 4.50 to 4.70 | Still inside, without room to spare |

Measured on this Mac, not on Railway: an idle API and worker used 0.34% of one processor and 48 to 154 MB.

- **The worker cannot sleep.** It asks the database for work, and Railway counts that as activity. After five minutes without work it now asks every 10 seconds instead of every 2. A new job can therefore wait up to 10 seconds.
- **The demo can sleep.** Its workers close their database connections after 60 seconds without a visitor. Railway puts a service to sleep after 5 to 10 quiet minutes.
- **The first visitor after a pause waits.** The app repeats a read until the backend is awake, and never repeats a change.
- **If the 5 dollars are used up,** the services stop until the next month. Nothing is charged.
- **The free plan also means:** at most 3 services of 0.5 GB, no domain of our own at Railway (not needed), logs for 3 days, and Railway chooses the region.
- **A new account starts with a 30 day trial.** It may block the database port until the account is verified through GitHub.

**Supabase Free** pauses a project after about a week with little activity. It is then started again by hand. I did not build a trick around that.

## Steps

Each step is reviewed before the next. **6.5 to 6.7 are local and free.** Nothing is created or paid before 6.8.

| Step | What | Done when |
|---|---|---|
| **6.5 Ownership and database** | Migration `0008`, ownership check, the three roles, row level security rules | A stranger gets "not found" on every route. All tests pass with the restricted roles. The demo role cannot read `praxis` |
| **6.6 Sessions and spending** | Token check, owner sign-in, guest sessions, limits before each paid call, off switch | Forged, expired and foreign tokens are refused. With a limit of 0 not one call reaches the fake Claude, also with two workers and after a crash |
| **6.7 Hosted mode** | Host settings, start checks, the demo moved from `tests/` to a program of its own with its limits, PDF and Word switched off | All browser journeys pass in hosted mode on this computer, as guest and as owner |
| **6.8 Private preview** | The accounts and services below. Guests off | Owner signs in, one paid design and run in the sandbox, restart while an approval waits, backup restored, key replaced |
| **6.9 Public** | Guests on | Guest journey on a phone, limits reached on purpose, guest tries the owner's IDs, daily reset seen |

### Deployment steps in 6.8 and 6.9

1. **Ahmar:** create the Supabase production project, switch off its Data API and new sign-ups, register the GitHub login, sign in once by invitation. Create the Railway project and the Claude workspace with its limit.
2. **Ahmar, with commands I prepare:** create the roles and apply all migrations from this computer.
3. Railway chooses its region on the free plan. So create the Railway project first, then Supabase and Vercel in the same region.
4. Upload `demo`, then `api`, then `worker` to Railway, then `web` to Vercel, from this computer with their command line tools. No push to GitHub is needed.
5. Run the smoke test: health, refusals without key or session, sign-in, one free demo journey.
6. The paid check, once, within an agreed limit.
7. Guests on, after a second approval by Ahmar.

**Going back:** both hosts can start the previous release again. Migrations only add, so the older program should work with the newer database; this is not tested yet. Guests can be switched off alone. A backup is made before every migration.

## Risks

| Risk | Answer |
|---|---|
| A release stops the worker in the middle of a run (Railway waits 0 seconds by default) | Raise the waiting time and release when nothing is running. The worker already finishes its job when asked to stop. If it is cut off, an operator resumes the run, as today |
| On Linux a parser process could read the API's secrets if it runs as the same user | PDF and Word files are switched off in hosting, before their content is looked at |
| Vercel accepts about 4.5 MB per request, Praxis 5 MB | The hosted limit becomes 4 MB, with a clear message |
| Many guests at once, or a script | Limits per address, session and day. In the worst case the demo stops and the owner's side goes on, unless Vercel's or Railway's monthly limit is reached |
| The demo fills the 500 MB that both schemas share | The daily session limit and reset, and a size check that stops new sessions |
| Railway builds with Python 3.13 by default | Version fixed to the tested one; to be proven in 6.8 |

## Decisions, approved on 2026-12-29

1. **Separate demo program and schema**, as described (recommended).
2. **New packages:** `PyJWT` with `cryptography` for checking tokens; `@supabase/supabase-js` and `@supabase/ssr` for signing in. Writing this ourselves would be riskier.
3. **Limits:** 3 dollars a day and 15 a month for Claude, 20 in the Console. The 10 dollars at Railway no longer apply: the plan is free.
4. **Supabase Free** with a manual backup before each migration.
5. **Vercel Hobby** is allowed only for personal, non-commercial use, which this is.

Migrating the main database, accounts, the paid check, opening to guests and pushes each need a separate yes.

## Not checked yet

- **The parser on Linux** passes its tests and gives up root's rights. It still has no memory limit, so PDF and Word stay off.
- A second GitHub account at the real sign-in. Only the tests with a stand-in show that it is refused.
- The database tests on Linux.
- The worker's real traffic against Supabase's free 5 GB a month.
- A longer stopping time for the worker.
- A whole day's use at Railway. Idle, each program used about 240 MB.

## Sources, read on 2026-12-29

- **Supabase:** [signing keys](https://supabase.com/blog/jwt-signing-keys), [server-side sign-in](https://supabase.com/docs/guides/auth/server-side/advanced-guide), [sign-in limits](https://supabase.com/docs/guides/auth/rate-limits), [connecting with an own role](https://supabase.com/docs/guides/database/connecting-to-postgres), [connection limits](https://supabase.com/docs/guides/platform/compute-and-disk), [prices](https://supabase.com/pricing)
- **Railway:** [private network](https://docs.railway.com/networking/private-networking/how-it-works), [prices](https://docs.railway.com/pricing), [spending limits](https://railway.com/features/usage-limits), [time to stop](https://docs.railway.com/guides/rotate-credentials-zero-downtime), [Python builds](https://railpack.com/languages/python/), [free plan](https://docs.railway.com/pricing/plans), [free trial](https://docs.railway.com/pricing/free-trial), [sleeping services](https://docs.railway.com/deployments/serverless)
- **Vercel:** [request limits](https://vercel.com/docs/functions/limitations), [rate limiting](https://vercel.com/docs/vercel-firewall/vercel-waf/rate-limiting), [builds from Git](https://vercel.com/docs/project-configuration/git-configuration), [terms](https://vercel.com/legal/terms)
- **Claude:** [workspaces and their limits](https://platform.claude.com/docs/en/manage-claude/workspaces)
