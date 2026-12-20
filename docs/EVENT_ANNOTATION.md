# Event annotation: derived submersion intervals

The per-frame boxes say where swimmers are. They say nothing about when one goes under. This
page describes the attempt to derive that second thing from the first, and what the derivation
is worth.

Everything here is produced by `src/derive_submersion_events.py` from `configs/submersion_events.yaml`.
Re-running the generator reproduces every number on this page.

**These labels inherit every error in the box corpus.** They are a test of the temporal logic,
not ground truth, and nothing below establishes ground truth.

## Corpus

| Property | Value |
| --- | --- |
| Label files | 48,070 (one per frame) |
| Clip segments | 91, cut from 62 source videos |
| Boxes | 99,602 (`swim` 75,096 · `drown` 24,506) |
| Boxes associated to an existing track | 99,241 (99.6%) |
| Tracks kept after the length filters | 288 |
| Segments with labels but no image in the archive | 3 (2,842 frames) |

The last row matters twice: those 2,842 frames belong to no split, so they are reported as
`unassigned`, and their events could not be inspected in the visual read.

Splits come from the dataset's own `images/train`, `images/val`, `images/test` assignment,
which is already video-grouped: 41 videos in train, 8 in val, 10 in test, and no video appears
in two splits. `labels/derived/video_split.json` records the mapping and the generator fails
loudly if the check ever breaks.

## How the events are derived

Tracks are rebuilt per segment with greedy IoU association (`iou_match 0.25`), an association
memory of 1.5 s, and a stitch-back pass that reattaches a new track to one that was lost up to
10 s earlier if it starts near the lost box. Three cues then mark intervals:

| Cue | What fires it | Main parameters |
| --- | --- | --- |
| `disappearance` | a track's box stops being emitted for at least 0.5 s while at least one other track keeps being detected, the last box is not at the frame edge, and no other box covers it | `min_missing_frames 15`, `min_peer_tracks 1`, `border_margin_ratio 0.025`, `occlusion_iou 0.20`, `min_frames_before_onset 30` |
| `area_collapse` | a track's box area drops below 45% of its own median over the previous 1.5 s, for at least 10 frames | `window_frames 45`, `collapse_ratio 0.45`, `min_collapse_frames 10` |
| `translation_stop` | a track's centre moves less than 0.005 box diagonals per frame for at least 1.5 s | `window_frames 30`, `stop_speed_ratio 0.005`, `min_still_frames 45` |

Cues that fire within 10 frames of each other become one interval. Every interval keeps the
cue list and the exact parameters that produced it, so an interval can be traced back to one
number in the config.

Outputs:

| File | What it holds |
| --- | --- |
| `labels/derived/submersion_events.json` | the 320 cue-derived intervals, one object each |
| `labels/derived/drown_class_intervals.json` | 70 intervals where a track carried a `drown` box |
| `labels/derived/video_split.json` | video and segment to split mapping |
| `results/derived_event_summary.json` | the summary tables below |
| `results/derived_event_visual_audit.json` | the 32-event visual read, verdict by verdict |

No existing label file is read-modify-written. The generator only reads `yolo_labels/` and
writes to `labels/derived/`.

## Cue-derived events

| Metric | Value |
| --- | --- |
| Events | 320 |
| of which fired the `disappearance` cue (`strong`) | 82 |
| of which only fired a weak cue | 238 |
| Videos with at least one event | 48 of 62 |
| Videos with at least one `strong` event | 27 of 62 |
| Videos with no event at all | 14 |
| Median events per video that has any | 4 |
| Most events in one video | 37 (`lvS0S6X3_xc`) |

Events by cue (an event can carry more than one): `translation_stop` 152, `area_collapse` 118,
`disappearance` 82. Events that fired exactly one cue: `translation_stop` 143, `area_collapse`
89, `disappearance` 58.

By split: train 202, val 47, test 43, unassigned 28.

### Interval length

| | all 320 | resurfaced only (266) | strong only (82) | `disappearance` alone (58) | `area_collapse` alone (89) | `translation_stop` alone (143) |
| --- | --- | --- | --- | --- | --- | --- |
| min | 0.50 | 0.50 | 0.57 | 0.57 | 0.50 | 1.50 |
| p25 | 0.83 | 0.73 | 2.79 | 2.19 | 0.57 | 1.69 |
| median | 1.93 | 1.67 | 7.13 | 5.81 | 0.63 | 2.27 |
| p75 | 4.14 | 2.77 | 16.40 | 14.19 | 0.77 | 3.60 |
| p90 | 12.40 | 5.17 | 28.78 | 28.27 | 0.87 | 5.26 |
| max | 67.07 | 29.90 | 67.07 | 55.30 | 1.53 | 29.90 |
| mean | 4.90 | 2.49 | 12.39 | 11.30 | 0.69 | 3.19 |

