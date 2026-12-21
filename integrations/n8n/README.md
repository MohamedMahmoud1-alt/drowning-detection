# Incident response: from the pipeline to the lifeguard

`src/alerts.py` sends a Telegram message and forgets about it. That is the right
shape for a notification and the wrong shape for a response: nobody knows
whether anyone is coming, how long it took, or what happened afterwards.

This directory is the stateful half. The pipeline POSTs an incident; a workflow
logs it, alerts a named lifeguard, waits for an acknowledgement, escalates if
there isn't one, and closes the incident with a response time and a written
summary. Telegram is the working channel. WhatsApp through WAHA is a documented
adapter behind the same interface.

```
src/incident_emitter.py ──POST──► n8n workflow ──► Sheets (the record)
                                        │
                                        ├─► Telegram: photo + ACK button ──► tap
                                        │                                    │
                                        ├─► escalation (supervisor chat + email)
                                        │
                                        └─► Gemini summary ──► Gmail closing report
```

Everything in this directory is unrun against real accounts except the tests.
What that means for each piece is in [What still needs a real account](#what-still-needs-a-real-account).

---

## The six steps and the nodes that implement them

| # | Step | Nodes |
| --- | --- | --- |
| 1 | The pipeline POSTs the incident and the frame | `Webhook: incident in` → `Normalize incident` → `Valid?` → `Route by kind` |
| 2 | Log the incident OPEN in Google Sheets | `Ledger: claim event` → `Event is new?` → `Ledger: upsert incident` → `Sheets: append OPEN` |
| 3 | Alert the lifeguard with swimmer id, location, image and an ACK | `Decide dispatch` → `Ledger: stamp dispatch` → `Channel switch` → `Telegram: send alert` |
| 4 | Escalate if no ACK and no surfacing inside the window | `Wait: escalation window` → `Sheets: read incident` → `Sheet not closed?` → `Ledger: claim escalation` → `Telegram: escalate supervisor` + `Gmail: escalate` |
| 5 | The ACK closes the incident with a response time and a summary | `Telegram: ACK callback` → `Verify callback` → `Ledger: claim ack` → `Gemini: incident summary` → `Sheets: close row` → `Gmail: closing report` |
| 6 | Video-upload mode: one summary when an analysis finishes | `Route by kind` → `Gemini: run summary` → `Gmail: run summary` |

Two things in the graph are not one of the six steps and are deliberate: the
**watchdog** (`Schedule: watchdog` → `Ledger: claim due incidents`), and the
**force escalation** path used when the alert itself could not be delivered.
Both exist because the six steps describe the happy path and a safety system is
judged on the others.

## Files

| Path | What it is |
| --- | --- |
| `workflows/drowning-incident-alert.json` | The workflow. Import into n8n. No credentials inside. |
| `../../src/incident_emitter.py` | Builds the payload and POSTs it, with retry and a no-op mode. |
| `../../src/ack_tokens.py` | The signed ACK token and the Telegram callback signature. |
| `ack_service/` | The signed-link ACK endpoint, needed only for the WhatsApp adapter. |
| `sim/` | The simulation: stubs for every service, a clock you can move. |
| `tests/` | 121 tests, standard library only, no network. |
| `env.example` | Every variable the workflow and the emitter read. |

---

## State names, checked against the code

The brief named states in prose. These are the ones the pipeline actually
defines, taken from `src/submersion_detector.py` and the event catalogue in
`docs/ARCHITECTURE.md`:

**Detector statuses** (`SwimmerTrack.status`): `ACTIVE`, `OCCLUDED`,
`SUBMERGED_NORMAL`, `SUBMERGED_WARNING`, `SUBMERGED_CRITICAL`, `EXITED`,
`NOISE`.

**Events** (`SubmersionDetector.events`, the stream the emitter consumes):
`SUBMERSION_START`, `SUBMERSION_WARNING`, `CRITICAL_DROWNING_ALARM`,
`SURFACE_DROWNING_WARNING`, `SURFACE_DROWNING_CRITICAL`, `SURFACED_RECOVERY`,
`BOUNDARY_EXIT`, `BEHAVIOR_THREAT_WARNING`, `BEHAVIOR_THREAT_CRITICAL`.

So, on the names in the brief:

- **`SURFACED_RECOVERY` exists, but it is an event, not a state.** It fires when
  a submerged swimmer is re-detected for `resurface_confirm_sec` (0.4 s) and the
  track returns to `ACTIVE`. The brief's condition, "the swimmer has not
  returned to the surface (`SURFACED_RECOVERY`)", therefore reads as *no
  `SURFACED_RECOVERY` event has arrived for this incident*. That is exactly what
  the workflow implements, as `dd_incidents.surfaced_at`.
- **The warning states exist**, as three events rather than one state:
  `SUBMERSION_WARNING` (under 5 s, or 2 s for a high-risk swimmer),
  `SURFACE_DROWNING_WARNING` (visible and flagged `drown` for 2.5 s) and
  `BEHAVIOR_THREAT_WARNING` (VideoMAE score sustained). Their critical
  counterparts are `CRITICAL_DROWNING_ALARM`, `SURFACE_DROWNING_CRITICAL` and
  `BEHAVIOR_THREAT_CRITICAL`.
- **There is no state called `DROWNING`.** The alarm is
  `CRITICAL_DROWNING_ALARM`; the state at that moment is `SUBMERGED_CRITICAL`
  (or `ACTIVE` for surface distress). The payload carries both, so nothing has
  to guess.
- **`SURFACE_DISTRESS` is not a state either.** It appears once in
  `realtime_pipeline.py` as a HUD colour key. Surface distress is a timer on
  `ACTIVE`, not a status.

The payload also carries `state` alongside `event_type` for exactly this reason:
the event says what happened, the state says what the swimmer's track looks like
now.

One consequence worth knowing. `SURFACED_RECOVERY` is a weak signal in this
codebase: it needs 0.4 s of re-detection, and the project's own derived-event
audit found the submersion cues fire on detector dropout. A swimmer who is
simply lost by the tracker can "surface". `ESCALATE_IF_SURFACED` (default
`false`) decides whether a surfacing suppresses the escalation; if you do not
trust the recovery signal yet, set it to `true` and the supervisor gets paged
either way.

---

## The eight-second window

### Where the clock starts

`Ledger: stamp dispatch` writes `dispatched_at = now()` and
`escalate_due_at = now() + ESCALATION_WINDOW_SEC` **immediately before** the
channel call, and it writes them once (`WHERE dispatched_at IS NULL`). Nothing
after that can move them:

- the channel's response is not consulted, so a slow send cannot shorten the
  window and a failed send cannot extend it;
- a second event for the same incident does not restamp it, so a warning
  followed by a critical alarm does not restart the clock;
- the emitter's own `dispatched_at` is recorded in the payload for comparison
  but is not used for the timer.

The window is **one value**: `ESCALATION_WINDOW_SEC`, read in one place
(`Decide dispatch`), carried per incident in the row, and used by the Wait node
and the watchdog. `test_the_window_is_configured_in_one_place` enforces that.

The timer itself is durable rather than in-memory. n8n's Wait node for a delay
under 65 s lives in the process, so a restart loses it; that is why
`escalate_due_at` is a column and `Schedule: watchdog` re-runs the same claim
every 30 s. The Wait node is the fast path, the watchdog is the guarantee.

### What the real latency is

Honest answer: with WAHA in the path, eight seconds is not enough, and even with
Telegram it only works if the lifeguard is already holding the phone. The
numbers below are engineering estimates from the shape of each hop. **None of
them were measured here**, because there is no WAHA session, no bot token and no
Google project in this build.

| Hop | Telegram (working path) | WhatsApp via WAHA (adapter) |
| --- | --- | --- |
| Pipeline event → emitter queue drained, POST issued | 1-20 ms | 1-20 ms |
| n8n receives, validates, writes the ledger row | 5-30 ms | 5-30 ms |
| Sheets append (before the send) | 150-800 ms, p95 ~1.5 s | same |
| Send call accepted by the provider | 80-400 ms (Bot API) | 100-600 ms (WAHA → WhatsApp Web protocol) |
| Provider → device display | 0.3-1.5 s | 0.5-5 s, worse on a sleeping phone |
| **Alert visible on the phone** | **~0.5-2.5 s** | **~1-6 s** |
| Human notices and acts | 2-15 s | 3-20 s |
| ACK actually recorded | one tap, ~100-300 ms | open WhatsApp, tap the link, page loads, press: 3-10 s extra |

So the realistic end-to-end figures are roughly **1.5-4 s for a Telegram tap by
someone already looking at the phone**, and **6-20 s for the WhatsApp link
path**, before the human's reaction time is counted at all.

What follows from that, plainly:

1. **Eight seconds is a "did anyone press the button immediately" window, not a
   "did the lifeguard fail" window.** Expect the escalation to fire on most real
   incidents. That is defensible for a safety system, but the supervisor message
   says "no acknowledgement yet", not "the lifeguard failed", and it should stay
   that way. **The deploy kit therefore ships 15 s, not 8**, as
   `ESCALATION_WINDOW_SEC` in `deploy/env.template`: it covers a lifeguard who
   looks up, takes two steps and unlocks the phone, and still gets a supervisor
   involved while the swimmer is in trouble. The value stays one number in one
   place; this is only its default.
2. **With WAHA the window is effectively always exceeded.** If WhatsApp is ever
   the primary channel, raise the window to 20-30 s or accept that the
   supervisor is paged on every alert.
3. **The only thing that can reliably acknowledge in eight seconds is something
   already in the lifeguard's hand.** A radio call, a physical button, or a
   phone that is on and unlocked on the stand. The messenger is the notification
   channel, not the acknowledgement mechanism. This is a product conclusion, not
   a technical one, and it matters more than any tuning of the number.

The simulation proves the arithmetic of the timer (`test_escalation_fires_at_the
_window_boundary`: 7.999 s does not fire, 8.000 s does) and that the send cost is
not subtracted from it (`test_send_latency_does_not_shorten_the_window`). It
cannot prove delivery timing.

---

## Idempotency and concurrency

Three separate problems, three separate mechanisms. All of them are database
constraints or single-statement claims, because application-level
check-then-write loses races.

**1. A duplicate delivery must not create a second incident.**
`dd_incident_events` has a primary key on `event_key`
(`incident_id:event_type:revision`). `Ledger: claim event` is
`INSERT ... ON CONFLICT (event_key) DO NOTHING` wrapped in a CTE that always
returns exactly one row, so the workflow cannot stall on "no rows" and cannot
proceed on a repeat. A duplicate gets a `200` with `duplicate: true`.

The subtle case is a crash *between* the ledger row and the sheet row: the
retry is a duplicate, so a naive implementation would leave the incident missing
from the sheet forever. `Sheet row missing?` handles it: a duplicate whose
`sheet_synced` is false goes to `Sheets: repair OPEN row`, writes the row, and
still sends no second alert.

**2. Two incidents at once must not corrupt each other in Sheets.** They cannot,
because nothing in this workflow addresses a row by position:

- the open row is appended with a stable `incident_id` column;
- every later write is `operation: update` with
  `matchingColumns: ["incident_id"]`, so it finds the row by value;
- all state transitions happen in Postgres first, and the sheet follows.

Sheets has no compare-and-set, so it cannot be the authority. It is the
projection; Postgres is the record. That is the one place this design departs
from the brief, which had step 4 re-checking the sheet: the workflow still reads
the sheet at that point (and treats a row a human closed as "handled"), but the
claim that decides the escalation is the SQL `UPDATE ... WHERE status = 'OPEN'`.

**3. The ACK must be recorded once.** `Ledger: claim ack` is
`UPDATE ... WHERE acked_at IS NULL RETURNING *`. A second tap, from a second
device, or a replayed link finds no row and gets "already acknowledged" with the
original time. `test_second_tap_does_not_overwrite_the_first_response_time`
covers it.

**4. One escalation per incident.** `Ledger: claim escalation` and the watchdog's
`Ledger: claim due incidents` are both single statements that move the row from
`OPEN` to `ESCALATED` and return it. Whoever wins pages; the other gets nothing.
The send happens after the claim, and `escalation_sent_at` is written after the
send, so a failed send leaves a row the watchdog retries instead of a supervisor
nobody told.

---

## What the simulation proves, and what it does not

`python integrations/n8n/sim/run_simulation.py` walks the chain and prints the
timeline. `python -m unittest discover -s integrations/n8n/tests` runs the suite;
the captured output is in `sim/out/test-run.txt`.

The four the brief asked for:

| Claim | Test |
| --- | --- |
| The escalation fires at the boundary | `test_escalation_fires_at_the_window_boundary` |
| The ACK closes the incident | `test_ack_closes_the_incident` |
| A late ACK after escalation is recorded correctly | `test_late_ack_after_escalation_is_recorded` |
| A duplicate delivery is deduplicated | `test_duplicate_delivery_is_deduplicated` |

And the ones that make those hold: two incidents interleaved, a sheet write that
fails and is repaired by the retry, an alert that fails and escalates
immediately, a second tap, an ACK from the wrong chat, a forged callback, a
Gemini outage, a surfaced swimmer, a replayed link, an expired link, a WAHA
send without a link, the video summary.

**What it does not prove.** The simulation runs a Python implementation of the
same graph (`sim/workflow.py`), not the JSON. The JSON is checked separately by
`tests/test_workflow_shape.py`: the wiring, the SQL that carries the guarantees,
the absence of credentials, every `$('Node')` reference, and the parameter shapes
of the nodes whose nested options matter.

Those parameter shapes were verified against the compiled node descriptions in
`n8n-nodes-base` 3.6.6 rather than guessed. That check found two real defects,
both fixed: the inline keyboard was nested inside `additionalFields` when n8n
wants `replyMarkup` and `inlineKeyboard` at the top level (the button would have
been silently dropped), and the answer-query option is `show_alert`, not
`showAlert`. Every `typeVersion` was checked against the same package's version
arrays.

**The workflow has still never been imported into a live n8n**, because there is
no instance in this environment. `deploy/README.md` lists, in order, the nodes
whose rendering is worth a glance after the first import.

---

## Setup

**The fast path is the deploy kit** in [`deploy/`](deploy/): one command brings
up n8n and Postgres, imports the workflow over the REST API, activates it, and a
smoke test fires a synthetic incident and tells you what to look for on your
phone. Its runbook is [`deploy/README.md`](deploy/README.md). The rest of this
section is the manual equivalent, and the reference for what each piece needs.

### 1. Prerequisites

- n8n 1.60 or newer, with the Postgres node, the Google Sheets node, the
  Telegram node and the Gmail node available.
- A Postgres database for the ledger. The instance's own database is fine; a
  separate schema is tidier.
- A Telegram bot (the one `src/alerts.py` already uses is fine) and the chat ids
  of the lifeguard and the supervisor.

### 2. The ledger

Run this once. The constraints are the design, not an optimisation: the primary
key on `event_key` is the deduplication, and `dd_incidents` is the only thing
allowed to decide an incident's state.

```sql
CREATE TABLE IF NOT EXISTS dd_incident_events (
  event_key   TEXT PRIMARY KEY,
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
  escalation_window_sec NUMERIC NOT NULL DEFAULT 8,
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

The Gemini summary is written to the sheet and the closing email, not to
`dd_incidents`: n8n's Postgres node passes query parameters as a
comma-separated list, and free text with commas in it cannot be passed that way
without breaking. Storing it would need a JSON parameter and a cast, which is
more fragility than the column is worth.

### 3. The sheet

One tab, header row in row 1, in this order (the workflow maps by name, so the
order only matters for the human reading it):

`incident_id`, `opened_at`, `status`, `severity`, `swimmer_id`, `state`,
`event_type`, `location`, `dispatched_at`, `escalated_at`, `acked_at`,
`response_sec`, `closed_at`, `close_reason`, `acked_by`, `summary`, `run_id`,
`image_ref`

### 4. Credentials

Four credentials, each referenced by name in the node's note. Nothing is stored
in the JSON.

| Credential | Type | Used by | What it needs |
| --- | --- | --- | --- |
| `drowning-ledger` | Postgres | every `Ledger:` node | host, database, user with INSERT/UPDATE/SELECT on the two tables |
| `drowning-sheets` | Google Sheets OAuth2 | every `Sheets:` node | the spreadsheet shared with the account |
| `drowning-bot` | Telegram | every `Telegram:` node and the trigger | the bot token; the bot must be a member of both chats |
| `drowning-mail` | Gmail OAuth2 | every `Gmail:` node | send permission on the supervisor's mailbox |
| `Gemini API key` | Header Auth (`x-goog-api-key`) | the two `Gemini:` nodes | a key with access to `GEMINI_MODEL` |

After import, open each node once and pick its credential. This is unavoidable:
credentials are per-account and cannot ship in a file.

### 5. Variables

Copy `env.example` into n8n's environment (`N8N_…` variables are read with
`$env.` inside expressions, so they must be real environment variables, not
workflow settings). Minimum set:

```
CHANNEL=telegram
LIFEGUARD_CHAT_ID=<the lifeguard's chat id>
SUPERVISOR_CHAT_ID=<the supervisor's chat id>
SUPERVISOR_EMAIL=<the supervisor's address>
ESCALATION_WINDOW_SEC=15
ACK_SIGNING_SECRET=<32+ random bytes, shared with the emitter>
DROWNING_SHEET_ID=<spreadsheet id>
```

### 6. The webhook

There is nothing to register with Telegram. The button taps are collected by
`deploy/telegram-poll.mjs`, which asks Telegram for them (outbound only) and posts
each one to the workflow's `Telegram: ACK callback` webhook on localhost. That is
why this works on a laptop with no public address: see
[`deploy/README.md`](deploy/README.md#why-there-is-no-public-url).

The incident webhook URL is the production URL of `Webhook: incident in`; put it
in `N8N_WEBHOOK_URL` for the pipeline.

### 7. The pipeline

```bash
export N8N_WEBHOOK_URL=https://n8n.example.org/webhook/drowning/incident
export N8N_INCIDENT_SOURCE_ID=pool_cam_01
export N8N_POOL_LANES=6
export N8N_POOL_DEEP_END=top
python src/run_demo.py --source clip.mp4 --weights weights/best.pt
```

With `N8N_WEBHOOK_URL` unset the emitter is a no-op and the pipeline behaves
exactly as it did before. `--no-incidents` disables it when the variable is set.

### 8. Check it

```bash
python src/incident_emitter.py --show-config    # settings, secret redacted
python src/incident_emitter.py --test           # POST one synthetic incident
```

---

## The payload contract

`src/incident_emitter.py` builds it; the workflow reads it. The fields the
workflow depends on:

| Field | Why the workflow needs it |
| --- | --- |
| `incident_id` | the row key, the ACK binding, the sheet match |
| `event_key` | the dedupe key; unique per delivery, stable across retries |
| `kind` | `incident`, `surfaced`, `exited` or `video_summary` |
| `event_type`, `state`, `severity` | the message text, the sheet, the upgrade rule |
| `swimmer.canonical_id`, `swimmer.box`, `swimmer.submerged_sec` | who, and how long |
| `location.zone`, `location.normalized_xy` | "lane 3 of 6, deep end" plus the exact spot |
| `media.frame.b64` | the photo the lifeguard sees; when it is absent the workflow sends a text alert with the same button instead of failing |
| `source.source_id`, `source.frame_idx` | which camera, which frame |
| `ack.link` | the signed URL, used only by channels without buttons |
| `occurred_at_epoch` | the incident time, distinct from the dispatch time |

One incident per swimmer episode, not one per event: a warning and the critical
alarm that follows it share an `incident_id` and differ in `event_key`, so the
sheet gets one row and the escalation clock is not restarted. A new submersion
after a `SURFACED_RECOVERY` starts a new episode and a new id.

---

## The ACK, and why it is built the way it is

**Telegram (working path).** The button's `callback_data` is
`ack:<incident>:<signature>`, where the signature is the first 16 hex characters
of `HMAC-SHA256(ACK_SIGNING_SECRET, incident_id)`. That keeps it inside
Telegram's 64-byte limit while binding the button to one incident. The workflow
checks four things before it touches the ledger: the signature, that the data
names a known incident, that the tap came from `LIFEGUARD_CHAT_ID`, and that the
incident is still open. `src/ack_tokens.py` implements the same signature in
Python and `tests/test_token_parity.py` runs both implementations against the
same inputs, so the JavaScript in the Code node and the Python verifier cannot
drift apart unnoticed.

Three things make the button fail without failing loudly, and they look
identical from the outside: a workflow that is imported but not **active** has no
registered webhook, so the tap 404s; the **poller is not running**, so the tap
never leaves Telegram; and two processes polling one bot token steal each other's
updates and Telegram answers `409`. The alert still arrives in all three cases,
so the failure is invisible until someone presses the button. That is why the
poller runs as a container with `restart: unless-stopped`, and why
`docker compose logs -f poller` is the first thing to open when a tap does
nothing.

**WhatsApp via WAHA (adapter).** WAHA cannot send a button, so the ACK is a
signed link served by `ack_service/`. The token is `v1.<claims>.<hmac>` with a
128-bit random `jti` inside the signed claims, so it cannot be guessed even by
someone who knows the incident id. Single use is a unique constraint on the
`jti` and on the `incident_id`, which is why this needs a small service rather
than an n8n Code node: a Code node can compute an HMAC, but nothing in n8n makes
"once" true across two executions at the same moment. `GET` renders a
confirmation page and does **not** spend the token, because link previewers and
scanners issue GETs on URLs they find; `POST` spends it.

**What an ACK means when the incident was already dealt with.** Three cases are
kept apart rather than being recorded as a normal acknowledgement:

| Case | Status | Close reason |
| --- | --- | --- |
| Tapped inside the window | `CLOSED_ACKED` | `lifeguard_ack` |
| Tapped after the escalation | `CLOSED_LATE_ACK` | `lifeguard_ack_late` |
| Tapped after a human closed the row in the sheet | `CLOSED_ACKED` | `lifeguard_ack_after_manual_close` |
| Tapped more than `ACK_MAX_AGE_SEC` (default 1 h) later | `CLOSED_ACKED` | `lifeguard_ack_stale` |

The measured time is never adjusted in any of them: a tap on a week-old message
is a real tap, but it is not a reaction time, and the record says so. The closing
report repeats the distinction in words.

The important point for the future: **the signed-token design is not dead code
now that Telegram is the primary channel.** It is the ACK mechanism the moment
WhatsApp becomes the channel, and it is the only way to acknowledge from a
channel that cannot send a button.

---

## What this adds over `src/alerts.py`

| | `src/alerts.py` (Telegram) | this workflow |
| --- | --- | --- |
| Delivery | one message per event, best effort | one alert per incident, with retries and a fallback |
| State | none; the event is gone once sent | a row with a lifecycle: OPEN, ESCALATED, CLOSED_* |
| Acknowledgement | nobody can acknowledge | a recorded tap, a response time, late ACK distinguished |
| Escalation | no | a second recipient (chat + email) after the window, once |
| Record | none | Google Sheets, readable by the pool operator |
| Closing | none | Gemini summary + Gmail report |
| Deduplication | a 60 s cooldown per (swimmer, event) | per delivery, in the database, forever |
| Dependencies | the standard library | n8n, Postgres, Google, a bot, a Gemini key |

**They should coexist, with different jobs.** `alerts.py` is the dependency-free
dead man's switch: it fires from inside the process in ~120 ms and needs nothing
but a bot token. The workflow is the response record. Deleting `alerts.py` would
mean that an n8n outage is a silent outage, which is the wrong failure mode for
a safety system.

Two things make coexistence work rather than double-notify:

1. The emitter already uses the alerter as its fallback: if the webhook fails
   after every retry, the original event goes to `alerts.py` and somebody is
   still paged. That path is tested
   (`test_a_failed_delivery_falls_back_to_the_direct_notifier`).
2. Point `TELEGRAM_CHAT_ID` at the **supervisor or an ops channel**, not the
   lifeguard, and set `TELEGRAM_ALERT_LEVEL=critical`. The lifeguard then gets
   one message per incident (from the workflow, with the button) instead of two,
   and the ops channel gets the "the pipeline is alive and the workflow may be
   down" signal. If you would rather keep the lifeguard as `alerts.py`'s
   recipient, accept the double message on critical events; it is not wrong, it
   is just noisy.

## If you move to WhatsApp later

- Set `CHANNEL=whatsapp`, `WAHA_BASE_URL`, `WAHA_SESSION`, and give the HTTP
  node a WAHA API key.
- Set `ACK_BASE_URL` and `ACK_SIGNING_SECRET` in the emitter's environment so
  the payload carries a link, and deploy `ack_service/` on a public HTTPS host.
  Without a link the adapter refuses to send rather than sending an alert nobody
  can acknowledge.
- Raise `ESCALATION_WINDOW_SEC`. The link path cannot ack in eight seconds (see
  the latency table).
- Expect the lifeguard's `chatId` to be a phone number (`<number>@c.us`) rather
  than a Telegram chat id. The switch reads `LIFEGUARD_CHAT_ID` either way.
- Expect WAHA itself to be the weak point: it is an unofficial bridge over the
  WhatsApp Web protocol, so a dedicated number is required and a ban is a real
  risk. The official WhatsApp Business Cloud API would be the durable choice,
  and it supports template messages with buttons, which would let the ACK become
  a button again.

## What still needs a real account

Nothing below could be exercised in this build, and each item says what to check
first.

| Needs | What to check |
| --- | --- |
| **An n8n instance** | Run `deploy/up.sh`, which imports the JSON over the REST API. The parameters were checked against `n8n-nodes-base` 3.6.6, but never against a running n8n: `deploy/README.md` lists the nodes to glance at, starting with the ACK button. The ACK button needs the `poller` container running: it collects the taps, so no public URL is involved. |
| **A Telegram bot + two chat ids** | `Telegram: send alert` renders the photo and the button; a tap reaches `Telegram: ACK callback`. Check that `answerCallbackQuery` clears the spinner and that the button disappears or is answered within a second. |
| **A Google project** | The sheet must exist with the header row, and the OAuth account must have write access. Check `Sheets: append OPEN` writes one row and `Sheets: close row` updates that same row, not a second one. |
| **A Postgres database** | Run the two `CREATE TABLE` statements, then a synthetic incident, then confirm `dd_incident_events` has one row and `dd_incidents` one row. |
| **A Gemini key** | `GEMINI_MODEL` defaults to `gemini-2.5-flash`; set it to a model the key can reach. If the call fails the workflow still closes the incident with a template summary, so this is not on the critical path. |
| **Gmail OAuth** | Send permission on the supervisor's mailbox. The closing report and the escalation both use it. |
| **A WAHA session** (only for the adapter) | `POST /api/sendImage` with `file.data` and an API key. Check the caption renders and the link is tappable. Then deploy `ack_service/` and press it from a phone. |
| **Real delivery timing** | The latency table above is estimated. Instrument `alert_sent_at` minus `dispatched_at` in the ledger for a week and replace the estimates with measurements before choosing the window. |

## Running the tests

```bash
cd integrations/n8n/tests && python3 -m unittest discover -s . -p 'test_*.py' -v
```

Standard library only, no network. `test_token_parity.py` and `test_deploy_kit.py`
use `node` if it is installed and skip otherwise; `test_deploy_kit.py` runs the
deploy scripts against a stub n8n, runs `up.sh` for real in a throwaway copy, and
feeds the smoke payload back through the workflow's own validation. The captured
output of the last run is in `sim/out/test-run.txt`.

A review pass over this whole area, including what is assumed and what is still
untested, is in [`docs/internal/n8n-review.md`](../../docs/internal/n8n-review.md).
