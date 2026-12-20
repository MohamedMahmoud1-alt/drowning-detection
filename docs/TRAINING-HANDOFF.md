# Training handoff: external datasets, YOLO26n

Everything needed to train and evaluate YOLO26n on the cleaned external sets, on a Kaggle GPU.

## 1. Commit

`fe80f59b10e1c964694caeeb7586aa54d79b809e` on `main` holds the split manifests, the builder, the
materializer, the training script, the config and the integrity audit. Images are deliberately not
committed (12k JPEGs); the manifests plus `materialize.py` rebuild the audited split byte for byte,
verified on all three sets before this commit.

## 2. Datasets

| set | where it comes from | size | annotation format |
| --- | --- | --- | --- |
| `deeprescue` | `https://www.kaggle.com/api/v1/datasets/download/deeprescue/drowning-dataset` (no auth needed; also attachable in a Kaggle notebook as the dataset `deeprescue/drowning-dataset`) | 220 MB zip, ~270 MB prepared | source: COCO json; prepared: YOLO txt |
| `meepsn` | `https://media.githubusercontent.com/media/meepsn/INO-YOLO-drowning-detection/main/dataset/INO-YOLO.Dataset.yolo26.zip` (GitHub LFS object, public) | 101 MB zip, ~108 MB prepared | YOLO txt |
| `merged` | both of the above, one directory | ~380 MB prepared | YOLO txt |

Prepared layout for every set, after `materialize.py`:

```
<set>/data.yaml            train/val/test relative paths, nc, names
<set>/images/{train,val,test}/*.jpg
<set>/labels/{train,val,test}/*.txt    one "cls cx cy w h" per line, normalised, clipped
<set>/splits/...           not copied; the manifests live in the repo at experiments/external-datasets-2026-12/splits/<set>/
```

## 3. Classes

Index order, identical in `data.yaml` and in the labels:

| set | names |
| --- | --- |
| `deeprescue` | `0 drowning`, `1 swimming`, `2 out_of_water` |
| `meepsn` | `0 drowning`, `1 swimming` |
| `merged` | `0 drowning`, `1 swimming`, `2 out_of_water` |

Merged mapping, applied when the union was built: deeprescue `Drowning` → 0, `Swimming` → 1,
`Person out of water` → 2; meepsn `Drowning` → 0, `Swimming` → 1. Two deeprescue categories are not
in the scheme at all: `Humans` (no boxes) and `underwater_swimmers` (96 boxes, dropped). So merged
`out_of_water` has deeprescue as its only source, and `merged` row for that class is thin: 591 train
/ 41 val / 16 test boxes.

## 4. Splits and grouping

`experiments/external-datasets-2026-12/splits/<set>/{train,val,test}.txt` hold one image filename
per line; those files are the authority.

Grouping rule: a group is the union of (a) the source clip or photo key parsed from the Roboflow
filename with the trailing frame index stripped, and (b) every pair of images whose 256-bit dHash
distance is ≤ 2. Groups, not images, were assigned to splits, with class-aware balancing, so no
source clip and no near-duplicate pair straddles train/val/test. For `merged` the grouping was
computed across both datasets at once, because 44 near-duplicate pairs connect them.

Counts:

| set | train | val | test |
| --- | --- | --- | --- |
| `deeprescue` | 6,745 (13,277 boxes) | 1,569 (2,282) | 1,676 (2,810) |
| `meepsn` | 970 (1,231) | 602 (762) | 428 (657) |
| `merged` | 7,715 (14,508) | 2,171 (3,044) | 2,104 (3,467) |

`meepsn` is not 70/15/15 because 2,000 images over whole groups cannot hit 15% exactly.

## 5. Training script

`experiments/external-datasets-2026-12/train_yolo26n.py`. It does **not** install ultralytics; the
image must already have it (`pip install ultralytics`, tested with 8.4.250 / torch 2.14.1).
`yolo26n.pt` is downloaded by ultralytics on first use unless `--model` points at a local copy.

```
--data-dir   required   directory holding data.yaml + images/ + labels/ (data.yaml's `path` is
                        rewritten to this directory in <out>/data_resolved.yaml, so it works
                        wherever the images were unpacked)
--config     default configs/yolo26n.yaml
--model      default yolo26n.pt
--epochs/--imgsz/--batch/--workers/--seed/--device   override the config
--out        required   run directory
--conf       default 0.25, the operating point for the second metric block
--skip-test  skip the held-out evaluation
```

Outputs in `--out`: `weights/best.pt`, `weights/last.pt`, `results.csv`, `results.svg`/`.png`,
`confusion_matrix*.svg`, `PR_curve*`, plus `metrics_test_map.json` (default conf sweep),
`metrics_test_conf025.json` (operating point) and `summary.json` (args, versions, timings, both
metric blocks per class).

Run it three times, same config, changing only `--data-dir` and `--out`:

```bash
python materialize.py --set deeprescue --source /kaggle/input/deeprescue/train --out /kaggle/working/deeprescue
python materialize.py --set meepsn --source "/kaggle/input/meepsn/INO-YOLO Dataset.yolo26" --out /kaggle/working/meepsn
python materialize.py --set merged --source /kaggle/input/deeprescue/train \
    --source2 "/kaggle/input/meepsn/INO-YOLO Dataset.yolo26" --out /kaggle/working/merged

cd /kaggle/working/repo/experiments/external-datasets-2026-12
for s in deeprescue meepsn merged; do
  python train_yolo26n.py --data-dir /kaggle/working/$s --config configs/yolo26n.yaml \
      --out /kaggle/working/runs/$s --device 0
done
```

Config `configs/yolo26n.yaml`: imgsz 512, 40 epochs, batch 16, AdamW lr0 0.001, cos_lr, patience 12,
mosaic 1.0 with close_mosaic 10, seed 0, deterministic. Keep it identical across the three runs or
the comparison is void. The script was smoke-tested end to end on CPU (2 epochs, 40 images,
imgsz 320): training, both validations, metric extraction and `summary.json` all work, and
ultralytics 8.4.250 writes plots as `.svg` in addition to `.png`, which the copy step handles.

Report back, per set: per-class precision, recall, mAP@50 and mAP@50-95 on the held-out test split,
the confusion matrix, the training curve, and wall-clock time. Compare against the project's current
baseline of drown precision 0.129 and recall 0.439 on its own clips at conf 0.25.

## Evaluation-only material, not to be redistributed

`Z5cc/drowning-detection` ships 91 CVAT XML label files and a script that reconstructs 111 clips by
downloading 82 YouTube videos, but the repository has no licence at all, so it is used for internal
evaluation only: no footage or reconstructed clips go into this repo, and it must not be described
as reusable or openly licensed. The Kaggle mirror `nvbangg/drowning-test` (8 clips, declared MIT)
carries the re-uploader's claim, not the footage's.
