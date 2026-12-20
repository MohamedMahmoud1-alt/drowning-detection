# UDDD (Underwater Drowning Detection Dataset): access, audit, split

Alzaabi, Alzaabi and Kohail, *Multi-swimmer Drowning Detection Using a Custom Annotated Underwater
Dataset and Real-Time AI*, ICIAP 2025 (LNCS 16168). Pool footage from the Al Jazeera Cleopatra pool,
Abu Dhabi: DJI Osmo Action 4 at 4K 60 fps, underwater and poolside.

## Licence and access

| item | finding |
| --- | --- |
| record | figshare article 29497235, DOI `10.6084/m9.figshare.29497235.v2`, published 2025-07-07 |
| licence | **none declared**: the figshare record has no licence field, and the UMOD-H index page for it states "No license specified" |
| access | open direct download, no account and no form: `https://ndownloader.figshare.com/files/56039351` (1.6 GB, one file `datasets.zip`) |
| what is published | the 5,613-frame balanced subset only |
| the full 69,512 frames | not published on figshare and no request route is documented on either page |

So this is the opposite situation to the other two sets: downloadable by anyone, citable to a peer
reviewed paper, but with no licence text that grants reuse. For a graduation defence the honest
sentence is "publicly released by the authors for research, cited to the ICIAP 2025 paper, no
licence specified on the record". If a written permission is wanted, the authors are the route.

## What is actually in the download

- 5,613 JPEGs, all 1920x1080 (the figshare description's "640x640" is wrong; its own README and the
  files say 1920x1080).
- **exactly one box per image**, 5,613 boxes total, so this is a per-swimmer behaviour label on a
  frame, not a multi-swimmer detection set.
- classes `0 swimming`, `1 struggling`, `2 drowning`, 1,871 frames each, perfectly balanced.
- labels clean: 0 missing, 0 empty, 0 malformed, 0 out-of-bounds, 0 degenerate boxes; 0 exact
  duplicates; one orphan label file in each of the two shipped directories.
- the shipped split is 4,488 train / 1,125 val.

## The shipped split leaks, and cannot be fixed by regrouping

Frame numbers are the capture frame, and they give the structure away: **the balanced subset is
three contiguous recordings**, not a sample of a long session.

| class | frames | frame range | median gap between consecutive kept frames | consecutive (<= 2) |
| --- | --- | --- | --- | --- |
| 0 swimming | 1,871 | 7 .. 52,765 | 1 | 84% |
| 1 struggling | 1,871 | 63,873 .. 65,743 | 1 | 100% |
| 2 drowning | 1,871 | 65,891 .. 68,082 | 1 | 99% |

Only two class changes exist along the whole frame order. Struggling is one continuous 1,871-frame
take (about 62 s at 30 fps); drowning is another.

Consequences:

- The published random split cuts inside those takes: **522 near-duplicate image pairs straddle
  train/val** (256-bit dHash, hamming <= 2), so its benchmark numbers are inflated by adjacent
  frames of the same second.
- A grouped split is impossible here, because grouping by continuity collapses each class into a
  single group.

The split used here is therefore contiguous temporal blocks per class with a 60-frame buffer between
blocks, then any remaining cross-split near-duplicate forced into train:

| split | images | swimming | struggling | drowning |
| --- | --- | --- | --- | --- |
| train | 4,446 | 1,466 | 1,490 | 1,490 |
| val | 494 | 174 | 160 | 160 |
| test | 673 | 231 | 221 | 221 |

Residual cross-split near-duplicate pairs: **0** at hamming <= 2, 20 at <= 4.

What this split measures: generalisation to unseen *moments* of the same three takes, with the same
swimmers, pool and camera. It does not measure transfer to a new pool. Saying that plainly matters
more than the number, because a 97% mAP on this set is a same-scene number.

## Re-ranking with pool domain as the criterion

1. **UDDD, primary.** The only set shot in an actual pool, underwater, with the early-sign class
   (struggling) that the project claims to detect and currently does not. Citable to a peer-reviewed
   paper. Limits: one pool, one camera family, one box per frame, no licence text, and a split that
   can only measure temporal generalisation.
2. **deeprescue, secondary.** 9,990 images and 18,369 boxes across three classes, CC0, but the
   footage is YouTube and stock, mostly above water, and its drowning class mixes visible distress
   with barely visible submerged shapes (see `reports/integrity.md`).
3. **meepsn, tertiary.** Clean per-box labels but only 2,000 images, 2 classes, and the same
   above-water YouTube domain as deeprescue.
4. **merged, an ablation, not a headline.** Pool underwater footage and above-water YouTube footage
   in one detector pulls in two visual domains and dilutes the struggling class, which only UDDD
   has. Worth training once to show the dilution, not worth shipping.

Recommendation: ship UDDD as the primary training set, report deeprescue and meepsn as
cross-dataset comparisons, and keep merged only as the ablation that shows mixing domains does not
help.

## Label quality, read by eye

18 crops from the val split, six per class, cropped around the box with context and looked at.

- **swimming (6/6 coherent)**: horizontal body, arm extended, mid-stroke, in open water away from
  the wall.
- **struggling (6/6 coherent)**: the same swimmer vertical in the water, arms up near the surface,
  legs down, no forward progress. This is the classic instinctive-drowning posture and it is
  visually distinct from the swimming frames.
- **drowning (6/6 coherent)**: vertical, deeper, arms up, head back or under the surface. Distinct
  from struggling mainly by depth and head position, which is exactly the distinction a detector
  has to make from a single frame.

So the labels look right, and the three classes are separable by posture and depth rather than by
scene.

The caveat is what those crops show: **it is the same swimmer, in the same pool, from the same
camera, in all 18**. That matches the frame numbering: three contiguous takes. A model trained here
learns one person's posture in one pool, and the published 97.5% mAP@50 is a same-swimmer,
same-pool number. Cross-swimmer and cross-pool generalisation is unmeasured, and this dataset cannot
measure it however it is split.

## Pipeline check

`train_yolo26n.py` was run end to end on a 45/18/18-image sample of this set on CPU (2 epochs,
320 px): training, both validations, the three-class per-class report and `summary.json` all
complete. The numbers from that run mean nothing at that scale; it only proves the plumbing.
