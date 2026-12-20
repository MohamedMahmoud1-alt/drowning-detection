# The UDDD pool-footage demo

`demo/uddd_pool_demo.mp4` is the project's pipeline running on real pool video: a box on
the swimmer, a swimmer id that holds across every frame, the state machine's own state
written on the box, and its distress clock running until it escalates. This document says
exactly what was rendered, with which checkpoint, at which threshold, and how to
regenerate it.

**The footage is UDDD's own pool recordings, and the model was trained on the same
dataset.** It is an in-domain demonstration of the pipeline working end to end. It is not
evidence that the detector generalises to a new pool, and nothing here should be quoted as
a real-world validation. The transfer numbers on the project's own footage are in
[`EXPERIMENTS.md`](EXPERIMENTS.md), and they are not good.

## 1. What the demo runs

Everything below the checkpoint is the project's shipped code, unchanged:

| stage | code | what it contributes to the video |
| --- | --- | --- |
| detection | `src/realtime_pipeline.py` (`RealtimeDrowningPipeline`) | the box and the per-class confidence |
| tracking | ByteTrack, `configs/pool_bytetrack.yaml` | a raw track id per frame |
| canonical ids | `src/submersion_detector.py` (`_match_lost_track`, `raw_to_canonical`) | one `#id` per swimmer, stitched across a lost box |
| state machine | `src/submersion_detector.py` (`SubmersionDetector.step`) | the status string, the clocks, the events |
| rendering | `scripts/uddd_demo/render_demo.py` | burns those onto the frame |

The demo draws its own overlay instead of `draw_realtime_hud`, for one reason: the product
HUD prints `risk:0.12` for an `ACTIVE` swimmer, and a defence needs the state named. The
label on the box is the `status` field of `SubmersionDetector.step`, verbatim, plus the
clock that state keeps and the event it raised.

## 2. The checkpoint

| | |
| --- | --- |
| file | `uddd_b0r_512_40_epoch15_last_demo.pt`, 22,482,794 bytes |
| sha256 | `e8e456857d0e983957b0e9d70cec6b05c4c3003511fb1e2ae2c0f76c78da3e5d` |
| model | `yolov8s` fine-tuned on UDDD, 11.1 M parameters, input 512 px |
| classes | `0 swimming`, `1 struggling`, `2 drowning` (UDDD's own order) |
| provenance | trained on UDDD by this project's training agent; published as a private Kaggle dataset and delivered for this render as two parts, reassembled with `cat` and checked against the sha256 above before it was loaded |
| licence | **AGPL-3.0**, inherited from the starting checkpoint `yolo8s_drowning_detect` |

**It is a demo checkpoint, not the reported result.** It is the final epoch of a run that
stopped early, kept because the pipeline works on it, and its own metrics are not quoted
here and appear on no card in the video. The measured comparison of starting points, and
the numbers to quote, are in
[`experiments/external-datasets-2026-12/results-gpu.md`](../experiments/external-datasets-2026-12/results-gpu.md).

The weights and the ONNX export are **not committed** to this repository, for the same
reason the other foreign checkpoints are not: an AGPL-3.0 derivative shipped inside this
repository would relicense it. Regenerate them with
[`TRAINING-HANDOFF.md`](TRAINING-HANDOFF.md), or export the ONNX from the checkpoint with
the command in section 7.

## 3. The operating point

Detections at **confidence 0.25**, the threshold every number in
`results-gpu.md` was measured at, and **one threshold for the whole video** - not per clip,
not lowered to make a take look better. At this threshold the detector held the swimmer in
every one of the 1,684 frames rendered, so nothing had to be lowered and no number appears
on screen.

One interaction worth knowing about, because it affects the real system and not only this
video: `configs/pool_bytetrack.yaml` sets `new_track_thresh: 0.42` while detections are
kept from 0.25. A box scoring between 0.25 and 0.42 can continue an existing track but
cannot start a new one. On this footage every swimmer scored well above 0.42 so it never
bit, but on a weaker detection it would drop a swimmer for as long as their box stays under
0.42, and the state machine would read that as a submersion. It was left alone here rather
than tuned per clip.

## 4. The class mapping, and why it exists

The pipeline's state machine has **one binary drown signal**: `drown_ema` is an
exponential average of "the detector says this box is drowning" and every threshold in
`SubmersionConfig` is built on it. The project's own checkpoint is two-class
(`0 swim, 1 drown`), so `cid_class == 1` was hardcoded.

UDDD's model is three-class. Rather than renumber the head, the pipeline takes a class map
and the set of class indices that count as distress:

```python
RealtimeDrowningPipeline(
    class_names={0: "swimming", 1: "struggling", 2: "drowning"},
    drown_class_ids=(1, 2),
)
```

So `struggling` and `drowning` both feed the single distress signal, and `swimming` is the
only class that does not raise it. That is a **mapping onto the states the machine already
has**, not a new state: the box still shows `ACTIVE`, `SUBMERGED_NORMAL`,
`SUBMERGED_WARNING`, `SUBMERGED_CRITICAL`, `OCCLUDED` or `EXITED`, and the events are still
`SUBMERSION_START`, `SURFACE_DROWNING_WARNING`, `SURFACE_DROWNING_CRITICAL`,
`CRITICAL_DROWNING_ALARM` and so on.

Why both non-swimming classes: the state machine's surface-distress path
(`surface_drown_thresh = 0.45` on `drown_ema`) exists to catch a swimmer in trouble
*before* they go under, which is what UDDD calls `struggling`. Mapping only `drowning`
would make the early-warning path fire on the late class. The cost is stated plainly: with
this mapping the pipeline cannot tell struggling from drowning - it never could - and the
demo does not claim it does. The HUD line under the state shows the model's own answer
(`model: struggling 0.68`), so a viewer sees where the model and the state machine agree.

## 5. The clips

UDDD ships frames, not video, named by their index in the source recording. A run of
consecutive indices is a real, unbroken piece of one take, and
`scripts/uddd_demo/build_clips.py` refuses any range with a hole in it.

| clip | UDDD frames | length | ground truth for the take |
| --- | --- | --- | --- |
| `struggling-take` | 63873-64512 | 640 frames, 21.3 s | struggling |
| `drowning-take-a` | 66351-66893 | 543 frames, 18.1 s | drowning |
| `drowning-take-b` | 67008-67508 | 501 frames, 16.7 s | drowning |

The struggling take is 1,871 consecutive frames in the download; the demo uses its first
640, which is long enough for the state machine to reach its critical threshold and keeps
the render inside one shell call. The drowning take is two consecutive runs with a
115-frame hole between them, so it is rendered as two clips rather than stitched across
the hole.

**Frame rate.** UDDD publishes frames without a frame rate. The clips are played at 30 fps,
the pipeline's own default (`SubmersionConfig.fps`, `input.fps` in
`configs/submersion_events.yaml`) and the assumption every clock in the state machine is
built on. If the source recordings were not 30 fps, the clocks scale with that error and
nothing else changes.

