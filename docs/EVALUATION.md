# Evaluation

How good is this project, measured rather than asserted. Every number below is traceable to a file in `results/` or to metadata stored inside the checkpoint.

## What was measured, and on what

| Question | Artifact | Protocol |
| --- | --- | --- |
| Detector quality | `results/training_results.csv`, checkpoint `train_metrics` | Ultralytics validation after each training epoch on the project's own validation split |
| Per-class behaviour | `results/figures/confusion_matrix.png`, `confusion_matrix_normalized.png` | Validation pass at 640 px, conf 0.25 |
| F1 against the confidence threshold | `results/figures/BoxF1_curve.png` | Validation pass, F1 swept over conf 0 to 1, per class and for all classes |
| What the errors look like | `results/figures/val_batch0_labels.jpg`, `val_batch0_pred.jpg` | One validation batch, ground truth beside predictions, from the training run |
| Speed | `results/realtime_report_test_pool.json`, `results/realtime_telemetry_test_pool.csv` | 524-frame clip, end-to-end (detection + tracking + temporal engine + HUD), single Tesla T4 |
| Size | checkpoint file and tensor inventory | 5,407,685 bytes on disk; 2,561,683 parameters |
| Tracking stability | `submersion_summary` inside the run report | Raw ByteTrack IDs vs canonical swimmers over the clip |

**Not measured:** alarm-level precision and recall, false-alarm rate per hour, behaviour of the system on a pool it was not tuned on, accuracy under night lighting or occlusion-heavy scenes, and anything at all about Stage 4 (no fine-tuned behaviour checkpoint exists).

**The one held-out measurement in the project, and what it covers.** A rebuilt UDDD split, whose test
frames begin 432 frames (14.4 s) after the last training frame, scores `drowning` mAP@50 **0.1168** with
recall **0.000**, against 0.7326 on the split it was trained beside
([`docs/uddd-gap150-2026-12-21.md`](uddd-gap150-2026-12-21.md)). It is the number to quote when the
question is generalisation. It measures a UDDD-trained detector, not `weights/best.pt`, and it scores
boxes rather than alarms, so it does not fill the gap above; it is a temporal holdout inside the same
UDDD recordings, not a second pool.

## Detector

Trained on the project's labelled pool data (91 clips, 48,070 frames, 99,602 boxes; `swim` 75,096 · `drown` 24,506). Ten epochs, 320 px, batch 16, AdamW at lr 1.667e-3, 3 warmup epochs, AMP, from `yolo26n.pt`. Total training time 54 minutes on a T4.

| Epoch | Precision | Recall | mAP@50 | mAP@50-95 |
| --- | --- | --- | --- | --- |
| 1 | 0.339 | 0.469 | 0.330 | 0.155 |
| 5 (**best**) | 0.400 | 0.477 | 0.349 | 0.160 |
| 10 | 0.408 | 0.501 | 0.348 | 0.156 |

The curve has flattened by epoch 5 and is not still improving at epoch 10 — with 10 epochs there is no evidence the model had converged, only that this schedule ran out. `patience` was left at 100, so early stopping never fired.

### Per class, from the validation confusion matrix

Counts at 640 px, conf 0.25 (rows predicted, columns true):

|  | true swim | true drown | true background |
| --- | --- | --- | --- |
| **pred swim** | 2,549 | 570 | 3,306 |
| **pred drown** | 5,398 | 1,491 | 4,703 |
| **pred background** | 2,661 | 1,338 | — |

Derived:

| Class | Precision | Recall |
| --- | --- | --- |
| `drown` | 1,491 / 11,592 = **12.9 %** | 1,491 / 3,399 = **43.9 %** |
| `swim` | 2,549 / 6,425 = **39.7 %** | 2,549 / 10,608 = **24.0 %** |

These counts belong to the 10-epoch, 320 px baseline described above, validated at 640 px; they are not the result of a longer training schedule.

The F1-versus-confidence curve (`results/figures/BoxF1_curve.png`) puts a number on the
operating point. Its own legend records the best all-class F1 as **0.28, reached at
confidence 0.204**; the curve is flat from 0 to about 0.3 and collapses above 0.8, and
`drown` alone never gets above about 0.22. The pipeline serves at `conf = 0.18`, which is
just below that peak: consistent with the design choice below, but not evidence for it,
because the matrix here was taken at 0.25 and the curve is a different sweep.

Two things follow. First, the detector is weak at this operating point: about seven in eight boxes it calls `drown` are wrong, and it misses more than half of the true drown boxes. Second, the largest error cell is true swim called `drown` (5,398 boxes), with background called `drown` next (4,703 boxes). The operating point matters here: this table comes from a validation pass at `conf = 0.25`, while the pipeline runs the detector at `conf = 0.18`. These counts say nothing about what the 0.18 threshold costs or buys; that would need the same validation pass run at both thresholds, which has not been done.

