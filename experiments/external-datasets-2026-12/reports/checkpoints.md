# Foreign drowning checkpoints: what actually downloads and loads

Every row below was downloaded and loaded with ultralytics 8.4.250 / torch 2.14.1 before being
listed. A paper with no artifact is not a candidate, so MS-YOLO (Sensors 2024, 24:6955) and the
pool YOLO11-LiB paper (Sensors 2025) are absent: no code or weights link was found for either, and
the UDDD authors publish the dataset on figshare but no checkpoint anywhere I could find.

| checkpoint | source | licence | loads? | classes in index order | params |
| --- | --- | --- | --- | --- | --- |
| `best.pt` (H20Saver) | `https://huggingface.co/EsonH/best.pt/resolve/main/best.pt` | **none declared** on the HF repo | yes | `0 drowning, 1 out of water, 2 swimming` | 56.9 M (YOLO11x) |
| `INO-YOLO.pt` | `https://raw.githubusercontent.com/meepsn/INO-YOLO-drowning-detection/main/model/INO-YOLO.pt` | MIT (repo) | yes, but only after `pip install timm einops` and registering its three custom modules (`DynamicConvModule` -> `GhostC3k2`, `LAE`, `BiFPN`) into `ultralytics.nn.modules`; stock ultralytics raises `Can't get attribute 'GhostC3k2'` | `0 Drowning, 1 Swimming` | 1.4 M |
| `yolo26n.pt` (meepsn) | same repo, `model/yolo26n.pt` | MIT (repo) | yes | **COCO, 80 classes** — this is the stock base model, not a drowning checkpoint | 2.6 M |
| `yolo8s_drowning_detect.pt` | `https://huggingface.co/Bagsangbin/yolo8s-drowning-detection/resolve/main/yolo8s_drowning_detect.pt` | AGPL-3.0 | yes | `0 drowning, 1 swimming` | 11.1 M |
| `best_pool_adult_child.pt` | `https://raw.githubusercontent.com/mftnakrsu/yolo_pool/main/best_pool_adult_child.pt` | MIT | yes | `0 adult, 1 child` — person detection in a pool, **not** drowning | 25.9 M |
| `model.pth` (randhana) | `https://raw.githubusercontent.com/randhana/drowning-detection-/master/model.pth` | MIT | **no** — not an ultralytics checkpoint, a raw state dict; needs the author's own model definition, which the repo does not ship | unknown | — |

`h20_last.pt` does not exist: the H20Saver README says `git clone https://huggingface.co/EsonH/best.pt`
and mentions `best.pt` and `last.pt`, but the HF repo holds only `best.pt`.

## The two traps, and what to do about them

**Class index order differs in every checkpoint.** UDDD is `0 swimming, 1 struggling, 2 drowning`;
H20Saver is `0 drowning, 1 out of water, 2 swimming`; INO-YOLO and the YOLO8s checkpoint are
`0 drowning, 1 swimming`. Index 0 means drowning in three of them and swimming in UDDD. Any
comparison must map by name: for a 3-class UDDD head, `drowning` -> 2, `swimming` -> 0,
`out_of_water` has no UDDD destination and is dropped.

**No foreign checkpoint has a `struggling` class.** UDDD's early-sign class exists in none of them.
Consequences that must be stated with the numbers:

- Zero-shot scores on UDDD can only be reported for swimming and drowning. Struggling is
  unmeasurable zero-shot, because no source head predicts it.
- In every fine-tune, the struggling output is freshly initialised. So the struggling number measures
  what UDDD's labels teach, not what any checkpoint transferred, and it will be similar across all
  starting points. Saying "H20Saver transfers struggling best" would be wrong.
- A checkpoint with a different number of classes needs its head replaced before fine-tuning
  (`model.model.nc` and the head layer rebuilt, or `YOLO(...).train(data=...)` after setting
  `nc`/`names`). The zero-shot number and the fine-tuned number therefore come from different heads,
  and the table should say so rather than implying one continuous model.

## Protocol for the comparison (same eval everywhere)

1. Zero-shot: each foreign checkpoint, unmodified, evaluated on the UDDD test split
   (`splits/uddd/test.txt`, 673 images) at conf 0.25, with its own class indices mapped to
   `swimming`/`drowning` by name. Report per-class P/R/mAP@50 and the confusion matrix restricted to
   those two classes.
2. Fine-tune: same config as `configs/yolo26n.yaml`, same split, head reinitialised to UDDD's three
   classes, same epochs. Report all three classes.
3. Control: `yolo26n.pt` from COCO, fine-tuned identically.
4. Report the delta between 2 and 3 as the value of the pretrained start, per class, with struggling
   called out as the class no checkpoint carries.

Weights are not committed here: H20Saver's has no licence, and the YOLO8s checkpoint is AGPL-3.0,
which would relicense this repository. Download them from the URLs above.