## 6. What the video shows

68.1 s, 2,044 frames, 1280x720, 30 fps: a 3 s opening card, then per clip a 2 s card naming
the take and its frame range followed by the clip, and a 3 s closing card. The opening card
names the model and says the clips come from the same UDDD recordings. The closing card
states the limit. The footer on every frame repeats the in-domain point, so a clip taken
out of context still carries it. No metric appears on any card.

Per clip, from `demo/uddd_pool_demo_stats.json`, which `render_demo.py` writes:

| clip | canonical ids | id held for | frames with a box | model's class | events |
| --- | --- | --- | --- | --- | --- |
| struggling-take | 1 | 640 / 640 frames (21.3 s) | 640 / 640 | struggling in 640 | `SURFACE_DROWNING_WARNING`, `SURFACE_DROWNING_CRITICAL` |
| drowning-take-a | 1 | 543 / 543 frames (18.1 s) | 543 / 543 | drowning in 543 | `SURFACE_DROWNING_WARNING`, `SURFACE_DROWNING_CRITICAL` |
| drowning-take-b | 1 | 501 / 501 frames (16.7 s) | 501 / 501 | drowning in 501 | `SURFACE_DROWNING_WARNING`, `SURFACE_DROWNING_CRITICAL` |

One swimmer, one id, from the first frame to the last, with no id switch and no frame
without a box. The state machine escalates on the model's own judgement: `drown_ema` reaches
1.0, the distress clock starts at 0.0 s, `SURFACE_DROWNING_WARNING` fires at 2.5 s,
`SURFACE_DROWNING_CRITICAL` at 5.0 s, and the clock keeps running to the end of the clip.
On screen that is the box going `alert: none` to `alert: WARNING` to `alert: CRITICAL`,
lime to orange to red, with the clock counting up underneath and a banner naming the event
when it fires.

## 7. Reading the box

```
┌──────────────────────────────────────┐
│ #1 · alert: CRITICAL                 │  canonical id + the state machine's escalation level
│ distress 8.0s                        │  the clock that level is measured on
│ model: drowning 0.87                 │  what the detector said on this sighting
└──────────────────────────────────────┘
```

