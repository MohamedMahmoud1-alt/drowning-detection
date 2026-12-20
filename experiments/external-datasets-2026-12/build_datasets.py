"""Rebuild the deeprescue/meepsn/merged manifests and splits from the raw downloads.

This is the audit build: it recomputes the near-duplicate grouping from scratch and
writes `build_summary.json`. `materialize.py` is the cheap deterministic path that
reproduces the committed manifests without re-deriving them, and is what the training
run uses. Run this only when the manifests themselves need regenerating.

    python build_datasets.py --deeprescue /kaggle/input/deeprescue/train \
        --meepsn "/kaggle/input/meepsn/INO-YOLO Dataset.yolo26" --build ./build
"""
import argparse, json, os, re, collections, random, pickle
from PIL import Image

ap = argparse.ArgumentParser(description="Rebuild the external-dataset manifests and splits.")
ap.add_argument("--deeprescue", default=os.environ.get("DEEPRESCUE_SRC", "/downloads/drowning-data/deeprescue/train"),
                help="the unzipped deeprescue 'train' dir, holding _annotations.coco.json")
ap.add_argument("--meepsn", default=os.environ.get("MEEPSN_SRC", "/downloads/drowning-data/meepsn/INO-YOLO Dataset.yolo26"),
                help="the unzipped meepsn 'INO-YOLO Dataset.yolo26' dir")
ap.add_argument("--build", default=os.environ.get("BUILD_DIR", "/downloads/drowning-data/build"),
                help="output directory for the manifests, the sets and build_summary.json")
args = ap.parse_args()

DR_SRC = args.deeprescue
MP_SRC = args.meepsn
BUILD = args.build
os.makedirs(BUILD, exist_ok=True)
NAMES3 = ["drowning", "swimming", "out_of_water"]

def fname_key(fn, ds):
    b = fn.split(".rf.")[0]
    b = re.sub(r"\.(jpg|jpeg|png)$", "", b)
    b = re.sub(r"(_jpg|_jpeg|_png)$", "", b)
    b = re.sub(r"[-\s]+\d+$", "", b)
    b = re.sub(r"\(\d+\)$", "", b)
    return ds + ":" + b.strip("-_ ").lower()

def dhash16(p):
    with Image.open(p) as im:
        g = im.convert("L").resize((17, 16), Image.BILINEAR)
        px = list(g.getdata())
    v = 0; i = 0
    for r in range(16):
        row = px[r*17:(r+1)*17]
        for c in range(16):
            if row[c] > row[c+1]: v |= 1 << i
            i += 1
    return v

records = []   # dict(ds, path, fname, W, H, boxes=[(cls, cx,cy,w,h)], key)
DR_MAP = {1: 0, 3: 1, 2: 2}
DR_DROP = {0, 4}

# ---- deeprescue (COCO) ----
coco = json.load(open(os.path.join(DR_SRC, "_annotations.coco.json")))
by_img = collections.defaultdict(list)
for a in coco["annotations"]: by_img[a["image_id"]].append(a)
dr_fixed = dr_dropped = dr_clipped = 0
for im in coco["images"]:
    boxes = []
    for a in by_img[im["id"]]:
        cid = a["category_id"]
        if cid in DR_DROP or cid not in DR_MAP: dr_dropped += 1; continue
        bb = a["bbox"]
        if not all(isinstance(v, (int, float)) for v in bb): dr_fixed += 1
        x, y, w, h = [float(v) for v in bb]
        if w <= 0 or h <= 0: dr_dropped += 1; continue
        W, H = im["width"], im["height"]
        cx1, cy1 = max(0.0, x), max(0.0, y)
        cx2, cy2 = min(float(W), x + w), min(float(H), y + h)
        if cx2 - cx1 < 1 or cy2 - cy1 < 1: dr_dropped += 1; continue
        if (cx1, cy1, cx2, cy2) != (x, y, x + w, y + h): dr_clipped += 1
        boxes.append((DR_MAP[cid], (cx1+cx2)/2/W, (cy1+cy2)/2/H, (cx2-cx1)/W, (cy2-cy1)/H))
    records.append(dict(ds="deeprescue", path=os.path.join(DR_SRC, im["file_name"]),
                        fname=im["file_name"], key=fname_key(im["file_name"], "deeprescue"), boxes=boxes))