The batch images show the same thing without arithmetic: in `val_batch0_pred.jpg` the
boxes the model draws are small, low-confidence `drown` boxes (0.3 to 0.5) sitting on lane
fittings, the pool edge and reflections, while most tiles carry no box at all. That is the
background-called-`drown` column of the matrix, and it is the load the temporal layer is
asked to filter. `val_batch0_labels.jpg` is the same batch with the ground truth for
comparison.

The trade itself is deliberate: a missed swimmer is unrecoverable, while a false box can in principle be filtered by the temporal layer, which requires a swimmer to *stay* classified as drowning, or to *stay* submerged, before anything escalates. Whether that filtering actually removes this false-box load is design intent, not a measurement: no alarm of any severity fired on the benchmark clip, so the layer's benefit here has not been shown. What the matrix does establish is that the detector alone is not usable.

## Speed

| Measurement | Value |
| --- | --- |
| Source | 1280×720, 30 FPS, 524 frames |
| Model input | 640 px (frames resized to 1280 wide, then letterboxed by the detector) |
| Frames processed | 524 |
| Mean latency per frame | 19.69 ms |
| p95 latency per frame | 20.94 ms |
| Mean throughput | 53.2 FPS |
| 30 FPS budget met | yes (p95 ≤ 33.3 ms) |

Distribution across the 524 frames: median 18.56 ms, minimum 16.67 ms, maximum 424.44 ms. The maximum is frame 0 — the first inference pays for kernel warm-up — and only **2 frames** out of 524 exceeded the 33.3 ms budget. Excluding the first frame, the mean is 18.9 ms.

This is end-to-end per-frame time inside the pipeline loop, not a bare model benchmark: it includes detection, tracking, the temporal state machine and HUD rendering. It excludes video decode, which runs in a separate thread.

Caveat: measured on one GPU with one 1280×720 clip, model input 640 px. It says nothing about CPU-only deployments, and nothing about how the pipeline behaves with 40 simultaneous swimmers instead of the dozen in this clip.

## Size

| Item | Value |
| --- | --- |
| Parameters | 2,561,683 |
| Checkpoint | 5.41 MB |
| Runtime dependencies | PyTorch + Ultralytics + OpenCV (~2 GB installed) |

The model is small enough to run at the edge; the dependency stack is the real deployment weight.

## Tracking

On the 524-frame test clip:

| Metric | Value |
| --- | --- |
| Raw ByteTrack IDs | 76 |
| Canonical swimmers | 37 |
| Rejected noise tracks | 8 |
| Events emitted | 54 |

A 2:1 ratio of raw IDs to real swimmers is the clearest evidence for why the canonical-ID layer exists. Without it, every fragmentation looks like a new swimmer appearing and an old one vanishing — which the temporal engine would read as drownings.

### What the pipeline actually emitted

| Event | Count |
| --- | --- |
| `SUBMERSION_START` | 11 |
| `BOUNDARY_EXIT` | 29 |
| `SURFACED_RECOVERY` | 14 |
| `SUBMERSION_WARNING` | 0 |
| `CRITICAL_DROWNING_ALARM` | 0 |
| `SURFACE_DROWNING_WARNING` / `CRITICAL` | 0 |

This matters more than the totals suggest: **no alarm of any severity fired on the benchmark clip.** The clip exercises tracking and state transitions, not the alarm path. Anyone quoting "54 events" as evidence the system works is quoting exits and recoveries.

And the clip does not merely miss the thresholds — it misses them by a hair:

| Closest approach to an escalation, per swimmer | Value | Threshold it had to cross |
| --- | --- | --- |
| Longest submersion | **4.2 s** | 5.0 s → `SUBMERGED_WARNING` |
| Highest `drown_ema` reached | **0.314** | 0.35 → "high-risk swimmer" (faster clock) |
| Frames where the model said `drown` | 89 of 6,563 swimmer-frames (**1.4 %**) | — |
| Swimmers that ever got a `drown` detection | 9 of 37 | — |

That is the most useful sentence in this document: the whole system ran with roughly 0.8 s and 0.04 of probability between it and its first warning. Nothing here shows the thresholds are wrong — it shows they were never tested, and that the pipeline's behaviour near them is unmeasured.

## Honest summary

The engineering is sound and measured: the pipeline runs in real time with headroom, the tracking layer does what it claims, and the whole thing is reproducible from the artifacts. The **model** is a weak baseline — mAP@50 0.35, and roughly 13 % precision with 44 % recall on the `drown` class at conf 0.25 — trained for a tenth of the time and at a quarter of the resolution a production version would need.

If someone asks "does this work?", the accurate answer is: the pipeline runs, in real time, and tracks swimmers through submersion; the detector is early; the alarm thresholds have never fired on real data; and the combination has not been validated against labelled drowning events. `docs/IMPROVEMENTS.md` lists what would change that, in order of impact.
