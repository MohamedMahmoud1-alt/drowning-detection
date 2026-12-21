# Deploy kit

One Windows machine, Docker Desktop, no server, no public URL. This is the path
this kit is built for: n8n and its Postgres run in Docker on the machine that
watches the pool, and nothing on the internet calls it.

If you are the person setting this up and you did not build it, read this file
top to bottom once before typing anything. Steps 1 to 4 are the whole install.
Everything after that is checking it and living with it.

**Why Docker.** The workflow's correctness rests on two database facts: a primary
key on `event_key` that makes a duplicate delivery harmless, and a single
`UPDATE ... WHERE status = 'OPEN'` that makes two timers unable to page a
supervisor twice. Neither can be faked in a spreadsheet, so a real Postgres is
part of the install, and `docker compose` brings n8n and that Postgres up
together in one command.

Everything below assumes PowerShell opened in `integrations\n8n\deploy`:

```powershell
cd path\to\drowning-detection\integrations\n8n\deploy
```

`up.sh` is the same kit for macOS and Linux; the two scripts do the same checks
and print the same next steps. Nothing here needs a Mac.

---

## Before you start

| What | Why | How |
| --- | --- | --- |
| Windows 10 or 11, 64-bit | Docker Desktop's WSL2 backend needs it | — |
| Docker Desktop, **running** | n8n and Postgres | https://www.docker.com/products/docker-desktop/ ; start it and wait for the whale to stop animating |
| Node.js 22 LTS | the import script, the smoke test, the Telegram poller | https://nodejs.org/ , take the LTS installer, accept the defaults |
| The repo on disk | it holds the workflow and these scripts | `git clone https://github.com/MohamedMahmoud1-alt/drowning-detection.git` |
| The Telegram bot token | the alerts come from it | you already have it from the project's setup; `@BotFather` can show it again |

Check the first three in one go:

```powershell
docker version          # must print a Server section, not "cannot connect"
node --version          # v22.x
```

If `docker version` says it cannot connect, Docker Desktop is installed but not
started. Nothing below works until it is.

---

## The order

