# The n8n incident chain: what it is, what is proven, what is not

Review and status of the alerting work in `integrations/n8n/` and the code it
touches. Written after the build, and after checking the workflow against the
compiled node descriptions of `n8n-nodes-base` 3.6.6 and the scripts against a
stub n8n. Every claim below says how it was established.

---

## What the chain does

The pipeline already emits structured events (`SUBMERSION_WARNING`,
`CRITICAL_DROWNING_ALARM`, `SURFACE_DROWNING_CRITICAL`, `SURFACED_RECOVERY`, and
so on) and `src/alerts.py` turns some of them into one Telegram message. That is
a notification. It has no memory: nobody can acknowledge it, nothing records how
long anyone took, and there is no escalation.

The chain adds the stateful half:

```
event ──► src/incident_emitter.py ──POST──► n8n workflow ──► Postgres ledger
                                                  │              (authority)
                                                  ├─► Google Sheets (projection)
                                                  ├─► Telegram: frame + ACK button
                                                  ├─► escalation: supervisor chat + email
                                                  └─► Gemini summary ──► Gmail closing report
```

1. **Hand-off.** `IncidentEmitter` turns an event into one payload (incident id,
   event key, state, box, pool zone, cropped frame, signed ACK token) and posts
   it from a worker thread. One incident per swimmer episode: a warning and the
   critical alarm that follows share an `incident_id` and differ in `event_key`,
   so the sheet gets one row and the escalation clock is not restarted.
2. **Log.** The incident is written `OPEN` in Google Sheets and in Postgres.
3. **Alert.** The lifeguard gets the frame, the swimmer id, the pool location,
   and an inline button carrying `ack:<incident>:<signature>`.
4. **Escalate.** `ESCALATION_WINDOW_SEC` after dispatch, if nobody acknowledged
   and the swimmer has not surfaced, the supervisor chat and email get the
   incident. One `UPDATE ... WHERE status = 'OPEN'` decides who pages, so the
   Wait node and the 30 s watchdog cannot both do it.
5. **Close.** The tap records a response time, Gemini writes a summary, the sheet
   row closes, Gmail sends the report. A tap after the escalation closes it as
   `CLOSED_LATE_ACK` with both timestamps and no second page.
6. **Summarise the run.** When an analysis finishes, one summary of the key
   events, emailed.

Telegram is the working channel. WhatsApp through WAHA is an adapter behind the
same interface: no buttons, so the ACK becomes a signed link served by
`ack_service/`, which is why the signed-token design still exists.

---

## What is proven by tests

121 tests, standard library only, no network. `integrations/n8n/sim/out/test-run.txt`
holds the last full run.

**The rules that make it correct**

| Claim | Test |
| --- | --- |
| The escalation fires at the boundary: 7.999 s no, 8.000 s yes | `test_escalation_fires_at_the_window_boundary` |
| The window is one value and moves with it | `test_window_is_one_value_and_moves_with_it` |
| Send latency does not shorten the window | `test_send_latency_does_not_shorten_the_window` |
| The Wait path and the watchdog page once between them | `test_escalation_is_not_repeated_by_a_second_timer` |
| A failed alert escalates immediately instead of waiting | `test_failed_alert_escalates_immediately` |
| An ACK closes the incident and cancels the escalation | `test_ack_closes_the_incident` |
| A second tap cannot overwrite the first response time | `test_second_tap_does_not_overwrite_the_first_response_time` |
| A late ACK is recorded with both timestamps and no second page | `test_late_ack_after_escalation_is_recorded` |
| A duplicate delivery is deduplicated | `test_duplicate_delivery_is_deduplicated` |
| A duplicate repairs a sheet row the first attempt lost | `test_duplicate_repairs_a_missing_sheet_row` |
| Two incidents at once do not touch each other | `test_two_incidents_at_once_do_not_corrupt_each_other` |
| Two episodes of one swimmer stay independent | `test_two_incidents_for_the_same_swimmer_are_independent` |
| A warning and the critical alarm are one incident | `test_a_warning_then_a_critical_is_one_incident` |
| An ACK from the wrong chat is refused | `test_ack_from_another_chat_is_rejected` |
| A forged callback is refused | `test_forged_callback_data_is_rejected` |
| A replayed link and an expired link are refused | `test_replayed_link_is_rejected`, `test_expired_link_is_rejected` |
| A payload with no frame still alerts, with the button | `test_a_payload_without_a_frame_still_alerts_with_the_button` |
| A manual close in the sheet suppresses the escalation | `test_ack_after_a_manual_close_keeps_both_facts` |
| A stale ACK is recorded and flagged, not hidden | `test_a_stale_ack_is_recorded_and_flagged_not_hidden` |
| A Gemini outage still closes the incident | `test_gemini_outage_still_closes_the_incident` |
| A full emitter queue pages instead of dropping | `test_a_full_queue_falls_back_instead_of_dropping` |
| A broken event still reaches the fallback | `test_a_broken_event_still_reaches_the_fallback` |
| The video thread never waits on the network | `test_the_video_thread_never_waits_on_the_network` |
| The Python and JavaScript ACK signatures agree | `test_javascript_and_python_agree` (runs both) |
| The deploy scripts work against a stub n8n | `test_deploy_kit.py`, 17 tests |

