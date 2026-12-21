<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="site/assets/brand/ninu-seal-on-dark.png">
    <img src="site/assets/brand/ninu-seal.png" width="76" height="76" alt="New Ismailia National University">
  </picture>
  &nbsp;&nbsp;&nbsp;
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="site/assets/brand/ninu-engineering-on-dark.png">
    <img src="site/assets/brand/ninu-engineering.png" width="76" height="68" alt="Faculty of Engineering, New Ismailia National University">
  </picture>
</p>

# Real-Time Drowning & Submersion Detection

A computer-vision pipeline that turns pool footage into a per-swimmer picture of what is happening over time: who is in the water, who has gone under, how long they have been under, and how the cues around them are moving. It runs on ordinary CCTV or IP-camera streams, on a single GPU, at better than 30 FPS.

> **Research and portfolio prototype — not a safety product.** Real-world alarm performance is unvalidated. On the project's own benchmark clip no alarm of any severity fired, and alarm precision and recall have not been measured. This is not a substitute for lifeguards or for swimmer supervision.

The system is built as four layers that each answer a different question:

1. **Where are the people, and does one of them look like they are drowning?** — a YOLO26n detector with two classes, `swim` and `drown`.
2. **Is it the same person from frame to frame?** — ByteTrack, re-tuned for pool scenes, plus a canonical-ID layer that merges fragmented tracks and rejects noise.
3. **How long have they been under, and is the situation getting worse?** — a temporal state machine with hysteresis, pre-submersion cues and a fused risk score, which computes a graded risk level and a stream of timestamped events.
4. **Does the body movement itself look like distress?** *(optional)* — a VideoMAE clip classifier whose threat probability is fused into the risk score.

![Per-frame latency and throughput on the 524-frame pool test clip](results/figures/realtime_benchmark_test_pool.png)

---

## The pool-footage demo

[`demo/uddd_pool_demo.mp4`](demo/uddd_pool_demo.mp4) runs the whole pipeline — detection, ByteTrack, the canonical-id layer and the state machine — over continuous clips rebuilt from UDDD's pool recordings, and burns the result onto the frames: a box on the swimmer, an id that stays with them across frames, the state machine's own state written on the box, and the clock that state keeps. The checkpoint is a `yolov8s` fine-tuned on UDDD; it is a demo checkpoint, not the reported result, and `docs/UDDD-DEMO.md` says which one it is and how the render was made.

**It is in-domain.** The clips come from the same recordings the model was trained on, so the demo shows the pipeline working end to end; it is not evidence that the detector generalises to a new pool. [`docs/UDDD-DEMO.md`](docs/UDDD-DEMO.md) says exactly what was rendered, which takes, and how to regenerate it.

[`demo/naja_english_walkthrough.mp4`](demo/naja_english_walkthrough.mp4) is a narrated walkthrough of the same footage and the same pipeline, from the detection and the tracker through the state machine, the browser site and the alert chain; its narration is in [`demo/naja_english_walkthrough_script.txt`](demo/naja_english_walkthrough_script.txt). Same in-domain footage and same demo checkpoint, and the escalation it shows is a local simulation that sends no message.

---

## Results

All figures below are measured from artifacts produced by the project itself, on a single NVIDIA Tesla T4. Nothing here is estimated. The speed figures are one clip on one GPU, not a measure of field effectiveness; the detector figures are a baseline, not a validated model.