The label names one field, `alert`, and it is the only word on the frame that describes
danger. `alert` is derived from what the state machine emitted, and it takes one of three
values:

| `alert` | when |
| --- | --- |
| `CRITICAL` | its status is `SUBMERGED_CRITICAL`, or it fired `SURFACE_DROWNING_CRITICAL` |
| `WARNING` | its status is `SUBMERGED_WARNING`, or it fired `SURFACE_DROWNING_WARNING` |
| `none` | anything else, including a swimmer it is still watching |

The pipeline keeps two fields that both describe danger - `status`, which stays `ACTIVE`
while a swimmer is visible, and the surface-distress event it fired - and printing both put
"ACTIVE" next to "SURFACE_DROWNING_CRITICAL" on the same box. That reads as a
contradiction even though the two fields mean different things, so the box shows the level
and the field is named `alert` rather than `state`. The banner uses the same word: it says
`alert: CRITICAL · swimmer #1 · SURFACE_DROWNING_CRITICAL`, the level first and then the
machine's own name for the event that raised it.

Colour follows `alert`: lime for `none`, the surface-distress orange for `WARNING`, the
alarm red for `CRITICAL` - the same escalation `draw_realtime_hud` uses.

The clock on the second line is the one the machine keeps for what it is watching:
`distress x.xs` is `surface_distress_sec` for a swimmer it can see, `x.xs submerged` is
`submerged_sec` for a box that has disappeared. A `SUBMERGED_*` swimmer is drawn as a ring
at the machine's predicted position rather than a box, because there is no detection
there; `OCCLUDED` means another swimmer's box explains the disappearance, and it does not
accumulate a submersion clock.

## 8. Regenerate it

```bash
# 1. the data: figshare 56039351, no account needed (~1.6 GB)
curl -L -o datasets.zip https://ndownloader.figshare.com/files/56039351
unzip -q datasets.zip -d uddd

# 2. the weights: the UDDD fine-tune (docs/TRAINING-HANDOFF.md), then
#    sha256sum the file and check it before anything else

# 3. continuous clips from the takes
python scripts/uddd_demo/build_clips.py --dataset uddd/datasets --out demo/clips

# 4. run the pipeline and dump its output per frame (~0.10 s/frame on one CPU core).
#    One process per clip: the tracker and the state machine carry state, and a
#    restarted pipeline would restart them.
python scripts/uddd_demo/render_demo.py infer --weights runs/uddd/weights/best.pt \
    --clips demo/clips/manifest.json --states demo/clips/states.json --conf 0.25 --imgsz 512 \
    --only struggling-take --only drowning-take-a --only drowning-take-b

# 5. draw it and encode (~0.07 s/frame). Re-running skips segments already rendered.
python scripts/uddd_demo/render_demo.py render \
    --clips demo/clips/manifest.json --states demo/clips/states.json \
    --out demo/uddd_pool_demo.mp4

# 6. concatenate the segments and write demo/uddd_pool_demo_stats.json
python scripts/uddd_demo/render_demo.py render --assemble \
    --clips demo/clips/manifest.json --states demo/clips/states.json \
    --out demo/uddd_pool_demo.mp4

# 7. the ONNX export of the same checkpoint, kept out of git like every other weight
python scripts/uddd_demo/export_onnx.py --weights runs/uddd/weights/best.pt \
    --out models/uddd_yolov8s.onnx --imgsz 512 \
    --verify-frame path/to/a/frame.jpg
```

Step 7 also re-reads the exported graph with `onnx.checker` and, given `--verify-frame`,
runs that frame through both the checkpoint and the ONNX and reports whether they agree.
On the export made for this demo (44.7 MB, input `1x3x512x512`, output `1x7x5376`) they
returned the same class and the same box to within 2 px.

## 9. What this demo does not show

- **It is in-domain.** The clips are the same three recordings the model trained on. The
  detector scoring 0.006 mAP@50 on the project's own footage (see
  [`EXPERIMENTS.md`](EXPERIMENTS.md) section 3) is the number that governs a new pool.
- **One swimmer per frame.** Every UDDD frame carries exactly one box, so this exercises
  the tracker on a single swimmer. Multi-person association, crossings and occlusions
  between swimmers are untested here.
- **No submersion state was exercised.** Because the detector held the box in every frame,
  the state machine never entered `SUBMERGED_*` in this video; the escalation shown is the
  surface-distress path. The submersion path is exercised in the project's own benchmark
  clip, not here.
- **No alarm rate.** These are detection and tracking outputs. Precision, recall and
  false-alarm rate of an actual alarm are still unmeasured.
