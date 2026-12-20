#!/usr/bin/env python3
"""Train YOLO26n on one cleaned external drowning dataset and report held-out metrics.

Same script and same hyperparameters for every dataset, so the numbers compare.

Ultralytics is NOT installed by this script. Install it first:
    pip install ultralytics
(ultralytics pulls torch, torchvision and opencv-headless itself).

Examples
    python train_yolo26n.py --data-dir /kaggle/working/deeprescue --config configs/yolo26n.yaml \
        --epochs 40 --imgsz 512 --batch 16 --out runs/deeprescue
    python train_yolo26n.py --data-dir /kaggle/working/meepsn --config configs/yolo26n.yaml \
        --out /kaggle/working/runs/meepsn --device 0

Outputs, in --out:
    weights/best.pt, weights/last.pt, results.csv, results.png, confusion_matrix.png,
    confusion_matrix_normalized.png, PR_curve.png, F1_curve.png
    metrics_test_conf025.json   per-class P/R/mAP50 at the 0.25 confidence operating point
    metrics_test_map.json       per-class mAP50 / mAP50-95 at the default sweep
    summary.json                args, versions, timings, both metric blocks
"""
import argparse, json, os, shutil, sys, time
from pathlib import Path

import yaml


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--data-dir", required=True,
                   help="directory holding data.yaml, images/{train,val,test} and labels/{train,val,test}")
    p.add_argument("--config", default="configs/yolo26n.yaml", help="hyperparameter yaml")
    p.add_argument("--model", default="yolo26n.pt", help="starting weights (yolo26n.pt downloads if absent)")
    p.add_argument("--epochs", type=int, default=None)
    p.add_argument("--imgsz", type=int, default=None)
    p.add_argument("--batch", type=int, default=None)
    p.add_argument("--device", default=None, help="0 for the first GPU, cpu for CPU")
    p.add_argument("--workers", type=int, default=None)
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--out", required=True, help="run directory")
    p.add_argument("--name", default=None, help="run name recorded in summary.json")
    p.add_argument("--conf", type=float, default=0.25, help="operating-point confidence for the extra report")
    p.add_argument("--skip-test", action="store_true")
    return p.parse_args()