**The artifact, checked as an artifact.** `tests/test_workflow_shape.py` parses
the committed JSON and asserts the wiring of all six steps, the SQL that carries
each guarantee, that no credential is embedded, that every `$('Node')` reference
resolves, that no Sheets node uses `defineBelow` without a schema, that `append`
carries no `matchingColumns`, that every `update` matches on `incident_id`, that
the Telegram inline keyboard is at the top level, that the answer-query option is
`show_alert`, and that every `typeVersion` matches the installed package.

**Parameters against the real node schemas.** Every node's top-level parameter
names and every `typeVersion` were checked against the compiled descriptions in
`n8n-nodes-base` 3.6.6. That check found and fixed three real defects before they
could reach a deployment:

1. the inline keyboard was nested inside `additionalFields`, where n8n ignores
   it, so the ACK button would have vanished with no error;
2. `showAlert` is not a parameter; the option is `show_alert`;
3. `Sheets: repair OPEN row` used `mappingMode: defineBelow` with an empty
   schema, which throws at run time, so the duplicate-repair path would have
   failed exactly when it was needed.

The If node's conditions object was checked against `n8n-workflow`'s runtime
filter evaluator: `empty`, `notEmpty`, `true` and `false` are real single-value
operations, `operator.singleValue` is a field it reads, and `options.version` /
`options.typeValidation` are the keys it consumes. `equals` is universal.

---

## What is assumed

These are engineering judgements, not measured facts, and each one is load-bearing
somewhere:

- **Latency.** The alert reaches a phone in about 0.5-2.5 s over Telegram; a
  WhatsApp link path takes 6-20 s. Nothing here was measured against a live
  service. The deploy kit defaults the window to 15 s on that basis, and the
  README says to replace the table with a week of `alert_sent_at - dispatched_at`
  measurements.
- **The pool zone label.** "lane 3 of 6, deep end" is derived from the box centre
  and a lane count calibrated once per camera. The frame is not the pool. If the
  calibration is wrong the lifeguard is sent to the wrong place, which is worse
  than no label.
- **The recovery signal.** `SURFACED_RECOVERY` needs 0.4 s of re-detection, and
  this project's own derived-event audit found the cues fire on detector dropout.
  `ESCALATE_IF_SURFACED` therefore defaults to `false` (a surfacing suppresses
  the escalation), and the honest position is that the signal is weak.
- **Sheets as a projection.** The ledger decides, the sheet follows. If Google is
  slow the row lands late; the incident is already recorded in Postgres.
- **One bot, one consumer.** The design assumes nothing else polls the Telegram
  bot. A second consumer silently steals the callbacks.

---

## What is still untested

Said plainly, because a report that hides this is worth less than one that does:

- **The workflow has never run in a live n8n.** No instance exists in this
  environment. The JSON is checked structurally and against the node schemas, and
  the logic is proven in Python, but nothing has executed the JSON itself. The
  first import is the first execution.
- **No real Telegram bot has sent the alert or received a tap.** The message
  text, the button and the callback parsing are proven in the simulation, not on
  a phone.
- **No Google project, sheet or mailbox has been written to.** The Sheets
  resourceMapper and the Gmail OAuth flow are configured but unexercised.
- **Gemini has never been called.** The fallback path (a template summary) is
  tested; the real call is not.
- **WAHA has never been run.** No session, no number. The adapter's refusal to
  send without an ACK link is tested; its delivery is not.
- **Postgres here is a Python object, not a database.** The SQL in the workflow
  has been read carefully and mirrors the simulation, but it has not been
  executed against a server. This is the largest gap: the guarantees live in the
  SQL, and the tests prove the logic they encode, not the statements.
- **Restart behaviour.** The watchdog exists for a Wait node lost to a restart,
  and its query is tested in the simulation, but no process has actually been
  killed mid-window.

---

## The three things most likely to break first

**1. The ACK button not reaching the workflow.** Three separate ways for this to
happen, and they all look the same from the outside: the button spins, or does
nothing. Telegram cannot deliver a callback to `localhost`, so a laptop
deployment needs a tunnel and a matching `WEBHOOK_URL`. A workflow that is
imported but not activated has no registered webhook. And two processes consuming
one bot token steal each other's callbacks. The alert still arrives in all three
cases, so the failure is invisible until someone presses the button in anger. The
runbook puts the tunnel first for this reason.

