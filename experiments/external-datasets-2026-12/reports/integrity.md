# Integrity audit of the two external datasets

Every number here was measured on the downloaded files, not read from a description. The scripts
that produced them are `build_datasets.py` (cleaning, grouping, split) and `materialize.py`
(reproduces the audited split from the committed manifests; verified byte-identical on all three
sets).

## Summary

| check | deeprescue | meepsn |
| --- | --- | --- |
| licence | CC0 (declared by the Kaggle uploader) | repo MIT; dataset CC BY 4.0 per its own `data.yaml` |
| images in the download | 9,990 | 2,000 |
| boxes in the download | 18,465 | 2,650 |
| missing image files | 0 | 0 |
| unreadable images | 0 | 0 |
| image files with no label | 0 (COCO covers all) | 0 |
| empty label files | 95 after class filtering (backgrounds) | 0 |
| malformed label lines | 168 annotations with string-typed box coordinates | 0 |
| degenerate / out-of-bounds boxes | 0 / 0 | 0 / 0 |
| exact duplicate images (md5) | 0 | 0 |
| near-duplicate pairs across the shipped split | n/a, it ships no split | **2,906** |
| usable classes after mapping | 3 | 2 |
| resolution | 416x416 (9,826), 612-wide (164) | 640x640 (all) |

## deeprescue/drowning-dataset (Kaggle, CC0)

Ships a single flat `train/` with a COCO file and no split, so the split below is ours.

Raw class inventory: `Humans` 0 boxes, `Drowning` 10,603, `Swimming` 7,118, `Person out of water`
648, `underwater_swimmers` 96.

Cleaning applied:

- 168 annotations had box coordinates as strings (all of them in `underwater_swimmers`). The class
  was dropped anyway; 72 string coordinates remained in the kept classes and were cast to float.
- `underwater_swimmers` (96 boxes) and `Humans` (0 boxes) dropped: the first is not the drowning
  class, the second carries no boxes. This leaves 18,369 boxes in three classes.
- 7 boxes clipped to the image bounds.
- 95 images end with no boxes and are kept as background images.

Grouping: 1,289 distinct source keys parsed from the Roboflow filenames (clip or photo name, with
the trailing frame index stripped), merged into 873 groups by 256-bit dHash near-duplicate links at
hamming ≤ 2. Largest group 1,177 images, median 3.

Result: 6,745 / 1,569 / 1,676 images; 13,277 / 2,282 / 2,810 boxes. Residual cross-split
near-duplicate pairs: **0** at hamming ≤ 2, 452 at the looser ≤ 4.

## meepsn/INO-YOLO-drowning-detection (GitHub, MIT repo / CC BY 4.0 dataset)

Ships 1,400 / 400 / 200 images with YOLO labels. Its labels are clean; its split is not.

- 0 malformed lines, 0 empty files, 0 unreadable images, 0 out-of-bounds boxes.
- **2,906 near-duplicate pairs straddle its own train/valid/test** (64-bit average hash, hamming
  ≤ 2). Consecutive video frames were dealt into different splits by Roboflow's random split, so
  any mAP measured on the shipped split is inflated by memorised frames.

The split was therefore rebuilt from scratch with the same grouping method. Result: 970 / 602 / 428
images; 1,231 / 762 / 657 boxes. The split is coarser than 70/15/15 because this set has few, large
source groups: with 2,000 images, whole-group assignment cannot hit 15% exactly.

## merged

11,990 images, 21,019 boxes, 7,715 / 2,171 / 2,104.

44 near-duplicate pairs at hamming ≤ 2 connect a deeprescue image to a meepsn image, so the two
datasets draw on overlapping footage. Grouping was computed across both sets at once, which is why
merged is not two independent splits joined: the shared footage sits in one split.

## Label quality, read by eye

Not a metric: 36 boxes sampled from the validation split, cropped with context and looked at.

- **deeprescue, drowning, 18 crops**: 9 clearly show a person in water in distress or submerged; 1
  is questionable (a woman's face at the surface, which reads as ordinary swimming in a single
  frame); 8 are dark shapes in turquoise water inside a life ring where the person is barely
  visible. The ambiguous 8 are consistent with "submerged swimmer" only if you assume motion, which
  a single frame cannot show.
- **deeprescue, out_of_water, 6 crops**: 2 clearly show a person on the poolside; 4 are blurry
  low-resolution blobs on a deck. This class is both rare (648 boxes) and poorly labelled.
- **meepsn, drowning, 12 crops**: 10 clearly show a person in distress or submerged (face down on
  the bottom, mouth open at the surface, arms up, vertical sinking); 2 are ambiguous (underwater
  legs, a back view).

What this means for training: deeprescue's drowning class mixes clearly visible distress with
barely visible submerged shapes from one source. A detector trained on it will learn to fire on dark
water patches, which is the same failure mode the project's own detector shows at 0.129 drown
precision. meepsn is cleaner per box but 6x smaller and thinner on swimming.

## What is not established

- Neither dataset is validated as ground truth for drowning. Both are frame-level boxes drawn on
  footage from YouTube and stock sources; nobody checked them frame by frame.
- The grouping keys come from filenames. A clip re-uploaded under a different name, with no
  near-duplicate frame surviving the resize, would land in two splits unnoticed.
- The 452 residual near-duplicate pairs at hamming ≤ 4 are probably similar-looking frames rather
  than copies, but that is a judgement, not a measurement.
