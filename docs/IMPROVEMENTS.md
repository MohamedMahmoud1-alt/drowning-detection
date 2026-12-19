# Improvements, ordered by impact

What would actually make this project better, biggest lever first. Each item says what it buys, what it costs, and how you would know it worked.

---

## 1. Train the detector properly (biggest single lever)

**Now:** 10 epochs at 320 px, mAP@50 0.35, and the validation curve was still flat rather than converged.

**Change:** 60–100 epochs at 640 px, batch 16, cosine schedule, patience 20 so early stopping can actually fire, and `imgsz=640` at inference too (today the model trains at 320 and is served at 640 — a real mismatch). Add copy-paste augmentation of `drown` instances to attack the 3:1 class imbalance, or weight the `drown` class.

**Cost:** 6–10 GPU-hours on a free Colab/Kaggle T4. No code changes — it is a `yolo train` invocation.

**Success:** mAP@50 above 0.6 and `drown` recall above 0.7 on the same validation split. This is the difference between a pipeline demo and a detector anyone would trust.

## 2. Label real events, then measure alarms

**Now:** nobody measured whether the *system* is right. Detection metrics exist; alarm precision, alarm recall, time-to-alarm and false alarms per hour do not. This is the largest hole in the project's evidence, and the first thing a reviewer will ask about.

**Change:** take 20–30 clips, mark the true start and end of each distress/submersion episode, and run the pipeline over them. Report per clip: did it alarm, how many seconds after the true onset, how many spurious alarms per hour.

**Cost:** a day of annotation plus a small scoring script. Cheap, and it converts every other number in this repo from "plausible" to "measured".

**Success:** a table of alarm-level precision/recall and median time-to-alarm. Expect the first honest result to be uncomfortable — that is the point.

## 3. Tune the timers against that data instead of by hand

**Now:** every threshold (5 s / 10 s submersion, 2.5 s / 5 s surface distress, EMA alpha 0.30) was reasoned out, not fitted. On the benchmark clip **no alarm ever fired**: 11 submersion starts, 29 boundary exits, 14 recoveries, zero warnings.

**Change:** grid-search the warning/critical timers and EMA alpha on the labelled events from item 2, optimising for time-to-alarm at a fixed false-alarm budget. Keep the "high-risk swimmer escalates faster" rule — just fit its constants.

**Cost:** hours of CPU once item 2 exists.

**Success:** lower median time-to-alarm at equal false alarms, measured on held-out clips.

## 4. Kill background false positives

**Now:** at conf 0.25 the model puts 4,703 boxes on background and calls them `drown`. That is the dominant error, and it is what forces the temporal layer to work so hard.

**Change:** mine the false positives from test clips and either (a) add them as background-only images in training, (b) mask the water polygon before detection so deck, lane ropes and reflections never enter the model, or (c) add a third `background`/`person-on-deck` class. Option (b) is a few lines and uses the ROI the pipeline already computes.

**Cost:** half a day for (b), one to two days for (a)/(c).

**Success:** background column of the confusion matrix drops sharply with no loss of `drown` recall.

## 5. Use the behaviour model that is already wired in

**Now:** `drowning_analysis.py` implements a VideoMAE clip classifier with training, inference, per-swimmer rolling buffers and fusion into the risk score — and it has never been trained.

**Change:** cut 2–4 s clips around each labelled swimmer, train the two-class (`swim` / `drown`-behaviour) head, and fuse as designed. This is the only layer that can catch the case the detector structurally cannot: someone who is *visible* but behaving wrongly.

**Cost:** a day of clip extraction plus a few GPU-hours; needs the labels from item 2.

**Success:** catches distress episodes the detector misses, without raising the false-alarm rate.

## 6. Appearance-based re-identification

**Now:** canonical IDs use geometry only — distance, speed, box scale. That is why 76 raw IDs collapse to 37 swimmers, and it is also why a busy pool will still fragment.

**Change:** add a lightweight appearance embedding (OSNet via BoT-SORT, or a small re-ID head) to the association step, keeping the geometric rules as a fallback when the embedding is ambiguous.

**Cost:** 2–4 ms per frame, one day of integration.

**Success:** raw-ID-to-swimmer ratio closer to 1:1 on crowded clips; no identity swaps through crossings.

## 7. Make the runtime deployment real

**Now:** 19.7 ms/frame on a T4, PyTorch + Ultralytics (~2 GB of dependencies). Nothing runs on the kind of box a pool would actually buy.

**Change:** export to TensorRT FP16 (the notebook already has the export path) or INT8, then measure on a Jetson Orin Nano / a mid-range CPU. Report FPS and latency per device.

**Cost:** half a day plus hardware access.

**Success:** a table of device → FPS → power, which is the number a buyer asks for.

## 8. Make it work on a pool it has never seen

**Now:** one pool, one camera angle, one lighting condition, a fixed rectangle ROI or colour-based auto-detection.

**Change:** per-camera calibration (click the water polygon once), a segmentation model for water, and a small validation set from two or three other venues and a night session.

**Cost:** days, plus access to other pools.

**Success:** the same alarm thresholds hold on unseen venues; document where they do not.

---

## What not to spend time on

- **A fancier detector architecture.** The gap is training time and data quality, not the model family. Swapping YOLO26n for a bigger backbone before item 1 is done would move the number less than a proper training run.
- **A live public demo.** The pipeline needs a video stream and a GPU; a hosted toy would say more about the hosting than the system. A recorded clip plus reproducible commands is more honest.
- **Real-time alerting integrations** (SMS, siren) before item 2. Wiring alarms to a phone before knowing the false-alarm rate is how a project gets uninstalled in a week.
