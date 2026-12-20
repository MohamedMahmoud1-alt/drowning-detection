#!/usr/bin/env python3
"""Derive frame-level submersion events from the per-frame YOLO box files.

The dataset labels every frame with boxes (`class cx cy w h`, normalised), but says
nothing about *when* a swimmer goes under. This script rebuilds swimmer tracks from
those boxes alone and marks submersion intervals from three observable cues:

  disappearance     the box stops being emitted while other swimmers' boxes persist
  area_collapse     the box area falls well below its own recent median
  translation_stop  the box centre stops moving while the swimmer is still visible

Every parameter lives in one config file (configs/submersion_events.yaml). Nothing is
inferred from the class label except a per-event `drown_prior`, so the temporal logic
is tested rather than the class head.

These annotations inherit every error in the box corpus. They are a test of the
temporal logic, not ground truth.

Usage:
    python src/derive_submersion_events.py --config configs/submersion_events.yaml
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import yaml

Box = Tuple[float, float, float, float]  # x1, y1, x2, y2 normalised


# --------------------------------------------------------------------------- config


def load_config(path: str) -> dict:
    """Read the derivation config and fail loudly if a required section is missing."""
    with open(path, "r", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    required = ("input", "tracking", "cues", "class_prior", "output")
    missing = [k for k in required if k not in cfg]
    if missing:
        raise ValueError(f"config is missing sections: {missing}")
    return cfg


# --------------------------------------------------------------------------- parsing

NAME_RE = re.compile(
    r"^(?P<video>.+)_(?P<segment>\d\d-\d\d-\d\d--\d\d-\d\d-\d\d)_"
    r"(?P<crop>[^_]+)_(?P<frame>\d{6})$"
)


def segment_offset_sec(segment: str) -> float:
    """'00-00-18--00-00-28' -> 18.0 (start of the cut inside the source video)."""
    start = segment.split("--")[0]
    h, m, s = (int(p) for p in start.split("-"))
    return h * 3600 + m * 60 + s


def parse_name(stem: str) -> Optional[dict]:
    m = NAME_RE.match(stem)
    if not m:
        return None
    return {
        "video": m.group("video"),
        "segment": m.group("segment"),
        "frame": int(m.group("frame")),
    }


def read_frame_boxes(path: str) -> List[Tuple[int, Box]]:
    """One label file -> [(class_id, xyxy_normalised), ...]."""
    out: List[Tuple[int, Box]] = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            parts = line.split()
            if len(parts) < 5:
                continue
            cls = int(float(parts[0]))
            cx, cy, w, h = (float(p) for p in parts[1:5])
            out.append((cls, (cx - w / 2.0, cy - h / 2.0, cx + w / 2.0, cy + h / 2.0)))
    return out


def load_segment(label_dir: str) -> Dict[Tuple[str, str], Dict[int, List[Tuple[int, Box]]]]:
    """Group every label file into (video, segment) -> {frame_idx: boxes}."""
    segs: Dict[Tuple[str, str], Dict[int, List[Tuple[int, Box]]]] = defaultdict(dict)
    unparsed = 0
    for fn in os.listdir(label_dir):
        if not fn.endswith(".txt"):
            continue
        info = parse_name(fn[: -len(".txt")])
        if info is None:
            unparsed += 1
            continue
        key = (info["video"], info["segment"])
        segs[key][info["frame"]] = read_frame_boxes(os.path.join(label_dir, fn))
    if unparsed:
        print(f"[warn] {unparsed} label files did not match the name pattern")
    return segs


def load_splits(dataset_root: str) -> Tuple[Dict[str, str], Dict[Tuple[str, str], str]]:
    """Read the dataset's own train/val/test assignment for videos and segments."""
    video_split: Dict[str, str] = {}
    seg_split: Dict[Tuple[str, str], str] = {}
    for split in ("train", "val", "test"):
        d = os.path.join(dataset_root, "labels", split)
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            info = parse_name(os.path.splitext(fn)[0])
            if info is None:
                continue
            video_split[info["video"]] = split
            seg_split[(info["video"], info["segment"])] = split
    return video_split, seg_split


