# External drowning datasets, cleaned and split

Two public drowning-detection datasets, cleaned, grouped so that no source clip and no
near-duplicate pair straddles train/val/test, and converted to one YOLO class space so the same
YOLO26n configuration can be trained on each and on their union.

The point is a cross-dataset answer to one question: does a detector trained on public drowning
data do better than the project's own baseline (drown precision 0.129, recall 0.439 on the project's
clips), and does any of it transfer to the 62 source videos?

| set | images | train / val / test | boxes | classes |
| --- | --- | --- | --- | --- |
| `deeprescue` | 9,990 | 6,745 / 1,569 / 1,676 | 18,369 | drowning, swimming, out_of_water |
| `meepsn` | 2,000 | 970 / 602 / 428 | 2,650 | drowning, swimming |
| `merged` | 11,990 | 7,715 / 2,171 / 2,104 | 21,019 | drowning, swimming, out_of_water |

Images are **not** committed: 12k JPEGs would bloat the repo past a sensible size and both sources
are public. What is committed is everything needed to rebuild the exact audited split byte for
byte: the split manifests, the builder, and a materializer that takes the raw download and
reproduces `images/{split}` and `labels/{split}`.

## Reproduce

```bash
# 1. raw sources
curl -L -o dr.zip "https://www.kaggle.com/api/v1/datasets/download/deeprescue/drowning-dataset"
unzip -q dr.zip -d /kaggle/input/deeprescue            # -> /kaggle/input/deeprescue/train/

curl -L -o mp.zip "https://media.githubusercontent.com/media/meepsn/INO-YOLO-drowning-detection/main/dataset/INO-YOLO.Dataset.yolo26.zip"
unzip -q mp.zip -d /kaggle/input/meepsn                # -> "/kaggle/input/meepsn/INO-YOLO Dataset.yolo26"

# 2. rebuild one prepared set from the committed manifests
python materialize.py --set deeprescue --source /kaggle/input/deeprescue/train --out /kaggle/working/deeprescue
python materialize.py --set meepsn --source "/kaggle/input/meepsn/INO-YOLO Dataset.yolo26" --out /kaggle/working/meepsn
python materialize.py --set merged --source /kaggle/input/deeprescue/train \
    --source2 "/kaggle/input/meepsn/INO-YOLO Dataset.yolo26" --out /kaggle/working/merged

# 3. train and evaluate the same configuration on each
python train_yolo26n.py --data-dir /kaggle/working/deeprescue --config configs/yolo26n.yaml \
    --out /kaggle/working/runs/deeprescue --device 0
```

`build_datasets.py` regenerates the manifests from the raw sources (it recomputes the near-duplicate
grouping); `materialize.py` is the cheap deterministic path and is what the training run uses.

## What was changed in the source data

- **deeprescue** ships one flat `train/` directory and no split. The audit build fixed 168
  annotations whose box coordinates were strings, dropped the 96 `underwater_swimmers` boxes and the
  empty `Humans` category so the label space is the three classes above, clipped 7 boxes to the
  image, and kept 95 background images with empty label files.
- **meepsn** ships a random Roboflow split whose frames leak across train/valid/test: 2,906
  near-duplicate pairs straddle its own split. The split was rebuilt from scratch; its labels
  themselves were clean (0 malformed, 0 empty, 0 unreadable).
- **both**: the two sets share 44 near-duplicate image pairs at dHash hamming ≤ 2, so they draw on
  overlapping footage. In `merged` those images are grouped together, which is why merged is 11,990
  images and not a simple sum of two independent splits.

`reports/integrity.md` has the full audit; `reports/build_summary.json` has the machine-readable
version.

## License and provenance

| source | code/licence of the repo | dataset licence | note |
| --- | --- | --- | --- |
| [deeprescue/drowning-dataset](https://www.kaggle.com/datasets/deeprescue/drowning-dataset) | n/a (Kaggle dataset) | CC0 (declared by uploader) | a Roboflow Universe export; images are footage frames the uploader marked CC0 |
| [meepsn/INO-YOLO-drowning-detection](https://github.com/meepsn/INO-YOLO-drowning-detection) | MIT | CC BY 4.0 (declared in the export's `data.yaml`) | attribution required when reused |

Z5cc/drowning-detection (video) is used for evaluation only and is not redistributed here; see
`docs/TRAINING-HANDOFF.md`.
