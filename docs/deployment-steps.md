# Deployment steps: Supabase, Railway, Vercel and GitHub sign-in

Prepared on 2026-12-29 from the current documentation. **Steps 1 to 7 were done on 2026-12-30**, with the address `https://praxis-agents.vercel.app`; the public demo is open. Step 8 was done for one test and undone again. Everything uses free plans. The design and its limits are in `docs/deployment-plan.md`.

**Rules for every step**

- Never enter a card and never press "Upgrade".
- Passwords and keys go from your password manager straight into the host's settings. Never into this repository, a chat or a command line.
- Nothing is pushed to GitHub. The files are uploaded from this computer.
- No step costs Claude money until step 8, which needs its own approval.

## 1. Prepare this computer

1. Install the two upload tools: `brew install railway`, and use Vercel's through `npx vercel`.
2. Make a clean copy of the committed code. It holds no `.env`, no tests and no backup:

```bash
cd path/to/praxis-agents
rm -rf ~/praxis-release && mkdir ~/praxis-release
git archive HEAD backend frontend | tar -x -C ~/praxis-release
rm -rf ~/praxis-release/backend/tests
```

3. Make five secrets, each with `openssl rand -hex 32`, and store them in your password manager: three database passwords (api, worker, demo) and two gateway keys (api, demo).

## 2. Railway: create the project first

Railway chooses the region on the free plan, and the others should follow it.

1. Sign up at railway.com **with GitHub**. An account that is not verified may have the database port blocked.
2. A new account gets a trial. On the Plans page, switch to **Free** when it is offered. No card is needed.
3. Create an empty project `praxis` with one empty service named `demo`.
4. In `~/praxis-release/backend`: `railway login`, `railway link` (choose the project), then `railway up --service demo --detach`.
5. This first start fails with `missing: PRAXIS_DATABASE_URL, …`, as it should. Note the region in the service's settings.

**Stop if** Railway asks for a card.

## 3. Supabase: a new project

The present project keeps your development data and is not used in hosting. The free plan allows two active projects.

1. Create a project `praxis-production` in the region closest to Railway's. Store the administrator password in your password manager.
2. **Data API:** turn off "Enable Data API". Praxis does not use it.
3. **Database settings:** enforce SSL and download the certificate, to `~/.config/praxis/production-ca.crt`.
4. **JWT signing keys:** the current key must be **ES256**. If the page shows a legacy secret (HS256), change to a new ES256 key. Praxis refuses HS256.
5. Copy the project's address and its **publishable** key (`sb_publishable_…`). The secret key is needed nowhere.

## 4. The database

1. Create `~/.config/praxis/production.env` with `chmod 600`. It holds the administrator's login, for this computer only:

```bash
# Connect → Session pooler, port 5432, not 6543. Keep the quotes.
PRAXIS_DATABASE_URL='postgresql://postgres.<ref>:<password>@<pooler-host>:5432/postgres'
PRAXIS_DATABASE_CA_CERT='/Users/<you>/.config/praxis/production-ca.crt'
```

2. Create the tables, in a new terminal. The first command must print nothing but the new project's ID, so that this cannot reach the development project:

```bash
cd path/to/praxis-agents/backend && source .venv/bin/activate
set -a; source ~/.config/praxis/production.env; set +a
echo "$PRAXIS_DATABASE_URL" | sed -E 's/.*postgres\.([a-z]+):.*/\1/'
python -m praxis.db.migrate        # applied: 0001 to 0008
python -m praxis.db.migrate        # already up to date
```

3. Create the three logins in Supabase's SQL Editor, with the passwords from step 1. Delete the query there afterwards, because it holds the passwords:

```sql
create role praxis_api    login password '<api password>';
create role praxis_worker login password '<worker password>';
create role praxis_demo   login password '<demo password>';
create schema praxis_demo;
grant usage, create on schema praxis_demo to praxis_demo;
```

4. Give the first two their exact rights. The demo sets up its own schema:

```bash
python -m praxis.db.rules praxis_api praxis_worker     # rules applied
```

5. Close this terminal, so that the administrator's login is gone from it.

## 5. Railway: the demo and the API

**Common to both services**

| Setting | Value |
|---|---|
| Healthcheck path | `/health` |
| Serverless | On. It applies from the next deployment |
| Public address | Settings → Networking → Generate Domain |
| `PRAXIS_HOSTED` | `1` |
| `RAILPACK_PYTHON_VERSION` | `3.14` |
| `PRAXIS_DATABASE_CA_PEM` | The whole text of `production-ca.crt` |

**What differs**

| | `demo` | `api` |
|---|---|---|
| Start command | `python -m demo.main` | `python -m praxis.main` |
| `PRAXIS_DATABASE_URL` | `postgresql://praxis_demo.<ref>:<demo password>@<pooler-host>:5432/postgres` | the same with `praxis_api` and its password |
| `PRAXIS_GATEWAY_KEYS` | demo gateway key | api gateway key |
| `PRAXIS_AUTH_URL` | not set | `https://<ref>.supabase.co/auth/v1` |
| `PRAXIS_OWNER_ID` | not set | for now `00000000-0000-0000-0000-000000000000`, which is nobody |

Then, in `~/praxis-release/backend`:

```bash
railway up --service demo --detach
railway up --service api --detach
```

**Check:** `https://<address>/health` answers on both. `https://<address>/projects` answers `missing_or_wrong_key`.

- **If the build does not find Python 3.14:** stop. Another version would have to be tested first.
- **If a program does not start:** its log names the variable that is missing or must not be there, never the value.

