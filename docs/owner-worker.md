# Switching the hosted owner worker on and off

The worker is the only hosted program that calls Claude, so it is the only one that costs money. **Its normal state is off:** no service, no key, spending paused. The public demo does not need it.

Without it the owner can still sign in, but extractions, designs and runs wait in the queue.

**Tested on 2026-12-30:** the worker was created, used for one test and removed. The steps below follow that order. The commands to create the service were checked against the Railway tool's help, not run again in this form.

## Before you start

- **Decide on a budget.** One extraction, one design and two runs cost between $0.32 and $0.51 in our tests. A design that needs corrections costs more.
- **Check the hosts.** Railway's trial lasts 30 days, and Supabase pauses a free project after about a week without activity.
- **You need** the administrator's database login, the password of `praxis_worker`, and a Claude key from the production workspace. If the old key was deleted, make a new one in the Claude Console and check the workspace's monthly limit.

Never paste a key or password into a chat, a file in this repository, or a command line.

## Switch it on

1. **Load the administrator's settings** for the hosted database and activate the virtual environment, as in `deployment-steps.md`, step 4. Then, in `backend/`:

   ```bash
   python -m praxis.spending pause     # so that nothing can be spent yet
   python -m praxis.recover list       # work that is still waiting
   ```

   **Waiting work starts as soon as the worker runs and spending is allowed.** Continue only if you want everything on that list.

2. **Create the service** in Railway's project `praxis`:

   ```bash
   cd ~/praxis-release/backend
   railway add --service worker
   ```

3. **Set it up** in Railway's dashboard, on the service `worker`:

   | Setting | Value |
   |---|---|
   | Start command | `python -m praxis.worker` |
   | Public address, healthcheck | None |
   | Serverless | Off |
   | Restart policy | Never |
   | `PRAXIS_HOSTED` | `1` |
   | `RAILPACK_PYTHON_VERSION` | `3.14` |
   | `RAILWAY_DEPLOYMENT_DRAINING_SECONDS` | `300` |
   | `PRAXIS_DATABASE_URL` | The login of `praxis_worker` |
   | `PRAXIS_DATABASE_CA_PEM` | The whole text of the database certificate |
   | `ANTHROPIC_API_KEY` | The key of the production workspace |
   | `PRAXIS_DAILY_LIMIT_USD`, `PRAXIS_MONTHLY_LIMIT_USD` | Your budget. Without them, $3 and $15 apply |

   Set the same two limits on `api`, so that the app shows the right figures. Limits count per UTC day and month, including what was already spent.

   Do not add a GitHub token or live tools. The program would refuse to start.

4. **Deploy and look at the log:**

   ```bash
   railway up --service worker --detach
   railway logs --service worker       # must say "sandbox tools"
   ```

5. **Allow spending:** `python -m praxis.spending resume`, then `show`.

## During the demonstration

- Tickets 12 and 13 exist in the hosted sandbox. Both already carry a category label, so the document or your answers must say what happens then.
- You approve or reject every write yourself.
- **To stop at once:** `python -m praxis.spending pause`. No new paid call starts; one that was already sent is still charged.

## Switch it off

1. `python -m praxis.spending pause`
2. `python -m praxis.recover list` should show nothing running.
3. Remove the key, then the service with its other credentials:

   ```bash
   railway variable delete ANTHROPIC_API_KEY --service worker
   railway service delete --service worker --environment production
   ```

4. If you changed the two limits on `api`, remove them there and deploy it again.
5. Delete the Claude key in the Console if you will not need it soon.

**Check:**

- `railway service list` shows only `api` and `demo`.
- `python -m praxis.spending show` says `PAUSED`.
- The public demo still works.
- The database may show one idle connection of the worker for about a minute. It closes by itself.