54 intervals never end inside their clip: the box never comes back. Those are marked
`end_reason: absent_to_clip_end` and their length is a lower bound, not a measurement. They are
the reason the maximum is 67 s.

## Check 1: internal consistency with the project's 5 s and 10 s timers

`SubmersionConfig` warns at 5 s and goes critical at 10 s of continuous submersion. A timer can
only fire on an interval at least that long, so the share of derived intervals crossing each
threshold is an upper bound on how often the alarm can fire at all.

| | Count | Share of 320 |
| --- | --- | --- |
| Derived intervals at least 5 s (would reach WARNING) | 68 | 21.2% |
| Derived intervals at least 10 s (would reach CRITICAL) | 41 | 12.8% |
| Derived intervals under 5 s (never alarm) | 252 | 78.8% |

Restricted to intervals that end inside their clip, where the length is a real measurement
rather than a lower bound: 29 of 266 reach 5 s (10.9%) and 9 of 266 reach 10 s (3.4%).

Restricted to intervals whose track was mostly `drown`-class before onset: 68 events, of which
2 reach 5 s.

So the two timers and the derived intervals disagree in the ordinary sense: four out of five
derived intervals are too short for the pipeline to say anything about them. The distribution
is also bimodal, not continuous: a cluster at 0.5 to 0.9 s that is box flicker, and a long tail
of 10 to 67 s that is boxes lost for the rest of the clip. The 1 to 5 s band where a real short
submersion would sit is comparatively thin.

## Check 2: an independent visual read

32 events were sampled with a fixed seed from eight strata (strong-short, strong-medium,
strong-long, strong-censored, area-only, stop-only, weak-multi-cue, drown-class-prior), four
per stratum, one event per video where possible. The 28 events on the three image-less segments
were excluded from sampling because their frames do not exist.

For each event the frames were pulled from `yolo_dataset/images` and inspected: a four-frame
overview around the interval, then a zoomed six-frame strip centred on the track's last box,
which is what makes the water surface legible at 224 px. The question asked of each event was
narrow: does the interval correspond to a swimmer actually going under the water surface.

| Verdict | Count of 32 | Of the 15 strong events |
| --- | --- | --- |
| yes | 1 | 1 |
| no | 24 | 9 |
| unclear | 7 | 5 |

By stratum:

| Stratum | n | yes | no | unclear |
| --- | --- | --- | --- | --- |
| strong, under 3 s | 4 | 0 | 4 | 0 |
| strong, 3 to 10 s | 4 | 0 | 1 | 3 |
| strong, over 10 s | 4 | 0 | 3 | 1 |
| strong, never resurfaced | 4 | 1 | 2 | 1 |
| area collapse only | 4 | 0 | 3 | 1 |
| translation stop only | 4 | 0 | 4 | 0 |
| weak, two cues | 4 | 0 | 2 | 2 |
| drown-class prior | 4 | 0 | 2 | 2 |

The single `yes` is event 103 (`Y_nXru9bjbA`, 4.57 s, disappearance, never resurfaced): the
swimmer's head is above water, then only one arm shows, then open water for the rest of the
clip.

The typical `no` is a swimmer still at the surface in every frame: event 148
(`lvS0S6X3_xc`, 10.0 s, disappearance plus area collapse) is a freestyle swimmer whose box is
lost mid-stroke, and event 123 (`hSPOqCbpq1c`, 10.2 s) is a swimmer whose head stays above
water for the whole interval. Event 96 (`Xdu3Kq8bmxc`, 1.43 s) is a person visible at the
surface in every frame, with only the box missing.

Reading limits: one reader, no second annotator, so this is an audit rather than an
inter-annotator agreement figure. Frames are 224 px crops upscaled, and in crowded scenes the
tracked swimmer can be confused with a peer at the same spot. Verdicts are recorded event by
event in `results/derived_event_visual_audit.json`.

## Failure modes

1. **Detector dropout on a swimmer who stays at the surface.** The most common pattern by a
   wide margin. The box stops for a second or ten, the swimmer is still there, the interval
   records a submersion that did not happen. This is what 9 of the 15 strong events turned out
   to be.
