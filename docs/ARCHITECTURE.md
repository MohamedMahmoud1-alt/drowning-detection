# Architecture

Three stages turn a video stream into alarms. A fourth, optional stage adds a behaviour model.

```
frame ──► YOLO26n ──► ByteTrack ──► canonical IDs ──► temporal state machine ──► events
             ▲                            ▲                    ▲
             │                            │                    │
        best.pt (5.4 MB)        pool_bytetrack.yaml      VideoMAE (optional)
```

Everything below is implemented in `src/` and is exactly what the code does; the threshold values are the dataclass defaults in `src/submersion_detector.py` and the pipeline constructor in `src/realtime_pipeline.py`.

---

## Stage 1 — Detection

`RealtimeDrowningPipeline` calls `model.track(...)` once per processed frame, which runs detection and ByteTrack association in one pass.

| Parameter | Value | Why |
| --- | --- | --- |
| Model | YOLO26n, 2 classes (`swim`, `drown`) | Nano backbone: the pipeline must hold 30 FPS while tracking dozens of swimmers |
| `imgsz` | 640 at inference (320 during training) | Larger inference resolution recovers small, distant swimmers |
| `conf` | 0.18 | Deliberately low; the temporal layer filters false positives, and a missed swimmer is the expensive error |
| `iou` | 0.50 | NMS overlap threshold |
| `min_box_area_ratio` | 1.2e-4 | Drops specks and reflections that pass the confidence filter |

Frames are resized to at most 1280 px wide before inference, and detections smaller than the minimum area ratio of the frame are discarded.

## Stage 2 — Tracking and canonical identities

**ByteTrack** is used with a pool-tuned configuration (`configs/pool_bytetrack.yaml`):

```yaml
tracker_type: bytetrack
track_high_thresh: 0.30    # association threshold for confident detections
track_low_thresh: 0.08     # ... and for the low-score pool, which is what keeps a sinking swimmer alive
new_track_thresh: 0.42     # a new ID needs this much confidence, so noise does not spawn tracks
track_buffer: 120          # 4 s at 30 FPS: a submerged swimmer keeps their ID
match_thresh: 0.80
fuse_score: true
```

ByteTrack alone is not enough in a pool: swimmers cross, get occluded by each other, dive, and come up as a head and shoulders that looks nothing like the box that went under. `SubmersionDetector` therefore keeps a layer of **canonical swimmer IDs** over the raw tracker IDs:

- **Re-identification.** A new raw ID is attached to a lost canonical swimmer if it appears within a radius derived from the swimmer's last size and speed (`reid_base_radius_factor` 1.45, `reid_swim_speed_diag_sec` 1.15) and within `reid_max_gap_sec` (6 s), with a minimum scale ratio of 0.28 so that a head-only detection after submersion still matches.
- **Noise rejection.** Tracks shorter than `min_valid_track_sec` (0.5 s) are marked `NOISE` and never alarm, unless they already carried at least three `drown` boxes.
- **Border exits.** A track that leaves through the frame edge with matching velocity (at least `border_exit_speed_px_s`, 15 px/s, toward that edge) is `EXITED`/`DECK_EXIT`, not submerged — this is what stops people walking along the pool deck from raising alarms.
- **Occlusion handling.** A track that vanishes behind another swimmer (`occlusion_iou_thresh` 0.20, `occlusion_dist_factor` 0.85) becomes `OCCLUDED` and is only escalated to submerged if it does not come back within `occlusion_grace_sec` (2.5 s).

## Stage 3 — Temporal state machine

Each canonical swimmer is a `SwimmerTrack` with three continuously updated cues:

| Cue | How it is computed |
| --- | --- |
| `drown_ema` | Exponential moving average (`alpha` 0.30) of the detector's `drown` probability |
| `sink_cue` | `0.6 ×` rate of box shrinkage `+ 0.4 ×` downward velocity, normalised by the box diagonal |
| `conf_drop_cue` | how fast detection confidence falls while the swimmer is still visible |

