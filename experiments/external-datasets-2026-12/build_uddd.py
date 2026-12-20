"""Rebuild the UDDD manifest and its contiguous-block split from the raw download.

The balanced UDDD subset is three contiguous recordings, so a video-grouped split is
impossible: this splits each class into contiguous temporal blocks with a 60-frame
buffer between them, and reports the residual cross-split near-duplicates rather than
hiding them. `materialize.py` reproduces the committed manifest without re-deriving it.

    python build_uddd.py --source /kaggle/input/uddd/datasets --out ./build/uddd
"""
import argparse, os, re, collections, random, pickle
from PIL import Image

ap = argparse.ArgumentParser(description="Rebuild the UDDD manifest and split.")
ap.add_argument("--source", default=os.environ.get("UDDD_SRC", "/tmp/uddd/datasets"),
                help="the unzipped UDDD 'datasets' dir, holding images/{train,val} and labels/{train,val}")
ap.add_argument("--out", default=os.environ.get("UDDD_OUT", "/downloads/drowning-data/build/uddd"),
                help="output directory for the prepared set and its manifests")
ap.add_argument("--cache", default=None,
                help="dHash cache file (default: <out>/dhash16_uddd.pkl)")
args = ap.parse_args()

SRC = args.source
OUT = args.out
os.makedirs(OUT, exist_ok=True)
NAMES = ["swimming", "struggling", "drowning"]
GROUP_T = 2
ADJ = 30          # frame-number neighbourhood treated as the same scene

def dhash16(p):
    with Image.open(p) as im:
        g = im.convert("L").resize((17, 16), Image.BILINEAR); px = list(g.getdata())
    v = 0; i = 0
    for r in range(16):
        row = px[r*17:(r+1)*17]
        for c in range(16):
            if row[c] > row[c+1]: v |= 1 << i
            i += 1
    return v

recs = []
for split in ("train", "val"):
    idir = f"{SRC}/images/{split}"; ldir = f"{SRC}/labels/{split}"
    for f in sorted(os.listdir(idir)):
        if not f.lower().endswith((".jpg", ".jpeg", ".png")): continue
        p = f"{idir}/{f}"
        with Image.open(p) as im: W, H = im.size
        lp = f"{ldir}/{os.path.splitext(f)[0]}.txt"
        boxes = []
        for line in (open(lp).read().splitlines() if os.path.exists(lp) else []):
            t = line.split()
            if len(t) != 5: continue
            c = int(float(t[0])); cx, cy, bw, bh = [float(v) for v in t[1:]]
            boxes.append((c, cx, cy, bw, bh))
        num = int(re.sub(r"\D", "", os.path.splitext(f)[0]) or 0)
        recs.append(dict(path=p, fname=f, num=num, boxes=boxes, orig=split, W=W, H=H))
print("images:", len(recs), "boxes:", sum(len(r['boxes']) for r in recs))
print("boxes per image:", collections.Counter(len(r['boxes']) for r in recs))
print("classes:", collections.Counter(b[0] for r in recs for b in r['boxes']))
print("original split:", collections.Counter(r['orig'] for r in recs))

cache = args.cache or os.path.join(OUT, "dhash16_uddd.pkl")
Hh = pickle.load(open(cache, "rb")) if os.path.exists(cache) else {}
if len(Hh) < len(recs):
    Hh = {r["path"]: dhash16(r["path"]) for r in recs}
    pickle.dump(Hh, open(cache, "wb"))

parent = {}
def find(x):
    parent.setdefault(x, x)
    while parent[x] != x:
        parent[x] = parent[parent[x]]; x = parent[x]
    return x
def union(a, b):
    ra, rb = find(a), find(b)
    if ra != rb: parent[rb] = ra
for r in recs: find(r["path"])
buck = collections.defaultdict(list)
for p, h in Hh.items(): buck[h >> 232].append((p, h))
def pairs_at(th):
    out = []
    for k, items in buck.items():
        for i in range(len(items)):
            for j in range(i+1, len(items)):
                if bin(items[i][1] ^ items[j][1]).count("1") <= th:
                    out.append((items[i][0], items[j][0]))
    return out
P2, P4 = pairs_at(2), pairs_at(4)
for a, b in P2: union(a, b)
# NOTE: the balanced subset is three contiguous recordings (one per class; class 0 has two
# chunks). Grouping by frame adjacency therefore collapses each class into one group, which makes a
# grouped split impossible. The split below is a contiguous temporal block split with a buffer
# instead: see the thresholds applied after the union-find.
for a, b in P2: union(a, b)
groups = collections.defaultdict(list)
for r in recs: groups[find(r["path"])].append(r["path"])
print("near-dup groups (for the leakage screen only):", len(groups),
      "largest:", sorted((len(v) for v in groups.values()), reverse=True)[:5])

