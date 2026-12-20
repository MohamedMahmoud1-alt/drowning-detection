"""Rebuild continuous clips from UDDD's frames, so the pipeline can be run on video.

UDDD ships frames, not video, and the frames are named by their global index in the
source recordings (``frame_66351.jpg``). Sorting by that index and taking a run of
consecutive indices therefore gives back a real, unbroken piece of one recording: the
same swimmer, the same camera, in order. A run with holes in it is not a clip and this
script refuses to pretend otherwise - it reports the gap and stops.

What comes out, per clip:

  <out>/<name>.mp4            H.264, yuv420p, so a browser can play it
  <out>/manifest.json         frame range, class of every frame, and the label boxes

Usage
-----
    python scripts/uddd_demo/build_clips.py --dataset /path/to/uddd/datasets
    python scripts/uddd_demo/build_clips.py --dataset /path/to/uddd/datasets \
        --clip struggling:63873-65743 --clip drowning:66351-66893 --fps 30

The UDDD download is figshare 56039351 (DOI 10.6084/m9.figshare.29497235.v2); unzip it
and pass the ``datasets`` directory that holds ``images/{train,val}`` and
``labels/{train,val}``.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Tuple

UDDD_CLASSES = {0: "swimming", 1: "struggling", 2: "drowning"}

# The two takes long enough to hold an unbroken run, and the ranges that are
# actually consecutive. Verified against the 5,613 frames in the figshare download:
# 63873-65743 is 1,871 consecutive frames, 66351-66893 is 543, 67008-68023 is 1,016.
DEFAULT_CLIPS = [
    ("struggling-take", 63873, 64512),
    ("drowning-take-a", 66351, 66893),
    ("drowning-take-b", 67008, 67508),
]


def index_frames(dataset: Path) -> Dict[int, Tuple[Path, Path]]:
    """Map global frame index -> (image path, label path) across both source splits."""
    frames: Dict[int, Tuple[Path, Path]] = {}
    for split in ("train", "val"):
        image_dir = dataset / "images" / split
        if not image_dir.is_dir():
            raise SystemExit(f"missing {image_dir}: pass the UDDD 'datasets' directory")
        for name in os.listdir(image_dir):
            stem, ext = os.path.splitext(name)
            if ext.lower() not in (".jpg", ".jpeg", ".png"):
                continue
            match = re.search(r"(\d+)", stem)
            if not match:
                continue
            frames[int(match.group(1))] = (image_dir / name, dataset / "labels" / split / f"{stem}.txt")
    return frames


def read_labels(label_path: Path) -> List[Tuple[int, float, float, float, float]]:
    """Read one YOLO label file as (class, cx, cy, w, h), normalised."""
    boxes = []
    if label_path.exists():
        for line in label_path.read_text().splitlines():
            parts = line.split()
            if len(parts) != 5:
                continue
            boxes.append((int(float(parts[0])), *(float(v) for v in parts[1:])))
    return boxes


def build_clip(
    name: str,
    start: int,
    end: int,
    frames: Dict[int, Tuple[Path, Path]],
    out_dir: Path,
    fps: float,
    crf: int,
) -> dict:
    """Link one consecutive frame range and encode it, returning its manifest record."""
    wanted = list(range(start, end + 1))
    missing = [n for n in wanted if n not in frames]
    if missing:
        raise SystemExit(
            f"{name}: {len(missing)} of {len(wanted)} frames are missing "
            f"(first gap at {missing[0]}); this is not a continuous run"
        )

    per_frame = []
    for n in wanted:
        image, label = frames[n]
        boxes = read_labels(label)
        per_frame.append({
            "index": n,
            "image": str(image),
            "classes": sorted({b[0] for b in boxes}),
            "boxes": [[round(b[1], 6), round(b[2], 6), round(b[3], 6), round(b[4], 6)] for b in boxes],
        })

    tmp = Path(tempfile.mkdtemp(prefix=f"uddd-{name}-"))
    try:
        for position, record in enumerate(per_frame, start=1):
            os.symlink(frames[record["index"]][0], tmp / f"{position:06d}.jpg")
        out_path = out_dir / f"{name}.mp4"
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-framerate", str(fps), "-i", str(tmp / "%06d.jpg"),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(out_path),
        ]
        subprocess.run(cmd, check=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    classes = sorted({c for record in per_frame for c in record["classes"]})
    return {
        "name": name,
        "video": out_path.name,
        "frame_start": start,
        "frame_end": end,
        "frames": len(per_frame),
        "fps": fps,
        "duration_sec": round(len(per_frame) / fps, 2),
        "gt_classes": [UDDD_CLASSES.get(c, str(c)) for c in classes],
        "per_frame": [
            {"index": r["index"], "classes": r["classes"], "boxes": r["boxes"]} for r in per_frame
        ],
    }


def main() -> int:
    repo = Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description="Rebuild continuous UDDD clips as mp4")
    ap.add_argument("--dataset", required=True, help="unzipped UDDD 'datasets' directory")
    ap.add_argument("--out", default=str(repo / "demo" / "clips"), help="output directory")
    ap.add_argument(
        "--clip", action="append", default=None,
        help="name:start-end, repeatable; default is the two takes with long consecutive runs",
    )
    ap.add_argument("--fps", type=float, default=30.0,
                    help="playback rate (UDDD publishes frames only; 30 matches the pipeline's default)")
    ap.add_argument("--crf", type=int, default=20, help="x264 quality, lower is better")
    args = ap.parse_args()

    dataset = Path(args.dataset).expanduser()
    out_dir = Path(args.out).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    frames = index_frames(dataset)
    print(f"{len(frames)} frames indexed from {dataset}")

    specs = DEFAULT_CLIPS
    if args.clip:
        specs = []
        for item in args.clip:
            name, rng = item.split(":", 1)
            start, end = (int(v) for v in rng.split("-", 1))
            specs.append((name, start, end))

    manifest = {"dataset": str(dataset), "fps": args.fps, "classes": UDDD_CLASSES, "clips": []}
    manifest_path = out_dir / "manifest.json"
    if manifest_path.exists() and args.clip:
        # Rebuilding one clip must not drop the others from the manifest.
        previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        names = {name for name, _, _ in specs}
        manifest["clips"] = [c for c in previous.get("clips", []) if c["name"] not in names]
    for name, start, end in specs:
        record = build_clip(name, start, end, frames, out_dir, args.fps, args.crf)
        manifest["clips"].append(record)
        print(f"{name}: frames {start}-{end} -> {record['video']} "
              f"({record['frames']} frames, {record['duration_sec']}s, {record['gt_classes']})")
    manifest["clips"].sort(key=lambda c: (c["frame_start"], c["name"]))

    (manifest_path).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"manifest: {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
