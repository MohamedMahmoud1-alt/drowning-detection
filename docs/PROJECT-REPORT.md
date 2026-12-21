# Project report

What this project is, what it has measured, and what its measurements cover.

December 2026, against the repository at the time of writing. Every number below names the file it comes from. Where two documents disagree, both are named and the disagreement is left standing rather than resolved in the project's favour.

Companion documents, each with a narrower job: `docs/EVALUATION.md` and `docs/EXPERIMENTS.md` (the project's own measurements), `experiments/external-datasets-2026-12/` (the external-dataset work), and `docs/internal/` (the reviews kept for the record). This page says which of those numbers can be trusted, and for what.

> **Evaluation update (21 December 2026):** The `drowning` mAP@50 of 0.812 below is a historical result from the original December UDDD split, where the first drowning test frame came one frame after the last training frame. It is not an estimate of generalization. The [time-separated UDDD rebuild](uddd-gap150-2026-12-21.md) measured **0.117 drowning mAP@50** (0.1168 before rounding), with **recall 0.000** at the reported operating point. This is a temporal holdout within the same UDDD recordings, not validation at an independent pool or an event-level alarm test.

## 1. What the project is and what it does today

It is a computer-vision pipeline that watches pool footage and keeps a per-swimmer account of what is happening: who is in the water, whether one of them has gone under, for how long, and whether the detector's opinion of them is getting worse. It is a graduation project, and a research prototype. It is not a safety product and nothing in it has been validated as one.

What actually runs, from `src/`:

- **Detection.** A YOLO26n checkpoint with two classes, `swim` and `drown`, at confidence 0.18, IoU 0.50, image size 640, frames resized to at most 1280 px wide. The low confidence is deliberate: the design assumes a missed swimmer is worse than a false box (`docs/ARCHITECTURE.md`, Stage 1).
- **Tracking.** ByteTrack with a pool-tuned config: a 120-frame buffer so a submerged swimmer keeps an ID, relaxed association thresholds, and a 0.42 new-track threshold. On top of it, a canonical-ID layer merges fragmented raw tracks (re-identification within a size-and-speed derived radius, 6 s maximum gap, scale ratio 0.28 so a head-only detection after submersion still matches), rejects tracks shorter than 0.5 s as noise, and marks tracks that leave through the frame edge as exits rather than drownings (`src/submersion_detector.py`, `configs/pool_bytetrack.yaml`).
- **A temporal state machine per swimmer.** An exponential moving average of the `drown` probability (alpha 0.30), a sink cue built from box shrinkage and downward velocity, and a confidence-drop cue. A swimmer who disappears inside the water polygon goes `SUBMERGED_NORMAL`, then `SUBMERGED_WARNING` at 5 s and `SUBMERGED_CRITICAL` at 10 s, with shorter clocks (2 s / 4.5 s) for swimmers already flagged high-risk. A swimmer who stays visible while the model keeps saying `drown` gets a separate surface-distress timer at 2.5 s and 5 s. Every transition emits a timestamped event with the swimmer ID and the evidence behind it.
- **Outputs.** An annotated video and a JSON run report with per-frame telemetry, every event and a per-swimmer summary (`src/run_demo.py`), plus an event stream that can be handed to callbacks.
- **Optional alerting.** `src/alerts.py` turns warning and critical events into Telegram messages through a bounded queue and a background thread, so the video loop never waits on the network. `src/incident_emitter.py` posts incidents to an n8n workflow with a signed ACK token, and `integrations/n8n/` holds the workflow JSON, an ACK service, a deploy kit and a simulation harness.
- **Optional Stage 4.** `src/drowning_analysis.py` implements a VideoMAE clip classifier per swimmer, fused into the risk score by noisy-OR. The code exists and the pipeline runs without it; **no trained behaviour checkpoint exists in the repository or anywhere else**, so this layer has never produced a real score.

What it does not do today: it does not make a validated judgement about drowning. On the project's own benchmark clip no alarm of any severity fired (`results/realtime_report_test_pool.json`). It has no appearance-based re-identification, no multi-camera calibration, and no measurement of what it costs to run on anything but one GPU.

## 2. What is measured

Everything in this section comes from a file in the repository. The "read against" column says what a number should be compared with; a number without a baseline is not a result.

### 2.1 The project's own pipeline

Source: `results/training_results.csv`, `results/model_summary.json`, `results/realtime_report_test_pool.json`, `docs/EVALUATION.md`.

| Measurement | Value | Split / what it was measured on | Confidence basis | Read against |
| --- | --- | --- | --- | --- |
| Detector, best epoch (5 of 10) | P 0.400 · R 0.477 · mAP@50 0.349 · mAP@50-95 0.160 | The project's own validation split; Ultralytics validation after each epoch | One training run, one seed, no repeat | The final-epoch row (0.408 / 0.501 / 0.348), which is not better in any way that matters |
| Detector, final epoch (10) | P 0.408 · R 0.501 · mAP@50 0.348 · mAP@50-95 0.156 | Same | Same | Epoch 5; the curve is flat, so 10 epochs is a schedule that ran out, not a model that converged |
| `drown` class, per class | Precision 12.9 % · recall 43.9 % | Validation pass at 640 px, conf 0.25, from the confusion matrix in `docs/EVALUATION.md` | One validation pass; the arithmetic was re-derived from the published cell counts | A classifier that called every box `drown` would score 24.3 % precision and 100 % recall on this pass (3,399 true drown boxes out of 14,007); 12.9 % precision is worse than that |
| `swim` class, per class | Precision 39.7 % · recall 24.0 % | Same pass | Same | The same matrix: the largest single error is true `swim` called `drown`, 5,398 boxes |
| Speed | 19.69 ms mean · 20.94 ms p95 · 53.2 FPS | 524-frame 1280×720 clip, end to end, single Tesla T4, model input 640 px | One clip, one GPU; 2 of 524 frames over the 33.3 ms budget | The 30 FPS budget. It excludes video decode, and says nothing about a busy pool |
| Tracking stability | 76 raw ByteTrack IDs → 37 canonical swimmers, 8 noise tracks rejected | The same 524-frame clip | One clip | A 1:1 ratio; the 2:1 gap is the whole justification for the canonical-ID layer |
| Events on the benchmark clip | 54 events: 11 `SUBMERSION_START`, 29 `BOUNDARY_EXIT`, 14 `SURFACED_RECOVERY`, **0 warnings, 0 critical alarms** | The same clip | One clip, the only one reported | The alarm path. It was never exercised |
| Closest approach to an alarm | Longest submersion 4.2 s against a 5.0 s threshold; highest `drown_ema` 0.314 against 0.35; 89 of 6,563 swimmer-frames said `drown` (1.4 %); 9 of 37 swimmers ever got a `drown` detection | The same clip | One clip | The margin. The system ran roughly 0.8 s and 0.04 of probability away from its first warning |
| Alarm-level precision and recall | **Not measured** | No independently labelled test footage for scoring alarms | Not applicable | Anything. This is the largest hole in the project |

### 2.2 The experiment arms, on the project's own data

Source: `docs/EXPERIMENTS.md`. All of these are clip-level classifications, not decisions the deployed pipeline would make.

| Arm | Best result | Split | Confidence basis | Read against |
| --- | --- | --- | --- | --- |
| Appearance model (VideoMAE, RGB clips) | Accuracy 0.765, `drown` recall 0.939, precision 0.568, F2 0.830 | 320 drown / 414 swim clips, split by source video | One run, best epoch 5 of 10 | The 0.704 majority baseline, which it barely beats. Shuffling frames made it *better* (0.815), so it reads appearance, not motion |
| Motion model (frame differences, 3 lags) | Accuracy 0.7333, recall 0.8679, precision 0.6133 on the video-disjoint split; 29 of 82 non-drowning clips labelled drowning (35.4 %) | 53 drown / 82 swim val clips, video-disjoint | Three runs (two seeds on one split, one on a second); McNemar 16 / 3, p 0.0044 for the frame-order effect | The 0.6074 majority baseline on that split. The order effect is real and replicated; the model is still unusable. The 35.4 % is a **clip-level false-positive rate on that validation split**, not an alarm metric: no alarm has ever been scored, and alarm precision and recall remain unmeasured (section 2.1) |
| MIL with attention pooling (frozen `r3d_18`) | Accuracy 0.7037, precision 0.5057, recall 0.898, F2 0.7774 | 162 val clips (49 drown / 113 swim), video-grouped | One run; McNemar 29 / 11, p 0.0064 for frame order | The 0.6975 majority baseline: 0.006 above it, with 43 of 113 swim clips called drowning. Attention entropy 0.999 against 1.099 for uniform, so the model spreads weight instead of localising the event, which is the question the arm existed to answer |
| Pose (YOLO26n-pose + GRU) | Accuracy 0.463 | 732 clips, same split | One run; McNemar p 0.743 for frame order | The 0.704 majority baseline. Far below a constant predictor; mean keypoint confidence 0.1755 on 224 px turbid crops explains it |
| Tracker features + logistic regression / random forest | Accuracy 0.650 / 0.687, precision 0.457 / 0.488, recall 0.878 / 0.837 | 163 val windows (49 drown / 114 swim) | One run each | The 0.704 majority baseline: both are below it and drown-biased |
| Box dynamics and change points (self-supervised) | Multivariate AUC 0.735 with simple aggregates, 0.629 change-point only, 5-fold CV grouped by video | 734 clips, 60 label permutations | Permutation p 0.016; per-feature 95 % CIs clustered by source video reach down to 0.53 | Chance (0.5). Change-point *position* does not separate the classes at all (means 0.480 against 0.479); what separates is dispersion, not timing |

### 2.3 Derived-event work

Source: `docs/EVENT_ANNOTATION.md`, `results/derived_event_summary.json`, `results/derived_event_visual_audit.json`.

| Measurement | Value | Split / basis | Read against |
| --- | --- | --- | --- |
| Cue-derived intervals | 320, of which 82 fired the `disappearance` cue ("strong"); 48 of 62 videos have at least one | Whole corpus, video-grouped (41 train / 8 val / 10 test videos) | A human. The visual audit is the verdict |
| Would reach the 5 s / 10 s timers | 68 (21.2 %) and 41 (12.8 %) of 320; restricted to intervals that end inside their clip, 29 of 266 (10.9 %) and 9 of 266 (3.4 %) | Same | The timers, which only fire on long intervals. Four in five derived intervals are too short for the pipeline to say anything about them |
| Visual audit | 32 events sampled across 8 strata: **1 yes, 24 no, 7 unclear** | One reader, no second annotator; 224 px crops | "Does this interval correspond to a swimmer actually going under?" The answer was no in three quarters of the cases, and 9 of the 15 strong events were detector dropout on a swimmer still at the surface |
| `drown`-class intervals (a different artifact) | 70 intervals, median 10.15 s, 56 (80 %) at least 5 s, 43 (61.4 %) at least 10 s | Whole corpus | This is the class labels with a time axis. It inherits the labels wholesale and is not independent evidence of anything |

### 2.4 External datasets, in-domain

Source: `experiments/external-datasets-2026-12/results-gpu.md`. Each set trained and evaluated on its own audited split, at conf 0.25, one Kaggle Tesla T4, 40 epochs, imgsz 512, seed 0.

| Set | Test images | Overall mAP@50 | mAP@50-95 | `drowning` mAP@50 | Read against |
| --- | --- | --- | --- | --- | --- |
| deeprescue | 1,676 | 0.357 | 0.168 | 0.519 | The other sets below, and nothing else. Not comparable to the project's own detector: different footage, different label semantics |
| meepsn | 428 | 0.534 | 0.248 | 0.532 | Same |
| merged | 2,104 | 0.360 | 0.168 | 0.524 | Same; this is the ablation that shows mixing above-water and underwater footage does not help |
| uddd (primary) | 673 | 0.766 | 0.562 | 0.535 | The published split of this set scores higher (about 97 % mAP@50) because it cuts inside three contiguous takes; this split is contiguous temporal blocks with a 60-frame buffer |

Confidence basis for all four: one seed, one GPU, one session; small test sets where the class is small (16 `out_of_water` boxes in deeprescue and merged, 221 `struggling`, 428 meepsn images). `out_of_water` is 0.000 everywhere and is not a result.

The `struggling` class reaches mAP@50 1.000 on UDDD. That is an artefact of the data, not a capability: the balanced subset is three contiguous recordings, struggling is one continuous 1,871-frame take with a distinctive posture, and the test blocks are the same take, the same swimmer and the same camera as the training blocks. It means "these frames are separable from swimming frames of the same recordings". It does not mean struggling is detected in a new pool.

### 2.5 The capacity-matched control, and the transfer test

Source: `experiments/external-datasets-2026-12/results-gpu.md`, sections 3 and 4.

| Measurement | Value | Basis | Read against |
| --- | --- | --- | --- |
| Fine-tune from COCO, `yolo26n` (the control) | overall mAP@50 0.766, `drowning` 0.535 | UDDD test split, one seed | The rows below |
| Fine-tune from COCO, `yolov8s` (capacity control) | overall 0.757, `drowning` 0.545 | Same split, same config, one seed | The row above: +0.010 on `drowning` for twice the parameters, which is noise-sized |
| Fine-tune from the `yolo8s` drowning checkpoint | `drowning` mAP@50 **0.7326** on the protocol-corrected run (`long640_120`, 640 px, 120 epochs, declared `best.pt`, recall 0.544, precision 1.000). The published overall 0.928, `drowning` 0.812, recall 0.815 and precision 1.000 belong to the run whose `drowning` figure did not reproduce | **One UDDD test split only** (673 images of three contiguous takes), head reinitialised to UDDD's three classes, one seed; the test boundary sits one frame from training, so this is a ceiling | The capacity control: **+0.188 `drowning` mAP@50** against the 0.545 control. Approximate, not exact: the control was not re-run under the corrected protocol, so the size is indicative while the direction holds. The published +0.237 `swimming` and +0.171 overall came from the same run as the 0.812 and cannot be recomputed, because the corrected run reports `drowning` only, so they are not stated. `struggling` stays flat because no foreign checkpoint carries that class. Not a pool result: the same weights score **0.006** on the project's own validation frames and **0.000** on matched crops (the two rows below) |
| Transfer, full frames | Overall mAP@50 **0.006** on the project's own 6,699-image validation split; 10,457 of 10,608 `swim` boxes and 3,323 of 3,399 `drown` boxes predicted as background; 4 `drown` boxes predicted in the whole split | UDDD model, zero-shot, classes mapped by name | Chance-ish. This is the number that matters for deployment |
| Transfer, crop to crop | UDDD rebuilt as 224 px per-swimmer crops with 30 % padding, trained on those crops: **0.990** `swimming` and **0.663** `drowning` on its own crop test set, **0.000** overall on the project's 6,699 validation crops; 10,608 of 10,608 `swim` boxes and 3,394 of 3,399 `drown` boxes predicted as background | Same, matching the project's input shape, crop size and resolution | The row above. Matching the framing did not help, so the collapse is not a framing mismatch |

**The 0.812 in that table did not reproduce, and the delta above it inherits that.**
`results-gpu.md` section 6 re-ran the same configuration on the same committed split twice and
measured `drowning` mAP@50 **0.545** and **0.535** from the checkpoint ultralytics keeps as
`best.pt`, which is what makes 0.812 "a number without a checkpoint": the gap between the epoch
ultralytics keeps and the epoch it stops at is 0.42 mAP@50 inside one run. Section 7 gives the
protocol-corrected run, fixed in advance, at **0.7326**. Against the capacity control's 0.545 that
is **+0.188, not +0.267**, and even that compares a protocol-corrected run against a control that
was never re-run under the same protocol. The direction of the finding survives: drowning
pretraining is worth far more than capacity here. Its size does not, and **0.812 should not be
quoted as a result**.

## 3. What the work added beyond the pipeline

Beyond the four stages themselves, this project contributed the external-dataset work, two
findings about the data that change what the detector's numbers mean, and the engineering
work that came out of the final review. Each is stated with the file that carries it.

**Four external datasets, cleaned and split so nothing leaks.** `deeprescue` (9,990 images, CC0), `meepsn` (2,000 images, MIT repo, CC BY 4.0 dataset) and `uddd` (5,613 images, no licence declared, cited to a peer-reviewed paper), plus a `merged` ablation. The cleaning is documented and reproducible: `meepsn` shipped a random Roboflow split with 2,906 near-duplicate pairs straddling its own train/valid/test, and was re-split from scratch; `deeprescue` shipped no split at all, 168 annotations with string box coordinates, and a class inventory that had to be reduced to three; the residual cross-split near-duplicate count is reported rather than hidden: 0 at hamming ≤ 2 and 452 at ≤ 4 for deeprescue, 0 and 20 for UDDD (`reports/integrity.md`, `reports/uddd.md`). Images are not committed; the manifests and a materializer that reproduces the audited split byte for byte are (`experiments/external-datasets-2026-12/README.md`).

**What that proved: the drowning pretraining is worth more than capacity, on one UDDD test split.** On UDDD — 673 test images cut from three contiguous takes of one pool — changing only the starting weights on a fixed architecture moved `drowning` mAP@50 by **+0.188** on the protocol-corrected run (0.7326 against the capacity control's 0.545), while a four-times-larger model (`yolo26n` 2.6 M parameters to `yolov8s` 11.1 M) from the same COCO start moved it by 0.010. The published 0.812 for this comparison did not reproduce (section 2.5); 0.7326 is the number that stands, and it is a number about this split, not about pools in general: the next paragraph is the same checkpoint scoring 0.006 on the project's own footage. Drowning recall went from 0.543 to 0.815 and precision from 0.866 to 1.000 at conf 0.25. Nearly all of the gain is the pretraining, not the model size. `struggling` stays flat in both comparisons, which is what should be expected when the class's output is randomly initialised in every fine-tune.

**What that proved: transfer to the project's own footage collapses.** The UDDD model scores 0.006 overall mAP@50 on the project's own validation split, and 0.000 when both sides are rebuilt as per-swimmer crops at the same size and resolution. That second row is the important one: it rules out framing, crop shape and resolution as the explanation. Something in the footage itself, water colour or turbidity, camera height or angle, sharpness, or the pose inside the crop, does the damage, and these two runs cannot separate which. The practical consequence is that a public drowning dataset, however well audited, is not a substitute for labelled data from the deployment pool.

**A finding that changes what the dataset is worth: the labels are clip-level.** The `drown` label is not a per-frame annotation of drowning. It is a clip-level attribute stamped onto nearly every frame of a clip that contains a drowning event: 29 of 62 source videos carry a `drown` box in 95 % or more of their frames, and 22 carry exactly one `drown` box in every frame (`docs/EXPERIMENTS.md`, section 1). Per-frame `drown` detection is therefore not a learnable task on this data, and the per-class numbers measure the detector's ability to reproduce a stamp, not to find the moment. It also explains why 100 epochs did not beat 30 class-weighted ones: the ceiling is the label, not the schedule.

**A finding about the evidence base: the video data is not independent.** The project's 91 clips, 48,070 frames, 99,602 boxes and 24,506 `drown` boxes are byte-for-byte the label set of the public `Z5cc/drowning-detection` repository, which ships no licence and rebuilds its clips from 82 YouTube videos (`reports/z5cc-labels.md`). So there is no independent video source in this project at all: no second pool, no second camera. Every video number is an in-domain number, and for clips in the training split a memorisation number. The one held-out measurement, the time-separated UDDD rebuild, is a holdout inside those same recordings (`docs/uddd-gap150-2026-12-21.md`). The genuine cross-dataset evidence has to come from the image sets, and it did.

**Six defects were found and fixed in the pipeline, each with a test.** `point_in_polygon()` divided by `abs(yj - yi)`, so its ray-crossing test was wrong for any edge that runs upward; axis-aligned rectangles hid it, which is why the benchmark numbers stand, but `--auto-roi` was testing against a different region than it computed. Alerts queued at the end of a stream were silently dropped, because `close()` set the stop flag before queueing the sentinel, so the last seconds of a session, the ones most likely to matter, lost their alerts. A dropped alert still started its per-swimmer cooldown. `--roi` rejected the comma form its own help documented. `python src/run_demo.py --help` died on a machine without torch. `peak_drown_ema` published the final EMA rather than the peak, so a swimmer whose score spiked and decayed was reported as never having risen above background. Plus two missing requirements, a README layout that described a repository that no longer existed, a framework version nothing records, and three claims in `docs/ARCHITECTURE.md` the code does not support (`docs/internal/PROJECT-REVIEW.md`, H1, H4, M1 to M8).

**Three defects were fixed in the alert chain, and three more were found before deployment.** `encode_frame_jpeg` raised instead of returning `None`, so the suite was red on any machine that had installed `requirements.txt`. `redacted()` printed the full webhook URL, which is a bearer credential. `close()` dropped the backlog and `flush()` could return early, the same shutdown bug as above. Separately, checking every node's parameters against the compiled `n8n-nodes-base` 3.6.6 descriptions found that the ACK inline keyboard was nested where n8n ignores it (the button would have vanished with no error), that `showAlert` is not a parameter name (`show_alert` is), and that the duplicate-repair Sheets node used `defineBelow` with an empty schema, which throws at run time, exactly when the repair path was needed (`docs/internal/n8n-review.md`).

**The test suites now cover `src/` and the alert chain.** 22 unit tests cover `src/`, including the polygon cases, the alert drain, the cooldown ordering, the `--roi` parser and `run_demo --help`, plus 5 that check the repository's own consistency. The n8n suite gained the emitter and workflow-shape tests, and collects **128** (measured here; `docs/internal/n8n-review.md` recorded 121 when it was written), with a test that runs the Python and JavaScript HMAC implementations against each other so the two sides of the ACK contract cannot drift.

**The notebook now imports the pipeline instead of carrying a copy of it.** `notebooks/computer-vision.ipynb` had written the modules into `/kaggle/working/` from string literals and imported those, and that copy had drifted: all three Stage-4 behaviour functions were missing from it, so anyone re-running the Colab got a pipeline without the behaviour layer. It now locates the repository, imports `src/` and asserts that the modules it loaded are the repository's, and it shrank from 89 KB to 30 KB in the process. It has not been re-executed end to end, which needs a GPU and the dataset (`docs/internal/PROJECT-REVIEW.md`, H2).

## 4. Strengths

1. **Every headline number traces to an artifact that contains it.** The audit re-derived the whole results table: 2,561,683 parameters in `results/model_summary.json`, epoch-5 metrics in row 5 of `results/training_results.csv`, 19.69 ms and 53.2 FPS in `results/realtime_report_test_pool.json`, 320 events and 82 strong in `results/derived_event_summary.json`. All of them check out (`docs/internal/PROJECT-REVIEW.md`, strength 1).
2. **The documentation says what it did not measure.** `docs/EVALUATION.md` carries an explicit "Not measured" list, notes that the confusion matrix was taken at conf 0.25 while the pipeline runs at 0.18, and states that the temporal layer's false-positive filtering is design intent rather than a measurement. The README opens with a "not a safety product" banner. This is the hardest thing to get right and it is right.
3. **The splits are leak-free and the check is automated.** The event corpus's split is video-grouped and `split_check.ok` is true in `results/derived_event_summary.json`; the external datasets were re-split by source group after the audit found 2,906 leaking pairs in the shipped `meepsn` split; the residual cross-split near-duplicate count is reported rather than hidden (`reports/integrity.md`).
4. **The alerting path cannot slow the video loop, and now it cannot lose the end of a stream either.** Bounded queue, daemon worker, drop-oldest, retries that honour Telegram's `retry_after`, non-429 4xx treated as final, and after this work an in-flight counter and a sentinel queued behind the backlog (`src/alerts.py`, `tests/test_alerts.py`).
5. **The n8n chain's guarantees are tested as behaviour, not asserted.** 128 tests on the merged tree, with a manual clock and stubbed services: escalation at the 8.000 s boundary and not at 7.999, one page between the Wait node and the watchdog, a second tap cannot overwrite the first response time, forged and replayed and expired links refused, an ACK from the wrong chat refused, a Gemini outage still closing the incident, a full queue paging instead of dropping (`integrations/n8n/tests/`, `sim/out/test-run.txt`).
6. **The external-dataset work is reproducible without the data.** Manifests, builders and a materializer that was verified byte-identical on all three sets, so the audited split can be rebuilt from a public download (`experiments/external-datasets-2026-12/`).
7. **The capacity-matched control was done properly.** The obvious way to claim "drowning pretraining helps" is to compare a big pretrained model to a small COCO one. This work held the architecture fixed and moved only the weights, and reports the delta against the matched control rather than against the convenient one (`results-gpu.md`, section 4).
8. **Event derivation is config-driven.** Every threshold lives in `configs/submersion_events.yaml` with a comment, and each derived interval records the cue list and the parameters that produced it, so a re-run is a config edit (`docs/EVENT_ANNOTATION.md`).

## 5. Scope and limits

What this work establishes, and the boundaries on those claims. The order is by how far a
boundary constrains the headline claims, not by how easy it would be to move. Each item
states the boundary, the evidence for it, and what would move it.

### Boundaries on the main claims

**H1. Alarm precision and recall: not measured.** Nothing in this project establishes event-level performance. There is no independently labelled test footage for scoring alarms; the UDDD temporal holdout scores boxes, not alarms. Every number in section 2 is either a detection metric, a clip classification or a runtime measurement. *Status:* nothing yet; the work is specified in `docs/IMPROVEMENTS.md` item 2. *What would move it:* the annotation itself, because it needs a person and the source clips.

**H2. Notebook and pipeline: one implementation.** 271 of the 349 substantial lines of `src/submersion_detector.py` and 130 of 248 in `src/realtime_pipeline.py` had appeared verbatim inside string literals in `notebooks/computer-vision.ipynb`, and all three Stage-4 behaviour functions were missing from that copy. *Status:* closed. The literals are gone. The notebook locates the repository, imports `src/` and asserts that the modules it loaded are the repository's, so there is one implementation again; it has not been re-executed end to end, which still needs a GPU and the dataset.

**H3. Licensing and provenance: open, and the team's decision.** The training data is the label set of a third-party repository that ships no licence and rebuilds its clips from 82 YouTube videos; `site/assets/demo_clip.mp4` is a clip cut from that footage and is deployed publicly. The README's licence section mentioned only Ultralytics and AGPL-3.0. UDDD, the primary external set, also declares no licence, though it is publicly downloadable and citable. *Status:* the README licence section now states all three facts - the AGPL weights, the third-party provenance of the labels, and the publicly served clip cut from that footage - while explicitly leaving the choice to the authors. *What would move it:* choosing a licence and deciding what footage may be redistributed, which is the team's call.

**H4. Detector quality at the operating point.** `drown` precision 12.9 % and recall 43.9 % at conf 0.25; the largest error cells are true `swim` called `drown` (5,398 boxes) and background called `drown` (4,703). The model was trained for 10 epochs at 320 px and served at 640 px. `docs/EVALUATION.md` states plainly that the detector alone is not usable. *Status:* the external-dataset work established what a better starting point is worth. *What would move it:* retraining on the project's own data with a corrected label formulation and a real schedule.

**H5. The label formulation bounds every per-frame claim.** `drown` is a clip-level stamp, not an event label. That is why the derived-event audit found only 1 of 32 sampled intervals corresponded to a swimmer going under, and why the 5 s and 10 s timers end up filtering persistence of a class label rather than filtering submersions. *Status:* the finding is documented, and the 70 `drown`-class intervals in `labels/derived/drown_class_intervals.json` are a starting point. *What would move it:* relabelling.

### Boundaries on the supporting evidence

**M1. The n8n chain has never run.** No live n8n instance, no real Telegram tap, no Google sheet, no mailbox, no Gemini call, no WAHA session, and Postgres is a Python object in the tests. Every guarantee that matters lives in SQL that has never executed against a server (`docs/internal/n8n-review.md`, "What is still untested"). The deploy kit and `deploy/smoke-test.mjs` exist to close this, and nobody has run them.

**M2. Stage 4 is implemented and untrained.** The fusion, the rolling buffer and the hysteresis are wired in and have never seen a checkpoint. It is the only layer that could catch a swimmer who is visible but behaving wrongly, and today it contributes nothing.

**M3. The external-dataset numbers are in-domain and small.** One seed per configuration, no hyperparameter search, one GPU, one session, and validation sets as small as 16 boxes. UDDD results measure unseen moments of three takes with the same swimmer, pool and cameras; they are not transfer to a new pool.

**M4. The transfer collapse is unexplained.** Two runs establish that matching crop shape and resolution does not recover any performance on the project's footage, and cannot say which property of the footage is responsible. That is a question, not an answer, and it is the one that decides whether external data can help at all.

**M5. Dependencies are lower bounds, not pins.** Every requirement is a lower bound, so two installs a month apart resolve differently; the only version recorded anywhere is Ultralytics 8.4.213 in the checkpoint, and the external-dataset runs used 8.4.250 (`requirements.txt`, `results-gpu.md`). There is no CI workflow in the repository and no lint configuration, so both suites and the figure check run only when someone runs them.

**M6. `results/*.json` predate the `peak_drown_ema` fix.** They carry the old meaning of the field and a summary without `final_drown_ema`. Regenerating them needs the 197 MB source clip, which is not in the repository.

### Housekeeping and known inconsistencies

**L1. Three places where sources disagree, left standing.** (a) Test counts: `docs/internal/PROJECT-REVIEW.md` reports 102 n8n tests and a combined 124 after its fix, and `docs/internal/n8n-review.md` reports 121. The tree collects **201** (128 in `integrations/n8n/tests`, 73 in `tests/`). Neither review's total matches it, because neither was re-taken after the merge; **201 is the figure to quote**, and `README.md` says so. 61 of the 73 import OpenCV and skip without it, reported by pytest as 3 module-level skips. (b) Dataset size: `docs/EXPERIMENTS.md` describes "the same 31,843-image dataset described in `DATA.md`", but `DATA.md` and every other document say 91 clips and 48,070 labelled frames, and 31,843 appears nowhere else in the repository. (c) Test split: the README says "there is no held-out test split in the artifacts", while `labels/derived/video_split.json` records a 41 / 8 / 10 video train / val / test assignment and the event summary reports 43 test events. The split exists; what does not exist is any detector evaluation on it.

**L2. Duplicated resolution arithmetic and a hard-coded velocity threshold.** `stream()` and `_normalize_frame_resolution()` computed the processed frame size twice, and `frame_area`, which drives `min_box_area_ratio`, came from the first computation. `_check_boundary_exit()` used a literal 15.0 px/s in four comparisons while every other threshold is a named config field. *Status:* closed. One `_processed_size()` feeds both callers, with the arithmetic unchanged, and the threshold is `SubmersionConfig.border_exit_speed_px_s`.

**L3. Orphan and duplicated artifacts.** `results/figures/BoxF1_curve.png` was referenced by nothing; it is now cited in `docs/EVALUATION.md` with the operating point its legend records. Three PNGs are byte-identical between `results/figures/` and `site/assets/`; the duplication is justified because `site/` deploys standalone, and it is now made by `scripts/sync_site_assets.py` rather than by hand, with a test that fails when the two drift.

**L4. Licensing: no `LICENSE` file.** Without one the default is all-rights-reserved, which contradicts publishing the repository as a portfolio piece, and the AGPL-3.0 obligations that come with Ultralytics weights are not addressed.

## 6. What to do next

Ranked by value per effort. The order departs from `docs/IMPROVEMENTS.md` in one place and the reason is given.

| # | Action | Why it is here | Cost | How you would know it worked |
| --- | --- | --- | --- | --- |
| 1 | **Label the events, then measure alarms.** Take 20 to 30 of the project's own clips, mark the true start and end of each distress or submersion episode, run the pipeline over them, and report per clip whether it alarmed, how many seconds after the true onset, and how many spurious alarms per hour. | It is the only thing that turns every other number in this repository from "plausible" into "measured", and it is the first question anyone will ask. Everything below depends on it, including the timer tuning and the decision about whether the current formulation can work at all. | About a day of annotation plus a small scoring script. | A table of alarm precision, alarm recall, median time to alarm and false alarms per hour on clips that were not used to design the thresholds. Expect the first result to be uncomfortable. |
| 2 | **Fix the label formulation before training anything again.** Replace the clip-level `drown` stamp with event intervals, starting from the 70 `drown`-class intervals already in `labels/derived/drown_class_intervals.json` and the 73 drown intervals in the Z5cc labels. | This is the ceiling, not the schedule. 100 epochs did not beat 30 class-weighted ones because the target is a stamp. Training a better model against a clip-level label buys reproduction of the stamp. | A few days of relabelling, and it can start with the clips from item 1. | Per-frame `drown` precision above the 24 % class-prior baseline, and a validation curve that stops improving for a reason other than the epoch budget. |
| 3 | **Train the detector properly on the corrected labels:** 60 to 100 epochs at 640 px, cosine schedule, patience 20 so early stopping can fire, `imgsz=640` at inference to remove the 320/640 mismatch, and copy-paste or class weighting for the 3.1 : 1 imbalance. | `docs/IMPROVEMENTS.md` item 1, still correct as an engineering step, demoted below items 1 and 2 because with a clip-level label it improves the wrong target. | 6 to 10 GPU-hours on a free T4. No code changes. | mAP@50 above 0.6 and `drown` recall above 0.7 on the same validation split, with the alarm numbers from item 1 also improving. |
| 4 | **Try the drowning-pretrained start on the project's own data.** Fine-tune from the `yolo8s` drowning checkpoint rather than from COCO. | It is the single largest measured effect in the whole body of work: +0.188 `drowning` mAP@50 at matched capacity on the protocol-corrected run, measured on one UDDD test split (the published +0.267 came from a 0.812 that did not reproduce). The same checkpoint transfers to the project's footage at 0.006, so whether the delta survives the move is exactly what this item would establish. | GPU hours, plus a licence decision: that checkpoint is AGPL-3.0 and would relicense the repository. | The same delta, measured on the project's own split. If it does not appear there, the transfer collapse explains why and that becomes the finding. |
| 5 | **Tune the timers against the labelled events** instead of by hand: grid-search the 5 s / 10 s and 2.5 s / 5 s timers and the EMA alpha, optimising time to alarm at a fixed false-alarm budget. | Every threshold in Stage 3 was reasoned out, not fitted, and the benchmark clip missed its first warning by 0.8 s. | Hours of CPU once item 1 exists. | Lower median time to alarm at equal false alarms, on held-out clips. |
| 6 | **Kill background false positives with the water mask.** Mask the water polygon before detection so deck, lane ropes and reflections never reach the model. | 4,703 background boxes called `drown` is the dominant error, and the ROI is already computed. This is the cheapest of the three options in `docs/IMPROVEMENTS.md` item 4. | Half a day. | The background column of the confusion matrix drops sharply with no loss of `drown` recall. |
| 7 | **Run the n8n chain end to end once**, against a real Postgres and a real n8n, using the deploy kit and `deploy/smoke-test.mjs`. | Every guarantee that matters is in SQL that has never executed against a server, and the first import is the first execution. | A day, plus a tunnel for the Telegram callback. | An incident that opens, alerts, escalates and closes in a real ledger, with the row and the timestamps to show it. |
| 8 | **Resolve the licensing before publishing anything else.** Decide what may be redistributed, and add a `LICENSE`. | Publicly deployed third-party footage with no licence is a problem that grows with the portfolio's reach, and it is the team's decision, not a reviewer's. | An hour of discussion. | A licence file, and a README licence section that says what the footage is. |

Two things not to spend time on, for the reasons in `docs/IMPROVEMENTS.md`: a bigger detector architecture before items 1 to 3, and any live alerting integration before item 1. Wiring alarms to a phone before the false-alarm rate is known is how a project gets uninstalled in a week.

## 7. Summary

The engineering is the strongest part. Detection, tracking, canonical identities and a temporal state machine run end to end at 53 FPS on a single T4, the tracking layer halves the raw ID count, every number in the documentation traces to an artifact, and the final review found and fixed six defects, each with a test.

The measurements are narrower than the engineering. The detector has 12.9 % precision and 43.9 % recall on the `drown` class, which on that validation pass is less precision than calling every box a drowning; the training label is a clip-level stamp rather than an event; and on the only clip the system has been run on, no alarm of any severity fired, missing its first threshold by 0.8 s. The external-dataset work showed that a drowning-pretrained model is worth far more than a bigger one (+0.188 mAP@50 against +0.010 on the protocol-corrected run, one UDDD test split), and that none of it transfers to this footage: 0.006 mAP@50 on full frames and 0.000 when the inputs are matched.

So the project delivers a design, a working pipeline and measurements that state what they cover; whether it would catch a drowning in a real pool is outside what has been measured, labelled or tested. The next step is not a better model. It is labelling 20 to 30 clips and finding out what the alarms actually do.
