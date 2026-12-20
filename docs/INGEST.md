# Getting footage into the pipeline

The pipeline runs on any video OpenCV can open, and then measures time in seconds
and space in frame coordinates. That means a clip at 12 FPS, a phone recording with a
rotation flag, or a 4K file with the pool in one corner will all run — and the numbers
they produce will not be comparable with the ones in `results/`, because the timers were
built for 30 FPS, the ROI polygon is in normalised frame coordinates, and the detector is
fed whatever size the frame happens to be.

`scripts/video_ingest.py` is the one command that removes that class of difference. It
normalises a video to the shape the pipeline expects and writes a manifest recording
every change, so a result measured on the output can be traced back to the transformation
that produced it.

## When to use it

- **New footage from a different camera.** Fix the frame rate and the size once, then every
  run on that clip starts from the same place.
- **A phone video.** It is usually variable frame rate, often rotated, and always a size
  the pipeline has never seen.
- **A long recording.** Cut it into pipeline-sized clips with an overlap, so a two-hour
  session becomes a set of runs that each finish.
- **Before labelling.** `--emit frames` writes numbered images at a chosen rate, which is
  the starting point for a YOLO label set.
- **Before trusting a timing.** Submersion warnings fire at 5 s and 10 s of *video time*.
  A clip whose frame rate is not what its container claims will fire them at the wrong
  moment, and nothing in the pipeline will notice.

Do not use it to "improve" a clip, to resize a 1080p pool clip down for speed and then
compare that run against the benchmark, or to convert footage of a different scene into
something the detector was trained on. It cannot do the last one; see below.

## What it does

```bash
python scripts/video_ingest.py --source pool.mp4 --size 1280x720 --fps 30
```

| Transformation | Flag | Why the pipeline cares |
| --- | --- | --- |
| Trim | `--start`, `--end` | Every timestamp in an event, and every timer, is relative to the start of the file it was given |
| ROI crop | `--roi`, `--auto-roi` | The water polygon is normalised to the frame; cropping to it makes the polygon mean the same thing in the output, and the tool re-exports it in output coordinates for `run_demo.py --roi` |
| Resize | `--size`, `--fit pad\|stretch` | Frames are resized to at most 1280 px wide before inference, and the minimum-box-area filter divides by the processed area, so a different size changes which boxes survive |
| Frame rate | `--fps` | Frame index is divided by one nominal FPS to get seconds; the ByteTrack buffer of 120 frames is 4 s only at 30 FPS |
| Split | `--clip-seconds`, `--overlap-seconds` | A long recording becomes clips that each fit one run, with an overlap so an event on a boundary is not cut in half |
| Frames | `--emit frames` | Numbered images at a chosen rate, for labelling or for a frame-level corpus |

The ROI flags reuse the project's own code rather than a second copy of the geometry:
`run_demo.parse_roi` parses the polygon (`"x,y x,y ..."`, colons accepted), and
`detect_pool_water_roi` is the colour segmentation that `--auto-roi` in `run_demo.py` uses.
When a crop is applied, the polygon is also written into the manifest in the coordinates of
the output frame, which is exactly what `run_demo.py --roi` expects for that clip.

## The manifest

Every run writes `<out>/ingest_manifest.json`. It is the point of the tool: without it, an
ingested clip is a file whose relationship to the original is remembered by whoever made it.

```json
{
  "source": {"path": "site/assets/demo_clip.mp4", "width": 880, "height": 496, "fps": 30.0,
             "frame_count": 300, "codec": "h264",
             "frame_timing": {"verified_constant": true, "variable_frame_rate": false}},
  "target": {"fps": 15.0, "width": 640, "height": 360, "fit": "pad", "output_frames": 150},
  "transformations": [
    {"name": "trim", "params": {"start_sec": 0.0, "end_sec": 10.0}},
    {"name": "resize", "params": {"from": "880x496", "to": "640x360", "content": "640x360",
                                  "fit": "pad", "aspect_ratio_change_pct": 0.202, "pad_px": {"x": 0, "y": 0}}},
    {"name": "resample_fps", "params": {"from": 30.0, "to": 15.0, "method": "nearest-source-frame",
                                        "dropped_or_repeated": "dropped"}},
    {"name": "split", "params": {"clip_seconds": 4.0, "overlap_seconds": 1.0, "clips": 3}}
  ],
  "outputs": [{"path": "…/clip_000.mp4", "kind": "video", "frames": 60, "fps": 15.0,
               "width": 640, "height": 360, "source_start_sec": 0.0, "source_end_sec": 4.0}],
  "warnings": []
}
```

A worked example from the repository's own demo clip, with the command that produced it, is
in [`experiments/video-ingest-example/`](../experiments/video-ingest-example/README.md).

