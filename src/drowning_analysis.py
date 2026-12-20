"""
drowning_analysis.py
====================
VideoMAE-based *behaviour* analysis for the drowning-detection stack.

What this adds on top of the YOLO + ByteTrack + SubmersionDetector pipeline
---------------------------------------------------------------------------
YOLO classifies a single frame ("swim" / "drown").  VideoMAE looks at ~2.4 s
of *motion* of one person (vertical posture, climbing-the-ladder arm motion,
head tilting back, no forward progress ...) and outputs the probability that
the movement pattern is a threat.  That probability is fused with the
existing submersion / surface-distress logic in `submersion_detector.py`.

Contents
--------
1. Inference  : `VideoMAEThreatAnalyzer`  (used by realtime_pipeline.py)
                - one rolling clip buffer per tracked swimmer (canonical id)
                - background worker thread so the video loop never blocks
                - EMA-smoothed "threat probability" per swimmer
2. Training   : `train_videomae()`        (fine-tunes VideoMAE on your clips)
3. CLI        : `python drowning_analysis.py train ...`
                `python drowning_analysis.py predict ...`

Training data layout (folder name = class name)
-----------------------------------------------
    data_dir/
        swim/      *.mp4   normal swimming, treading water, playing, diving ...
        drown/     *.mp4   active drowning / distress / struggling clips
        (optional extra classes, e.g. float/, dive/ ...)
    or pre-split:  data_dir/train/<class>/*.mp4  +  data_dir/val/<class>/*.mp4

Every class whose name contains "drown", "distress", "struggl" or "threat"
counts as a THREAT class (override with --threat-labels).  Short clips of
2-4 s, one swimmer per clip, work best.  Pass --yolo-weights so training clips
are cropped around the swimmer exactly like at inference time.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import random
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple, Union

import cv2
import numpy as np
import torch

log = logging.getLogger("drowning_analysis")

DEFAULT_BASE_MODEL = "MCG-NJU/videomae-base-finetuned-kinetics"
IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)
VIDEO_EXTS = (".mp4", ".avi", ".mov", ".mkv", ".webm", ".m4v")
DEFAULT_THREAT_LABELS = ("drown", "distress", "struggl", "threat")


# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #
def _to_torch_device(device: Optional[Union[int, str, torch.device]]) -> torch.device:
    if isinstance(device, torch.device):
        return device
    if device is None:
        return torch.device("cuda:0" if torch.cuda.is_available() else "cpu")
    if isinstance(device, int):
        return torch.device(f"cuda:{device}") if torch.cuda.is_available() else torch.device("cpu")
    if isinstance(device, str) and device.isdigit():
        return torch.device(f"cuda:{device}") if torch.cuda.is_available() else torch.device("cpu")
    return torch.device(device)


def square_crop(
    frame: np.ndarray,
    x1: float, y1: float, x2: float, y2: float,
    pad: float,
    out_size: int,
) -> Optional[np.ndarray]:
    """Square crop around a bbox (expanded by `pad` on each side), resized to out_size."""
    h, w = frame.shape[:2]
    if h < 2 or w < 2:
        return None
    cx, cy = (x1 + x2) * 0.5, (y1 + y2) * 0.5
    side = max(x2 - x1, y2 - y1, 8.0) * (1.0 + 2.0 * pad)
    side_i = int(round(min(side, w, h)))
    if side_i < 4:
        return None
    left = int(round(min(max(cx - side_i / 2.0, 0), w - side_i)))
    top = int(round(min(max(cy - side_i / 2.0, 0), h - side_i)))
    crop = frame[top:top + side_i, left:left + side_i]
    if crop.size == 0:
        return None
    interp = cv2.INTER_AREA if side_i > out_size else cv2.INTER_LINEAR
    return cv2.resize(crop, (out_size, out_size), interpolation=interp)


def resolve_threat_ids(id2label: Dict, threat_labels: Sequence[str]) -> List[int]:
    """Class ids that count as 'threat' (substring match on the class name)."""
    names = {int(k): str(v).lower() for k, v in id2label.items()}
    wanted = [t.lower() for t in threat_labels]
    ids = sorted(i for i, n in names.items() if any(w in n for w in wanted))
    if not ids and len(names) == 2:
        ids = [1]
        log.warning("No class name matched %s; assuming class id 1 (%s) is the threat class.",
                    list(threat_labels), names[1])
    if not ids:
        raise ValueError(
            f"None of the classes {sorted(names.values())} match threat labels {list(threat_labels)}. "
            f"Rename a class folder or pass --threat-labels."
        )
    return ids


def _load_mean_std(model_path: str) -> Tuple[Tuple[float, ...], Tuple[float, ...]]:
    try:
        from transformers import VideoMAEImageProcessor
        proc = VideoMAEImageProcessor.from_pretrained(model_path)
        return tuple(proc.image_mean), tuple(proc.image_std)
    except Exception:
        return IMAGENET_MEAN, IMAGENET_STD


# --------------------------------------------------------------------------- #
# 1) REAL-TIME INFERENCE
# --------------------------------------------------------------------------- #
@dataclass
class VideoMAEConfig:
    """Settings for Stage 4: the clip buffer, the inference cadence and the fusion weights.

    The clip geometry is overridden by whatever the checkpoint's own config says, so a
    model trained elsewhere still gets the frames it expects.
    """

    model_path: str                                  # local dir from train_videomae() or HF hub id
    device: Optional[Union[int, str]] = None
    use_half: Optional[bool] = None                  # None -> fp16 autocast on CUDA only
    num_frames: int = 16                             # overridden by the checkpoint's own config
    input_size: int = 224                            # overridden by the checkpoint's own config
    clip_sec: float = 2.4                            # temporal window the 16 frames are spread over
    crop_pad: float = 0.30                           # context margin around the swimmer box
    min_person_px: int = 40                          # ignore swimmers smaller than this (box max side)
    min_fill_ratio: float = 0.75                     # fraction of the buffer needed to run a clip
    max_gap_sec: float = 1.0                         # a longer visibility gap resets the buffer
    infer_interval_sec: float = 0.75                 # per-swimmer re-evaluation period
    max_batch: int = 8                               # clips per forward pass
    ema_alpha: float = 0.55                          # smoothing of the threat probability
    result_ttl_sec: float = 4.0                      # results older than this are not reported
    track_ttl_sec: float = 8.0                       # drop buffers of swimmers unseen this long
    threat_labels: Tuple[str, ...] = DEFAULT_THREAT_LABELS


class _ClipBuffer:
    __slots__ = ("frames", "last_seen_ts", "last_submit_ts")

    def __init__(self, maxlen: int):
        self.frames: deque = deque(maxlen=maxlen)     # (ts, RGB uint8 crop)
        self.last_seen_ts: float = -1e9
        self.last_submit_ts: float = -1e9


class VideoMAEThreatAnalyzer:
    """
    Per-swimmer VideoMAE threat scoring.

        analyzer.update(frame_bgr, states, ts_sec)   # call once per processed frame
        scores = analyzer.get_scores(ts_sec)         # {canonical_id: {"prob","label",...}}

    `states` is the list returned by SubmersionDetector.step(); only ACTIVE
    (visible) swimmers are cropped.  The score is P(threat) = sum of the softmax
    probabilities of all threat classes.
    """

    def __init__(self, cfg: VideoMAEConfig, async_mode: bool = True):
        from transformers import VideoMAEForVideoClassification  # lazy: keeps import light

        self.cfg = cfg
        self.device = _to_torch_device(cfg.device)
        want_half = (self.device.type == "cuda") if cfg.use_half is None else bool(cfg.use_half)
        self.use_half = want_half and self.device.type == "cuda"

        self.model = VideoMAEForVideoClassification.from_pretrained(cfg.model_path)
        self.model.to(self.device).eval()
        mc = self.model.config
        # Positional embeddings are tied to these two values, so the checkpoint wins.
        self.num_frames = int(getattr(mc, "num_frames", cfg.num_frames))
        self.input_size = int(getattr(mc, "image_size", cfg.input_size))
        self.id2label = {int(k): str(v) for k, v in mc.id2label.items()}
        self.threat_ids = resolve_threat_ids(self.id2label, cfg.threat_labels)

        mean, std = _load_mean_std(cfg.model_path)
        self._mean = torch.tensor(mean, device=self.device, dtype=torch.float32).view(1, 1, 3, 1, 1)
        self._std = torch.tensor(std, device=self.device, dtype=torch.float32).view(1, 1, 3, 1, 1)

        self.async_mode = async_mode
        self._lock = threading.Lock()
        self._buffers: Dict[int, _ClipBuffer] = {}
        self._pending: Dict[int, Tuple[np.ndarray, float]] = {}
        self._results: Dict[int, dict] = {}
        self._wake = threading.Event()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._errors = 0
        self.last_infer_ms = 0.0

        # Warm-up so the first real clip has no cold-start spike.
        dummy = np.zeros((1, self.num_frames, self.input_size, self.input_size, 3), dtype=np.uint8)
        self._infer_batch(dummy)
        self._infer_batch(dummy)
        log.info("VideoMAE ready: %s | labels=%s | threat_ids=%s | device=%s | half=%s",
                 cfg.model_path, self.id2label, self.threat_ids, self.device, self.use_half)

    # ------------------------------------------------------------------ #
    # model call
    # ------------------------------------------------------------------ #
    def _infer_batch(self, clips_rgb: np.ndarray) -> np.ndarray:
        """clips_rgb: (B, T, H, W, 3) uint8 -> (B, num_labels) softmax probabilities."""
        t0 = time.perf_counter()
        x = torch.from_numpy(clips_rgb).to(self.device, non_blocking=True)
        x = x.permute(0, 1, 4, 2, 3).float().div_(255.0)          # (B, T, 3, H, W)
        x = (x - self._mean) / self._std
        with torch.inference_mode():
            with torch.autocast(device_type=self.device.type, dtype=torch.float16, enabled=self.use_half):
                logits = self.model(pixel_values=x).logits
            probs = torch.softmax(logits.float(), dim=-1).cpu().numpy()
        self.last_infer_ms = (time.perf_counter() - t0) * 1000.0
        return probs

    def predict_clip(self, clip_rgb: np.ndarray) -> dict:
        """Score one (T, H, W, 3) RGB uint8 clip (T must equal the model's num_frames)."""
        p = self._infer_batch(clip_rgb[None])[0]
        top = int(p.argmax())
        return {
            "threat_prob": float(p[self.threat_ids].sum()),
            "label": self.id2label[top],
            "probs": {self.id2label[i]: float(p[i]) for i in range(len(p))},
        }

    # ------------------------------------------------------------------ #
    # life-cycle
    # ------------------------------------------------------------------ #
    def reset(self, async_mode: Optional[bool] = None) -> None:
        """Forget all swimmers (call at the start of every stream)."""
        self.stop()
        if async_mode is not None:
            self.async_mode = async_mode
        with self._lock:
            self._buffers.clear()
            self._pending.clear()
            self._results.clear()

    def stop(self) -> None:
        """Stop the background worker, waiting up to 3 s for the current batch to finish."""
        if self._thread is not None and self._thread.is_alive():
            self._stop_evt.set()
            self._wake.set()
            self._thread.join(timeout=3.0)
        self._thread = None
        self._stop_evt.clear()

    def _ensure_worker(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop_evt.clear()
            self._thread = threading.Thread(target=self._worker_loop, name="videomae-worker", daemon=True)
            self._thread.start()

    def _worker_loop(self) -> None:
        while not self._stop_evt.is_set():
            self._wake.wait(timeout=0.5)
            self._wake.clear()
            try:
                while not self._stop_evt.is_set() and self._run_pending() > 0:
                    pass
            except Exception:                                    # never let the thread die silently
                self._errors += 1
                log.exception("VideoMAE worker error (%d)", self._errors)
                time.sleep(0.5)

    # ------------------------------------------------------------------ #
    # buffering / scheduling
    # ------------------------------------------------------------------ #
    def update(self, frame_bgr: np.ndarray, states: List[dict], ts_sec: float) -> None:
        """Offer one frame to every visible swimmer's clip buffer, and score the clips that are due.

        Runs inline on offline streams and on the worker thread on live ones. Swimmers
        that have not been seen for ``track_ttl_sec`` are dropped with their buffers.
        """
        cfg = self.cfg
        submitted = False
        for st in states:
            if st.get("status") != "ACTIVE":
                continue
            cid = int(st["canonical_id"])
            buf = self._buffers.get(cid)
            if buf is None:
                buf = self._buffers[cid] = _ClipBuffer(self.num_frames)
            self._push(buf, frame_bgr, st, ts_sec)
            if self._clip_due(buf, ts_sec):
                submitted |= self._submit(cid, buf, ts_sec)

        # drop swimmers we have not seen for a long time
        for cid in [c for c, b in self._buffers.items() if ts_sec - b.last_seen_ts > cfg.track_ttl_sec]:
            del self._buffers[cid]
            with self._lock:
                self._results.pop(cid, None)
                self._pending.pop(cid, None)

        if self.async_mode:
            if submitted:
                self._ensure_worker()
                self._wake.set()
        else:
            while self._run_pending() > 0:
                pass

    def _push(self, buf: _ClipBuffer, frame_bgr: np.ndarray, st: dict, ts: float) -> None:
        cfg = self.cfg
        x1, y1, x2, y2 = float(st["x1"]), float(st["y1"]), float(st["x2"]), float(st["y2"])
        if max(x2 - x1, y2 - y1) < cfg.min_person_px:
            return
        if buf.frames and ts - buf.last_seen_ts > cfg.max_gap_sec:
            buf.frames.clear()                                  # temporal discontinuity -> restart clip
        buf.last_seen_ts = ts
        sample_dt = cfg.clip_sec / self.num_frames
        if buf.frames and ts - buf.frames[-1][0] < sample_dt * 0.9:
            return
        crop = square_crop(frame_bgr, x1, y1, x2, y2, cfg.crop_pad, self.input_size)
        if crop is None:
            return
        buf.frames.append((ts, cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)))

    def _clip_due(self, buf: _ClipBuffer, ts: float) -> bool:
        need = int(math.ceil(self.cfg.min_fill_ratio * self.num_frames))
        return len(buf.frames) >= need and (ts - buf.last_submit_ts) >= self.cfg.infer_interval_sec

    def _submit(self, cid: int, buf: _ClipBuffer, ts: float) -> bool:
        frames = list(buf.frames)
        idx = np.linspace(0, len(frames) - 1, self.num_frames).round().astype(int)
        clip = np.stack([frames[i][1] for i in idx])            # (T, H, W, 3)
        buf.last_submit_ts = ts
        with self._lock:
            self._pending[cid] = (clip, frames[-1][0])          # newest clip per swimmer wins
        return True

    def _run_pending(self) -> int:
        with self._lock:
            keys = list(self._pending.keys())[: self.cfg.max_batch]
            items = [(k, self._pending.pop(k)) for k in keys]
        if not items:
            return 0
        clips = np.stack([clip for _, (clip, _) in items])
        probs = self._infer_batch(clips)
        alpha = self.cfg.ema_alpha
        with self._lock:
            for (cid, (_, clip_ts)), p in zip(items, probs):
                raw = float(p[self.threat_ids].sum())
                prev = self._results.get(cid)
                ema = raw if prev is None else alpha * raw + (1.0 - alpha) * prev["prob"]
                top = int(p.argmax())
                self._results[cid] = {
                    "prob": float(ema),
                    "raw_prob": raw,
                    "label": self.id2label[top],
                    "top_prob": float(p[top]),
                    "ts_sec": float(clip_ts),
                    "infer_ms": round(self.last_infer_ms, 1),
                }
        return len(items)

    # ------------------------------------------------------------------ #
    def get_scores(self, ts_sec: Optional[float] = None) -> Dict[int, dict]:
        """Latest P(threat) per canonical swimmer, optionally dropping results older than the TTL."""
        with self._lock:
            out = {c: dict(r) for c, r in self._results.items()}
        if ts_sec is not None:
            out = {c: r for c, r in out.items() if ts_sec - r["ts_sec"] <= self.cfg.result_ttl_sec}
        return out


# --------------------------------------------------------------------------- #
# 2) TRAINING
# --------------------------------------------------------------------------- #
def list_videos(root: Path) -> List[Tuple[Path, str]]:
    """Every video under ``root/<class>/`` as ``(path, class_name)``, sorted."""
    items = []
    for cls_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        for f in sorted(cls_dir.rglob("*")):
            if f.suffix.lower() in VIDEO_EXTS:
                items.append((f, cls_dir.name))
    return items


def load_clip(
    path: Union[str, Path],
    num_frames: int = 16,
    size: int = 224,
    train: bool = False,
    box: Optional[Tuple[float, float, float, float]] = None,
    crop_pad: float = 0.30,
) -> np.ndarray:
    """Read `num_frames` frames evenly spread over the video -> (T, size, size, 3) RGB uint8."""
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open video: {path}")
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    frames: List[np.ndarray] = []
    if total > 0:
        edges = np.linspace(0, total, num_frames + 1)
        if train:   # TSN-style jitter: one random frame per temporal segment
            idx = [random.randint(int(edges[i]), max(int(edges[i + 1]) - 1, int(edges[i])))
                   for i in range(num_frames)]
        else:
            idx = [min(total - 1, int((edges[i] + edges[i + 1]) / 2)) for i in range(num_frames)]
        wanted = sorted(set(idx))
        cache: Dict[int, np.ndarray] = {}
        pos, last_i = 0, wanted[-1]
        while pos <= last_i:                                   # sequential read = reliable on every codec
            ok, fr = cap.read()
            if not ok:
                break
            if pos in wanted:
                cache[pos] = fr
            pos += 1
        if cache:
            keys = sorted(cache)
            frames = [cache[min(keys, key=lambda k: abs(k - i))] for i in idx]
    else:
        allf = []
        while True:
            ok, fr = cap.read()
            if not ok:
                break
            allf.append(fr)
        if allf:
            sel = np.linspace(0, len(allf) - 1, num_frames).round().astype(int)
            frames = [allf[i] for i in sel]
    cap.release()
    if not frames:
        raise RuntimeError(f"No frames decoded from: {path}")

    out = []
    for fr in frames:
        if box is not None:
            c = square_crop(fr, *box, pad=crop_pad, out_size=size)
        else:   # no detector: centre square crop of the short side
            h, w = fr.shape[:2]
            s = min(h, w)
            c = cv2.resize(fr[(h - s) // 2:(h - s) // 2 + s, (w - s) // 2:(w - s) // 2 + s], (size, size))
        out.append(cv2.cvtColor(c, cv2.COLOR_BGR2RGB))
    return np.stack(out)


def augment_clip(clip: np.ndarray) -> np.ndarray:
    """Clip-consistent augmentation: flip, random-resized-crop, brightness/contrast."""
    if random.random() < 0.5:
        clip = np.ascontiguousarray(clip[:, :, ::-1])
    t, h, w, _ = clip.shape
    s = random.uniform(0.80, 1.0)
    ch, cw = int(h * s), int(w * s)
    y, x = random.randint(0, h - ch), random.randint(0, w - cw)
    clip = np.stack([cv2.resize(f[y:y + ch, x:x + cw], (w, h)) for f in clip])
    a, b = random.uniform(0.8, 1.2), random.uniform(-20, 20)
    return np.clip(clip.astype(np.float32) * a + b, 0, 255).astype(np.uint8)


class YoloPersonCropper:
    """Finds one swimmer box per clip (union over first/middle/last frame) with your YOLO weights."""

    def __init__(self, weights: str, device: Optional[Union[int, str]] = None, conf: float = 0.25):
        from ultralytics import YOLO
        self.model = YOLO(weights)
        self.device = 0 if (device is None and torch.cuda.is_available()) else (device or "cpu")
        self.conf = conf

    def __call__(self, path: Path) -> Optional[Tuple[float, float, float, float]]:
        cap = cv2.VideoCapture(str(path))
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        picks = sorted({0, max(total // 2, 0), max(total - 2, 0)}) if total > 0 else [0]
        frames = []
        for i in picks:
            cap.set(cv2.CAP_PROP_POS_FRAMES, i)
            ok, fr = cap.read()
            if ok:
                frames.append(fr)
        cap.release()
        if not frames:
            return None
        boxes = []
        for r in self.model.predict(source=frames, conf=self.conf, device=self.device, verbose=False):
            if r.boxes is None or len(r.boxes) == 0:
                continue
            best = int(r.boxes.conf.argmax())
            boxes.append(r.boxes.xyxy[best].cpu().numpy().tolist())
        if not boxes:
            return None
        b = np.array(boxes)
        return float(b[:, 0].min()), float(b[:, 1].min()), float(b[:, 2].max()), float(b[:, 3].max())


def compute_boxes(items: List[Tuple[Path, str]], cropper: YoloPersonCropper, cache: Path) -> Dict[str, list]:
    """Run YOLO once per clip and cache boxes, so DataLoader workers never touch the GPU."""
    boxes: Dict[str, list] = json.loads(cache.read_text()) if cache.exists() else {}
    todo = [p for p, _ in items if str(p) not in boxes]
    for n, p in enumerate(todo, 1):
        b = cropper(p)
        boxes[str(p)] = list(b) if b else None
        if n % 25 == 0:
            log.info("auto-crop %d/%d", n, len(todo))
    cache.write_text(json.dumps(boxes))
    missing = sum(1 for p, _ in items if boxes.get(str(p)) is None)
    if missing:
        log.warning("%d clip(s) had no detection -> centre crop is used for them", missing)
    return boxes


class ClipDataset(torch.utils.data.Dataset):
    """Clips on demand: one item is a sampled, cropped clip and its class index."""

    def __init__(self, items, class_to_id, num_frames, size, train, boxes, crop_pad, mean, std):
        self.items, self.class_to_id = items, class_to_id
        self.num_frames, self.size, self.train = num_frames, size, train
        self.boxes, self.crop_pad = boxes or {}, crop_pad
        self.mean = np.array(mean, dtype=np.float32).reshape(1, 1, 1, 3)
        self.std = np.array(std, dtype=np.float32).reshape(1, 1, 1, 3)

    def __len__(self):
        return len(self.items)

    def __getitem__(self, i):
        path, cls = self.items[i]
        try:
            clip = load_clip(path, self.num_frames, self.size, self.train,
                             box=self.boxes.get(str(path)), crop_pad=self.crop_pad)
        except Exception as e:                                  # corrupt clip -> try another one
            log.warning("skipping %s (%s)", path, e)
            return self.__getitem__(random.randrange(len(self.items)))
        if self.train:
            clip = augment_clip(clip)
        x = (clip.astype(np.float32) / 255.0 - self.mean) / self.std
        x = torch.from_numpy(x).permute(0, 3, 1, 2).contiguous()   # (T, 3, H, W)
        return x, self.class_to_id[cls]


def _split_items(data_dir: Path, val_ratio: float, seed: int):
    if (data_dir / "train").is_dir() and (data_dir / "val").is_dir():
        return list_videos(data_dir / "train"), list_videos(data_dir / "val")
    items = list_videos(data_dir)
    rng = random.Random(seed)
    by_cls: Dict[str, list] = {}
    for it in items:
        by_cls.setdefault(it[1], []).append(it)
    train, val = [], []
    for cls, lst in by_cls.items():                             # stratified split
        rng.shuffle(lst)
        n_val = max(1, int(round(len(lst) * val_ratio))) if len(lst) > 1 else 0
        val += lst[:n_val]
        train += lst[n_val:]
    return train, val


def _evaluate(model, loader, device, threat_ids, use_amp) -> dict:
    model.eval()
    tp = fp = fn = tn = correct = total = 0
    with torch.inference_mode():
        for x, y in loader:
            x, y = x.to(device), y.to(device)
            with torch.autocast(device_type=device.type, dtype=torch.float16, enabled=use_amp):
                logits = model(pixel_values=x).logits
            probs = torch.softmax(logits.float(), -1)
            correct += (probs.argmax(-1) == y).sum().item()
            total += y.numel()
            pred_t = probs[:, threat_ids].sum(-1) >= 0.5
            true_t = torch.isin(y, torch.tensor(threat_ids, device=device))
            tp += (pred_t & true_t).sum().item()
            fp += (pred_t & ~true_t).sum().item()
            fn += (~pred_t & true_t).sum().item()
            tn += (~pred_t & ~true_t).sum().item()
    prec = tp / max(tp + fp, 1)
    rec = tp / max(tp + fn, 1)
    f2 = 5 * prec * rec / max(4 * prec + rec, 1e-9)             # recall-weighted: a missed drowning is worse
    return {"acc": correct / max(total, 1), "threat_precision": prec, "threat_recall": rec,
            "threat_f2": f2, "tp": tp, "fp": fp, "fn": fn, "tn": tn}


def train_videomae(
    data_dir: str,
    out_dir: str,
    base_model: str = DEFAULT_BASE_MODEL,
    epochs: int = 8,
    batch_size: int = 4,
    grad_accum: int = 4,
    lr: float = 5e-5,
    weight_decay: float = 0.05,
    warmup_ratio: float = 0.10,
    val_ratio: float = 0.20,
    num_workers: int = 2,
    seed: int = 42,
    yolo_weights: Optional[str] = None,
    crop_pad: float = 0.30,
    threat_labels: Sequence[str] = DEFAULT_THREAT_LABELS,
    device: Optional[Union[int, str]] = None,
    fp16: bool = True,
    grad_ckpt: bool = False,
) -> dict:
    """Fine-tune VideoMAE on your drowning / swimming clips. Returns the training report."""
    from transformers import VideoMAEForVideoClassification, get_cosine_schedule_with_warmup

    random.seed(seed); np.random.seed(seed); torch.manual_seed(seed)
    dev = _to_torch_device(device)
    use_amp = fp16 and dev.type == "cuda"
    data_root, out = Path(data_dir), Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    train_items, val_items = _split_items(data_root, val_ratio, seed)
    classes = sorted({c for _, c in train_items + val_items})
    if len(classes) < 2:
        raise ValueError(f"Need at least 2 class folders under {data_dir}, found {classes}")
    class_to_id = {c: i for i, c in enumerate(classes)}
    id2label = {i: c for c, i in class_to_id.items()}
    threat_ids = resolve_threat_ids(id2label, threat_labels)
    log.info("classes=%s threat_ids=%s | train=%d val=%d", classes, threat_ids, len(train_items), len(val_items))
    if not val_items:
        log.warning("No validation clips: the last epoch is saved without model selection.")

    boxes = None
    if yolo_weights:
        cropper = YoloPersonCropper(yolo_weights, device=device)
        boxes = compute_boxes(train_items + val_items, cropper, out / "crop_boxes.json")
        del cropper
        if dev.type == "cuda":
            torch.cuda.empty_cache()
    else:
        log.warning("--yolo-weights not given: clips are centre-cropped. Training crops should match the "
                    "person-centred crops used at inference for best accuracy.")

    model = VideoMAEForVideoClassification.from_pretrained(
        base_model, num_labels=len(classes), id2label=id2label, label2id=class_to_id,
        ignore_mismatched_sizes=True,
    )
    if grad_ckpt:
        model.gradient_checkpointing_enable()
    model.to(dev)
    num_frames, size = int(model.config.num_frames), int(model.config.image_size)
    mean, std = _load_mean_std(base_model)

    ds_tr = ClipDataset(train_items, class_to_id, num_frames, size, True, boxes, crop_pad, mean, std)
    ds_va = ClipDataset(val_items, class_to_id, num_frames, size, False, boxes, crop_pad, mean, std)
    dl_tr = torch.utils.data.DataLoader(ds_tr, batch_size=batch_size, shuffle=True, drop_last=len(ds_tr) > batch_size,
                                        num_workers=num_workers, persistent_workers=num_workers > 0)
    dl_va = torch.utils.data.DataLoader(ds_va, batch_size=batch_size, shuffle=False, num_workers=num_workers) \
        if val_items else None

    counts = np.bincount([class_to_id[c] for _, c in train_items], minlength=len(classes)).astype(np.float32)
    weights = counts.sum() / np.maximum(counts, 1.0) / len(classes)
    loss_fn = torch.nn.CrossEntropyLoss(weight=torch.tensor(weights, device=dev))

    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=weight_decay)
    steps_per_epoch = max(1, math.ceil(len(dl_tr) / grad_accum))
    total_steps = steps_per_epoch * epochs
    sched = get_cosine_schedule_with_warmup(opt, int(warmup_ratio * total_steps), total_steps)
    scaler = torch.amp.GradScaler("cuda", enabled=use_amp)

    history, best = [], None
    for ep in range(1, epochs + 1):
        model.train()
        run_loss, n_seen = 0.0, 0
        opt.zero_grad(set_to_none=True)
        for step, (x, y) in enumerate(dl_tr, 1):
            x, y = x.to(dev), y.to(dev)
            with torch.autocast(device_type=dev.type, dtype=torch.float16, enabled=use_amp):
                logits = model(pixel_values=x).logits
            loss = loss_fn(logits.float(), y)
            scaler.scale(loss / grad_accum).backward()
            if step % grad_accum == 0 or step == len(dl_tr):
                scaler.unscale_(opt)
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                scaler.step(opt); scaler.update(); sched.step()
                opt.zero_grad(set_to_none=True)
            run_loss += loss.item() * y.numel()
            n_seen += y.numel()
        rec = {"epoch": ep, "train_loss": run_loss / max(n_seen, 1)}
        if dl_va is not None:
            rec.update(_evaluate(model, dl_va, dev, threat_ids, use_amp))
        history.append(rec)
        log.info("epoch %d/%d %s", ep, epochs, {k: (round(v, 4) if isinstance(v, float) else v) for k, v in rec.items()})

        score = (rec.get("threat_f2", 0.0), rec.get("acc", 0.0)) if dl_va is not None else (ep, 0)
        if best is None or score > best[0]:
            best = (score, ep)
            model.save_pretrained(out)
            try:
                from transformers import VideoMAEImageProcessor
                VideoMAEImageProcessor(image_mean=list(mean), image_std=list(std),
                                       size={"shortest_edge": size}).save_pretrained(out)
            except Exception:
                pass

    report = {
        "classes": classes, "id2label": id2label, "threat_ids": threat_ids,
        "num_frames": num_frames, "image_size": size, "best_epoch": best[1],
        "history": history, "base_model": base_model,
    }
    (out / "training_report.json").write_text(json.dumps(report, indent=2))
    log.info("Best epoch %d saved to %s", best[1], out)
    return report


# --------------------------------------------------------------------------- #
# 3) CLI
# --------------------------------------------------------------------------- #
def _cli() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="VideoMAE drowning-behaviour analysis")
    sub = ap.add_subparsers(dest="cmd", required=True)

    t = sub.add_parser("train", help="fine-tune VideoMAE")
    t.add_argument("--data-dir", required=True)
    t.add_argument("--out-dir", default="videomae_drowning")
    t.add_argument("--base-model", default=DEFAULT_BASE_MODEL)
    t.add_argument("--epochs", type=int, default=8)
    t.add_argument("--batch-size", type=int, default=4)
    t.add_argument("--grad-accum", type=int, default=4)
    t.add_argument("--lr", type=float, default=5e-5)
    t.add_argument("--val-ratio", type=float, default=0.2)
    t.add_argument("--num-workers", type=int, default=2)
    t.add_argument("--yolo-weights", default=None, help="your YOLO weights; crops training clips around the swimmer")
    t.add_argument("--threat-labels", nargs="+", default=list(DEFAULT_THREAT_LABELS))
    t.add_argument("--no-fp16", action="store_true")
    t.add_argument("--grad-ckpt", action="store_true", help="save GPU memory")

    p = sub.add_parser("predict", help="score one video clip")
    p.add_argument("--model", required=True)
    p.add_argument("--video", required=True)
    p.add_argument("--yolo-weights", default=None)
    p.add_argument("--threat-labels", nargs="+", default=list(DEFAULT_THREAT_LABELS))

    a = ap.parse_args()
    if a.cmd == "train":
        train_videomae(a.data_dir, a.out_dir, a.base_model, a.epochs, a.batch_size, a.grad_accum, a.lr,
                       val_ratio=a.val_ratio, num_workers=a.num_workers, yolo_weights=a.yolo_weights,
                       threat_labels=a.threat_labels, fp16=not a.no_fp16, grad_ckpt=a.grad_ckpt)
    else:
        an = VideoMAEThreatAnalyzer(VideoMAEConfig(model_path=a.model, threat_labels=tuple(a.threat_labels)),
                                    async_mode=False)
        box = YoloPersonCropper(a.yolo_weights)(Path(a.video)) if a.yolo_weights else None
        clip = load_clip(a.video, an.num_frames, an.input_size, train=False, box=box, crop_pad=an.cfg.crop_pad)
        print(json.dumps(an.predict_clip(clip), indent=2))


if __name__ == "__main__":
    _cli()