1. [Create the bot ids](#1-the-bot-and-the-two-chat-ids)
2. [Fill in `.env`](#2-fill-in-env)
3. [Start it](#3-start-it)
4. [Attach the four credentials](#4-attach-the-four-credentials)
5. [Create the sheet](#5-create-the-sheet)
6. [Smoke test](#6-smoke-test)
7. [Point the pipeline at it](#7-point-the-pipeline-at-it)
8. [Day two](#8-day-two)

Read [Why there is no public URL](#why-there-is-no-public-url) once. It explains
the one thing that is different from every n8n tutorial you will find, and it is
the reason the ACK works on a laptop.

---

## 1. The bot and the two chat ids

Two chat ids: the lifeguard's and the supervisor's.

Open a chat with the bot from the phone that will act as the lifeguard, send it
any message, then open this in a browser, with the real token in place of
`<YOUR_TOKEN>`:

```
https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates
```

Read the `"chat":{"id":...}` value. That number is `LIFEGUARD_CHAT_ID`. For a
group the id is negative and starts with `-100`.

Do the same from the supervisor's account: that number is `SUPERVISOR_CHAT_ID`.

Send the bot a message from each account first. Telegram only lets a bot write to
a chat it has been spoken to in, so an id you never messaged fails on the first
alert with "chat not found".

## 2. Fill in `.env`

```powershell
Copy-Item env.template .env
notepad .env
```

Five values are required before anything works:

| Variable | Where it comes from |
| --- | --- |
| `LIFEGUARD_CHAT_ID` | step 1 |
| `SUPERVISOR_CHAT_ID` | step 1 |
| `SUPERVISOR_EMAIL` | the address that should get the escalation and the closing report |
| `ACK_SIGNING_SECRET` | `node -e "console.log(require('crypto').randomBytes(32).toString('base64url'))"` |
| `N8N_ENCRYPTION_KEY` | `node -e "console.log(require('crypto').randomBytes(32).toString('hex'))"` |

And one that the poller needs:

| Variable | Where it comes from |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | the same token as the bot above. The n8n credential holds it for sending; the poller needs it to collect the button taps |

Then, once n8n is up, one more for the import:

- `N8N_API_KEY`: n8n -> Settings -> n8n API -> Create an API key. Paste it into
  `.env` and run `node import-workflow.mjs`. This is the supported way.
- or `N8N_EMAIL` + `N8N_PASSWORD`: the import logs in with the owner account
  instead. It works, but it uses n8n's internal API and a future version may
  change it.

`ESCALATION_WINDOW_SEC` is **15**, not 8. The alert reaches the phone in about
0.5-2.5 s and a tap by someone already holding it takes 1.5-4 s, so 8 s pages the
supervisor on almost every real incident, including the ones where the lifeguard
was already moving. 15 s still gets a supervisor involved while the swimmer is in
trouble. The full latency reasoning is in [`../README.md`](../README.md).

`N8N_ENCRYPTION_KEY` must not change after you enter credentials, or n8n cannot
decrypt them and every credential has to be re-entered. Keep it with the database
volume: they are one unit.

Leave `WEBHOOK_URL` at `http://localhost:5678/`. On this install nothing external
calls the machine, so it is only used for links inside n8n and the Google OAuth
redirect.

## 3. Start it

```powershell
powershell -ExecutionPolicy Bypass -File .\up.ps1
```

The `-ExecutionPolicy Bypass` is there because a fresh Windows profile refuses to
run a downloaded `.ps1` at all ("running scripts is disabled on this system").
It applies to this one invocation; nothing system-wide changes.

It checks the required values (and names the ones that are still empty), checks
that Docker is running, checks that the port is free, starts n8n, Postgres and
the Telegram poller, waits for health, imports the workflow, activates it, and
prints what is left to do. Re-running it is safe: an instance that is already up
is left alone, and the import updates the workflow in place instead of creating a
second one.

If the port is taken by something else it says so and suggests `N8N_PORT=5679`
rather than starting a second n8n on a busy port.

The first run does nothing but create `.env` from the template and tell you what
to fill in. That is deliberate: starting with empty chat ids produces a workflow
that fails on its first alert for a reason that looks unrelated.

Manual equivalent, if you would rather see each step:

```powershell
Copy-Item env.template .env          # fill it in first
docker compose up -d
docker compose ps                    # n8n, postgres and poller, all Up
node import-workflow.mjs
```

### What is running

| Container | What it does |
| --- | --- |
| `postgres` | the incident ledger, and n8n's own data |
| `n8n` | the workflow. Published on `127.0.0.1:5678` only, not on the network |
| `poller` | collects the Telegram button taps and hands them to n8n (see below) |

`docker compose logs -f n8n` follows the log. `docker compose logs -f poller`
shows each tap as it is forwarded.

### If Docker is not an option

`./up.sh --npx` starts n8n with `npx n8n start` on macOS or Linux and leaves the
Postgres to you. There is no Windows equivalent on purpose: `npx` on Windows
needs a Postgres installed and configured by hand, which is more work than
installing Docker Desktop and is the kind of setup that breaks six months later.

## 4. Attach the four credentials

The import prints them. Each node also carries a note naming its own, so you can
always tell which node needs what. Nothing is in the JSON file.

In the n8n editor at http://localhost:5678: open the workflow, double-click a
node, click the credential dropdown, "Create new".

**Postgres** (`drowning-ledger`), used by every `Ledger:` node:

| Field | Value |
| --- | --- |
| Host | `postgres` |
| Database | `n8n` (or whatever `POSTGRES_DB` says) |
| User / Password | `n8n` / `n8n` (or what `.env` says) |
| Port | `5432` |
| SSL | disabled for the docker service |

Click "Test" once. If it fails with a hostname error, the `postgres` service is
not healthy yet: `docker compose ps`.

**Google Sheets** (`drowning-sheets`) and **Gmail** (`drowning-mail`) both use
OAuth2 and both need a Google Cloud OAuth client:

1. Google Cloud Console, create or pick a project.
2. Enable the Google Sheets API and the Gmail API.
3. OAuth consent screen: External, add your own address as a test user.
4. Credentials -> Create credentials -> OAuth client ID -> Web application.
5. Authorised redirect URI, exactly:

   ```
   http://localhost:5678/rest/oauth2-credential/callback
   ```

   Google allows `http` for `localhost`, so this works with no public URL. It is
   the only place the address of this machine appears in the Google setup.
6. Paste the client id and secret into the credential, click "Connect my
   account", finish the Google consent screen.

**Telegram** (`drowning-bot`), used by every `Telegram:` node: just the bot token.

**Gemini API key** (`Gemini API key`), used by the two `Gemini:` nodes: create a
credential of type **Header Auth** with

| Field | Value |
| --- | --- |
| Name | `x-goog-api-key` |
| Value | your Gemini key |

Set `GEMINI_MODEL` in `.env` to a model the key can reach. If the call fails, the
incident still closes: the workflow writes a factual template summary instead, so
this is never on the critical path.

## 5. Create the sheet

One spreadsheet, one tab named `Incidents` (or set `DROWNING_SHEET_TAB`), header
row in row 1, in this order:

```
incident_id  opened_at  status  severity  swimmer_id  state  event_type
location  dispatched_at  escalated_at  acked_at  response_sec  closed_at
close_reason  acked_by  summary  run_id  image_ref
```

Put the spreadsheet id in `DROWNING_SHEET_ID`: the long string in the URL between
`/d/` and `/edit`, then `docker compose up -d` so the container picks it up.
Share the sheet with the Google account you connected in step 4, or the write
fails with "The resource you are requesting could not be found".

The workflow maps columns by name, so the order only matters for a human reading
it. It matches on `incident_id`, never on a row number.

## 6. Smoke test

```powershell
node smoke-test.mjs
```

It posts the same body the pipeline posts, with a real frame from
`site/assets/frame_01.jpg`, and prints what you should see. In short:

1. within about 2 s, a Telegram photo in the lifeguard chat: `CRITICAL - swimmer
   #3`, `Where: main: lane 3 of 6, deep end`, and a button `I'm responding`;
2. the same moment, a row in the sheet, status `OPEN`;
3. when you tap: the button answers `Acknowledged - N.Ns`, the row becomes
   `CLOSED_ACKED` with the summary, and the closing report arrives by email;
4. if you do nothing for `ESCALATION_WINDOW_SEC`: the supervisor chat gets
   `ESCALATION - no acknowledgement`, an email arrives, the row shows
   `ESCALATED`. A tap after that still closes it, as `CLOSED_LATE_ACK`, with the
   real response time and no second escalation.

If the tap in step 3 does nothing, the poller is the first thing to look at:
`docker compose logs poller`. Step 3 is the only step that depends on it.

Run it twice with `--same-id` to watch deduplication: the second call answers
`duplicate: true` and sends nothing.

## 7. Point the pipeline at it

In the environment where the detector runs, on the same machine:

```powershell
$env:N8N_WEBHOOK_URL="http://localhost:5678/webhook/drowning/incident"
$env:N8N_INCIDENT_SOURCE_ID="pool_cam_01"
$env:N8N_POOL_LANES="6"          # calibrate for your camera
$env:N8N_POOL_DEEP_END="top"     # which side of the frame is the deep end
python src/run_demo.py --source clip.mp4 --weights weights/best.pt
```

With `N8N_WEBHOOK_URL` unset the emitter is a no-op and the pipeline behaves
exactly as before. `--no-incidents` disables it when the variable is set.

The pool location in the alert ("lane 3 of 6, deep end") is a guess from the box
centre, calibrated once per camera. Set `N8N_POOL_LANES` and `N8N_POOL_DEEP_END`
from a frame you can see, and check one alert. If it is wrong, the lifeguard is
being sent to the wrong place, which is worse than no location at all.

## 8. Day two

**Statuses in the sheet.** `OPEN` (alert sent, waiting), `ESCALATED` (window
passed with no acknowledgement, supervisor told), `CLOSED_ACKED` (tapped in
time), `CLOSED_LATE_ACK` (tapped after the escalation; both times are kept),
`CLOSED_SURFACED` (the pipeline reported `SURFACED_RECOVERY`), `CLOSED_EXITED`
(the swimmer left the frame), `CLOSED_MANUAL` (someone closed the row by hand,
which the workflow treats as "handled").

**Changing the window.** `ESCALATION_WINDOW_SEC` in `.env`, then
`docker compose up -d`. It is read per incident at dispatch, so the change
applies to the next incident, not the ones already open.

**Looking at the record.**

```powershell
docker compose exec postgres psql -U n8n -d n8n -c "SELECT incident_id, status, response_sec, escalated_at, acked_at FROM dd_incidents ORDER BY created_at DESC LIMIT 10;"
```

**Logs.** `docker compose logs -f n8n`, `docker compose logs -f poller`. Each
execution is also visible in the editor under Executions, with the item that
entered each node.

**After a reboot.** Docker Desktop does not start itself unless you tell it to:
Settings -> General -> "Start Docker Desktop when you sign in". The containers
have `restart: unless-stopped`, so once Docker is up they come back on their own.
The poller starts polling again by itself; taps sent while the machine was off
stay queued at Telegram for 24 hours and are delivered when it comes back.

**Stopping.** `docker compose stop` keeps everything. `docker compose down -v`
deletes the database, the credentials and the encryption key: it is a full reset,
including the ledger.

---

## Why there is no public URL

Every n8n Telegram tutorial assumes a server with a hostname, because the
standard way to receive a button tap is a webhook: Telegram POSTs it to your n8n.
Telegram cannot call `localhost`, so on a laptop that means a tunnel, and a
tunnel URL changes every time it restarts, which means editing `.env`, restarting
n8n and re-activating the workflow each time. For someone who did not build this,
that is the setup that quietly stops working a month later.

So nothing is pushed to this machine. The `poller` container asks Telegram for the
taps instead (`getUpdates`, outbound only) and posts each one to the workflow's
ACK webhook over the compose network. The workflow's entry node is a plain
webhook (`telegram/ack`), not a Telegram Trigger.

What that changes, plainly:

- **No inbound connection, ever.** No port forwarded, no tunnel, no firewall
  rule, no public address. Nothing on the internet can reach this machine.
- **No URL to keep in sync.** Reboot, new Wi-Fi, new IP: the poller reconnects on
  its own. There is nothing to edit.
- **n8n listens on `127.0.0.1` only.** The editor is reachable from this machine
  and from nowhere else, which also means nobody on the same Wi-Fi can post a
  fake incident or forge an ACK.
- **The ACK link is off.** The alert can carry a signed `https://...` link as a
  second way to acknowledge. That link has to point at a public address, so on
  this install `ACK_BASE_URL` stays empty and the alert carries the button only.
  The button is the ACK. If you ever need the link, you need a public host, and
  `ack_service/` exists for that.
- **The machine has to be awake and online while the pool is watched.** If it
  sleeps, alerts stop: the pipeline's posts fail and fall back to the notifier,
  and taps queue at Telegram until it wakes. Set the power plan to never sleep
  while plugged in.
- **One poller per bot token.** Two processes polling the same bot steal each
  other's updates and Telegram returns 409. That is why the poller is a container
  with `restart: unless-stopped` rather than something to start by hand, and why
  a second n8n on the same token would break it.

If you later move this to a real host with a hostname, the swap is small and
documented in the workflow: the ACK entry node goes back to being a Telegram
Trigger, the `poller` service is deleted, `WEBHOOK_URL` becomes the public URL,
and `ACK_BASE_URL` can be set so the link works too.

## What to check first after import

The JSON was checked against the compiled node descriptions in `n8n-nodes-base`
3.6.6: every node's top-level parameter names, every `typeVersion`, the SQL, the
wiring, and that no credential is embedded. That check found and fixed two real
defects (the inline keyboard was nested one level too deep, and the answer-query
option is `show_alert`, not `showAlert`).

What it cannot tell you is whether your n8n version renders those parameters the
same way. So, in this order:

| Node | What to look at |
| --- | --- |
| `Telegram: send alert` | Does the photo arrive **with a button**? If not, open the node and confirm Reply Markup = Inline Keyboard and the button text is there. |
| `Telegram: ACK callback` | A tap has to arrive here. `docker compose logs -f poller` shows each tap being forwarded; if it does not, the poller is down or the workflow is not active. |
| `Sheets: append OPEN` | Open the node: the document and the sheet tab must be selected, and the column mapping should list the header names. |
| `Sheets: update row`, `Sheets: close row` | Same, plus "Column to match on" = `incident_id`. |
| `Postgres` nodes (14) | Each needs the `drowning-ledger` credential; open one and press Test. |
| `Gemini: incident summary` | Run once with a bad key on purpose: the incident must still close, with a template summary. |
| `Wait: escalation window` | Confirm the amount expression shows the number, not the text `{{ }}`. |
| `Gmail: closing report` | The OAuth account needs send permission. |

If the import itself is rejected with a 400, the script prints n8n's own error
body and tells you to import the JSON by hand instead (n8n -> Workflows ->
Import from File -> `integrations/n8n/workflows/drowning-incident-alert.json`).
That path always works; the script is a convenience.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `up.ps1` will not run: "running scripts is disabled" | Windows execution policy | `powershell -ExecutionPolicy Bypass -File .\up.ps1` |
| `docker version` cannot connect | Docker Desktop is not running | Start it, wait for the whale to settle, run again |
| `smoke-test` gets HTTP 404 | The workflow is not active, so the webhook path is not registered | Activate it: `node import-workflow.mjs`, or the toggle in the editor |
| The photo arrives, the button does not | Reply Markup not applied by your n8n version | Open `Telegram: send alert`, re-pick Reply Markup = Inline Keyboard, save |
| The button spins forever | The tap never reached n8n | `docker compose logs poller`; if it is not running, `docker compose up -d` |
| The poller logs `409` | A webhook is set on the bot (an old Telegram Trigger, or a tunnel left behind) | The poller deletes it on startup; if it keeps happening, something else is setting it. Check for a second n8n or a second poller on the same token |
| The tap does nothing at all, no spinner | Another process is polling the same bot (a second n8n, or `src/alerts.py --test`) | Only one consumer per bot token; stop the other |
| A tap answers "Not accepted: ..." | Signature mismatch (different `ACK_SIGNING_SECRET`) or the tap came from a chat that is not `LIFEGUARD_CHAT_ID` | Check both |
| The escalation fires immediately | The alert itself failed, and the workflow escalates rather than wait on a message nobody got | Look at `alert_error` in `dd_incidents`; usually the Telegram credential or the chat id |
| No row in the sheet | Sheets credential, or the sheet is not shared with the connected account | Steps 4 and 5 |
| `relation "dd_incidents" does not exist` | `init-db.sql` never ran | Run the `psql` command in step 3, or recreate the volume |
| Gemini errors, incident still closes | Expected: the summary falls back to a template | Fix `GEMINI_MODEL` or the key when convenient |
| Response time shows 0.0 s | The ACK arrived before the dispatch stamp (clock skew) and was clamped | Check the machine clock; harmless |

## Files

| File | What it is |
| --- | --- |
| `up.ps1` | Windows: check, start, wait, import, activate, print next steps |
| `up.sh` | The same for macOS and Linux |
| `docker-compose.yml` | n8n + Postgres + the Telegram poller |
| `telegram-poll.mjs` | Collects button taps from Telegram and forwards them to n8n |
| `init-db.sql` | The two tables, applied automatically on first start |
| `import-workflow.mjs` | Creates or updates the workflow over the REST API, then activates it |
| `smoke-test.mjs` | One synthetic incident, with the expected result printed |
| `env.template` | Every variable, one line each |