The rule the tool is built around: **nothing is letterboxed, cropped or resampled without
being recorded.** `fit: pad` writes the bar sizes in pixels; `fit: stretch` writes the
percentage the aspect ratio changed; a clamped `--end` says it was clamped; an accepted
rotation flag, variable frame rate or upscale is a warning in the manifest rather than a
silent decision. If a number is not in the manifest, the tool did not do it.

## What it refuses, and why

Each refusal exits with status 2, prints what is wrong and prints a `hint:` line with what to
do. These are the cases that actually happen.

| Case | Why it is refused | What the message suggests |
| --- | --- | --- |
| A codec OpenCV cannot open (HEVC, ProRes, AV1, a truncated file) | The pipeline would fail later, mid-run, with a less clear error | Transcode once with `ffmpeg -i IN -c:v libx264 -pix_fmt yuv420p OUT.mp4` |
| A rotation flag in the container | Some OpenCV builds apply it and some ignore it, so the frame orientation is not certain, and the ROI coordinates depend on it | Transcode with ffmpeg (which bakes the rotation in), or `--allow-rotation` after looking at the output |
| A variable frame rate | Frame index ÷ one FPS is the pipeline's only clock; uneven gaps become timing errors in the 5 s / 10 s timers | `ffmpeg -i IN -r 30 -fps_mode cfr …`, or `--allow-vfr` (recorded) |
| A target larger than the source | Upscaling adds no detail and changes the scale the detector sees without improving it | Use a size no larger than the source, or `--allow-upscale` (recorded) |
| An ROI outside the frame, or one enclosing no area | Almost always a decimal comma or a swapped axis; a crop of a few pixels is not a crop | The message names the offending point and the 0..1 range |

The frame-timing check reads the first 120 frames in order and compares each gap with the
nominal interval. Seeking to a frame number is not exact on every backend, and a seek-based
check reports a constant-rate file as variable — which is how the first version of this tool
refused the repository's own demo clip. The manifest records how many frames were sampled,
so a `"variable_frame_rate": false` on a very short clip is a weaker claim than on a long one.

## What it does not fix

This is the part that matters most.

- **It does not change the domain.** Normalising a video makes its *geometry and timing*
  comparable with the benchmark. It does not make the scene comparable. The detector was
  trained on 91 clips of pool footage from one style of venue, filmed from a fixed elevated
  camera. A phone held at the pool edge, a GoPro in the water, a wide-angle ceiling dome, a
  night-lit pool: each has a different viewpoint, lens, motion blur and colour response, and
  none of that is a frame rate or a resolution. **Footage from a phone is not footage from a
  pool camera, and no flag in this tool changes that.**
- **It does not validate the ROI.** `--auto-roi` is a colour heuristic for one camera
  geometry (`docs/EVALUATION.md` says so). It will happily find "water" in a blue tarp. The
  crop is recorded, not verified.
- **It does not make labels.** `--emit frames` produces images, not boxes. A new domain
  needs its own labels, and this tool has nothing to say about them.
- **It does not tune anything.** Every threshold in Stage 3 is unchanged by ingestion, and
  the timers are still the hand-set ones `docs/IMPROVEMENTS.md` describes. A clip that is
  perfectly 30 FPS and 1280×720 can still alarm at the wrong moment.
- **It does not make a run comparable in accuracy.** Two clips at the same size and frame
  rate are comparable in *timing and scale*. Whether the detector is any good on either of
  them is a question about data, not about geometry.
- **It cannot see everything.** A container whose nominal FPS is wrong but whose gaps look
  even is accepted; so is a file whose frames are already upside down with no metadata
  saying so. The first is rare, the second is a camera setting.

## Verified, and not

- The tool was run on `site/assets/demo_clip.mp4` (880×496, 30 FPS, 300 frames) and produced
  three 4-second clips at 640×360 and 15 FPS with a 1 s overlap; the manifest from that run is
  committed in `experiments/video-ingest-example/`.
- The output was then fed to the pipeline itself: `src/run_demo.py` on the first ingested clip
  processed all 60 frames at 640×360 and 15 FPS and emitted 13 events. That says the pipeline
  accepts what the tool writes and that its timings run off the new frame rate — not that the
  events are right, which is the point of the section above.
- A crop run's `polygon_in_output` was passed back into `run_demo.py --roi` unchanged and
  accepted, which is the round trip the ROI re-export exists for.
- `tests/test_video_ingest.py` covers the transformations, the geometry and every refusal
  above, on synthetic clips generated inside the test. It needs no footage and no GPU.
- **Not verified:** that a run on ingested footage produces better detections or alarms. That
  needs labelled events on the new footage, which is item 2 in `docs/IMPROVEMENTS.md`.