States and transitions:

```
                 ┌────────┐   visible, in water, model says drown
                 │ ACTIVE │──────────────────────────────┐
                 └───┬────┘                              ▼
      disappears    │                        surface-distress timer
      inside water   │                        2.5 s → SURFACE_DROWNING_WARNING
                     ▼                        5.0 s → SURFACE_DROWNING_CRITICAL
             ┌────────────────┐
             │ SUBMERGED_NORMAL│   5.0 s (2.0 s if high-risk)
             └───────┬────────┘
                     ▼
             ┌─────────────────┐  10.0 s (4.5 s if high-risk)
             │ SUBMERGED_WARNING│
             └───────┬─────────┘
                     ▼
             ┌──────────────────┐
             │ SUBMERGED_CRITICAL│  → CRITICAL_DROWNING_ALARM
             └──────────────────┘
```

Resurfacing for `resurface_confirm_sec` (0.4 s) returns the swimmer to `ACTIVE` and emits `SURFACED_RECOVERY`. "High-risk" means `drown_ema ≥ 0.35`, or `drown_ema ≥ 0.22` with `sink_cue ≥ 0.50`.

**Risk score.** A single 0–1 number per swimmer, used for the HUD and for prioritising alerts:

- `ACTIVE`: `max(0.70 × (0.75 × drown_ema + 0.25 × sink_cue), surface_time_factor)` — surface time ramps to 1.0 over `surface_critical_sec`.
- `SUBMERGED_*`: `0.85 ×` the submerged-time factor `min(1, submerged_sec / critical_sec)`, plus `0.25 × drown_ema + 0.10 × sink_cue + 0.05 × conf_drop_cue`, plus `0.20 ×` the behaviour effect when Stage 4 is on; capped at 1.
- With Stage 4 enabled, the score is fused with the behaviour probability by noisy-OR at weight 0.80.

**Event catalogue** (each carries `event_type`, `canonical_id`, `frame_idx`, `timestamp_sec`, `submerged_duration_sec`, human-readable `details`):

| Event | Meaning |
| --- | --- |
| `SUBMERSION_START` | Swimmer disappeared inside the water polygon |
| `SUBMERSION_WARNING` | Under longer than the warning threshold |
| `CRITICAL_DROWNING_ALARM` | Under longer than the critical threshold |
| `SURFACE_DROWNING_WARNING` / `SURFACE_DROWNING_CRITICAL` | Visible but flagged `drown` for 2.5 s / 5 s |
| `SURFACED_RECOVERY` | A submerged swimmer came back up |
| `BOUNDARY_EXIT` | Track left through the frame edge |
| `BEHAVIOR_THREAT_WARNING` / `BEHAVIOR_THREAT_CRITICAL` | Stage 4 behaviour score sustained above threshold |

## Stage 4 — Behaviour model (optional)

`src/drowning_analysis.py` implements a `VideoMAEThreatAnalyzer`:

- One rolling clip buffer per canonical swimmer, ~2.4 s of frames, cropped around the swimmer's box and square-padded.
- Base model `MCG-NJU/videomae-base-finetuned-kinetics`, fine-tunable on `swim/` and `drown/` clip folders via `python src/drowning_analysis.py train ...`.
- Inference runs in a background worker thread on live streams (never blocks the video loop) and inline on offline runs (so scores line up with video time).
- Output is an EMA-smoothed `P(threat)` per swimmer, with hysteresis: 0.60 for 1.5 s → warning, 0.85 for 3 s → critical; a stale score decays after 3 s.

This layer is wired in but **not trained in this repository**. Without a fine-tuned checkpoint the pipeline runs on Stages 1–3 alone.

## Runtime behaviour