# ---- meepsn (YOLO txt) ----
mp_fixed = mp_dropped = mp_clipped = mp_empty = 0
for split in ("train", "valid", "test"):
    idir = f"{MP_SRC}/{split}/images"; ldir = f"{MP_SRC}/{split}/labels"
    for fn in sorted(os.listdir(idir)):
        if not fn.lower().endswith((".jpg", ".jpeg", ".png")): continue
        p = os.path.join(idir, fn)
        with Image.open(p) as im: W, H = im.size
        lp = os.path.join(ldir, os.path.splitext(fn)[0] + ".txt")
        boxes = []
        if os.path.exists(lp):
            for line in open(lp):
                p5 = line.split()
                if len(p5) != 5: mp_dropped += 1; continue
                c = int(float(p5[0])); cx, cy, bw, bh = [float(v) for v in p5[1:]]
                if bw <= 0 or bh <= 0: mp_dropped += 1; continue
                x1, y1 = (cx-bw/2)*W, (cy-bh/2)*H
                x2, y2 = (cx+bw/2)*W, (cy+bh/2)*H
                cx1, cy1, cx2, cy2 = max(0, x1), max(0, y1), min(W, x2), min(H, y2)
                if cx2-cx1 < 1 or cy2-cy1 < 1: mp_dropped += 1; continue
                if (cx1, cy1, cx2, cy2) != (x1, y1, x2, y2): mp_clipped += 1
                boxes.append((c, (cx1+cx2)/2/W, (cy1+cy2)/2/H, (cx2-cx1)/W, (cy2-cy1)/H))
        else: mp_empty += 1
        records.append(dict(ds="meepsn", path=p, fname=fn, key=fname_key(fn, "meepsn"), boxes=boxes))

print("records: deeprescue", sum(1 for r in records if r["ds"]=="deeprescue"),
      "meepsn", sum(1 for r in records if r["ds"]=="meepsn"))
print("deeprescue fixes:", dr_fixed, "dropped:", dr_dropped, "clipped:", dr_clipped)
print("meepsn dropped:", mp_dropped, "clipped:", mp_clipped, "missing label files:", mp_empty)

# ---- hashes ----
cache = os.path.join(BUILD, "dhash16_all.pkl")
H = pickle.load(open(cache, "rb")) if os.path.exists(cache) else {}
if len(H) < len(records):
    H = {}
    for r in records:
        try: H[r["path"]] = dhash16(r["path"])
        except Exception: pass
    pickle.dump(H, open(cache, "wb"))
print("hashed:", len(H))

# ---- union-find ----
parent = {}
def find(x):
    parent.setdefault(x, x)
    while parent[x] != x:
        parent[x] = parent[parent[x]]; x = parent[x]
    return x
def union(a, b):
    ra, rb = find(a), find(b)
    if ra != rb: parent[rb] = ra

for r in records: find(r["path"])
bykey = collections.defaultdict(list)
for r in records: bykey[r["key"]].append(r["path"])
for k, paths in bykey.items():
    for x in paths[1:]: union(paths[0], x)
n_keys = len(bykey)
buckets = collections.defaultdict(list)
for p, h in H.items(): buckets[h >> 232].append((p, h))
def pairs_at(th):
    out = []
    for b, items in buckets.items():
        for x in range(len(items)):
            for y in range(x+1, len(items)):
                if bin(items[x][1] ^ items[y][1]).count("1") <= th:
                    out.append((items[x][0], items[y][0]))
    return out
P2 = pairs_at(2); P4 = pairs_at(4)
for a, b in P2: union(a, b)
cross_ds = sum(1 for a, b in P2 if a.startswith(DR_SRC) != b.startswith(DR_SRC))
print("filename keys:", n_keys, "near-dup links(<=2):", len(P2), "of which cross-dataset:", cross_ds)
groups = collections.defaultdict(list)
for r in records: groups[find(r["path"])].append(r["path"])
gsz = sorted((len(v) for v in groups.values()), reverse=True)
print("groups:", len(groups), "largest:", gsz[:6])

# ---- stratified split by group, per dataset class totals ----
cls_of = {}
for r in records:
    c = collections.Counter(b[0] for b in r["boxes"])
    cls_of[r["path"]] = c
