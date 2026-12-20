#!/usr/bin/env python3
"""Rebuild one prepared dataset (images/{split} + labels/{split} + data.yaml) from its raw source.

The split manifests committed next to this script (splits/<set>/{train,val,test}.txt) are the
authority: this script only copies the images they name and writes the YOLO labels, so the exact
split that was audited is the exact split that gets trained on, on any machine.

    # deeprescue (Kaggle, CC0): download and unzip first
    curl -L -o dr.zip "https://www.kaggle.com/api/v1/datasets/download/deeprescue/drowning-dataset"
    unzip -q dr.zip -d /kaggle/input/deeprescue            # -> /kaggle/input/deeprescue/train/
    python materialize.py --set deeprescue --source /kaggle/input/deeprescue/train --out /kaggle/working/deeprescue

    # meepsn (GitHub, MIT repo / CC BY 4.0 dataset), LFS object:
    curl -L -o mp.zip "https://media.githubusercontent.com/media/meepsn/INO-YOLO-drowning-detection/main/dataset/INO-YOLO.Dataset.yolo26.zip"
    unzip -q mp.zip -d /kaggle/input/meepsn                  # -> ".../INO-YOLO Dataset.yolo26"
    python materialize.py --set meepsn --source "/kaggle/input/meepsn/INO-YOLO Dataset.yolo26" --out /kaggle/working/meepsn

    # merged: both sources, one directory
    python materialize.py --set merged --source /kaggle/input/deeprescue/train --source2 "/kaggle/input/meepsn/INO-YOLO Dataset.yolo26" --out /kaggle/working/merged
"""
import argparse, json, os, shutil, sys
from pathlib import Path

NAMES3 = ["drowning", "swimming", "out_of_water"]
DR_MAP = {1: 0, 3: 1, 2: 2}     # deeprescue COCO ids -> class index
DR_DROP = {0, 4}                # Humans (no boxes), underwater_swimmers (96 boxes, dropped)

def deeprescue_labels(src: Path):
    """image file_name -> list of 'cls cx cy w h' strings, from the COCO file."""
    coco = json.load(open(src / "_annotations.coco.json"))
    by_img = {}
    for a in coco["annotations"]:
        by_img.setdefault(a["image_id"], []).append(a)
    out = {}
    for im in coco["images"]:
        W, H = im["width"], im["height"]
        lines = []
        for a in by_img.get(im["id"], []):
            cid = a["category_id"]
            if cid in DR_DROP or cid not in DR_MAP:
                continue
            x, y, w, h = [float(v) for v in a["bbox"]]
            if w <= 0 or h <= 0:
                continue
            x1, y1 = max(0.0, x), max(0.0, y)
            x2, y2 = min(float(W), x + w), min(float(H), y + h)
            if x2 - x1 < 1 or y2 - y1 < 1:
                continue
            lines.append(f"{DR_MAP[cid]} {(x1+x2)/2/W:.6f} {(y1+y2)/2/H:.6f} {(x2-x1)/W:.6f} {(y2-y1)/H:.6f}")
        out[im["file_name"]] = lines
    return out