**2. The SQL against a real Postgres.** Every guarantee that matters (dedupe,
single escalation, single acknowledgement) is a constraint or a single-statement
claim, and none of it has run against a server. The specific risks: `xmax = 0` as
the insert test in the upsert, `row_to_json` in a CTE returning a shape the next
node expects, and `EXTRACT(EPOCH FROM (now() - dispatched_at))` on a row where
`dispatched_at` is null. Each is small and each would stop the chain at that
node. This is the first thing to run end to end, and `deploy/smoke-test.mjs`
exists to do exactly that.

**3. Google, on the day it is slow or the credential expires.** Sheets is in the
path before the alert is dispatched, so a slow Sheets call delays the alert
itself (the window is stamped first, so the timer is honest, but the message is
late). A revoked OAuth token makes every sheet write fail while the alert keeps
working, which looks like "the log stopped" rather than "the credential died".
The mitigation in place: the ledger is written before the sheet, a failed sheet
write leaves `sheet_synced = false` so a retry repairs it, and the alert does not
depend on the sheet at all.

A fourth, less likely but worse: the detector's own false-positive rate. The
chain is correct about incidents it is told about; it cannot make a bad detector
good. A false alarm every ten minutes trains the lifeguard to ignore the button,
and then none of this matters.

## Follow-up: the independent audit's three findings

The repo audit found three defects on this branch. All three are fixed here rather
than listed.

**R1, a stray frame object raised instead of returning `None`.** `encode_frame_jpeg`
read `frame.shape` directly, so `encode_frame_jpeg(object())` raised
`AttributeError`. The existing test passed only on a machine without OpenCV: the
one input it checked that reached the shape read was a JPEG `bytes` block, which
short-circuits before it. On a machine that followed `requirements.txt`, that call
raised and the suite went red. The encoder now reads `getattr(frame, "shape", None)`
and returns `None` for anything without a usable shape, and the degenerate
assertion (`assertEqual(x, "" + x)`, which cannot fail) is replaced with real ones:
junk input returns `None`, bytes round-trip byte for byte, a frame encodes through
a stub `cv2`, and a failed `imencode` returns `None`.

**R2, `redacted()` printed the webhook URL in full.** An n8n webhook path is a
bearer credential: whoever holds the path can post incidents, and `redacted()`
exists so the settings can be pasted into a log or an issue. Both webhook URLs now
keep their scheme and host and lose their path (`https://n8n.example/…`).

**R3, `close()` dropped the end of the stream and `flush()` could return early.**
`close()` set the stop flag before queueing the sentinel, so a backlog queued at
the end of a stream was abandoned, and the incidents at the end of a run are the
ones nobody would notice missing. `flush()` polled a `_busy` flag that the worker
clears between items, so it could return with a payload still in flight. Both now
follow the pattern `alerts.py` uses: an in-flight counter that `flush()` waits to
reach zero, the sentinel queued behind the backlog, and the worker handle kept
while it is still alive, since clearing it would let the next event start a second
worker on the same queue. `stats()` reports the counter as `pending`.

One environment fix came with R1: the deploy-kit test parses `docker-compose.yml`
with PyYAML, which is not in `requirements.txt`, so it errored instead of skipping
on a machine that installed only what the repo declares. It now skips with a
message when PyYAML is absent.

## Follow-up: it runs locally, so the ACK stopped needing a public URL

The deployment decision is local: one Windows machine, no server, no public
address, operated by someone who did not build it. That invalidated one
assumption in this document, the one in step 5.

The ACK used to arrive as a Telegram Trigger, which means Telegram had to POST
the tap to us, which means a public HTTPS URL and therefore a tunnel on a laptop.
A tunnel URL changes on every restart, and the operator would have to edit
`.env`, restart n8n and re-activate the workflow each time. Instead, nothing is
pushed to the machine: `deploy/telegram-poll.mjs` asks Telegram for the taps
(`getUpdates`, outbound only) and posts each one to a plain webhook at
`telegram/ack`. `Verify callback` accepts the update either at the top level (a
trigger) or under `body` (a webhook), so the same workflow runs either way.

What that costs, stated plainly: one more container to keep running, the raw bot
token in `deploy/.env` for the poller, and a hard rule that only one process
polls a bot token. What it buys: no inbound connection, no URL to keep in sync,
and an ACK that still works after a reboot or a change of network. The poller
confirms an update to Telegram only after n8n accepted it, so a tap is never
lost to a restart; it stays queued at Telegram instead.

`deploy/README.md` is written for the person operating this, not for whoever
built it, and it states what changes without a public host: the editor on
loopback only, the signed ACK link off (it needs a public address, so the button
is the ACK), and the machine has to stay awake while the pool is watched.