2. **Distress at the surface produces no cue at all.** Five clips are labelled `drown` in 100%
   of their frames with a single swimmer per frame (`ALbQbfHaRL0`, `T5mDQeDkca0`, `1_l6-wMAvaA`,
   `n8O__d9ecZs`, `iVMA7GhSJjM`). Looking at their frames, they show a person in distress with
   their head up: arms splashing, one arm raised, treading. The boxes persist, the person does
   not translate and the box does not collapse, so the cue logic returns five intervals between
   0.57 s and 1.77 s across those five clips, and two of them return nothing. The cue set is
   silent exactly where the drowning is.
3. **Box flicker read as area collapse.** `area_collapse` alone gives 89 intervals with a
   median of 0.63 s. A one-frame scale change in a detection is enough. The border guard
   removed the obvious cases (a box shrinking as someone leaves frame) but not the flicker.
4. **Standing still read as sinking.** `translation_stop` alone gives 143 intervals, median
   2.27 s: people treading water, sitting in float rings, standing in the shallow end. Being
   stationary is the opposite of the signal a swimmer in trouble gives while still at the
   surface.
5. **Crop boundaries.** These are 224 px crops, not full frames. A subject who leaves the crop
   never comes back, which produces the 54 `absent_to_clip_end` intervals and the 30 to 67 s
   tail. The border guard works on the frame edge, and the crop edge is not the frame edge.
6. **The peer assumption barely applies.** The disappearance cue wants other swimmers to keep
   being detected, but only 16 of 62 videos average two or more boxes per frame. Dropping the
   requirement entirely adds 2 events, so the guard is nearly inert: the corpus is mostly one
   or two swimmers, not a busy pool.
7. **Frames too small to judge.** 7 of 32 sampled events could not be resolved at 224 px. That
   caps how far any visual audit of this corpus can go.

## What the boxes do support: drown-class intervals

The same generator also aggregates the existing per-frame class labels into intervals: a
maximal stretch where one track carries a `drown` box, bridging gaps of up to 10 frames.

| Metric | Value |
| --- | --- |
| Intervals | 70 |
| Videos with at least one | 55 of 62 |
| Median length | 10.15 s |
| p25 to p75 | 6.26 to 15.17 s |
| At least 5 s | 56 (80.0%) |
| At least 10 s | 43 (61.4%) |
| Median share of frames inside an interval carrying a drown box | 1.00 |

These are honest frame-level event annotations of what the corpus actually labels, and they sit
where the timers expect events to sit. They are not independent evidence of anything: they are
the class labels with a time axis, so they inherit them wholesale.

## Parameter sensitivity

Event counts under different settings of the same config:

| Setting | Events | Strong | Videos | Median length | At least 5 s | Drown-prior events |
| --- | --- | --- | --- | --- | --- | --- |
| default | 320 | 82 | 48 | 1.93 s | 21.2% | 68 |
| `min_peer_tracks 0` | 322 | 86 | 49 | 1.93 s | 21.4% | 69 |
| `min_missing_frames 30` | 318 | 80 | 48 | 1.95 s | 21.4% | 66 |
| `collapse_ratio 0.30` | 258 | 82 | 45 | 2.47 s | 26.0% | 41 |
| disappearance only | 82 | 82 | 27 | 6.90 s | 57.3% | 7 |

The strong cue's count is stable to a few events across its own parameters. What moves the
total is the mix of cues: the two weak cues add 238 events with a median near 1.6 s.

## What this means for the pipeline

Applied to the cue-derived intervals, the 5 s warning would fire on 21% of them and the 10 s
critical on 13%. Applied to the drown-class intervals, it would fire on 80% and 61%. The timer
is therefore not filtering submersions in this corpus; it is filtering persistence of the
`drown` class label. That is worth knowing before the temporal engine is credited with anything
the detector did not already say.

What the project still does not have: a set of intervals that a human has confirmed are
submersions. Deriving them from boxes alone does not produce that, for the reasons in the
failure-mode list, and no amount of parameter tuning inside this generator will, because the
information is not in the boxes.

## Reproduce

```bash
# labels/ and yolo_dataset/ are the two archives described in docs/DATA.md
python src/derive_submersion_events.py --config configs/submersion_events.yaml
```

The generator reads `yolo_labels/` for boxes and `yolo_dataset/` only for the split assignment.
It writes the four files listed above and prints the summary.