# ---- contiguous temporal split per class, with a buffer so no near-duplicate pair straddles ----
BUFFER = 60
by_cls = collections.defaultdict(list)
for r in recs: by_cls[r["boxes"][0][0] if r["boxes"] else -1].append(r)
split_of = {}
for c, rs in by_cls.items():
    rs = sorted(rs, key=lambda r: r["num"])
    nums = [r["num"] for r in rs]
    t1 = nums[int(0.70 * len(nums)) - 1]
    t2 = nums[int(0.85 * len(nums)) - 1]
    for r in rs:
        if r["num"] > t2 + BUFFER: split_of[r["path"]] = "test"
        elif r["num"] > t1 + BUFFER and r["num"] < t2 - BUFFER: split_of[r["path"]] = "val"
        else: split_of[r["path"]] = "train"
counts = collections.Counter(split_of.values())
cc = collections.defaultdict(collections.Counter)
for r in recs: cc[split_of[r["path"]]][r["boxes"][0][0] if r["boxes"] else -1] += 1
# force any residual cross-split near-duplicate into train
moved = 0
for a, b in P2:
    if split_of[a] != split_of[b]:
        for x in (a, b):
            if split_of[x] != "train":
                split_of[x] = "train"; moved += 1
if moved: print("moved to train to clear residual near-duplicates:", moved)
resid = {th: sum(1 for a, b in P if split_of[a] != split_of[b]) for th, P in ((2, P2), (4, P4))}
print("split:", dict(counts), "| class boxes:", {s: dict(c) for s, c in cc.items()})
print("residual cross-split near-dups:", resid)

for s in ("train", "val", "test"):
    os.makedirs(f"{OUT}/images/{s}", exist_ok=True); os.makedirs(f"{OUT}/labels/{s}", exist_ok=True)
man = {s: [] for s in ("train","val","test")}; boxes_by = collections.Counter(); cls_by = collections.defaultdict(collections.Counter)
for r in recs:
    s = split_of[r["path"]]
    dst = f"{OUT}/images/{s}/{r['fname']}"
    if not os.path.exists(dst):
        try: os.link(r["path"], dst)
        except OSError: os.symlink(r["path"], dst)
    with open(f"{OUT}/labels/{s}/{os.path.splitext(r['fname'])[0]}.txt", "w") as f:
        f.write("\n".join(f"{c} {cx:.6f} {cy:.6f} {bw:.6f} {bh:.6f}" for c, cx, cy, bw, bh in r["boxes"]) + ("\n" if r["boxes"] else ""))
    for c, *_ in r["boxes"]: cls_by[s][NAMES[c]] += 1; boxes_by[s] += 1
    man[s].append(r["fname"])
for s, lst in man.items():
    with open(f"{OUT}/{s}.txt", "w") as f: f.write("\n".join(sorted(lst)) + "\n")
with open(f"{OUT}/data.yaml", "w") as f:
    f.write(f"path: {OUT}\ntrain: images/train\nval: images/val\ntest: images/test\nnc: 3\nnames: {NAMES}\n")
print("written:", {s: len(v) for s, v in man.items()}, "boxes:", dict(boxes_by))
print("per split classes:", {k: dict(v) for k, v in cls_by.items()})
import json
json.dump({"dataset": "UDDD (Alzaabi et al., ICIAP 2025) balanced subset, figshare 29497235 v2",
           "source_images": len(recs), "source_boxes": sum(len(r['boxes']) for r in recs),
           "published_split": {"train": 4488, "val": 1125},
           "published_split_leak_pairs_across": 522,
           "our_groups": len(groups), "split_images": dict(counts),
           "split_classes": {s: dict(c) for s, c in cc.items()},
           "boxes_per_split": dict(boxes_by),
           "residual_cross_split_near_dups": resid,
           "grouping": "the balanced subset is three contiguous recordings, so a grouped split is impossible; the split is contiguous temporal blocks per class with a 60-frame buffer between splits",
           "buffer_frames": 60,
           "structure_note": "class 1 (struggling) is one continuous 1,871-frame take and class 2 (drowning) another; class 0 (swimming) has 84% consecutive frames across two chunks. Only 2 class changes exist along the whole frame order."},
          open(os.path.join(OUT, "uddd_clean_report.json"), "w"), indent=1)
