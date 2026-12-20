# External-dataset training runs, GPU results

What was actually trained on the cleaned external sets, on a Kaggle Tesla T4, with the committed splits, the committed config and the committed training script. Every number is on a held-out test split at conf 0.25 unless stated otherwise, and every table says which split it belongs to.

**Correction, 2026-12-21.** The `drowning` mAP@50 **0.812** in section 4 did not reproduce. Two re-runs of the same configuration, the same starting checkpoint and the same committed test split scored 0.545 and 0.535 on the same measurement, because of which epoch gets kept, not because of the training. Section 6 has the measurements. Nothing in this file is deleted: the 0.812 stays where it is, marked as not reproduced. Every other number stands as written.

Environment: Python 3.13, torch 2.11.0+cu130, ultralytics pinned to 8.4.250 (the version the script was smoke-tested with), imgsz 512, 40 epochs, batch 16, AdamW lr0 0.001, cosine, patience 12, mosaic 1.0 with close_mosaic 10, seed 0, deterministic. Model: `yolo26n.pt` from COCO unless a foreign checkpoint is named.

## 1. In-domain results

Each set trained and evaluated on its own audited split. Format: precision / recall / mAP@50 / mAP@50-95.

| set | test images | drowning | swimming | out_of_water | overall mAP50 | mAP50-95 | wall clock |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deeprescue | 1,676 | 0.623 / 0.612 / 0.519 / 0.275 | 0.888 / 0.541 / 0.552 / 0.228 | 0.000 / 0.000 / 0.000 / 0.000 | 0.357 | 0.168 | 38.6 min |
| meepsn | 428 | 0.580 / 0.634 / 0.532 / 0.251 | 0.688 / 0.586 / 0.537 / 0.246 | — | 0.534 | 0.248 | 7.5 min |
| merged | 2,104 | 0.661 / 0.576 / 0.524 / 0.275 | 0.752 / 0.591 / 0.556 / 0.228 | 0.000 / 0.000 / 0.000 / 0.000 | 0.360 | 0.168 | 45.5 min |
| uddd | 673 | 1.000 / 0.532 / 0.535 / 0.381 | 0.693 / 1.000 / 0.764 / 0.631 | — | 0.766 | 0.562 | 13.9 min |

`out_of_water` is 0.000 everywhere because it has 16 test boxes in deeprescue and 16 in merged. It is not a result and should not be quoted as one.

Confusion matrices (rows predicted, columns true, last row and column are background):

deeprescue, order `drowning, swimming, out_of_water, background`:
```
[[819, 178, 0, 483],
 [ 12, 871, 0, 193],
 [  0,   0, 0,   0],
 [438, 476, 16,  0]]
```
meepsn, order `drowning, swimming, background`:
```
[[125,  45,  69],
 [ 16, 285, 184],
 [ 45, 141,   0]]
```
merged, order `drowning, swimming, out_of_water, background`:
```
[[883,  142,  0, 485],
 [ 95, 1236,  0, 500],
 [  0,    0,  0,   2],
 [477,  618, 16,   0]]
```
uddd, order `swimming, struggling, drowning, background`:
```
[[231,   0, 103,  2],
 [  0, 221,   0, 12],
 [  0,   0, 118,  1],
 [  0,   0,   0,  0]]
```
The uddd matrix is the one worth reading: of 221 drowning frames the model calls 118 drowning and 103 swimming, and it calls none of them background. Drowning is not confused with the scene, it is confused with ordinary swimming, which is exactly the failure the project's own detector has.

## 2. The struggling class

struggling: precision 0.998, recall 1.000, mAP@50 1.000, mAP@50-95 0.673, on 221 test boxes from 1,490 training boxes.

That number is an artefact of what the class is, not a demonstration that struggling is recognised. UDDD's balanced subset is three contiguous recordings, and struggling is one continuous take with a distinctive posture. Our split cuts it into contiguous temporal blocks with a 60-frame buffer, which is the leak-free option available, but it still means the test blocks are the same take, the same swimmer and the same camera as the training blocks. So mAP@50 1.000 means "these frames are separable from swimming frames of the same recordings". It does not mean "struggling is detected in a new pool". It is also why the published 4,488/1,125 split, which cuts inside the takes with 522 near-duplicate pairs across it, produces higher numbers than ours.

## 3. Transfer to the project's own footage

Two separate rows, because they answer different questions.

Row A, full frames: the uddd model, zero-shot, on the project's own 6,699-image validation split at imgsz 512, its boxes relabelled by class name (project `swim` to `swimming`, project `drown` to `drowning`).

