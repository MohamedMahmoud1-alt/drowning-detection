# Z5cc/drowning-detection: what its video labels actually are

Read from the 91 CVAT XML files in `dataset_lifeguard/labels/` of
[Z5cc/drowning-detection](https://github.com/Z5cc/drowning-detection) (master), parsed with
`z5cc_label_stats.py`. The repository ships **no licence** and **no video**: `dataset_utils/`
rebuilds the clips by downloading 82 YouTube videos with yt-dlp and cutting 111 snippets. Nothing
from it is redistributed here; it is evaluation-only material.

## What is in the labels

- 91 XML files, one per clip, each covering a clip of 300 to 2,254 frames at 224x224.
- Per-frame boxes with two labels and no track ids: `drown` 24,506 boxes, `swim` 75,096, total
  99,602 over 48,070 frames.
- 55 of the 91 clips contain at least one `drown` box; 36 contain none.
- Drown intervals (contiguous runs of frames carrying a `drown` box, gaps of up to 5 frames merged):
  73 intervals, median 302 frames (10.1 s at 30 fps), p90 621 frames (20.7 s), max 1,190 frames
  (39.7 s). A drowning label therefore spans most of a clip rather than marking one moment.
- The median clip carries a drown box in 88% of its frames (mean 57% across clips), so "drown" here
  means "this swimmer is drowning for this stretch of the clip", not "this frame is the event".

## The finding that matters

These counts are **identical to this project's own dataset**: 91 clips, 48,070 frames, 99,602 boxes,
24,506 of them drown. His `docs/EVALUATION.md` and `docs/DATA.md` describe the same 91 clip segments
cut from 62 source videos, and 48,070 frames is exactly the sum of the 91 clips' frame counts here.

So Z5cc is not an independent video source. It is the footage his model was trained and validated
on. Consequences:

- It cannot serve as a held-out video-level test for his detector; any number measured on it is an
  in-domain number, and for clips that were in his training split it is a memorisation number.
- The genuine cross-dataset evidence has to come from the image sets (`deeprescue`, `meepsn`), or
  from new footage neither project has seen.
- Its per-frame drown boxes do give him something he did not have: a frame-level ground truth for
  the 91 clips, which is exactly what `labels/derived/submersion_events.json` approximates from box
  dynamics. Comparing the derived intervals against these labels would measure the derivation rather
  than validate the model.

## Status of the clips

Not reconstructed. The labels are public and parse cleanly; the frames depend on YouTube still
serving 82 videos to a download from this machine, and the repo's script downloads the whole channel
first. Since the clips add nothing for evaluation (he already has them) the download was not run.
