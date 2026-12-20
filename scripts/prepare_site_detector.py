#!/usr/bin/env python3
"""Fetch or rebuild the assets the in-browser detector needs.

The site runs the project's own detector inside the page, so it ships two
things that are build artefacts rather than source:

  site/assets/model/best.onnx   weights/best.pt exported to ONNX
  site/assets/ort/*             onnxruntime-web runtime (JS + WASM)

Both are committed so a plain static deploy works, but they can be rebuilt or
re-fetched from the weights and the pinned runtime version with:

    python3 scripts/prepare_site_detector.py            # fetch what is missing
    python3 scripts/prepare_site_detector.py --rebuild  # re-export the model

Exporting needs `pip install ultralytics onnx` (torch comes with ultralytics).
The download needs network access; nothing at runtime does, which is the point.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "site" / "assets" / "model" / "best.onnx"
ORT_DIR = ROOT / "site" / "assets" / "ort"
WEIGHTS = ROOT / "weights" / "best.pt"

ORT_VERSION = "1.22.0"
# the webgpu build carries both the WebGPU and the WebAssembly execution
# providers; the .jsep wasm binaries are the ones it loads
ORT_FILES = [
    "ort.webgpu.min.js",
    "ort-wasm-simd-threaded.jsep.wasm",
    "ort-wasm-simd-threaded.jsep.mjs",
]
CDN = "https://cdn.jsdelivr.net/npm/onnxruntime-web@{v}/dist/{name}"

# the export settings the pipeline ran at; see src/realtime_pipeline.py
IMGSZ = 640
OPSET = 12


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def export_model(rebuild: bool) -> None:
    if MODEL.exists() and not rebuild:
        print(f"model    {MODEL.relative_to(ROOT)}  {MODEL.stat().st_size / 1e6:.1f} MB  (present)")
        return
    if not WEIGHTS.exists():
        sys.exit(f"missing {WEIGHTS.relative_to(ROOT)}; cannot export the detector")
    try:
        from ultralytics import YOLO  # noqa: PLC0415
    except ImportError:
        sys.exit("ultralytics is not installed: pip install ultralytics onnx")
    print(f"exporting {WEIGHTS.relative_to(ROOT)} -> {MODEL.relative_to(ROOT)}")
    MODEL.parent.mkdir(parents=True, exist_ok=True)
    # dynamic=False keeps the graph static at 640x640, which is what the page feeds it
    model = YOLO(str(WEIGHTS))
    out = model.export(format="onnx", imgsz=IMGSZ, opset=OPSET, simplify=False, dynamic=False)
    produced = Path(out)
    if produced.resolve() != MODEL.resolve():
        produced.replace(MODEL)
    print(f"model    {MODEL.relative_to(ROOT)}  {MODEL.stat().st_size / 1e6:.1f} MB  sha256 {sha256(MODEL)[:16]}")


def fetch_runtime() -> None:
    ORT_DIR.mkdir(parents=True, exist_ok=True)
    for name in ORT_FILES:
        dest = ORT_DIR / name
        if dest.exists():
            print(f"runtime  {dest.relative_to(ROOT)}  {dest.stat().st_size / 1e6:.1f} MB  (present)")
            continue
        url = CDN.format(v=ORT_VERSION, name=name)
        print(f"fetching {url}")
        with urllib.request.urlopen(url) as resp, dest.open("wb") as fh:
            fh.write(resp.read())
        print(f"runtime  {dest.relative_to(ROOT)}  {dest.stat().st_size / 1e6:.1f} MB")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rebuild", action="store_true", help="re-export best.onnx from weights/best.pt")
    args = ap.parse_args()
    export_model(args.rebuild)
    fetch_runtime()
    total = sum(p.stat().st_size for p in list(ORT_DIR.iterdir()) + [MODEL] if p.is_file())
    print(f"total    {total / 1e6:.1f} MB under site/assets")


if __name__ == "__main__":
    main()