def main():
    a = parse_args()
    cfg = {}
    if a.config and os.path.exists(a.config):
        cfg = yaml.safe_load(open(a.config)) or {}
    data_dir = Path(a.data_dir).resolve()
    src_yaml = data_dir / "data.yaml"
    if not src_yaml.exists():
        sys.exit(f"no data.yaml in {data_dir}")

    # ultralytics resolves split paths against the yaml's `path` key; pin it to this directory
    # so the same manifest works wherever the images were unpacked (local box, Kaggle, Colab).
    d = yaml.safe_load(open(src_yaml))
    d["path"] = str(data_dir)
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    resolved = out / "data_resolved.yaml"
    yaml.safe_dump(d, open(resolved, "w"), sort_keys=False)

    from ultralytics import YOLO
    import ultralytics, torch

    hp = dict(
        imgsz=a.imgsz or cfg.get("imgsz", 512),
        epochs=a.epochs or cfg.get("epochs", 40),
        batch=a.batch or cfg.get("batch", 16),
        optimizer=cfg.get("optimizer", "AdamW"),
        lr0=cfg.get("lr0", 0.001),
        lrf=cfg.get("lrf", 0.01),
        weight_decay=cfg.get("weight_decay", 0.0005),
        warmup_epochs=cfg.get("warmup_epochs", 3.0),
        cos_lr=cfg.get("cos_lr", True),
        patience=cfg.get("patience", 12),
        mosaic=cfg.get("mosaic", 1.0),
        close_mosaic=cfg.get("close_mosaic", 10),
        fliplr=cfg.get("fliplr", 0.5),
        hsv_s=cfg.get("hsv_s", 0.7),
        hsv_v=cfg.get("hsv_v", 0.4),
        seed=a.seed or cfg.get("seed", 0),
        deterministic=cfg.get("deterministic", True),
        workers=a.workers if a.workers is not None else cfg.get("workers", 4),
        project=str(out.parent),
        name=out.name,
        exist_ok=True,
        plots=True,
        val=True,
        verbose=True,
    )
    if a.device is not None:
        hp["device"] = a.device
    elif cfg.get("device") is not None:
        hp["device"] = cfg["device"]

    model = YOLO(a.model)
    t0 = time.time()
    model.train(data=str(resolved), **hp)
    train_s = time.time() - t0

    run_dir = Path(model.trainer.save_dir)
    best = run_dir / "weights" / "best.pt"

    def block(res):
        b = res.box
        names = res.names
        per = {}
        for i, c in enumerate(b.ap_class_index):
            cname = names[int(c)] if not isinstance(c, str) else c
            per[cname] = {
                "precision": float(b.p[i]),
                "recall": float(b.r[i]),
                "mAP50": float(b.ap50[i]),
                "mAP50_95": float(b.ap[i]),
            }
        return {
            "overall": {"precision": float(b.mp), "recall": float(b.mr),
                        "mAP50": float(b.map50), "mAP50_95": float(b.map)},
            "per_class": per,
            "speed_ms_per_image": getattr(res, "speed", {}),
        }

    summary = {
        "name": a.name or out.name,
        "data_dir": str(data_dir),
        "model": a.model,
        "classes": d.get("names"),
        "hyperparameters": {k: v for k, v in hp.items() if k not in ("project",)},
        "versions": {"ultralytics": ultralytics.__version__, "torch": torch.__version__,
                     "cuda": torch.cuda.is_available(),
                     "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None},
        "train_seconds": round(train_s, 1),
        "run_dir": str(run_dir),
        "best_weights": str(best),
    }

    if not a.skip_test:
        test_yaml = out / "data_test_only.yaml"
        dt = dict(d); dt["val"] = d.get("test", "images/test")
        yaml.safe_dump(dt, open(test_yaml, "w"), sort_keys=False)

        res_map = YOLO(str(best)).val(data=str(test_yaml), split="val", imgsz=hp["imgsz"],
                                      batch=hp["batch"], device=hp.get("device", None),
                                      plots=True, project=str(out), name="test_map", exist_ok=True)
        json.dump(block(res_map), open(out / "metrics_test_map.json", "w"), indent=1)

        res_op = YOLO(str(best)).val(data=str(test_yaml), split="val", imgsz=hp["imgsz"],
                                     batch=hp["batch"], device=hp.get("device", None),
                                     conf=a.conf, plots=True, project=str(out),
                                     name="test_conf025", exist_ok=True)
        json.dump(block(res_op), open(out / "metrics_test_conf025.json", "w"), indent=1)
        summary["test_map"] = block(res_map)
        summary["test_at_conf"] = {"conf": a.conf, **block(res_op)}
        summary["confusion_matrix"] = str(Path(res_map.save_dir) / "confusion_matrix.png")
        summary["test_run_dirs"] = {"map": str(res_map.save_dir), "conf": str(res_op.save_dir)}

        # keep the training curves next to the summary
        for f in ("results.csv", "results.png", "results.svg", "confusion_matrix.png",
                  "confusion_matrix.svg", "confusion_matrix_normalized.png",
                  "confusion_matrix_normalized.svg", "PR_curve.png", "PR_curve.svg",
                  "F1_curve.png", "F1_curve.svg", "BoxPR_curve.png", "BoxPR_curve.svg"):
            p = run_dir / f
            if p.exists() and p.resolve() != (out / f).resolve():
                shutil.copy(p, out / f)

    json.dump(summary, open(out / "summary.json", "w"), indent=1)
    print("\n=== held-out test, operating point conf %.2f ===" % a.conf)
    for k, v in summary.get("test_at_conf", {}).get("per_class", {}).items():
        print(f"  {k:<16} P {v['precision']:.4f}  R {v['recall']:.4f}  mAP50 {v['mAP50']:.4f}  mAP50-95 {v['mAP50_95']:.4f}")
    print(json.dumps(summary.get("test_at_conf", {}).get("overall", {}), indent=1))
    print("summary written to", out / "summary.json")


if __name__ == "__main__":
    main()