| What | Value | Source artifact |
| --- | --- | --- |
| Detector | YOLO26n, 2 classes, 2,561,683 parameters, 5.4 MB checkpoint | `results/model_summary.json` |
| Validation (the project's own split), best epoch 5/10 | P 0.400 · R 0.477 · mAP@50 0.349 · mAP@50-95 0.160 | `results/training_results.csv` |
| Validation (the same split), final epoch 10/10 | P 0.408 · R 0.501 · mAP@50 0.348 · mAP@50-95 0.156 | `results/training_results.csv` |
| Throughput, 524-frame pool clip | 19.7 ms mean / 20.9 ms p95 per frame · 53.2 FPS (single T4, model input 640 px, source 1280×720) | `results/realtime_report_test_pool.json` |
| Tracking on the same clip | 76 raw ByteTrack IDs → 37 canonical swimmers · 8 noise tracks rejected | `results/realtime_report_test_pool.json` |
| Events on the same clip | 11 submersion starts · 29 boundary exits · 14 recoveries · **0 warnings, 0 critical alarms** | `results/realtime_report_test_pool.json` |
| Training setup | 10 epochs · 320 px · batch 16 · AdamW · AMP · 54 min | checkpoint metadata |

**Scope of these results.**

- **The detector is an early baseline.** Ten epochs at 320 px is enough to prove the pipeline works end to end; it is not enough to trust the detector on a new pool. `docs/EVALUATION.md` breaks down where it fails and what that costs downstream.
- **The numbers above are validation numbers on the project's own split**, so they are a baseline rather
  than a claim of field accuracy. The project does contain one held-out evaluation: a rebuilt UDDD split
  whose test frames start 432 frames (14.4 s) after training ends scores **drowning mAP@50 0.117 with
  recall 0.000**, against 0.733 on the split it was trained beside. That is the number to quote for
  unseen footage, and [`docs/uddd-gap150-2026-12-21.md`](docs/uddd-gap150-2026-12-21.md) has the
  protocol, the frame boundaries and the frame-by-frame check behind it.
- **The alarm path is outside what this clip exercised.** Nobody stayed under long enough to reach a warning threshold, so the escalation timers are untested outside the clips they were designed against, and alarm precision and recall have not been measured. `docs/IMPROVEMENTS.md` sets out what measuring them takes.

---

## How it works

```
video / RTSP / camera
        │
        ▼
┌───────────────────────────┐
│ Stage 1 · Detection       │  YOLO26n · classes {swim, drown}
│                           │  conf 0.18 · IoU 0.50 · min box area 1.2e-4
└───────────┬───────────────┘
            ▼
┌───────────────────────────┐
│ Stage 2 · Tracking        │  ByteTrack, pool-tuned
│                           │  buffer 120 frames · new-track 0.42 · match 0.80
│  + canonical swimmer IDs  │  re-ID across gaps · noise rejection · deck-exit
└───────────┬───────────────┘
            ▼
┌───────────────────────────┐
│ Stage 3 · Temporal engine │  ACTIVE → SUBMERGED_NORMAL → WARNING → CRITICAL
│                           │  EMA of drown probability · sink cue · confidence drop
│                           │  surface-distress timers · risk score · events
└───────────┬───────────────┘
            ▼
     HUD overlay + alert callbacks + Telegram alerts + n8n incident chain + JSON report
            ▲
┌───────────┴───────────────┐
│ Stage 4 · Behaviour (opt.)│  VideoMAE clip model → P(threat) per swimmer
│                           │  noisy-OR fused into the risk score
└───────────────────────────┘
```

**Stage 1 — Detection.** A fine-tuned YOLO26n predicts two classes per frame. A confidence of 0.18 is deliberately low: the temporal layer is designed to filter false positives, and a missed swimmer is far more expensive than a spurious box.

**Stage 2 — Tracking.** ByteTrack's association thresholds are relaxed and its track buffer extended to 120 frames (4 s at 30 FPS), because a submerged swimmer disappears for seconds and must still be the same track when they resurface. On top of the tracker, `SubmersionDetector` maintains **canonical swimmer IDs**: raw tracker IDs are merged when a new detection appears close to where a lost track was heading, with a scale check so that a head-only detection after submersion is still recognised as the same person. Tracks that vanish at the frame border are marked as exits, not drownings, so people walking off the edge of the pool do not trigger alarms.

**Stage 3 — Temporal engine.** Each canonical swimmer carries an exponential moving average of the `drown` class probability, a "sink cue" built from box shrinkage and downward velocity, and a confidence-drop cue. When a swimmer disappears inside the water polygon the track becomes `SUBMERGED_NORMAL`; after 5 s it escalates to `SUBMERGED_WARNING`, after 10 s to `SUBMERGED_CRITICAL`. Swimmers already flagged as high-risk escalate on a shorter clock (2 s / 4.5 s). If the swimmer stays visible but the model keeps saying `drown`, a separate surface-distress timer fires `SURFACE_DROWNING_WARNING` at 2.5 s and `SURFACE_DROWNING_CRITICAL` at 5 s. Every transition emits a structured event with a timestamp, the swimmer ID and the evidence behind it.

**Stage 4 — Behaviour (optional).** `drowning_analysis.py` keeps a rolling ~2.4 s clip per swimmer and runs a VideoMAE model over it, producing a probability that the *movement* is a distress pattern. The score is fused into the risk score with a noisy-OR and its own hysteresis (0.60 sustained 1.5 s → warning, 0.85 sustained 3 s → critical). The pipeline runs unchanged without it; this layer needs a fine-tuned checkpoint that this repository does not ship.

The full design, thresholds and event catalogue are in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## Documentation

The README is the front door. Each document below owns one question, and every one of
them says what it measured and what it did not.

| Question | Document |
| --- | --- |
| How does it work, and what are the thresholds? | [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) |
| How good is the detector, and where does it fail? | [`docs/EVALUATION.md`](docs/EVALUATION.md) |
| How well does it do on footage it has not seen? | [`docs/uddd-gap150-2026-12-21.md`](docs/uddd-gap150-2026-12-21.md) |
| Where do the data and the weights come from? | [`docs/DATA.md`](docs/DATA.md) |
| What did the derived-event work find? | [`docs/EVENT_ANNOTATION.md`](docs/EVENT_ANNOTATION.md) |
| What did the external-dataset experiments show? | [`docs/EXPERIMENTS.md`](docs/EXPERIMENTS.md), and the reports in [`experiments/external-datasets-2026-12/`](experiments/external-datasets-2026-12/README.md) |
| How do I retrain it somewhere else? | [`docs/TRAINING-HANDOFF.md`](docs/TRAINING-HANDOFF.md) |
| How do I get a new video into the format the pipeline expects? | [`docs/INGEST.md`](docs/INGEST.md) |
| What does it look like running on pool footage? | [`demo/uddd_pool_demo.mp4`](demo/uddd_pool_demo.mp4), and [`docs/UDDD-DEMO.md`](docs/UDDD-DEMO.md) |
| What should be done next, and in what order? | [`docs/IMPROVEMENTS.md`](docs/IMPROVEMENTS.md) |
| What is the overall picture, and what are its limits? | [`docs/PROJECT-REPORT.md`](docs/PROJECT-REPORT.md) |
| What does the alert chain do? | [`integrations/n8n/README.md`](integrations/n8n/README.md) |
| How do I set up a machine and run the tests? | [`CONTRIBUTING.md`](CONTRIBUTING.md) |
| How do I run all of this on my own laptop, Windows included? | [`docs/RUN-LOCALLY.md`](docs/RUN-LOCALLY.md) |

The reviews that were made while finishing the project are kept in
[`docs/internal/`](docs/internal/README.md). They are the record of what was checked and
what changed, not an introduction to the work.

---

## Repository layout

```
.
├── src/                          The detection stack. Nothing here needs the dataset.
│   ├── submersion_detector.py    Stage 3: canonical IDs, state machine, risk score, events
│   ├── realtime_pipeline.py      Stages 1-3 wired together: capture, inference, tracking, HUD
│   ├── drowning_analysis.py      Stage 4: VideoMAE behaviour model (inference + training CLI)
│   ├── alerts.py                 Optional Telegram phone alerts for critical/warning events
│   ├── incident_emitter.py       Optional n8n incident webhook, the stateful half of the response chain
│   ├── ack_tokens.py             Signed ACK tokens shared by the emitter and the ACK service
│   ├── derive_submersion_events.py  Derives frame-level events from the per-frame boxes
│   └── run_demo.py               Command-line demo: video in, annotated video + JSON report out
├── tests/                        Unit tests for src/. Runs without a GPU, weights or video.
├── configs/
│   ├── pool_bytetrack.yaml       ByteTrack settings tuned for pool scenes
│   └── submersion_events.yaml    Every parameter the event derivation uses
├── integrations/
│   └── n8n/                      The alert -> ACK -> escalation workflow, its ACK service,
│                                 a local deploy kit and a simulation harness. See its README.
├── experiments/
│   ├── external-datasets-2026-12/   Building the external datasets, the leak-free splits and
│   │                             the training handoff. Reports and data.yaml files included.
│   └── video-ingest-example/     One real ingest run on the demo clip, with its manifest
├── scripts/
│   ├── start_local.py           Checks the machine, runs the demo, serves site/ locally
│   ├── serve_site.py            Static server for site/ with the headers Vercel sets
│   ├── sync_site_assets.py      Copies results/figures into site/assets and checks they match
│   └── video_ingest.py          Normalises any video to the pipeline's format, with a manifest
├── notebooks/
│   └── computer-vision.ipynb     Kaggle/Colab run that imports src/ and benchmarks it
├── weights/
│   └── best.pt                   Trained YOLO26n checkpoint, 5.4 MB, swim/drown head
├── results/
│   ├── training_results.csv      Per-epoch detector metrics
│   ├── realtime_report_test_pool.json   Full run report on the 524-frame test clip
│   ├── realtime_telemetry_test_pool.csv Per-frame latency and swimmer counts
│   ├── model_summary.json        Checkpoint metadata (classes, parameters, training args)
│   ├── derived_event_summary.json       Counts and durations for the derived events
│   └── figures/                  Confusion matrix, PR/F1 curves, benchmark plot, val batches
├── labels/
│   └── derived/                  Event intervals derived from the boxes (not hand labels)
├── docs/
│   ├── ARCHITECTURE.md           Design, thresholds, event catalogue
│   ├── EVALUATION.md             How good the model actually is, measured and unpacked
│   ├── DATA.md                   Dataset, labels and how to obtain them
│   ├── IMPROVEMENTS.md           What would improve it next, ordered by impact
│   ├── EVENT_ANNOTATION.md       Derived submersion events, and what the visual audit found
│   ├── EXPERIMENTS.md            The external-dataset experiments, with counts and caveats
│   ├── TRAINING-HANDOFF.md       How to reproduce the training runs elsewhere
│   ├── PROJECT-REPORT.md         What is measured, what is not, and what to do next
│   ├── RUN-LOCALLY.md            The whole thing on one laptop: Windows first, then macOS/Linux
│   └── internal/                 The reviews kept for the record (audit, alert chain)
├── site/
│   ├── index.html                Project page: results, figures, demo clip
│   └── assets/                   Demo clip, frames and the figures the page shows
├── .env.example                  Variable names for the optional Telegram alerts and n8n webhook
├── requirements.txt
└── CONTRIBUTING.md               Setup, the test commands, and the conventions
```

## Quick start

```bash
git clone https://github.com/MohamedMahmoud1-alt/drowning-detection.git
cd drowning-detection
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

Both test suites need no GPU, no weights and no video. From the repository root:

```bash
python -m pytest tests integrations/n8n/tests
```

On a clean clone that collects **201 tests** (128 in `integrations/n8n/tests`, 73 in
`tests/`) and all of them pass. Three of the modules, 61 tests between them, import OpenCV
and skip without it, so a machine with only numpy and PyYAML collects 12 of the 73. Five
of the 73 are not about the pipeline at all: they check that the repository agrees with
itself (the site's figures match `results/figures/`, no figure is orphaned, every document
is linked, every relative link resolves, every environment variable is documented).
[`CONTRIBUTING.md`](CONTRIBUTING.md) has the per-script commands and the conventions.

Phone alerts are optional and off by default. To have critical events reach a phone through Telegram, set these before running (see [Telegram alerts](#telegram-alerts)):

```bash
export TELEGRAM_BOT_TOKEN=...          # from @BotFather
export TELEGRAM_CHAT_ID=...            # the chat that receives the alerts
export TELEGRAM_ALERT_LEVEL=critical   # or "warning" to also send warnings
export TELEGRAM_ALERT_COOLDOWN_SEC=60  # per swimmer and event type
export TELEGRAM_ALERT_MAX_PER_MIN=10   # global cap on messages
export TELEGRAM_ALERT_TIMEOUT_SEC=10   # HTTP timeout per attempt
export TELEGRAM_ALERT_RETRIES=3        # attempts per message, with backoff
```

The trained checkpoint ships with the repository at `weights/best.pt` (5.4 MB), so a clone can run inference without downloading anything. Put a video somewhere outside the repository (see [Data and weights](#data-and-weights)) and run:

```bash
python src/run_demo.py \
  --weights weights/best.pt \
  --source  /path/to/pool_clip.mp4 \
  --output  outputs/demo.mp4 \
  --report  outputs/demo_report.json
```

Add `--display` to watch the annotated stream in a window, or pass a camera index / RTSP URL as `--source`. Add `--behavior-model /path/to/videomae_dir` to enable Stage 4, or `--no-alerts` to silence Telegram alerts for a run.

New footage that is not already 30 FPS and a sane size goes through the ingest tool first,
which normalises it and records what it changed:

```bash
python scripts/video_ingest.py --source phone.mp4 --size 1280x720 --fps 30 \
    --clip-seconds 20 --overlap-seconds 2 --out outputs/ingest
```

It writes the clips plus `outputs/ingest/ingest_manifest.json`, and it refuses a rotation
flag, a variable frame rate, a codec OpenCV cannot open or a target larger than the source
with a message that says what to do instead. [`docs/INGEST.md`](docs/INGEST.md) explains
what it normalises and, more importantly, what normalising a video cannot fix.

From Python:

```python
from realtime_pipeline import RealtimeDrowningPipeline

pipe = RealtimeDrowningPipeline(weights_path="weights/best.pt", tracker_cfg="configs/pool_bytetrack.yaml")
for packet in pipe.stream(source="pool_clip.mp4", on_alert=lambda ev: print(ev["event_type"], ev["details"])):
    frame = packet["annotated_frame"]     # BGR frame with the HUD drawn
    states = packet["states"]             # per-swimmer status, timers, risk score
```

## Telegram alerts

`src/alerts.py` turns the event stream from Stage 3 into messages on a phone. It is wired into the pipeline's event path, so every event the pipeline emits is offered to it, and only the ones that matter are sent:

| Event | Level | Sent when `TELEGRAM_ALERT_LEVEL` is |
| --- | --- | --- |
| `CRITICAL_DROWNING_ALARM`, `SURFACE_DROWNING_CRITICAL`, `BEHAVIOR_THREAT_CRITICAL` | critical | `critical` or `warning` |
| `SUBMERSION_WARNING`, `SURFACE_DROWNING_WARNING`, `BEHAVIOR_THREAT_WARNING` | warning | `warning` only |
| `SUBMERSION_START`, `SURFACED_RECOVERY`, `BOUNDARY_EXIT` | info | never |

Each message carries the swimmer ID, the risk level, the event type, a wall-clock timestamp with the stream time and frame index, the submerged duration and the pipeline's own `details` line.

**Setup.**

1. In Telegram, message [@BotFather](https://t.me/BotFather), send `/newbot`, and keep the token it returns.
2. Send your new bot any message (a bot cannot open a chat first), then read the chat id:

   ```bash
   curl -s "https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/getUpdates" \
     | python -c "import json,sys; print(json.load(sys.stdin)['result'][-1]['message']['chat']['id'])"
   ```

3. Export `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`, then check delivery:

   ```bash
   python src/alerts.py --show-config   # resolved settings, token redacted
   python src/alerts.py --test          # sends one real test alert, prints the API reply
   ```

**Behaviour.**

- **No-op without configuration.** If `TELEGRAM_BOT_TOKEN` or `TELEGRAM_CHAT_ID` is missing the alerter does nothing and the pipeline runs exactly as before. `--no-alerts` disables it even when the variables are set.
- **Never blocks the video loop.** Messages go through a bounded queue drained by a background thread, so a slow network costs no frame latency. A full queue drops its oldest message.
- **Retries with backoff.** Network errors, HTTP 429 and 5xx are retried with exponential backoff and jitter, honouring Telegram's `retry_after`. A wrong token or chat id (4xx other than 429) is reported once and not retried.
- **No spam.** A repeating event is sent at most once per swimmer and event type per `TELEGRAM_ALERT_COOLDOWN_SEC`, and at most `TELEGRAM_ALERT_MAX_PER_MIN` messages leave per minute overall. A warning does not suppress the critical alarm that follows it.

**Never commit the token.** Configuration comes from the environment only; the repository contains no credentials. `.env` is git-ignored and `.env.example` lists the variable names.

This is a notification path, not a safety system: it is only as good as the detector and the thresholds behind it, and it says nothing about whether anyone is actually drowning.

## Data and weights

The dataset, the source videos and the raw training runs are **not** in this repository — together they are about 900 MB. The trained checkpoint is, so a fresh clone can run the pipeline immediately. `docs/DATA.md` describes the dataset, the label format and where each artifact lives. The short version:

- **Weights** — `weights/best.pt` (5,407,685 bytes, YOLO26n, classes `{0: swim, 1: drown}`), committed to the repository and what the quick start above loads. It is the 10-epoch baseline described under Results, not a finished detector. Any YOLO checkpoint with the same two-class head also works; pass it with `--weights`.
- **Dataset** — 91 clips, 48,070 labelled frames, 99,602 boxes (`swim` 75,096 · `drown` 24,506), in YOLO detection format with a `data.yaml`.
- **Test clip** — a 524-frame pool sequence used for the benchmark numbers above.

## Evaluation and limitations

`docs/IMPROVEMENTS.md` orders the work that would change these numbers, biggest lever first.

`docs/EVALUATION.md` contains the full measurement: per-class behaviour from the validation confusion matrix, where the detector breaks, what that does to the temporal layer, and which claims in this repository are verified and which are not.

**Scope and limits.** What the numbers above do and do not cover:

- Detector trained for 10 epochs at 320 px: it is underfit, and it confuses `drown` with background clutter.
- Every threshold in Stage 3 is set by hand from a small number of clips, not fitted on a labelled event set.
- There is no labelled ground truth for *events*, so alarm precision and recall are not measured. Detection quality and runtime are.
- One camera geometry and one pool style. The water polygon is a fixed rectangle by default, or detected by colour segmentation; neither is validated across venues.
- Identity persists through occlusion by other swimmers for 2.5 s, not longer.

## Tech stack

Python · PyTorch (>= 2.1, see `requirements.txt`) · Ultralytics 8.4.213, the version recorded in the checkpoint that produced `weights/best.pt` · OpenCV · ByteTrack · (optional) Hugging Face Transformers / VideoMAE

## Team

Graduation project, New Ismailia National University.

- Mohamed Mahmoud Mohamed Salem ([@MohamedMahmoud1-alt](https://github.com/MohamedMahmoud1-alt))
- Antwan Gamil
- Ali Khaled Raafat
- Abdelrahman Gamal Hussein Ali
- Yousef Samer Hamdy Ali

Per-member roles are not recorded in this repository.

## License

**There is no `LICENSE` file in this repository.** Until the five authors add one, the
default is all rights reserved, which is not what publishing the code as a portfolio piece
wants. Choosing a licence is their decision, and nothing here should be read as granting
one. Three facts the decision has to account for, all documented in the repository:

- **The code depends on Ultralytics YOLO, which is AGPL-3.0**, and `weights/best.pt` is a
  fine-tune of a YOLO26n checkpoint. Redistributing the weights, or serving a modified
  version over a network, carries obligations under that licence.
- **The training footage is third-party material of unknown licence.** The 91 clips and
  their labels are the label set of the public `Z5cc/drowning-detection` repository, which
  ships no licence and rebuilds its clips from 82 YouTube videos
  ([`reports/z5cc-labels.md`](experiments/external-datasets-2026-12/reports/z5cc-labels.md)).
  The dataset itself is not redistributed here.
- **`site/assets/demo_clip.mp4` is a clip cut from that footage and is served publicly**
  by the project page; `frame_01..03.jpg` come from the same source. Whether they may stay
  is part of the same decision.

The external datasets used under `experiments/` carry their own terms, tabulated in
[`experiments/external-datasets-2026-12/README.md`](experiments/external-datasets-2026-12/README.md#license-and-provenance):
`uddd` declares no licence, `deeprescue` is CC0 and `meepsn` is CC BY 4.0.