| class | precision | recall | mAP50 | mAP50-95 |
| --- | --- | --- | --- | --- |
| swimming | 0.183 | 0.014 | 0.012 | 0.008 |
| drowning | — | — | — | — |

Overall mAP50 0.006. The confusion matrix says why: 10,457 of 10,608 swim boxes and 3,323 of 3,399 drown boxes are predicted as background, and 4 drown boxes are predicted in the whole split.

Row B, crop to crop, the apples-to-apples row: UDDD rebuilt as 224 px per-swimmer crops with 30 % padding (the shape of the project's own inputs), yolo26n trained on those crops at imgsz 224 for 40 epochs, then evaluated zero-shot on the project's 6,699 validation crops.

| evaluation | swimming | struggling | drowning | overall mAP50 |
| --- | --- | --- | --- | --- |
| the crop model on UDDD's own crop test set | 0.878 / 0.983 / 0.990 / 0.949 | 1.000 / 1.000 / 1.000 / 1.000 | 1.000 / 0.544 / 0.663 / 0.663 | not recorded |
| the same model on the project's crops | 0.000 / 0.000 / 0.000 / 0.000 | 0.000 / 0.000 / 0.000 / 0.000 | — | 0.000 |

Its confusion matrix on the project's crops: 10,608 of 10,608 swim boxes and 3,394 of 3,399 drown boxes predicted as background.

So the collapse is not a framing mismatch. Matching the crop shape, the crop size and the resolution brought the model's own test set up to mAP50 0.990 for swimming and 0.663 for drowning, and changed nothing on the project's footage. The gap is in the footage itself. Which property of it does the damage, resolution and sharpness, water colour and turbidity, camera height and angle, or the pose inside the crop, is not separable from these two runs.

## 4. Foreign checkpoints

Zero-shot on the uddd test split restricted to swimming and drowning images (452 of 673; struggling has no destination in any foreign head, so it is unmeasurable zero-shot), class indices mapped by name, conf 0.25.

| checkpoint | licence | params | drowning P / R / mAP50 / mAP50-95 | swimming P / R / mAP50 | overall mAP50 |
| --- | --- | --- | --- | --- | --- |
| yolo8s_drowning_detect | AGPL-3.0 | 11.1 M | 0.976 / 0.543 / 0.545 / 0.334 | 0.016 / 0.017 / 0.000 | 0.272 |
| H20Saver best.pt | none declared | 56.9 M (YOLO11x) | 0.191 / 0.036 / 0.021 / 0.011 | — | 0.162 |
| INO-YOLO.pt | MIT | 1.4 M | did not load in this environment (`GhostC3k2`, `LAE`, `Bi_FPN` are not in stock ultralytics; registering them from its repo got the loader further but not through) | | |

Fine-tuned on uddd with the head reinitialised to UDDD's three classes, same config, same split:

| starting point | swimming | struggling | drowning | overall mAP50 | mAP50-95 | wall clock |
| --- | --- | --- | --- | --- | --- | --- |
| yolo26n from COCO (control) | 0.693 / 1.000 / 0.764 / 0.631 | 0.998 / 1.000 / 1.000 / 0.673 | 1.000 / 0.532 / 0.535 / 0.381 | 0.766 | 0.562 | 13.7 min |
| yolov8s from COCO (capacity control) | 0.682 / 1.000 / 0.738 / 0.638 | 0.981 / 0.957 / 0.987 / 0.574 | 0.866 / 0.543 / 0.545 / 0.396 | 0.757 | 0.536 | 13.6 min |
| yolo8s drowning checkpoint | 0.750 / 1.000 / 0.975 / 0.860 | 0.978 / 1.000 / 0.998 / 0.719 | 1.000 / 0.815 / 0.812 / 0.535 | 0.928 | 0.705 | 25.8 min |
| H20Saver (YOLO11x) | stopped by decision, see below | | | | | |
| INO-YOLO | fine-tune could not start: its custom modules do not import in the training subprocess | | | | | |

Delta of the yolo8s drowning start over its capacity-matched control (yolov8s from COCO), mAP@50: drowning +0.267, swimming +0.237, struggling +0.011, overall +0.171. Drowning recall goes 0.543 to 0.815 and precision 0.866 to 1.000 at conf 0.25.

Capacity is not the explanation. yolov8s from COCO scores drowning mAP50 0.545 against yolo26n from COCO's 0.535, a difference of 0.010, while changing only the starting weights on the same architecture moves the same number by 0.267. Nearly all of the gain in this table is the drowning pretraining, not the model size.

struggling stays flat in both comparisons (+0.011 at matched capacity, −0.002 against the smaller control), which is what should be expected: no foreign checkpoint carries a struggling head, so its output is randomly initialised in every fine-tune and the number measures UDDD's labels, not transfer.

H20Saver was stopped by decision rather than run to completion: it was the largest checkpoint (YOLO11x, 56.9 M), the weakest zero-shot on drowning (mAP50 0.021), and its fine-tune needed about two hours at 1.3 it/s while the capacity-matched control already answered the question it existed to answer. Its zero-shot numbers are in the table above; it has no fine-tuned row and none should be inferred.

## 5. What none of this proves

- Every in-domain number is on the dataset's own test split. None of them is evidence about the project's pool footage; the two transfer rows are, and both collapse.
- UDDD results measure unseen moments of the same three takes, same swimmers, same pool, same cameras. They are not transfer to a new pool.
- The struggling class is a per-swimmer behaviour label on single-swimmer frames. None of these per-class numbers is multi-person detection.
- Validation sets are small where the class is small: 16 out_of_water boxes, 221 struggling boxes, 428 meepsn test images.
- Single seed per configuration, no hyperparameter search, one GPU, one session.
- No alarm-level precision, recall or false-alarm rate is measured anywhere here. These are clip or frame classifications, not decisions the deployed pipeline would make.
- Weights of the foreign checkpoints are not committed: one has no licence and one is AGPL-3.0. They are reproduced from the URLs in `reports/checkpoints.md`.

## 6. The 0.812 did not reproduce, and the cause is checkpoint selection (2026-12-21)

Section 4 reports `drowning` mAP@50 0.812 for `yolov8s` fine-tuned from the `yolo8s_drowning_detect` checkpoint on UDDD. That number did not reproduce. Two independent re-runs of the same configuration, the same starting checkpoint and the same committed test split (673 images, 221 drowning boxes) scored `drowning` mAP@50 0.545 and 0.535 when measured from the checkpoint ultralytics keeps as `best.pt`.

| run | batch | epochs run of 40 | epoch `best.pt` came from | test `drowning` from `best.pt` | test `drowning` from the final epoch |
| --- | --- | --- | --- | --- | --- |
| re-run A | 32, DDP on 2x T4 | 30 | 11 | 0.5446 / P 1.000 / R 0.543 | not measured |
| re-run B | 16, DDP on 2x T4 | 15 | 5 | 0.5347 / P 0.993 / R 0.534 | 0.9570 / P 0.987 / R 0.663 |

Both re-runs are on the committed split, the committed config (`configs/yolo26n.yaml`), seed 0, deterministic, ultralytics 8.4.250, torch 2.11.0+cu130, starting from `https://huggingface.co/Bagsangbin/yolo8s-drowning-detection/resolve/main/yolo8s_drowning_detect.pt`. Wall clock 1141 s and 636 s.

### The starting weights were not the problem

The class remap was checked on the tensors, not inferred from the log line. In re-run B's `best.pt`, the `drowning` row of the first detection head's classification branch has cosine similarity **0.9896** with the starting checkpoint's `drowning` row and 0.4765 with its `swimming` row; the `swimming` row has 0.9945 with the checkpoint's `swimming` row. `struggling` is close to neither (0.18 and 0.06), which is the documented behaviour: no foreign checkpoint carries that class, so its output is freshly initialised. The drowning pretraining did reach the fine-tune.

### The problem is which epoch gets kept

`best.pt` is chosen by ultralytics' fitness, the mean of mAP@50-95 over the classes present. On this split `drowning` mAP@50 on the validation set reaches **1.000 by epoch 5** and stays there, so that fitness carries no information about drowning and is driven by `swimming` and `struggling`. It picked epoch 5. The same run's final epoch, epoch 15, scores `drowning` mAP@50 0.957 on test. Early stopping then ended the run at epoch 15 of 40, on patience 12 counted from epoch 5.

Two separate consequences:

- **0.812 is a number without a checkpoint.** Any drowning result on this split has to name the epoch that produced it, because the gap between the epoch ultralytics keeps and the epoch it stops at is 0.42 mAP@50 inside one run.
- **The validation split cannot rank drowning models.** `drowning` mAP@50 1.000 by epoch 5 means validation is saturated for this class and is not a selection signal.

The 0.957 is not evidence that the ceiling is near 1.0. It is evidence that this split is easy enough for the drowning class that validation saturates immediately, which is what a contiguous-block split of three takes from one pool should be expected to do. It is a diagnostic, measured on test, from an early-stopped run, and it is not a result.

### Protocol adopted after this finding

Full cosine schedule with early stopping disabled, and the reported model is the final-epoch model, both fixed in advance. No test evaluation until the configuration is fixed. Numbers from that protocol go in a later dated section of this file, with the epoch, resolution, schedule and early-stopping state recorded next to them.
