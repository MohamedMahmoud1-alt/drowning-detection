#!/usr/bin/env python3
"""UDDD drowning sweep, 2026-12-21: resolution, schedule, checkpoint selection.

Run as a single cell in the Kaggle notebook, on 2x Tesla T4, ultralytics 8.4.250,
torch 2.11.0+cu130. This is the code that produced the numbers in
results-gpu.md section 7. It is committed verbatim so the numbers can be reproduced.

What it does, in order:
  1. builds the dataset from the committed split manifests (materialize.py, run separately)
  2. trains each configuration from the public drowning checkpoint, full cosine schedule
     with early stopping disabled, and evaluates val only
  3. writes one summary.json per run and appends to sweep_results.jsonl

Nothing here touches the test split. The test pass for the chosen configuration is a
separate script, run once per fixed configuration.
"""
import json, time
from pathlib import Path
from ultralytics import YOLO

W = Path("/kaggle/working")
RUNS = W / "runs"
UDDD = W / "uddd"
VAL_YAML = W / "uddd_val.yaml"
TEST_YAML = W / "uddd_test.yaml"
RESULTS = W / "sweep_results.jsonl"
CKPT = W / "ckpts" / "yolo8s_drowning_detect.pt"

# the audited config, from experiments/external-datasets-2026-12/configs/yolo26n.yaml
BASE = dict(imgsz=512, epochs=40, batch=16, optimizer="AdamW", lr0=0.001, lrf=0.01,
            weight_decay=0.0005, warmup_epochs=3.0, cos_lr=True, patience=12, mosaic=1.0,
            close_mosaic=10, fliplr=0.5, hsv_s=0.7, hsv_v=0.4, seed=0, deterministic=True, workers=4)


def block(res):
    b = res.box
    names = res.names
    per = {}
    for i, c in enumerate(b.ap_class_index):
        cn = names[int(c)] if not isinstance(c, str) else c
        per[cn] = {"p": round(float(b.p[i]), 4), "r": round(float(b.r[i]), 4),
                   "mAP50": round(float(b.ap50[i]), 4), "mAP50_95": round(float(b.ap[i]), 4)}
    return per


def ev(weights, yaml, imgsz, conf=None, aug=False):
    m = YOLO(str(weights))
    kw = dict(data=str(yaml), split="val", imgsz=imgsz, device="0,1", plots=False,
              verbose=False, augment=aug)
    if conf:
        kw["conf"] = conf
    return block(m.val(**kw))


def run2(name, ov, do_test=False, device="0,1"):
    """Train one configuration. Early stopping is disabled by setting patience to the
    epoch count, so every run sees the full cosine schedule. The reported checkpoint is
    chosen on val, between best.pt and last.pt, by drowning mAP50-95."""
    out = RUNS / name
    summ = out / "summary.json"
    if summ.exists():
        print("SKIP", name, flush=True)
        return json.load(open(summ))
    hp = dict(BASE)
    hp.update(ov)
    hp["patience"] = hp["epochs"]
    print("\n===== RUN2", name, hp, flush=True)
    t0 = time.time()
    model = YOLO(str(CKPT))
    model.train(data=str(VAL_YAML), project=str(RUNS), name=name, exist_ok=True,
                plots=True, val=True, verbose=True, device=device, **hp)
    secs = round(time.time() - t0, 1)
    rd = Path(model.trainer.save_dir)
    res = {"name": name,
           "protocol": "full cosine schedule, early stopping disabled, checkpoint chosen on val",
           "hyperparameters": hp, "device": device, "train_seconds": secs}
    res["val_best"] = ev(rd / "weights" / "best.pt", VAL_YAML, hp["imgsz"])
    res["val_last"] = ev(rd / "weights" / "last.pt", VAL_YAML, hp["imgsz"])
    if do_test:
        res["test_last"] = ev(rd / "weights" / "last.pt", TEST_YAML, hp["imgsz"])
        res["test_last_conf025"] = ev(rd / "weights" / "last.pt", TEST_YAML, hp["imgsz"], conf=0.25)
        res["test_best"] = ev(rd / "weights" / "best.pt", TEST_YAML, hp["imgsz"])
    json.dump(res, open(summ, "w"), indent=1)
    with open(RESULTS, "a") as f:
        f.write(json.dumps(res) + "\n")
    dl = res["val_last"].get("drowning", {})
    print(f"RESULT2 {name} val_last_drowning mAP50 {dl.get('mAP50')} "
          f"mAP50-95 {dl.get('mAP50_95')} R {dl.get('r')} | {secs}s | "
          f"{hp['imgsz']}px {hp['epochs']}ep", flush=True)
    return res


if __name__ == "__main__":
    QUEUE3 = [
        ("p512_40", dict(imgsz=512, epochs=40, batch=16), False),
        ("p640_40", dict(imgsz=640, epochs=40, batch=16), False),
        ("p960_40", dict(imgsz=960, epochs=40, batch=16), False),
    ]
    for name, ov, test in QUEUE3:
        try:
            run2(name, ov, do_test=test)
        except Exception as e:
            print("RUN2 FAILED", name, repr(e), flush=True)
    print("QUEUE3 DONE", flush=True)