# --------------------------------------------------------------------------- geometry


def iou(a: Box, b: Box) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0.0 else 0.0


def area(b: Box) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def center(b: Box) -> Tuple[float, float]:
    return ((b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0)


def diag(b: Box) -> float:
    return math.hypot(b[2] - b[0], b[3] - b[1])


# --------------------------------------------------------------------------- tracking


@dataclass
class Track:
    track_id: int
    first_frame: int
    last_frame: int
    frames: List[int] = field(default_factory=list)
    boxes: List[Box] = field(default_factory=list)
    classes: List[int] = field(default_factory=list)

    def add(self, frame: int, box: Box, cls: int) -> None:
        self.frames.append(frame)
        self.boxes.append(box)
        self.classes.append(cls)
        self.last_frame = frame

    @property
    def last_box(self) -> Box:
        return self.boxes[-1]

    def box_at(self, frame: int) -> Optional[Box]:
        # small linear scan is fine: tracks are short
        for f, b in zip(self.frames, self.boxes):
            if f == frame:
                return b
        return None

    def drown_prior(self, onset_frame: int, window: int) -> float:
        sel = [c for f, c in zip(self.frames, self.classes) if onset_frame - window <= f <= onset_frame]
        if not sel:
            return 0.0
        return sum(1 for c in sel if c == 1) / len(sel)


def build_tracks(
    frames: Dict[int, List[Tuple[int, Box]]],
    cfg: dict,
) -> Tuple[List[Track], dict]:
    """IoU association over one segment.

    Returns (tracks, stats). A track that is missing for longer than `max_gap_frames` is
    closed; a later box is then linked back to it if it starts within
    `resurface_max_gap_frames` and lands near the lost box, so a long submersion stays one
    track instead of two.
    """
    iou_match = float(cfg["iou_match"])
    max_gap = int(cfg["max_gap_frames"])
    frame_list = sorted(frames)

    tracks: List[Track] = []
    open_tracks: List[Track] = []
    next_id = 0
    n_boxes = 0
    n_matched = 0
    n_new = 0

    for frame in frame_list:
        dets = frames[frame]
        n_boxes += len(dets)
        alive = [t for t in open_tracks if frame - t.last_frame <= max_gap]
        # greedy IoU assignment, highest overlap first
        pairs = []
        for ti, trk in enumerate(alive):
            for di, (_, box) in enumerate(dets):
                v = iou(trk.last_box, box)
                if v >= iou_match:
                    pairs.append((v, ti, di))
        pairs.sort(reverse=True)
        used_t, used_d = set(), set()
        for v, ti, di in pairs:
            if ti in used_t or di in used_d:
                continue
            used_t.add(ti)
            used_d.add(di)
            alive[ti].add(frame, dets[di][1], dets[di][0])
            n_matched += 1
        for di, (cls, box) in enumerate(dets):
            if di in used_d:
                continue
            trk = Track(track_id=next_id, first_frame=frame, last_frame=frame)
            trk.add(frame, box, cls)
            next_id += 1
            tracks.append(trk)
            alive.append(trk)
            n_new += 1
        open_tracks = [t for t in alive if frame - t.last_frame <= max_gap]

    # --- resurface linking: stitch a new track onto a recently lost one
    resurface_gap = int(cfg["resurface_max_gap_frames"])
    radius = float(cfg["resurface_radius_diag"])
    tracks.sort(key=lambda t: t.first_frame)
    links = 0
    absorbed = set()
    for j, new in enumerate(tracks):
        best, best_d = None, None
        for i, old in enumerate(tracks):
            if i == j or old is new or i in absorbed or old.track_id == new.track_id:
                continue
            gap = new.first_frame - old.last_frame
            if gap < 1 or gap > resurface_gap:
                continue
            if old.first_frame > new.first_frame:
                continue
            cx_o, cy_o = center(old.last_box)
            cx_n, cy_n = center(new.boxes[0])
            d = math.hypot(cx_n - cx_o, cy_n - cy_o)
            if d > radius * diag(old.last_box):
                continue
            if best_d is None or d < best_d:
                best, best_d = old, d
        if best is not None:
            for f, b, c in zip(new.frames, new.boxes, new.classes):
                best.add(f, b, c)
            best.frames, best.boxes, best.classes = (
                list(x) for x in zip(*sorted(zip(best.frames, best.boxes, best.classes)))
            )
            best.last_frame = max(best.last_frame, new.last_frame)
            absorbed.add(j)
            links += 1

    kept = [t for i, t in enumerate(tracks) if i not in absorbed]
    kept.sort(key=lambda t: t.track_id)
    stats = {
        "boxes": n_boxes,
        "tracks": len(kept),
        "matched": n_matched,
        "new_tracks": n_new,
        "resurface_links": links,
    }
    return kept, stats


# --------------------------------------------------------------------------- cues


def gaps_of(track: Track, first_frame: int, last_frame: int) -> List[Tuple[int, int]]:
    """(gap_start_frame, gap_end_frame_exclusive) for every absence inside the segment."""
    out: List[Tuple[int, int]] = []
    present = track.frames
    for a, b in zip(present, present[1:]):
        if b - a > 1:
            out.append((a + 1, b))
    if present[-1] < last_frame:
        out.append((present[-1] + 1, last_frame + 1))
    if present[0] > first_frame:
        out.insert(0, (first_frame, present[0]))
    return out


def in_border(box: Box, margin: float) -> bool:
    cx, cy = center(box)
    return cx < margin or cx > 1.0 - margin or cy < margin or cy > 1.0 - margin


def peer_visible(others: Sequence[Track], frame_from: int, frame_to: int) -> int:
    """How many other tracks show a box in [frame_from, frame_to]."""
    n = 0
    for o in others:
        if any(frame_from <= f <= frame_to for f in o.frames):
            n += 1
    return n


def occluded_at(others: Sequence[Track], box: Box, frame_from: int, frame_to: int, iou_thresh: float) -> bool:
    for o in others:
        for f, b in zip(o.frames, o.boxes):
            if frame_from <= f <= frame_to and iou(box, b) >= iou_thresh:
                return True
    return False


def cue_disappearance(
    track: Track, others: Sequence[Track], seg_first: int, seg_last: int, cfg: dict
) -> List[dict]:
    out = []
    for g0, g1 in gaps_of(track, seg_first, seg_last):
        length = g1 - g0
        if length < int(cfg["min_missing_frames"]):
            continue
        onset_box = track.box_at(g0 - 1) if g0 - 1 >= track.first_frame else None
        if onset_box is None:
            continue
        if (g0 - track.first_frame) < int(cfg["min_frames_before_onset"]):
            continue  # track was too young for its loss to mean anything
        if in_border(onset_box, float(cfg["border_margin_ratio"])):
            continue  # walked out of frame, not a submersion
        if occluded_at(others, onset_box, g0, min(g1 - 1, g0 + int(cfg["occlusion_grace_frames"])), float(cfg["occlusion_iou"])):
            continue  # somebody else's box sits on top of it
        peers = peer_visible(others, g0, min(g1 - 1, g0 + int(cfg["peer_persist_frames"])))
        if peers < int(cfg["min_peer_tracks"]):
            continue  # camera cut / empty frame, not a swimmer going under
        terminal = g1 - 1 >= seg_last
        if terminal and (seg_last - g0) < int(cfg["terminal_gap_tail_guard_frames"]):
            continue  # clip ended right after the box stopped: cannot tell
        out.append(
            {
                "cue": "disappearance",
                "start": g0 - 1,
                "end": g1 - 1,
                "params": {
                    "min_missing_frames": int(cfg["min_missing_frames"]),
                    "min_peer_tracks": int(cfg["min_peer_tracks"]),
                    "peer_persist_frames": int(cfg["peer_persist_frames"]),
                    "border_margin_ratio": float(cfg["border_margin_ratio"]),
                    "occlusion_iou": float(cfg["occlusion_iou"]),
                    "occlusion_grace_frames": int(cfg["occlusion_grace_frames"]),
                    "terminal_gap_tail_guard_frames": int(cfg["terminal_gap_tail_guard_frames"]),
                    "min_frames_before_onset": int(cfg["min_frames_before_onset"]),
                    "peers_seen": peers,
                },
                "terminal": terminal,
            }
        )
    return out


def rolling_median(values: Sequence[float], i: int, window: int) -> Optional[float]:
    lo = max(0, i - window)
    if i - lo < 1:
        return None
    return statistics.median(values[lo:i])


def cue_area_collapse(track: Track, cfg: dict) -> List[dict]:
    window = int(cfg["window_frames"])
    min_hist = int(cfg["min_history_frames"])
    ratio = float(cfg["collapse_ratio"])
    min_run = int(cfg["min_collapse_frames"])
    margin = float(cfg["border_margin_ratio"])
    guard = bool(cfg["apply_border_guard"])
    areas = [area(b) for b in track.boxes]
    flags = []
    for i, a in enumerate(areas):
        if i < min_hist:
            flags.append(False)
            continue
        if guard and in_border(track.boxes[i], margin):
            flags.append(False)  # shrinking at the frame edge is somebody walking out
            continue
        med = rolling_median(areas, i, window)
        flags.append(med is not None and med > 0 and a < ratio * med)
    return runs_from_flags(flags, track.frames, min_run, "area_collapse", {
        "window_frames": window,
        "min_history_frames": min_hist,
        "collapse_ratio": ratio,
        "min_collapse_frames": min_run,
        "border_margin_ratio": margin if guard else None,
    })


def cue_translation_stop(track: Track, cfg: dict) -> List[dict]:
    window = int(cfg["window_frames"])
    speed_ratio = float(cfg["stop_speed_ratio"])
    min_run = int(cfg["min_still_frames"])
    min_hist = max(2, int(cfg["min_history_frames"]))
    margin = float(cfg["border_margin_ratio"])
    guard = bool(cfg["apply_border_guard"])
    flags = []
    for i in range(len(track.frames)):
        if i < min_hist:
            flags.append(False)
            continue
        if guard and in_border(track.boxes[i], margin):
            flags.append(False)
            continue
        j = max(0, i - window)
        f0, f1 = track.frames[j], track.frames[i]
        span = max(1, f1 - f0)
        (x0, y0), (x1, y1) = center(track.boxes[j]), center(track.boxes[i])
        speed = math.hypot(x1 - x0, y1 - y0) / span  # frame-to-frame centre motion
        scale = diag(track.boxes[i])
        flags.append(scale > 0 and speed / scale < speed_ratio)
    return runs_from_flags(flags, track.frames, min_run, "translation_stop", {
        "window_frames": window,
        "stop_speed_ratio": speed_ratio,
        "min_still_frames": min_run,
        "min_history_frames": min_hist,
        "border_margin_ratio": margin if guard else None,
    })


def runs_from_flags(
    flags: Sequence[bool], frame_ids: Sequence[int], min_run: int, name: str, params: dict
) -> List[dict]:
    out, start = [], None
    for i, f in enumerate(flags):
        if f and start is None:
            start = i
        if (not f or i == len(flags) - 1) and start is not None:
            end = i - 1 if not f else i
            if end - start + 1 >= min_run:
                out.append(
                    {
                        "cue": name,
                        "start": frame_ids[start],
                        "end": frame_ids[end],
                        "params": params,
                        "terminal": False,
                    }
                )
            start = None
    return out


def merge_intervals(cands: List[dict], merge_gap: int) -> List[dict]:
    if not cands:
        return []
    cands = sorted(cands, key=lambda c: (c["start"], c["end"]))
    merged = [dict(cands[0], cues=[cands[0]["cue"]], cue_params={cands[0]["cue"]: cands[0]["params"]})]
    for c in cands[1:]:
        cur = merged[-1]
        if c["start"] <= cur["end"] + merge_gap + 1:
            cur["end"] = max(cur["end"], c["end"])
            if c["cue"] not in cur["cues"]:
                cur["cues"].append(c["cue"])
            cur["cue_params"][c["cue"]] = c["params"]
            cur["terminal"] = cur["terminal"] or c["terminal"]
        else:
            merged.append(dict(c, cues=[c["cue"]], cue_params={c["cue"]: c["params"]}))
    return merged


# ------------------------------------------------------- class-persistence intervals


def class_intervals(track: Track, bridge_gap: int, min_frames: int) -> List[dict]:
    """Maximal stretches where this track carries a drown-class box.

    This is the second event family: instead of inferring submersion from box dynamics,
    it aggregates the existing per-frame drown labels into intervals. It inherits the
    class labels wholesale, so it is not independent evidence about anything, but it is
    the frame-level event annotation the per-frame boxes already imply.
    """
    runs: List[dict] = []
    cur_start = None
    cur_end = None
    drown_frames = 0
    last_drown = None
    for f, c in zip(track.frames, track.classes):
        if c == 1:
            if cur_start is None:
                cur_start = f
            elif last_drown is not None and f - last_drown > bridge_gap:
                runs.append({"start": cur_start, "end": cur_end, "drown_frames": drown_frames})
                cur_start, drown_frames = f, 0
            cur_end = f
            drown_frames += 1
            last_drown = f
    if cur_start is not None:
        runs.append({"start": cur_start, "end": cur_end, "drown_frames": drown_frames})
    return [r for r in runs if r["end"] - r["start"] + 1 >= min_frames]


# --------------------------------------------------------------------------- driver


def derive(cfg: dict) -> dict:
    """Rebuild tracks from the per-frame box files and mark submersion intervals from the cues.

    Returns ``{"events": [...], "corpus": {...}}``; each event carries its video, split,
    frame range, length, which cues fired, and the parameters that produced it. Nothing
    here reads the class label except to attach a per-event ``drown_prior``.
    """
    inp = cfg["input"]
    label_dir = inp["labels_dir"]
    fps = float(inp["fps"])
    video_split, seg_split = load_splits(inp["dataset_root"])
    segs = load_segment(label_dir)

    cue_cfg = cfg["cues"]
    merge_gap = int(cue_cfg["merge_gap_frames"])
    min_event = int(cue_cfg["min_event_frames"])
    prior_window = int(cfg["class_prior"]["window_frames"])
    prior_min = float(cfg["class_prior"]["drown_prior_min"])

    per_video: Dict[str, List[dict]] = defaultdict(list)
    class_per_video: Dict[str, List[dict]] = defaultdict(list)
    cls_cfg = cfg.get("class_events", {})
    cls_enabled = bool(cls_cfg.get("enabled", False))
    cls_bridge = int(cls_cfg.get("bridge_gap_frames", 10))
    cls_min = int(cls_cfg.get("min_event_frames", 15))
    seg_stats = []
    track_counts = defaultdict(int)

    for (video, segment), frames in sorted(segs.items()):
        if not frames:
            continue
        seg_first, seg_last = min(frames), max(frames)
        tracks, st = build_tracks(frames, cfg["tracking"])
        min_boxes = int(cfg["tracking"]["min_track_boxes"])
        min_len = int(cfg["tracking"]["min_track_frames"])
        usable = [t for t in tracks if len(t.frames) >= min_boxes and t.last_frame - t.first_frame >= min_len]
        track_counts[video] += len(usable)
        offset = segment_offset_sec(segment)

        n_events = 0
        for trk in usable:
            others = [o for o in usable if o is not trk]
            cands: List[dict] = []
            if cue_cfg["disappearance"]["enabled"]:
                cands += cue_disappearance(trk, others, seg_first, seg_last, cue_cfg["disappearance"])
            if cue_cfg["area_collapse"]["enabled"]:
                cands += cue_area_collapse(trk, cue_cfg["area_collapse"])
            if cue_cfg["translation_stop"]["enabled"]:
                cands += cue_translation_stop(trk, cue_cfg["translation_stop"])
            for ev in merge_intervals(cands, merge_gap):
                length = ev["end"] - ev["start"] + 1
                if length < min_event:
                    continue
                absent = ev["end"] >= seg_last and ev["terminal"]
                drown_prior = trk.drown_prior(ev["start"], prior_window)
                per_video[video].append(
                    {
                        "video": video,
                        "segment": segment,
                        "segment_offset_sec": offset,
                        "split": seg_split.get((video, segment), "unassigned"),
                        "track_id": trk.track_id,
                        "start_frame": int(ev["start"]),
                        "end_frame": int(ev["end"]),
                        "length_frames": int(length),
                        "length_sec": round(length / fps, 2),
                        "start_sec_in_source": round(offset + ev["start"] / fps, 2),
                        "end_sec_in_source": round(offset + ev["end"] / fps, 2),
                        "cues": sorted(ev["cues"]),
                        "cue_params": ev["cue_params"],
                        "end_reason": "absent_to_clip_end" if absent else "resurfaced",
                        "track_frames": len(trk.frames),
                        "track_drown_prior": round(drown_prior, 3),
                        "track_drown_mix": round(sum(1 for c in trk.classes if c == 1) / len(trk.classes), 3),
                        "drown_boxes_in_interval": sum(
                            1
                            for f, c in zip(trk.frames, trk.classes)
                            if ev["start"] <= f <= ev["end"] and c == 1
                        ),
                        "strength": "strong" if "disappearance" in ev["cues"] else "weak",
                        "is_drown_event": bool(drown_prior >= prior_min),
                    }
                )
                n_events += 1
        if cls_enabled:
            for trk in usable:
                for r in class_intervals(trk, cls_bridge, cls_min):
                    span = r["end"] - r["start"] + 1
                    class_per_video[video].append(
                        {
                            "video": video,
                            "segment": segment,
                            "segment_offset_sec": offset,
                            "split": seg_split.get((video, segment), "unassigned"),
                            "track_id": trk.track_id,
                            "start_frame": int(r["start"]),
                            "end_frame": int(r["end"]),
                            "length_frames": int(span),
                            "length_sec": round(span / fps, 2),
                            "start_sec_in_source": round(offset + r["start"] / fps, 2),
                            "end_sec_in_source": round(offset + r["end"] / fps, 2),
                            "drown_frames": int(r["drown_frames"]),
                            "coverage": round(r["drown_frames"] / span, 3),
                            "evidence": "class_persistence",
                        }
                    )
        seg_stats.append({"video": video, "segment": segment, "frames": len(frames), "tracks": len(usable), **st, "events": n_events})

    events = []
    for video in sorted(per_video):
        for e in sorted(per_video[video], key=lambda e: (e["segment"], e["start_frame"])):
            events.append(e)

    class_events = []
    for video in sorted(class_per_video):
        for e in sorted(class_per_video[video], key=lambda e: (e["segment"], e["start_frame"])):
            class_events.append(e)

    return {
        "events": events,
        "class_events": class_events,
        "video_split": video_split,
        "segment_split": {f"{v}|{s}": sp for (v, s), sp in seg_split.items()},
        "segment_stats": seg_stats,
        "track_counts": track_counts,
    }


def check_split(result: dict) -> List[str]:
    """Return a problem for every source video whose events land in more than one split."""
    problems = []
    seen: Dict[str, set] = defaultdict(set)
    for e in result["events"]:
        seen[e["video"]].add(e["split"])
    for v, splits in seen.items():
        if len(splits - {"unassigned"}) > 1:
            problems.append(f"video {v} appears in splits {sorted(splits)}")
    return problems


def summarise(result: dict, cfg: dict) -> dict:
    """Counts, distributions and timer agreement for the derived corpus, as written to results/."""
    evs = result["events"]
    fps = float(cfg["input"]["fps"])
    drown = [e for e in evs if e["is_drown_event"]]
    lengths = sorted(e["length_sec"] for e in evs)
    resurfaced = [e for e in evs if e["end_reason"] == "resurfaced"]
    videos_all = sorted({e["video"] for e in evs})
    videos_in_corpus = sorted({s["video"] for s in result["segment_stats"]})

    def pct(vals, q):
        if not vals:
            return None
        k = (len(vals) - 1) * q
        lo, hi = math.floor(k), math.ceil(k)
        return round(vals[lo] + (vals[hi] - vals[lo]) * (k - lo), 2)

    def dist(vals):
        if not vals:
            return {}
        return {
            "n": len(vals),
            "min": round(vals[0], 2),
            "p10": pct(vals, 0.10),
            "p25": pct(vals, 0.25),
            "median": pct(vals, 0.50),
            "p75": pct(vals, 0.75),
            "p90": pct(vals, 0.90),
            "max": round(vals[-1], 2),
            "mean": round(sum(vals) / len(vals), 2),
        }

    cue_counts = defaultdict(int)
    for e in evs:
        for c in e["cues"]:
            cue_counts[c] += 1

    cls = result.get("class_events") or []
    cls_lengths = sorted(e["length_sec"] for e in cls)

    return {
        "class_persistence_events": {
            "total": len(cls),
            "videos_with_event": len({e["video"] for e in cls}),
            "by_split": {sp: sum(1 for e in cls if e["split"] == sp) for sp in ("train", "val", "test", "unassigned")},
            "interval_length_sec": dist(cls_lengths),
            "timer_agreement": timer_agreement(cls, fps),
        },
        "corpus": {
            "videos": len(videos_in_corpus),
            "segments": len(result["segment_stats"]),
            "frames": sum(s["frames"] for s in result["segment_stats"]),
            "tracks_kept": sum(s["tracks"] for s in result["segment_stats"]),
        },
        "events": {
            "total": len(evs),
            "strong": sum(1 for e in evs if e["strength"] == "strong"),
            "weak": sum(1 for e in evs if e["strength"] == "weak"),
            "drown_class_prior_ge_threshold": len(drown),
            "videos_with_event": len(videos_all),
            "videos_without_event": len(set(videos_in_corpus) - set(videos_all)),
            "by_cue": dict(sorted(cue_counts.items())),
            "by_split": {
                sp: sum(1 for e in evs if e["split"] == sp) for sp in ("train", "val", "test", "unassigned")
            },
            "resurfaced": len(resurfaced),
            "absent_to_clip_end": len(evs) - len(resurfaced),
        },
        "interval_length_sec": {
            "all": dist(lengths),
            "resurfaced_only": dist(sorted(e["length_sec"] for e in resurfaced)),
            "drown_class": dist(sorted(e["length_sec"] for e in drown)),
            "strong_disappearance": dist(sorted(e["length_sec"] for e in evs if e["strength"] == "strong")),
            "weak_only": dist(sorted(e["length_sec"] for e in evs if e["strength"] == "weak")),
            "single_cue": {
                cue: dist(sorted(e["length_sec"] for e in evs if e["cues"] == [cue]))
                for cue in ("disappearance", "area_collapse", "translation_stop")
            },
        },
        "timer_agreement": timer_agreement(evs, fps),
        "per_video": [
            {
                "video": v,
                "events": sum(1 for e in evs if e["video"] == v),
                "drown_events": sum(1 for e in evs if e["video"] == v and e["is_drown_event"]),
                "tracks": result["track_counts"].get(v, 0),
                "split": next((e["split"] for e in evs if e["video"] == v), "unassigned"),
            }
            for v in videos_all
        ],
    }


def timer_agreement(events: List[dict], fps: float) -> dict:
    """How the derived intervals sit against the project's 5 s / 10 s submersion timers."""
    warn, crit = 5.0, 10.0
    n = len(events)
    if n == 0:
        return {"n": 0}
    ge_warn = [e for e in events if e["length_sec"] >= warn]
    ge_crit = [e for e in events if e["length_sec"] >= crit]
    lt_warn = [e for e in events if e["length_sec"] < warn]
    # A timer can only fire on an interval that is at least as long as the timer, so the
    # share of derived intervals crossing each threshold bounds how often the alarm can
    # fire at all.
    return {
        "warning_sec": warn,
        "critical_sec": crit,
        "n": n,
        "ge_5s": len(ge_warn),
        "ge_5s_pct": round(100.0 * len(ge_warn) / n, 1),
        "ge_10s": len(ge_crit),
        "ge_10s_pct": round(100.0 * len(ge_crit) / n, 1),
        "lt_5s": len(lt_warn),
        "lt_5s_pct": round(100.0 * len(lt_warn) / n, 1),
        "median_sec": round(statistics.median([e["length_sec"] for e in events]), 2),
        "resurfaced_ge_5s": sum(1 for e in events if e.get("end_reason", "resurfaced") == "resurfaced" and e["length_sec"] >= warn),
        "resurfaced_ge_10s": sum(1 for e in events if e.get("end_reason", "resurfaced") == "resurfaced" and e["length_sec"] >= crit),
        "resurfaced_n": sum(1 for e in events if e.get("end_reason", "resurfaced") == "resurfaced"),
    }


def main() -> None:
    """CLI: derive the events, check the split, and write the summary and intervals."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default="configs/submersion_events.yaml")
    args = ap.parse_args()
    cfg = load_config(args.config)

    result = derive(cfg)
    problems = check_split(result)
    summary = summarise(result, cfg)
    summary["split_check"] = {"ok": not problems, "problems": problems}

    out_class = cfg["output"].get("class_events_json")
    out_events = cfg["output"]["events_json"]
    out_summary = cfg["output"]["summary_json"]
    out_split = cfg["output"]["split_map_json"]
    for path in (out_events, out_summary, out_split):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)

    with open(out_events, "w", encoding="utf-8") as fh:
        json.dump(
            {
                "description": "Frame-level submersion events derived from the per-frame box corpus",
                "generator": "src/derive_submersion_events.py",
                "config": args.config,
                "fps": float(cfg["input"]["fps"]),
                "caveat": "Inherits every error in the box corpus; tests the temporal logic, not ground truth.",
                "events": result["events"],
            },
            fh,
            indent=1,
        )
    if out_class and result.get("class_events"):
        with open(out_class, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "description": "Frame-level drown-class intervals aggregated from the per-frame boxes",
                    "generator": "src/derive_submersion_events.py",
                    "config": args.config,
                    "fps": float(cfg["input"]["fps"]),
                    "caveat": "Inherits the per-frame class labels wholesale; not independent evidence.",
                    "events": result["class_events"],
                },
                fh,
                indent=1,
            )
    with open(out_summary, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2)
    with open(out_split, "w", encoding="utf-8") as fh:
        json.dump(
            {
                "source": "dataset train/val/test assignment, video-grouped",
                "video_split": result["video_split"],
                "segment_split": result["segment_split"],
            },
            fh,
            indent=1,
        )

    print(json.dumps(summary, indent=2))
    if problems:
        print("[FAIL] split check:", problems)


if __name__ == "__main__":
    main()
