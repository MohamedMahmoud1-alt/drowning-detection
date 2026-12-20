# Ingest example: the repository's own demo clip

`ingest_manifest.json` in this directory is the output of one real run of
`scripts/video_ingest.py` on `site/assets/demo_clip.mp4`, the 10-second clip the
project page plays. The command was:

```bash
python scripts/video_ingest.py \
  --source site/assets/demo_clip.mp4 \
  --size 640x360 --fps 15 \
  --clip-seconds 4 --overlap-seconds 1 \
  --out experiments/video-ingest-example
```

The three `clip_*.mp4` files it wrote are not committed (`.gitignore` keeps video
out of the repository); re-running the command above regenerates them byte-for-byte
in shape, and the manifest describes them. What is committed is the manifest,
because the manifest is the part a result is traceable to.

## What the manifest says

| Fact | Value | Where it comes from |
| --- | --- | --- |
| Source | 880×496, 30.000 FPS, 300 frames, 10.0 s, `h264` | read from the container by OpenCV |
| Frame timing | constant; 120 frames sampled, largest gap deviation 0 s | `sample_frame_timestamps` |
| Target | 640×360 at 15.000 FPS, `pad` fit | the command line |
| Trim | 0 → 10 s (no clamping) | `--start`/`--end` defaults |
| Resize | 880×496 → 640×360, content 640×360, aspect change +0.2 % | `plan_resize` |
| Frame rate | 30 → 15, nearest source frame, frames dropped | `resample_fps` |
| Split | 3 clips of 4 s with 1 s overlap, 60 frames each | `plan_segments` |
| Warnings | none | `warnings` |

The 0.2 % aspect change is the one thing worth looking at twice. The source is
1.774:1 and the target is 1.778:1, so the content fills the frame with no bars and
the picture is stretched by 0.2 % rather than letterboxed by one pixel. That is
recorded, not hidden: `transformations[resize].params.aspect_ratio_change_pct` is
`0.2`, and a bar of one pixel would have shown up in `pad_px` instead.

## What this example does not prove

It proves the tool runs on a real file and describes what it did. It does not
prove that the pipeline is more accurate on the ingested clip, and it does not
make this clip into training footage from the project's camera: the demo clip is
a cut from third-party pool footage of a different scene. `docs/INGEST.md` is
explicit about that boundary.