- Live sources (`camera index`, `rtsp://`, `http(s)://`) are read by a `LatestFrameGrabber` thread that always hands over the newest frame, so the pipeline degrades by dropping frames rather than by falling behind.
- File sources are read sequentially and can be paced to real time (`realtime_pacing=True`) or run as fast as the GPU allows.
- The HUD draws a colour-coded box per swimmer (lime `ACTIVE`, orange `SURFACE_DISTRESS`, yellow `OCCLUDED`, crimson `WARNING`, deep red `CRITICAL`), a pulsing ring at the last known position of submerged swimmers, and a status banner.
- `build_summary()` returns a JSON-serialisable report of every swimmer: raw IDs merged, time visible, drown frames, submersion episodes, the peak `drown_ema`, the final risk score and the final status.

## Phone alerts

`src/alerts.py` sits on the same event path as the HUD and the JSON report: every event `SubmersionDetector.step()` returns is passed to `TelegramAlerter.handle_event()`, which decides whether it deserves a message. Nothing in Stage 1-4 knows about Telegram; the pipeline calls one method and moves on.

- **Level mapping.** `CRITICAL_DROWNING_ALARM`, `SURFACE_DROWNING_CRITICAL` and `BEHAVIOR_THREAT_CRITICAL` are critical; `SUBMERSION_WARNING`, `SURFACE_DROWNING_WARNING` and `BEHAVIOR_THREAT_WARNING` are warnings; the remaining events are informational and are never sent.
- **Off the video thread.** Messages go into a bounded queue drained by a daemon worker, so an unreachable network cannot add frame latency. The queue drops its oldest entry when full.
- **Delivery.** One HTTP `sendMessage` per alert, retried with exponential backoff and jitter on network errors, HTTP 429 and 5xx (honouring `retry_after`); other 4xx responses are final. The alerter never raises into the pipeline.
- **Suppression.** A per-`(swimmer, event type)` cooldown and a global messages-per-minute cap keep a repeating event from turning into a stream of notifications. Because the key includes the event type, a warning does not mute the critical alarm that follows it.
- **Configuration.** Environment variables only (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_ALERT_LEVEL`, `TELEGRAM_ALERT_COOLDOWN_SEC`, `TELEGRAM_ALERT_MAX_PER_MIN`, `TELEGRAM_ALERT_TIMEOUT_SEC`, `TELEGRAM_ALERT_RETRIES`, `TELEGRAM_API_BASE`). With the token or chat id absent the alerter is a no-op and the pipeline is unchanged.

## Incident response chain (n8n)

`src/alerts.py` is a notification: one message per event, no state. The
response chain in `integrations/n8n/` is the stateful half, and `src/incident_emitter.py` feeds it from the same event stream.

- **Hand-off.** `IncidentEmitter.handle_event()` turns an event into one payload (incident id, state, box, pool zone, cropped frame, signed ACK token) and POSTs it to an n8n webhook off the video thread. With `N8N_WEBHOOK_URL` unset it is a no-op. If every retry fails it hands the original event to the Telegram alerter, so a dead workflow still pages somebody.
- **One incident per swimmer episode.** A warning and the critical alarm that follows it share an `incident_id` and differ in `event_key`; a new submersion after `SURFACED_RECOVERY` starts a new episode.
- **What n8n does with it.** Logs the incident OPEN in Google Sheets, alerts the lifeguard with the frame and an inline ACK button, escalates to a supervisor (chat and email) if there is no acknowledgement and no `SURFACED_RECOVERY` within a configurable window measured from dispatch, then closes the incident with a response time, a Gemini summary and a Gmail report. The same webhook carries the end-of-run summary.
- **Where the authority is.** Postgres holds the incident and the dedupe key; the sheet is its projection. Every transition is a single-statement claim, which is what makes a duplicate delivery and two simultaneous incidents harmless.

The six steps, the escalation-window arithmetic, the payload contract, the channel abstraction and what still needs a real account are in [`integrations/n8n/README.md`](../integrations/n8n/README.md).
