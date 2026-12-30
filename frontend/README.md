# Praxis frontend

The web app: Projects, Discovery, Agent Studio and Execution. Next.js, React
and TypeScript with plain CSS. It runs locally for one owner, or hosted for guests
and the owner (see "On the public site").

## Run it

1. `npm install`
2. Copy `.env.example` to `.env.local` and set `PRAXIS_API_TOKEN` to the value you
   already have in `backend/.env`. Git ignores `.env.local`.
3. Start three programs, each in its own terminal. In `backend/`, with the virtual
   environment and its settings loaded (see `backend/README.md`):

   ```bash
   python -m praxis.main      # the API
   python -m praxis.worker    # does the work, and calls Claude for real
   ```

   and in `frontend/`:

   ```bash
   npm run dev                # http://127.0.0.1:3000
   ```

**With the real worker, extracting a brief, designing, sending an edit for review and
running a workflow cost money.** Each of those buttons shows its limit beside it.

### Try it for free

The scripted backend has its own throwaway database schema, made-up tickets and
hand-written replies in place of Claude. "Try the demo" on the Projects screen then
sets up a prepared example: a triage procedure and the issues 31, 32 and 33. It also
knows `backend/e2e/document.md` with the issues 41, 42 and 43. It cannot read any other
document.

```bash
# in backend/, with the settings loaded; Ctrl-C drops the schema again
python -m tests.app_backend
# in frontend/
PRAXIS_API_URL=http://127.0.0.1:8123 npm run dev
```

`PRAXIS_DEMO_PACE=1.4` in front of the first command makes each reply take that many
seconds, so that a run can be followed. The app says "free", "scripted" and
"simulated" only if the backend itself reports it (`GET /demo`, which the real API
does not have). Without that answer every button is treated as costing money.

## How the browser reaches the API

`browser -> app/api/[...path] -> lib/gateway.ts -> Praxis API`

`lib/gateway.ts` is the only way through. It adds the API token on the server, passes
on only the listed routes, answers only to local host names, and accepts a change only
from the app's own pages. It never repeats a request. `proxy.ts` gives every page a
content policy under which it can load from and send to this app only.

Locally there is no login: **any program on this machine that can reach port 3000 can act
as the owner.** That is why the local mode must not be hosted or tunnelled.

### On the public site

With `PRAXIS_HOSTED=1` the same app serves guests and the owner. `lib/session.ts` finds out who asks, `lib/gateway.ts` sends a guest to the demo and the owner to the API, each with its own key. A session is kept in a cookie that no script can read. The backend checks every session itself. The app answers at one exact address and serves nothing if a setting is missing or wrong.

## Where things are

| Path | What |
|---|---|
| `app/` | One folder for each screen |
| `app/globals.css` | All colours, type and spacing, as variables at the top |
| `lib/graph.ts` | Which nodes and lines a workflow has, from its configuration only |
| `components/canvas.tsx` | Draws that graph; lights a line when its handoff was recorded |
| `components/inspector.tsx` | One agent: responsibilities, instructions, tools, policies, handoff |
| `components/documents.tsx` | The source documents, with the quoted passages marked |
| `components/demo.tsx` | "Try the demo" and its one-line guide |
| `components/design-approval.tsx` | Approving a design, before any run (teal) |
| `components/action-approval.tsx` | Approving one exact write, during a run (amber) |
| `lib/timeline.ts` | Turns run events into the trace |
| `lib/exact.ts` | Makes hidden characters visible before an approval |
| `public/brand/` | The mark, and the wordmark for dark and for light backgrounds. The favicon is `app/icon.svg` |
| `lib/api-types.ts` | Made from the API by `npm run types`. Do not edit |

The typeface is Figtree, stored in `app/fonts/` with its licence (SIL Open Font License).

## Test it

The public site, as guest and as owner, with a stand-in for the sign-in service (free, needs the two database settings):

```
npm run test:hosted
```

```bash
npm run check        # types
npm run test:unit    # gateway, graph, trace, texts
npx playwright install chromium-headless-shell   # once
npm run test:e2e     # needs the two PRAXIS_DATABASE_ settings; free
```

The browser tests start the scripted backend themselves. If they are killed hard, a
schema called `praxis_test_...` can stay behind; its name is printed at the start.
`PRAXIS_SCREENSHOTS=folder` also saves a picture of each screen.
