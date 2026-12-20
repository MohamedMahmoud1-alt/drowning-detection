# Experiments

Every number produced while trying to improve the drown class, with the protocol that produced it, the counts behind each headline figure, and what each result does not prove. Nothing here is an alarm-level measurement: every clip-level figure below is a classification of one clip as drowning or swimming, not a decision the deployed pipeline would make.

All runs were on Kaggle, GPU T4 x2, against the same 31,843-image dataset described in `DATA.md` (224 px frames, clip-level `drown` boxes).

## 1. Label audit

The `drown` label is not a per-frame annotation of drowning. It is a clip-level attribute stamped onto nearly every frame of a clip that contains a drowning event:

| Measure | Value |
| --- | --- |
| Source videos in the dataset | 62 |
| Clip segments in the dataset | 91 |
| Source videos carrying a `drown` box in 95 % or more of their frames | 29 |
| Source videos with exactly one `drown` box in every frame | 22 |

Consequence: per-frame `drown` detection is not a learnable task on this data, and the per-class numbers in `EVALUATION.md` describe the detector's ability to reproduce a clip-level stamp, not to find the moment of drowning. Any attempt to improve the drown class has to change the formulation, not the epoch count.

## 2. Detector runs

Two training schedules on the same data, to separate "needs more epochs" from "needs a different loss".

| Run | Epochs run | Best epoch | swim P / R | swim mAP50 | drown P / R | drown mAP50 | overall mAP50 / mAP50-95 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| unweighted | 100 | 7 (of 32 run, early stop) | 0.551 / 0.650 | 0.558 | 0.233 / 0.268 | 0.125 | 0.341 / 0.158 |
| class-weighted, `cls_pw` 0.25 | 40 (stopped at 30) | 15 | 0.612 / 0.566 | 0.539 | 0.233 / 0.402 | 0.161 | 0.350 / 0.164 |

What improved: drown recall 0.268 to 0.402 (+0.134) and drown mAP50 0.125 to 0.161 at the cost of swim recall (0.650 to 0.566). What did not: drown precision stayed at 0.233 and overall mAP50 moved 0.341 to 0.350, inside run-to-run noise. A hundred epochs did not beat the class-weighted thirty. The ceiling is the label, not the schedule.

## 3. Behaviour dataset

Built from the existing boxes: a greedy IoU tracker follows each box across frames, contiguous runs of one class become segments, and each segment is cut into 48-frame windows (1.6 s at 30 fps) cropped around the box with 30 % padding.

| Split | drown clips | swim clips |
| --- | --- | --- |
| train | 271 | 300 |
| val | 49 | 114 |
| total | 320 | 414 |

732 clips, 35,232 frames, from 49 source videos. Splits are by source video, so no video appears in both train and val.

## 4. Appearance model (VideoMAE, RGB clips)

Fine-tuned `MCG-NJU/videomae-base-finetuned-kinetics`, 10 epochs, best epoch 5, on the clips above.

| Condition | accuracy | drown recall | drown precision | F2 |
| --- | --- | --- | --- | --- |
| normal frame order | 0.765 | 0.939 | 0.568 | 0.830 |
| frames shuffled within each clip | 0.815 | 0.755 | 0.673 | 0.737 |

Shuffling frames made it better, so this model reads appearance, not motion. Its high recall is not evidence of behaviour understanding: it is a drown-biased classifier whose accuracy sits close to the 0.704 majority baseline.

## 5. Motion-input model (frame differences, appearance removed)

Input replaced with frame-to-frame differences at three lags, so static appearance cannot carry the answer.

Raw separability first, before any model: mean absolute frame difference is 5.97 in drown clips and 10.92 in swim clips (medians 5.47 and 9.71), AUC 0.30 for drown being higher. The distributions overlap heavily, so this is a weak cue on its own.

| Run | val clips (drown/swim) | normal TP / FP / FN / TN | normal acc | recall | precision | shuffled TP / FP / FN / TN | shuffled acc | McNemar ordered / shuffled | p | majority baseline |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| seed 42, split 1 | 49 / 113 | 43 / 30 / 6 / 83 | 0.7778 | 0.8776 | 0.5890 | 45 / 49 / 4 / 64 | 0.6728 | 20 / 3 | 0.0005 | 0.704 |
| seed 7, split 1 | 49 / 113 | 48 / 48 / 1 / 65 | 0.6975 | 0.9796 | 0.5000 | 49 / 63 / 0 / 50 | 0.6111 | 16 / 2 | 0.0013 | 0.6975 |
| seed 42, split 2 (video-disjoint) | 53 / 82 | 46 / 29 / 7 / 53 | 0.7333 | 0.8679 | 0.6133 | 45 / 41 / 8 / 41 | 0.6370 | 16 / 3 | 0.0044 | 0.6074 |

The order effect replicated in all three runs: shuffling the frames costs 8.6 to 10.5 accuracy points, and in every run many more clips are right when ordered than when shuffled (p at or below 0.0044). That is real temporal information in the frame-difference input.

It does not make the model usable. On the original split the seed-7 run's accuracy is exactly the majority baseline (0.6975): it labels 48 of 113 swim clips as drowning. On the video-disjoint split the model labels 29 of 82 non-drowning clips as drowning (35.4 %), which is the best honest figure in this file and still a false-alarm rate no alarm layer would accept.

