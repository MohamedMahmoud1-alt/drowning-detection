#!/usr/bin/env python3
"""Rebuild the UDDD split with a real gap between training and test (2026-12-21).

The committed split (experiments/external-datasets-2026-12/materialize.py) gives each class's
buffer zone to train, which leaves the last training frame and the first test frame adjacent:
drowning train ends at frame 67,812 and test starts at 67,813, one frame, 33 ms at 30 fps.
Every number measured on that split is an upper bound.

This script rebuilds the split from the same frame inventory with the buffer zones dropped
rather than assigned. Per class, frames are sorted by index and:
  train = every frame up to the 70th percentile
  val   = the 70-85th percentile band, trimmed by GAP_VAL frames on each side
  test  = every frame more than GAP_TEST frames after the validation band ends
Anything else (the buffer zones themselves) belongs to no split.

Run it in the Kaggle notebook where /kaggle/working/uddd holds the materialised dataset.
The manifests it produced are committed under splits/gap150/ and the numbers it led to are in
results-gpu.md section 7 and docs/uddd-gap150-2026-12-21.md.
"""
import json
import re
from pathlib import Path

import yaml

UDDD = Path("/kaggle/working/uddd")
OUT = Path("/kaggle/working/split_gap150")
GAP_TEST = 150  # frames between the last training frame and the first test frame
GAP_VAL = 60    # frames trimmed off each side of the validation band


def cls_of(n):
    # the pool footage is four contiguous takes: swimming, then struggling, then drowning
    return 0 if n <= 60000 else (1 if n < 65800 else 2)


def main():
    files = {}
    for s in ("train", "val", "test"):
        for p in (UDDD / "images" / s).iterdir():
            if p.suffix.lower() in (".jpg", ".jpeg", ".png"):
                files[p.name] = str(p)
    recs = sorted((int(re.sub(r"\D", "", f)), f) for f in files)
    by = {}
    for n, f in recs:
        by.setdefault(cls_of(n), []).append((n, f))
    split = {}
    for c, rs in by.items():
        rs.sort()
        t1 = rs[int(0.70 * len(rs)) - 1][0]
        t2 = rs[int(0.85 * len(rs)) - 1][0]
        for n, f in rs:
            if n > t2 + GAP_TEST:
                split[f] = "test"
            elif t1 + GAP_VAL < n < t2 - GAP_VAL:
                split[f] = "val"
            elif n <= t1:
                split[f] = "train"
    OUT.mkdir(exist_ok=True)
    counts = {}
    for s in ("train", "val", "test"):
        lst = sorted(files[f] for f, sp in split.items() if sp == s)
        (OUT / (s + ".txt")).write_text("\n".join(lst) + "\n")
        counts[s] = len(lst)
    d = {"path": str(UDDD), "train": str(OUT / "train.txt"), "val": str(OUT / "val.txt"),
         "test": str(OUT / "test.txt"), "nc": 3, "names": ["swimming", "struggling", "drowning"]}
    yaml.safe_dump(d, open(OUT / "data.yaml", "w"), sort_keys=False)
    d2 = dict(d)
    d2["val"] = str(OUT / "test.txt")
    yaml.safe_dump(d2, open(OUT / "data_test.yaml", "w"), sort_keys=False)
    print(json.dumps(counts))
    for c, name in ((0, "swimming"), (1, "struggling"), (2, "drowning")):
        tr = sorted(n for n, f in by[c] if split.get(f) == "train")
        va = sorted(n for n, f in by[c] if split.get(f) == "val")
        te = sorted(n for n, f in by[c] if split.get(f) == "test")
        print(name, "train", tr[0], tr[-1], len(tr), "val", va[0], va[-1], len(va),
              "test", te[0], te[-1], len(te), "gap", te[0] - tr[-1])


if __name__ == "__main__":
    main()