## 6. Vercel: the web app

1. Sign up for **Hobby** at vercel.com.
2. In `~/praxis-release/frontend`: `npx vercel login`, then `npx vercel link`, and create the project `praxis`. Do not connect a Git repository.
3. In the project's settings, note the exact production address under Domains. Set the function region to the one closest to Railway's.
4. Add these variables for **Production only**, the keys as "Sensitive":

| Variable | Value |
|---|---|
| `PRAXIS_HOSTED` | `1` |
| `PRAXIS_ORIGIN` | `https://<exact production address>`, without `/` at the end |
| `PRAXIS_API_URL`, `PRAXIS_API_KEY` | Address and gateway key of `api` |
| `PRAXIS_DEMO_URL`, `PRAXIS_DEMO_KEY` | Address and gateway key of `demo` |
| `SUPABASE_URL` | `https://<ref>.supabase.co` |
| `SUPABASE_PUBLISHABLE_KEY` | `sb_publishable_…` |

5. **Firewall:** the one free rate limit rule. Path equals `/auth/demo`, 10 requests in 10 minutes for each address, then publish it.
6. `npx vercel deploy --prod`

**Check:** the address shows the welcome page. "Praxis is not set up." means that a variable is missing or wrong.

## 7. GitHub sign-in

1. **GitHub:** Settings → Developer settings → **OAuth Apps** (not GitHub Apps) → register a new application.
   - Homepage: `https://<production address>`
   - Callback: `https://<ref>.supabase.co/auth/v1/callback`
   - Device Flow stays off. Create a client secret.
2. **Supabase → Authentication → Providers:** turn on GitHub with the client ID and secret. Turn off Email. Anonymous sign-ins stay off.
3. **Supabase → URL Configuration:**
   - Site URL: `https://<production address>`
   - Redirect URL: `https://<production address>/auth/callback`. No wildcards.
4. Open the site and sign in with GitHub. **You are turned away with "This account does not own this Praxis".** That is right: nobody is the owner yet, but Supabase now knows you.
5. **Supabase → Authentication → Users:** check that the one user is you, and copy its User UID.
6. **Supabase → Sign In / Providers:** turn **off** "Allow new users to sign up".
7. **Railway → `api`:** replace `PRAXIS_OWNER_ID` with that UID and redeploy.
8. Sign in again. The sidebar shows Claude spending: $0.00 of $3.00.

This GitHub app only proves who you are. It gives Praxis no access to repositories.

## 8. The worker (needs separate approval: it can spend money)

Until then you can sign in, but extractions and runs only wait in the queue.

1. **Claude Console:** a workspace of its own for production, with a monthly limit of 20 dollars and its own key.
2. **Railway:** a third service `worker`, without a public address or healthcheck, Serverless off.
   - Start command: `python -m praxis.worker`
   - Variables: `PRAXIS_HOSTED`, `RAILPACK_PYTHON_VERSION`, `PRAXIS_DATABASE_CA_PEM`, `PRAXIS_DATABASE_URL` with `praxis_worker`, `ANTHROPIC_API_KEY`
   - `RAILWAY_DEPLOYMENT_DRAINING_SECONDS=300`, so that a job can finish. Not verified on the free plan.
3. `railway up --service worker --detach`

The full procedure, also for switching it off again: `docs/owner-worker.md`.

## 9. Checks before anybody else gets the address

| Check | Expected |
|---|---|
| Guided demo from start to finish, also on a phone | Works, marked as scripted |
| A second private window | Sees none of the first one's projects |
| The owner's project address, opened as a guest | "This does not exist." |
| Another GitHub account | Turned away |
| `demo` left alone for 15 minutes | Shown as sleeping; the next visit wakes it |
| Railway's usage page after one day | Less than about 0.15 dollars |
| Supabase's traffic after one day | Far below 160 MB, which is a day's share of the free 5 GB |

## Going back, and switching off

- **Demo off:** stop the `demo` service. The owner's side goes on.
- **Claude off:** `python -m praxis.spending pause`, with the settings of step 4 loaded.
- **An earlier version:** both hosts can start the previous deployment again.
- **Everything off:** delete the Railway services and the Vercel project. The database stays.

## What could still surprise us

- Python 3.14 at Railway: its documentation says "3.10 and later" and names no newest version.
- Whether an account on the free plan may use the database port. It is only described for trial accounts.
- Supabase pauses a free project after a week without activity.
- Waking and sleeping, memory use, and all of this on Linux. We have only tested on this Mac.

**Sources, read on 2026-12-29:** Railway [upload](https://docs.railway.com/cli/up), [health checks](https://docs.railway.com/guides/healthchecks), [sleeping](https://docs.railway.com/deployments/serverless), [plans](https://docs.railway.com/pricing/plans), [trial](https://docs.railway.com/pricing/free-trial), [Python](https://railpack.com/languages/python/); Supabase [GitHub sign-in](https://supabase.com/docs/guides/auth/social-login/auth-github), [redirects](https://supabase.com/docs/guides/auth/redirect-urls), [sign-ups](https://supabase.com/docs/guides/auth/general-configuration), [signing keys](https://supabase.com/docs/guides/auth/signing-keys), [connecting](https://supabase.com/docs/guides/database/connecting-to-postgres), [prices](https://supabase.com/pricing); Vercel [deploy](https://vercel.com/docs/cli/deploy), [variables](https://vercel.com/docs/cli/env), [regions](https://vercel.com/docs/functions/configuring-functions/region), [rate limits](https://vercel.com/docs/vercel-firewall/vercel-waf/rate-limiting)