## 6. Pose input

`yolo26n-pose` over all 732 clips to extract 17 keypoints, then a GRU (hidden 64) over the 51-dimensional keypoint sequence.

Keypoint quality first: mean confidence 0.1755, median 0.1458; 81.15 % of clips have a mean keypoint confidence below 0.3, and 98.5 % below 0.5. On 224 px turbid underwater frames the pose estimator is mostly guessing.

| Model | accuracy | precision | recall | F2 |
| --- | --- | --- | --- | --- |
| GRU, normal order | 0.463 | 0.330 | 0.755 | 0.601 |
| GRU, shuffled order | 0.444 | — | — | 0.619 |

McNemar between the two: 20 clips right only when ordered, 17 right only when shuffled, p 0.743. Majority baseline is 0.704, so the pose model is far below a constant predictor and shows no order effect. Unusable on this footage, and the confidence numbers say why.

## 7. Tracker-feature classifier

Hand-built window-level features from the boxes (mean speed, submersion ratio, trajectory straightness, time below the waterline, motion variance), then logistic regression and a random forest on the same split. 734 windows, val 163 (49 drown / 114 swim).

| Model | accuracy | precision | recall | F2 |
| --- | --- | --- | --- | --- |
| logistic regression | 0.650 | 0.457 | 0.878 | 0.741 |
| random forest | 0.687 | 0.488 | 0.837 | 0.732 |

Strongest logistic-regression coefficients: area change −1.224, aspect-ratio mean −0.748, straightness +0.692, vertical position mean −0.526. Both models sit below or near the 0.704 majority baseline on accuracy while reaching high recall, i.e. they too are drown-biased rather than discriminative.

## 8. Box dynamics and change points

Self-supervised event timing, no new labels: per-frame box features (area, aspect ratio, centroid, centroid speed, crop frame-to-frame change) and, for each clip, the best two-segment split of each series. 734 clips, 320 drown / 414 swim, 49 source videos.

Change-point position does not separate the classes at all:

| Series | mean change-point position, drown | swim |
| --- | --- | --- |
| box area | 0.480 (sd 0.233) | 0.479 (sd 0.227) |
| vertical position | 0.496 (sd 0.240) | 0.497 (sd 0.231) |
| centroid speed | 0.499 (sd 0.221) | 0.491 (sd 0.215) |
| crop change | 0.483 (sd 0.215) | 0.497 (sd 0.207) |

If these clips contained a characteristic moment where the swimmer's behaviour changed, this is where it would appear. It does not.

Change-point strength, and simple per-clip aggregates, ranked by AUC for drown against swim (2000-permutation p, 95 % CI clustered by source video):

| Feature | AUC | 95 % CI |
| --- | --- | --- |
| aspect-ratio std (box shape variability) | 0.765 | 0.71–0.82 |
| centroid speed std | 0.715 | 0.60–0.83 |
| mean centroid speed | 0.707 | 0.56–0.83 |
| straightness (net displacement / path length) | 0.299 (0.70 inverted) | 0.25–0.35 |
| box area std | 0.677 | 0.53–0.81 |
| aspect-ratio mean | 0.672 | 0.60–0.74 |
| relative area variability | 0.669 | 0.59–0.75 |
| vertical position std | 0.651 | 0.53–0.76 |
| change-point strength, crop change | 0.625 | 0.56–0.68 |
| change-point strength, centroid x | 0.401 (0.60 inverted) | 0.35–0.45 |

Every feature is at permutation p 0.0005, but the confidence intervals are wide: the entries near 0.65–0.70 reach down to 0.53 and should be read as "some signal", not as firm values.

Multivariate, 5-fold cross-validation grouped by source video, 60 label permutations for the null:

| Feature set | AUC | accuracy | majority baseline | permutation p |
| --- | --- | --- | --- | --- |
| change-point features only | 0.629 | 0.595 | 0.564 | 0.016 |
| simple aggregates only | 0.732 | 0.672 | 0.564 | 0.016 |
| both | 0.735 | 0.681 | 0.564 | 0.016 |

The change-point family adds nothing on top of the aggregates. What separates is dispersion, not timing: drowning clips have a more variable box shape, a more variable and slower centroid track, and a less straight path. Each change-point strength was also compared against the same statistic after shuffling frames within the clip, and the excess carries the same weak signal as the raw value (crop-change excess AUC 0.619), so the temporal structure is real but small.

## What none of this proves

- Every figure here is a clip classification on 49 source videos. Scene, camera and lighting are shared within a class more often than chance, so part of every margin may be footage rather than behaviour.
- The label is clip-level: a clip counts as drowning if any drown box appears in it, which is why per-class mAP and clip accuracy are both weak measures of alarm quality.
- Validation sets are small (135 to 163 clips). One flipped clip moves accuracy by about 0.006 to 0.007, and the confidence intervals above say the rest.
- No alarm-level precision, recall or false-alarm rate has been measured anywhere in this work. The pipeline's alarm thresholds have never fired on real data.
- Single seed per configuration except where a second seed is listed, and no hyperparameter search: these are the results of one reasonable setting, not of a tuned model.