def meepsn_labels(src: Path):
    """image file_name -> label lines, from the YOLO txt files of the original export.

    The box is clipped to the image and re-normalised exactly as the audit build did, so the
    labels this script writes are byte-identical to the audited ones.
    """
    from PIL import Image
    out = {}
    for split in ("train", "valid", "test"):
        idir = src / split / "images"
        ldir = src / split / "labels"
        if not idir.exists():
            continue
        for p in sorted(idir.iterdir()):
            if p.suffix.lower() not in (".jpg", ".jpeg", ".png"):
                continue
            with Image.open(p) as im:
                W, H = im.size
            lp = ldir / (p.stem + ".txt")
            lines = []
            if lp.exists():
                for line in open(lp):
                    t = line.split()
                    if len(t) != 5:
                        continue
                    c = int(float(t[0])); cx, cy, bw, bh = [float(v) for v in t[1:]]
                    if bw <= 0 or bh <= 0:
                        continue
                    x1, y1 = (cx - bw / 2) * W, (cy - bh / 2) * H
                    x2, y2 = (cx + bw / 2) * W, (cy + bh / 2) * H
                    cx1, cy1 = max(0, x1), max(0, y1)
                    cx2, cy2 = min(W, x2), min(H, y2)
                    if cx2 - cx1 < 1 or cy2 - cy1 < 1:
                        continue
                    lines.append(f"{c} {(cx1+cx2)/2/W:.6f} {(cy1+cy2)/2/H:.6f} {(cx2-cx1)/W:.6f} {(cy2-cy1)/H:.6f}")
            out[p.name] = lines
    return out

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", required=True, choices=["uddd", "deeprescue", "meepsn", "merged"])
    ap.add_argument("--source", required=True, help="deeprescue: the unzipped 'train' dir with _annotations.coco.json; meepsn: the unzipped 'INO-YOLO Dataset.yolo26' dir")
    ap.add_argument("--source2", default=None, help="merged only: the meepsn dir when --source is deeprescue")
    ap.add_argument("--out", required=True)
    ap.add_argument("--manifests", default=None, help="dir holding train.txt/val.txt/test.txt (default: data/<set> next to this script)")
    a = ap.parse_args()

    here = Path(__file__).resolve().parent
    mdir = Path(a.manifests) if a.manifests else here / "splits" / a.set
    out = Path(a.out).resolve()
    src = Path(a.source).resolve()

    pools = []   # (root_dir, {fname: label_lines})
    if a.set == "uddd":
        # UDDD ships images/train + images/val with labels beside them; the manifests pick from both
        labels = {}
        for split in ("train", "val"):
            idir = src / "images" / split
            ldir = src / "labels" / split
            if not idir.exists():
                continue
            for p in sorted(idir.iterdir()):
                if p.suffix.lower() not in (".jpg", ".jpeg", ".png"):
                    continue
                lp = ldir / (p.stem + ".txt")
                lines = [l.strip() for l in open(lp).read().splitlines() if l.strip()] if lp.exists() else []
                labels[p.name] = lines
        pools.append((src, labels))
    if a.set in ("deeprescue", "merged"):
        pools.append((src, deeprescue_labels(src)))
    if a.set == "meepsn":
        pools.append((src, meepsn_labels(src)))
    if a.set == "merged":
        s2 = Path(a.source2).resolve()
        pools.append((s2, meepsn_labels(s2)))

    index = {}
    for root, labels in pools:
        for fname, lines in labels.items():
            # search the usual sub-locations for the image itself
            cands = [root / fname, root / "train" / fname, root / "images" / fname,
                     root / "images" / "train" / fname, root / "images" / "val" / fname,
                     root / "train" / "images" / fname, root / "valid" / "images" / fname,
                     root / "test" / "images" / fname]
            found = next((c for c in cands if c.exists()), None)
            if found:
                index[fname] = (found, lines)

    names = (["drowning", "swimming"] if a.set == "meepsn"
             else ["swimming", "struggling", "drowning"] if a.set == "uddd" else NAMES3)
    total = 0
    for split in ("train", "val", "test"):
        manifest = mdir / f"{split}.txt"
        if not manifest.exists():
            sys.exit(f"missing manifest {manifest}")
        (out / "images" / split).mkdir(parents=True, exist_ok=True)
        (out / "labels" / split).mkdir(parents=True, exist_ok=True)
        n = 0
        for fname in manifest.read_text().splitlines():
            fname = fname.strip()
            if not fname:
                continue
            if fname not in index:
                sys.exit(f"{fname} from {manifest} not found under {src}")
            p, lines = index[fname]
            dst = out / "images" / split / fname
            if not dst.exists():
                os.link(p, dst)
            with open(out / "labels" / split / (Path(fname).stem + ".txt"), "w") as f:
                f.write("\n".join(lines) + ("\n" if lines else ""))
            n += 1
        print(f"{split}: {n} images")
        total += n
    with open(out / "data.yaml", "w") as f:
        f.write(f"train: images/train\nval: images/val\ntest: images/test\nnc: {len(names)}\nnames: {names}\n")
    print(f"{a.set}: {total} images -> {out}")

if __name__ == "__main__":
    main()