grp_cls = collections.defaultdict(collections.Counter)
for r in records: grp_cls[find(r["path"])].update(cls_of[r["path"]])
cls_total = collections.Counter()
for g, c in grp_cls.items(): cls_total.update(c)
tot = len(records)
target = {"train": 0.70, "val": 0.15, "test": 0.15}
counts = {s: 0 for s in target}; cc = {s: collections.Counter() for s in target}
gkeys = sorted(groups.keys(), key=lambda g: -len(groups[g]))
random.seed(1337); random.shuffle(gkeys); gkeys.sort(key=lambda g: -len(groups[g]))
assign = {}
for g in gkeys:
    best, best_score = None, -1e18
    for s in target:
        need = (target[s]*tot - counts[s])/tot
        for c, n in cls_total.items():
            need += 0.35 * (target[s]*n - cc[s][c]) / max(1, n)
        if need > best_score: best, best_score = s, need
    assign[g] = best; counts[best] += len(groups[g]); cc[best].update(grp_cls[g])
split_of = {r["path"]: assign[find(r["path"])] for r in records}
resid = {th: sum(1 for a, b in P if split_of[a] != split_of[b]) for th, P in ((2, P2), (4, P4))}
print("split images:", counts, "| class boxes:", {s: dict(c) for s, c in cc.items()})
print("residual cross-split near-dups:", resid)

# ---- write the three sets ----
def write_set(name, names, keep_ds, mapf):
    OUT = f"{BUILD}/{name}"
    for split in ("train", "val", "test"):
        os.makedirs(f"{OUT}/images/{split}", exist_ok=True)
        os.makedirs(f"{OUT}/labels/{split}", exist_ok=True)
    written = collections.Counter(); boxed = collections.Counter()
    per_cls = collections.defaultdict(collections.Counter)
    manifests = collections.defaultdict(list)
    for r in records:
        if r["ds"] not in keep_ds: continue
        split = split_of[r["path"]]
        out_name = r["fname"] if r["ds"] == "deeprescue" else r["fname"]
        dst = f"{OUT}/images/{split}/{out_name}"
        if not os.path.exists(dst):
            try: os.link(r["path"], dst)
            except OSError: os.symlink(r["path"], dst)
        lines = []
        for c, cx, cy, bw, bh in r["boxes"]:
            nc = mapf(c)
            if nc is None: continue
            lines.append(f"{nc} {cx:.6f} {cy:.6f} {bw:.6f} {bh:.6f}")
            per_cls[split][names[nc]] += 1; boxed[split] += 1
        stem = os.path.splitext(out_name)[0]
        with open(f"{OUT}/labels/{split}/{stem}.txt", "w") as f:
            f.write("\n".join(lines) + ("\n" if lines else ""))
        written[split] += 1; manifests[split].append(out_name)
    for s, lst in manifests.items():
        with open(f"{OUT}/{s}.txt", "w") as f: f.write("\n".join(sorted(lst)) + "\n")
    with open(f"{OUT}/data.yaml", "w") as f:
        f.write(f"path: {OUT}\ntrain: images/train\nval: images/val\ntest: images/test\nnc: {len(names)}\nnames: {names}\n")
    print(f"[{name}] images={dict(written)} boxes={dict(boxed)} classes={ {k: dict(v) for k, v in per_cls.items()} }")
    return {"images": dict(written), "boxes": dict(boxed), "classes_per_split": {k: dict(v) for k, v in per_cls.items()}}

rep = {}
rep["deeprescue"] = write_set("deeprescue_yolo", NAMES3, {"deeprescue"}, lambda c: c)
rep["meepsn"] = write_set("meepsn_yolo", ["drowning", "swimming"], {"meepsn"}, lambda c: c)
rep["merged"] = write_set("merged_yolo", NAMES3, {"deeprescue", "meepsn"}, lambda c: c)

summary = {
  "grouping": "union of (a) source clip/photo key parsed from the filename with the trailing frame index stripped, scoped per dataset, and (b) 256-bit dHash near-duplicate links at hamming<=2 computed across both datasets; splits assigned per group so no source clip and no near-duplicate pair straddles train/val/test, in any of the three sets",
  "records": len(records), "filename_keys": n_keys, "groups": len(groups),
  "near_dup_links_le2": len(P2), "near_dup_links_le4": len(P4), "cross_dataset_links_le2": cross_ds,
  "split_images": counts, "split_class_boxes": {s: dict(c) for s, c in cc.items()},
  "residual_cross_split_near_dups": resid,
  "deeprescue_fixes": {"string_coord_annotations": dr_fixed, "dropped_boxes": dr_dropped, "boxes_clipped": dr_clipped},
  "meepsn_fixes": {"dropped_boxes": mp_dropped, "boxes_clipped": mp_clipped, "missing_label_files": mp_empty},
  "sets": rep,
}
json.dump(summary, open(f"{BUILD}/build_summary.json", "w"), indent=1)
print("done")
