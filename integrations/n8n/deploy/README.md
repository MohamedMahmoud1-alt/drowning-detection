# Deploy kit

From a fresh clone to a workflow that answers its webhook, on your own laptop.

**The default path is `docker compose`.** The workflow's correctness rests on two
database facts: a primary key on `event_key` that makes a duplicate delivery
harmless, and a single `UPDATE ... WHERE status = 'OPEN'` that makes two timers
unable to page a supervisor twice. Neither can be faked in a spreadsheet, so a
real Postgres is part of the install. `docker compose` brings n8n and that
Postgres up together in one command. The `npx n8n` path is there for machines
without Docker, but then you supply the Postgres yourself.

Everything below assumes you are in `integrations/n8n/deploy/`.

---

## The order

1. [Give Telegram a way to reach this machine](#1-telegram-must-be-able-to-reach-you)
2. [Create the bot and get the two chat ids](#2-the-bot-and-the-two-chat-ids)
3. [Fill in `.env`](#3-fill-in-env)
4. [`./up.sh`](#4-start-it)
5. [Attach the four credentials](#5-attach-the-four-credentials)
6. [Create the sheet](#6-create-the-sheet)
7. [Smoke test](#7-smoke-test)
8. [Point the pipeline at it](#8-point-the-pipeline-at-it)
9. [Day two: what the statuses mean](#9-day-two)

Step 1 is first on purpose. It is the one thing that cannot be fixed later
without restarting n8n, and it is the step people skip.

---

## 1. Telegram must be able to reach you

The ACK is an inline button. When the lifeguard taps it, **Telegram** sends the
tap to your n8n. Telegram cannot call `localhost`, so on a laptop the button will
spin forever unless n8n has a public HTTPS URL.

Two ways, pick one:

**A tunnel (fine for testing on the laptop).**

```bash
cloudflared tunnel --url http://localhost:5678
# or:  ngrok http 5678
```

It prints a URL like `https://random-words.trycloudflare.com`. Put it in `.env`:

```
WEBHOOK_URL=https://random-words.trycloudflare.com/
```

The tunnel URL changes every time you restart it. When it changes, update
`WEBHOOK_URL`, restart n8n, and re-activate the workflow so Telegram is told the
new address.

**A host with a real hostname.** A small VPS, or anything that keeps the same
HTTPS URL. `WEBHOOK_URL=https://pool.example.org/` and you never think about it
again. This is what you want once it is more than a demo.

If you skip this, everything except the ACK still works: the alert arrives with
a button, and pressing it does nothing. That failure mode looks like a bug in the
workflow and is not one.

## 2. The bot and the two chat ids

You already have a bot token from the project's Telegram setup. Reuse it.

**Lifeguard chat id.** Open a chat with the bot from the phone that will act as
the lifeguard, send it any message, then:

```bash
curl -s "https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates" | grep -o '"chat":{"id":-\?[0-9]*'
```

The number is `LIFEGUARD_CHAT_ID`. For a group, the id is negative and starts
with `-100`.

**Supervisor chat id.** Do the same from your own account. That number is
`SUPERVISOR_CHAT_ID`.

Send the bot a message from each account, or the bot cannot message that chat
first: Telegram only lets a bot write to a chat it has been spoken to in.

## 3. Fill in `.env`

```bash
cp env.template .env
```

Five values are required before anything works:

| Variable | Where it comes from |
| --- | --- |
| `LIFEGUARD_CHAT_ID` | step 2 |
| `SUPERVISOR_CHAT_ID` | step 2 |
| `SUPERVISOR_EMAIL` | your address |
| `ACK_SIGNING_SECRET` | `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `N8N_ENCRYPTION_KEY` | `openssl rand -hex 32` |

And two that the import script needs, either one:

- `N8N_API_KEY`: create it in the n8n UI once it is running (Settings -> n8n API
  -> Create an API key), then paste it into `.env` and run the import again. This
  is the supported way.
- or `N8N_EMAIL` + `N8N_PASSWORD`: the import logs in with the owner account
  instead. It works, but it uses n8n's internal API and a future version may
  change it.

`ESCALATION_WINDOW_SEC` is **15**, not 8. The alert reaches the phone in about
0.5-2.5 s and a tap by someone already holding it takes 1.5-4 s, so 8 s pages the
supervisor on almost every real incident, including the ones where the lifeguard
was already moving. 15 s still gets a supervisor involved while the swimmer is in
trouble. The full latency reasoning is in [`../README.md`](../README.md).

`N8N_ENCRYPTION_KEY` must not change after you enter credentials, or n8n cannot
decrypt them and every credential has to be re-entered.

## 4. Start it

```bash
./up.sh
```

It checks that the five required values are set (and names the ones that are
not), checks that the port is free, starts n8n and Postgres, waits for health,
imports the workflow over the REST API, activates it, and prints the endpoints
and the credentials still to attach.

Re-running it is safe: an instance that is already up is left alone, and the
import updates the workflow in place instead of creating a second one. If the
port is taken by something else it says so and suggests `N8N_PORT=5679` rather
than starting a second n8n on a busy port.

On the npx path the first run downloads n8n, which takes minutes, so it waits up
to 600 s (120 s on the docker path) and prints the container or process log if it
gives up. `N8N_WAIT_SEC` overrides the wait, `N8N_URL` points everything at a
hostname instead of localhost.

The first run does nothing but create `.env` from the template and tell you what
to fill in. That is deliberate: starting with empty chat ids produces a workflow
that fails on its first alert for a reason that looks unrelated.

```bash
./up.sh --npx      # no Docker: npx n8n start, you supply Postgres
./up.sh --no-import  # start n8n only
node import-workflow.mjs --dry-run   # what the import would do
```

### The database, if you are not using Docker

`docker compose` applies [`init-db.sql`](init-db.sql) automatically on first
start. On any other Postgres, run it once:

```bash
psql "postgresql://user:password@host:5432/dbname" -f init-db.sql
```

It creates two tables. This is the whole schema, and the constraints are the
design, not tuning:

```sql
CREATE TABLE IF NOT EXISTS dd_incident_events (
  event_key   TEXT PRIMARY KEY,               -- incident_id:event_type:revision
  incident_id TEXT NOT NULL,
  event_type  TEXT NOT NULL,
  occurred_at TIMESTAMPTZ NOT NULL,
  received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS dd_incidents (
  incident_id           TEXT PRIMARY KEY,
  run_id                TEXT NOT NULL,
  swimmer_id            INTEGER NOT NULL,
  event_type            TEXT NOT NULL,
  state                 TEXT,
  severity              TEXT NOT NULL,
  status                TEXT NOT NULL DEFAULT 'OPEN',
  created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
  first_event_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_event_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  escalation_window_sec NUMERIC NOT NULL DEFAULT 15,
  dispatched_at         TIMESTAMPTZ,
  escalate_due_at       TIMESTAMPTZ,
  alert_chat_id         TEXT,
  alert_message_id      TEXT,
  alert_sent_at         TIMESTAMPTZ,
  alert_error           TEXT,
  escalated_at          TIMESTAMPTZ,
  escalation_sent_at    TIMESTAMPTZ,
  acked_at              TIMESTAMPTZ,
  acked_by              TEXT,
  ack_source            TEXT,
  response_sec          NUMERIC,
  surfaced_at           TIMESTAMPTZ,
  closed_at             TIMESTAMPTZ,
  close_reason          TEXT,
  sheet_synced          BOOLEAN NOT NULL DEFAULT FALSE,
  sheet_row             INTEGER,
  payload_json          JSONB NOT NULL
);

CREATE INDEX IF NOT EXISTS dd_incidents_due
  ON dd_incidents (escalate_due_at) WHERE status = 'OPEN';
```

If the tables are missing at runtime, the symptom is a Postgres error
`relation "dd_incidents" does not exist` on the first webhook call. Note that
`init-db.sql` only runs against an **empty** Postgres data directory; if you
started the stack before adding the file, run the SQL by hand with the `psql`
command above.

## 5. Attach the four credentials

The import prints them. Each node also carries a note naming its own, so you can
always tell which node needs what. Nothing is in the JSON file.

In the n8n editor: open the workflow, double-click a node, click the credential
dropdown, "Create new".

**Postgres** (`drowning-ledger`), used by every `Ledger:` node:

| Field | Value |
| --- | --- |
| Host | `postgres` (docker) or your Postgres host |
| Database | `n8n` (or whatever `POSTGRES_DB` says) |
| User / Password | `n8n` / `n8n` (or what `.env` says) |
| Port | `5432` |
| SSL | disabled for the docker service |

Click "Test" once. If it fails inside Docker with a hostname error, the
`postgres` service is not healthy yet: `docker compose ps`.

**Google Sheets** (`drowning-sheets`) and **Gmail** (`drowning-mail`) both use
OAuth2 and both need a Google Cloud OAuth client:

1. Google Cloud Console, create or pick a project.
2. Enable the Google Sheets API and the Gmail API.
3. OAuth consent screen: External, add your own address as a test user.
4. Credentials -> Create credentials -> OAuth client ID -> Web application.
5. Authorised redirect URI, exactly:

   ```
   <WEBHOOK_URL>rest/oauth2-credential/callback
   ```

   With `WEBHOOK_URL=http://localhost:5678/` that is
   `http://localhost:5678/rest/oauth2-credential/callback`.
6. Paste the client id and secret into the credential, click "Connect my
   account", finish the Google consent screen.

**Telegram** (`drowning-bot`), used by every `Telegram:` node and the trigger:
just the bot token.

**Gemini API key** (`Gemini API key`), used by the two `Gemini:` nodes: create a
credential of type **Header Auth** with

| Field | Value |
| --- | --- |
| Name | `x-goog-api-key` |
| Value | your Gemini key |

Set `GEMINI_MODEL` in `.env` to a model the key can reach. If the call fails,
the incident still closes: the workflow writes a factual template summary
instead, so this is never on the critical path.

## 6. Create the sheet

One spreadsheet, one tab named `Incidents` (or set `DROWNING_SHEET_TAB`), header
row in row 1, in this order:

```
incident_id  opened_at  status  severity  swimmer_id  state  event_type
location  dispatched_at  escalated_at  acked_at  response_sec  closed_at
close_reason  acked_by  summary  run_id  image_ref
```

Put the spreadsheet id in `DROWNING_SHEET_ID`: the long string in the URL
between `/d/` and `/edit`. Share the sheet with the Google account you connected
in step 5, or the write fails with "The resource you are requesting could not be
found".

The workflow maps columns by name, so the order only matters for a human reading
it. It matches on `incident_id`, never on a row number.

## 7. Smoke test

```bash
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

Run it twice with `--same-id` to watch deduplication: the second call answers
`duplicate: true` and sends nothing.

## 8. Point the pipeline at it

In the environment where the detector runs:

```bash
export N8N_WEBHOOK_URL=http://localhost:5678/webhook/drowning/incident
export N8N_INCIDENT_SOURCE_ID=pool_cam_01
export N8N_POOL_LANES=6          # calibrate for your camera
export N8N_POOL_DEEP_END=top     # which side of the frame is the deep end
python src/run_demo.py --source clip.mp4 --weights weights/best.pt
```

With `N8N_WEBHOOK_URL` unset the emitter is a no-op and the pipeline behaves
exactly as before. `--no-incidents` disables it when the variable is set.

The pool location in the alert ("lane 3 of 6, deep end") is a guess from the box
centre, calibrated once per camera. Set `N8N_POOL_LANES` and
`N8N_POOL_DEEP_END` from a frame you can see, and check one alert. If it is
wrong, the lifeguard is being sent to the wrong place, which is worse than no
location at all.

## 9. Day two

**Statuses in the sheet.** `OPEN` (alert sent, waiting), `ESCALATED` (window
passed with no acknowledgement, supervisor told), `CLOSED_ACKED` (tapped in
time), `CLOSED_LATE_ACK` (tapped after the escalation; both times are kept),
`CLOSED_SURFACED` (the pipeline reported `SURFACED_RECOVERY`), `CLOSED_EXITED`
(the swimmer left the frame), `CLOSED_MANUAL` (someone closed the row by hand,
which the workflow treats as "handled").

**Changing the window.** `ESCALATION_WINDOW_SEC` in `.env`, then
`docker compose up -d` (or restart n8n). It is read per incident at dispatch, so
the change applies to the next incident, not the ones already open.

**Looking at the record.**

```bash
docker compose exec postgres psql -U n8n -d n8n -c \
  "SELECT incident_id, status, response_sec, escalated_at, acked_at FROM dd_incidents ORDER BY created_at DESC LIMIT 10;"
```

**Logs.** `docker compose logs -f n8n`. Each execution is visible in the editor
under Executions, with the item that entered each node.

**Stopping.** `docker compose stop` keeps everything. `docker compose down -v`
deletes the database, the credentials and the encryption key: it is a full reset,
including the ledger.

---

## What to check first after import

The JSON was checked against the compiled node descriptions in
`n8n-nodes-base` 3.6.6: every node's top-level parameter names, every
`typeVersion`, the SQL, the wiring, and that no credential is embedded. That
check found and fixed two real defects (the inline keyboard was nested one level
too deep, and the answer-query option is `show_alert`, not `showAlert`).

What it cannot tell you is whether your n8n version renders those parameters the
same way. So, in this order:

| Node | What to look at |
| --- | --- |
| `Telegram: send alert` | Does the photo arrive **with a button**? If not, open the node and confirm Reply Markup = Inline Keyboard and the button text is there. |
| `Telegram: ACK callback` | Does a tap reach it? The trigger's webhook must be registered (workflow active, `WEBHOOK_URL` public). |
| `Sheets: append OPEN` | Open the node: the document and the sheet tab must be selected, and the column mapping should list the header names. |
| `Sheets: update row`, `Sheets: close row` | Same, plus "Column to match on" = `incident_id`. |
| `Postgres` nodes (14) | Each needs the `drowning-ledger` credential; open one and press Test. |
| `Gemini: incident summary` | Run once with a bad key on purpose: the incident must still close, with a template summary. |
| `Wait: escalation window` | Confirm the amount expression shows the number, not the text `{{ }}`. |
| `Gmail: closing report` | The OAuth account needs send permission. |

If the import itself is rejected with a 400, the script prints n8n's own error
body and tells you to import the JSON by hand instead (n8n -> Workflows ->
Import from File). That path always works; the script is a convenience.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `smoke-test` gets HTTP 404 | The workflow is not active, so the webhook path is not registered | Activate it: `node import-workflow.mjs`, or the toggle in the editor |
| The photo arrives, the button does not | Reply Markup not applied by your n8n version | Open `Telegram: send alert`, re-pick Reply Markup = Inline Keyboard, save |
| The button spins forever | Telegram cannot reach `WEBHOOK_URL` | Step 1: a tunnel or a real hostname, then restart and re-activate |
| The tap does nothing at all, no spinner | Another process is polling the same bot (a second n8n, or `src/alerts.py --test`) | Only one consumer per bot token; stop the other |
| A tap answers "Not accepted: ..." | Signature mismatch (different `ACK_SIGNING_SECRET`) or the tap came from a chat that is not `LIFEGUARD_CHAT_ID` | Check both |
| The escalation fires immediately | The alert itself failed, and the workflow escalates rather than wait on a message nobody got | Look at `alert_error` in `dd_incidents`; usually the Telegram credential or the chat id |
| No row in the sheet | Sheets credential or the sheet is not shared with the connected account | Step 5 and 6 |
| `relation "dd_incidents" does not exist` | `init-db.sql` never ran | Run the `psql` command in step 4 |
| Gemini errors, incident still closes | Expected: the summary falls back to a template | Fix `GEMINI_MODEL` or the key when convenient |
| Response time shows 0.0 s | The ACK arrived before the dispatch stamp (clock skew) and was clamped | Check the machine clock; harmless |

## Files

| File | What it is |
| --- | --- |
| `up.sh` | Start n8n, wait, import, activate, print next steps |
| `docker-compose.yml` | n8n + Postgres, the default path |
| `init-db.sql` | The two tables, applied automatically on first start |
| `import-workflow.mjs` | Creates or updates the workflow over the REST API, then activates it |
| `smoke-test.mjs` | One synthetic incident, with the expected result printed |
| `env.template` | Every variable, one line each |
