"""Render the UDDD pool-footage demo: detection, tracking and the state machine on video.

The clips come from ``build_clips.py`` (continuous runs of UDDD frames, one recording
each). The work is split in two stages so that each one fits inside a shell call, and so
that the pipeline's output is a file you can inspect without re-running the model:

    infer   run the project's real pipeline over a clip and dump, per frame, every
            swimmer state and every event. One process per clip, because the tracker and
            the state machine carry state and a restarted pipeline would restart them.
    render  read that dump, draw it onto the clip's frames, and encode the video.

What the drawing shows is what the pipeline emitted:

  * the swimmer's box, in the state colour the pipeline uses
  * the state machine's own status string on the box (``ACTIVE``,
    ``SUBMERGED_NORMAL``, ``SUBMERGED_WARNING``, ``SUBMERGED_CRITICAL``, ``OCCLUDED``,
    ``EXITED``) with the clock that state carries
  * the canonical swimmer id, which survives a raw ByteTrack id change
  * the detector's class and confidence on that sighting, so the model's own answer is
    visible next to the state machine's decision
  * a banner when the state machine fires an event

Nothing here invents a state: the label is ``status`` verbatim from
``SubmersionDetector.step``, and the clock is the field that state maintains.

Usage
-----
    python scripts/uddd_demo/render_demo.py infer  --weights runs/uddd/weights/best.pt \\
        --clips demo/clips/manifest.json --states demo/clips/states.json
    python scripts/uddd_demo/render_demo.py render --clips demo/clips/manifest.json \\
        --states demo/clips/states.json --out demo/uddd_pool_demo.mp4
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
from PIL import Image, ImageDraw, ImageFont

SRC_DIR = Path(__file__).resolve().parents[2] / "src"
sys.path.insert(0, str(SRC_DIR))

FULL_FRAME_ROI = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]

# The pipeline's own palette, so the demo matches the product's HUD.
from realtime_pipeline import STATUS_COLORS_BGR, RealtimeDrowningPipeline, TelegramAlerter  # noqa: E402

INK = (15, 23, 42)          # the HUD's dark slate, as RGB
PAPER = (241, 245, 249)
MUTED = (148, 163, 184)

FONT_DIR = Path("/usr/share/fonts/truetype/dejavu")
F_TITLE = FONT_DIR / "DejaVuSans-Bold.ttf"
F_BOLD = FONT_DIR / "DejaVuSans-Bold.ttf"
F_BODY = FONT_DIR / "DejaVuSans.ttf"

# How long an event banner stays on screen, in frames.
FLASH_FRAMES = 45


def font(path: Path, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(str(path), size)
    except OSError:
        return ImageFont.load_default()


def bgr_to_rgb(color: Tuple[int, int, int]) -> Tuple[int, int, int]:
    b, g, r = color
    return (r, g, b)


def clock_text(state: dict) -> str:
    """The clock the state machine keeps for this state, or an empty string."""
    status = state["status"]
    if status.startswith("SUBMERGED"):
        return f"{state['submerged_sec']:.1f}s submerged"
    if status == "ACTIVE" and state.get("surface_distress_sec", 0.0) > 0.05:
        return f"distress {state['surface_distress_sec']:.1f}s"
    if status == "OCCLUDED":
        return "not visible"
    return ""


def alert_level(state: dict, surface_event: Optional[str]) -> str:
    """The state machine's escalation level, in one word, for the box.

    The pipeline keeps two fields that both describe danger: ``status`` (which stays
    ``ACTIVE`` while a swimmer is visible) and the surface-distress event it fired. Printing
    both put "ACTIVE" next to "SURFACE_DROWNING_CRITICAL" on the same box, which reads as a
    contradiction. The box shows this one field instead, and it is named ``alert`` so it is
    not mistaken for the status.
    """
    status = state["status"]
    if status == "SUBMERGED_CRITICAL" or surface_event == "SURFACE_DROWNING_CRITICAL":
        return "CRITICAL"
    if status == "SUBMERGED_WARNING" or surface_event == "SURFACE_DROWNING_WARNING":
        return "WARNING"
    return "none"


def draw_frame(
    frame_bgr,
    record: dict,
    clip: dict,
    position: int,
    class_names: Dict[int, str],
    flash: Optional[dict],
    surface: Optional[Dict[int, str]] = None,
) -> Image.Image:
    """Burn the pipeline's own output onto one frame."""
    image = Image.fromarray(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(image, "RGBA")
    width, height = image.size

    f_label = font(F_BOLD, 25)
    f_clock = font(F_BOLD, 21)
    f_small = font(F_BODY, 16)
    f_head = font(F_BOLD, 22)
    f_foot = font(F_BODY, 16)

    # ---- swimmer boxes and state labels -------------------------------------
    surface = surface or {}
    header = [
        f"UDDD · {clip['label']} · frames {clip['frame_start']}-{clip['frame_end']}",
        f"{clip['fps']:.0f} fps · frame {position}/{clip['frames']} · "
        f"t={record['timestamp_sec']:.2f}s · {len(record['states'])} tracked",
    ]
    header_w = int(max(draw.textlength(t, font=f) for t, f in zip(header, (f_head, f_small)))) + 26
    placed: List[Tuple[int, int, int, int]] = [(14, 14, 14 + header_w, 14 + 58)]

    # The event banner sits at the top, clear of the swimmer: at the bottom it covered
    # the box and the person in it.
    banner_rect: Optional[Tuple[int, int, int, int]] = None
    banner_text = ""
    if flash is not None:
        # Same vocabulary as the box: the alert level first, then the machine's own name
        # for the event that raised it.
        event_level = "CRITICAL" if "CRITICAL" in flash["event_type"] else "WARNING"
        banner_text = f"alert: {event_level} · swimmer #{flash['canonical_id']} · {flash['event_type']}"
        tw = draw.textlength(banner_text, font=f_head)
        bx = (width - tw) / 2
        banner_rect = (int(bx - 16), 84, int(bx + tw + 16), 128)
        placed.append(banner_rect)

    def free(rect: Tuple[int, int, int, int]) -> bool:
        x1r, y1r, x2r, y2r = rect
        return not any(x1r < b and x2r > a and y1r < d and y2r > c for a, c, b, d in placed)

    for state in record["states"]:
        status = state["status"]
        level = surface.get(state["canonical_id"]) if status == "ACTIVE" else None
        alert = alert_level(state, level)
        if alert == "CRITICAL":
            rgb = bgr_to_rgb(STATUS_COLORS_BGR["SUBMERGED_CRITICAL"])
        elif alert == "WARNING":
            rgb = bgr_to_rgb(STATUS_COLORS_BGR["SURFACE_DISTRESS"])
        else:
            rgb = bgr_to_rgb(STATUS_COLORS_BGR.get(status, (180, 180, 180)))
        x1, y1, x2, y2 = (int(state["x1"]), int(state["y1"]), int(state["x2"]), int(state["y2"]))
        if x2 <= x1 or y2 <= y1:
            continue

        if status.startswith("SUBMERGED") or status == "OCCLUDED":
            # The swimmer is not visible: mark the predicted position, not a box.
            cx, cy = int(state["pred_cx"]), int(state["pred_cy"])
            radius = 22
            draw.ellipse([cx - radius - 2, cy - radius - 2, cx + radius + 2, cy + radius + 2],
                         outline=INK, width=5)
            draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], outline=rgb, width=3)
            draw.line([cx - 11, cy, cx + 11, cy], fill=rgb, width=3)
            draw.line([cx, cy - 11, cx, cy + 11], fill=rgb, width=3)
            anchor_x, anchor_y = cx - 20, cy - radius - 62
        else:
            draw.rectangle([x1 - 2, y1 - 2, x2 + 2, y2 + 2], outline=INK, width=5)
            draw.rectangle([x1, y1, x2, y2], outline=rgb, width=3)
            anchor_x, anchor_y = x1, y1 - 62

        line1 = f"#{state['canonical_id']} · alert: {alert}"
        line2 = clock_text(state)
        cls_id = state.get("class_id", -1)
        line3 = f"model: {class_names.get(cls_id, cls_id)} {state.get('confidence', 0.0):.2f}"

        w1 = draw.textlength(line1, font=f_label)
        w2 = draw.textlength(line2, font=f_clock) if line2 else 0
        w3 = draw.textlength(line3, font=f_small)
        box_w = int(max(w1, w2, w3)) + 18
        box_h = 30 + (26 if line2 else 0) + 22

        anchor_x = max(4, min(anchor_x, width - box_w - 4))
        anchor_y = max(4, anchor_y)
        # Two swimmers close together put two labels on the same pixels; lift the
        # newer one until it is clear rather than drawing text on text.
        for step in range(6):
            candidate = anchor_y - step * (box_h + 6)
            if candidate < 4:
                break
            if free((anchor_x, candidate, anchor_x + box_w, candidate + box_h)):
                anchor_y = candidate
                break
        placed.append((anchor_x, anchor_y, anchor_x + box_w, anchor_y + box_h))
        draw.rectangle([anchor_x, anchor_y, anchor_x + box_w, anchor_y + box_h], fill=rgb)
        fg = (255, 255, 255) if (alert == "CRITICAL" or status.startswith("SUBMERGED")
                                or status == "EXITED") else INK
        draw.text((anchor_x + 10, anchor_y + 3), line1, font=f_label, fill=fg)
        y = anchor_y + 33
        if line2:
            draw.text((anchor_x + 10, y), line2, font=f_clock, fill=fg)
            y += 25
        draw.text((anchor_x + 10, y), line3, font=f_small, fill=fg)

    # ---- clip header ---------------------------------------------------------
    draw.rectangle([14, 14, 14 + header_w, 14 + 58], fill=(15, 23, 42, 220))
    draw.text((26, 18), header[0], font=f_head, fill=PAPER)
    draw.text((26, 46), header[1], font=f_small, fill=MUTED)

    # ---- event banner --------------------------------------------------------
    if flash is not None and banner_rect is not None:
        draw.rectangle(list(banner_rect), fill=(235, 0, 30, 235))
        draw.text((banner_rect[0] + 16, 90), banner_text, font=f_head, fill=(255, 255, 255))

    # ---- honesty footer ------------------------------------------------------
    footer = ("In-domain demonstration: this footage is from the UDDD recordings the model was "
              "trained on, not from a new pool.")
    fw = draw.textlength(footer, font=f_foot)
    draw.rectangle([0, height - 34, width, height], fill=(15, 23, 42, 225))
    draw.text(((width - fw) / 2, height - 27), footer, font=f_foot, fill=PAPER)

    return image


def caption_card(width: int, height: int, title: str, lines: Sequence[str], accent=(45, 212, 191)) -> Image.Image:
    image = Image.new("RGB", (width, height), INK)
    draw = ImageDraw.Draw(image)
    f_title = font(F_TITLE, 46)
    f_line = font(F_BODY, 24)
    draw.rectangle([0, 0, width, 6], fill=accent)
    draw.text((64, height // 2 - 140), title, font=f_title, fill=PAPER)

    # Wrap rather than run off the frame: a caption nobody can finish reading is worse
    # than a shorter one.
    wrapped: List[str] = []
    for line in lines:
        words, current = line.split(), ""
        for word in words:
            trial = f"{current} {word}".strip()
            if current and draw.textlength(trial, font=f_line) > width - 128:
                wrapped.append(current)
                current = word
            else:
                current = trial
        wrapped.append(current)

    y = height // 2 - 60
    for line in wrapped:
        draw.text((64, y), line, font=f_line, fill=MUTED)
        y += 38
    return image


def encode(frames_dir: Path, out_path: Path, fps: float, crf: int) -> None:
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-framerate", str(fps), "-i", str(frames_dir / "%06d.jpg"),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(out_path),
    ]
    subprocess.run(cmd, check=True)


# --------------------------------------------------------------------------- infer
def stage_infer(args, manifest: dict) -> int:
    class_names = {i: name for i, name in enumerate(args.class_names.split(","))}
    drown_classes = tuple(int(v) for v in args.drown_classes.split(",") if v != "")
    state_path = Path(args.states)
    payload = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    payload.setdefault("meta", {
        "weights": str(args.weights),
        "imgsz": args.imgsz,
        "conf": args.conf,
        "class_names": class_names,
        "drown_class_ids": list(drown_classes),
        "tracker": str(args.tracker),
    })
    payload.setdefault("clips", {})

    for clip in manifest["clips"]:
        if args.only and clip["name"] not in args.only:
            continue
        video = Path(args.clips).parent / clip["video"]
        pipeline = RealtimeDrowningPipeline(
            weights_path=args.weights,
            tracker_cfg=args.tracker,
            imgsz=args.imgsz,
            conf_thresh=args.conf,
            water_roi_polygon=FULL_FRAME_ROI,
            draw_water_roi=False,
            class_names=class_names,
            drown_class_ids=drown_classes,
            draw_hud=False,
            notifier=TelegramAlerter.disabled() if TelegramAlerter is not None else None,
            disable_incidents=True,
        )
        started = time.perf_counter()
        records: List[dict] = []
        detector = None
        for packet in pipeline.stream(source=str(video), realtime_pacing=False):
            detector = packet["detector"]
            records.append({
                "frame_idx": packet["frame_idx"],
                "timestamp_sec": packet["timestamp_sec"],
                "states": packet["states"],
                "events": packet["new_events"],
            })
        elapsed = time.perf_counter() - started
        payload["clips"][clip["name"]] = {
            "frames": records,
            "detector_summary": detector.build_summary() if detector is not None else {},
            "infer_sec": round(elapsed, 1),
            "per_frame_sec": round(elapsed / max(len(records), 1), 3),
        }
        state_path.write_text(json.dumps(payload), encoding="utf-8")
        print(f"inferred {clip['name']}: {len(records)} frames in {elapsed:.1f}s "
              f"({elapsed / max(len(records), 1):.3f}s/frame)")
    return 0


# -------------------------------------------------------------------------- render
def summarise(clip: dict, records: List[dict], detector_summary: dict, class_names: Dict[int, str]) -> dict:
    """Per-clip facts the report needs: how long each id lived, and what states it held."""
    by_id: Dict[int, dict] = {}
    for record in records:
        for state in record["states"]:
            cid = state["canonical_id"]
            entry = by_id.setdefault(cid, {
                "canonical_id": cid,
                "frames_present": 0,
                "first_frame": record["frame_idx"],
                "last_frame": record["frame_idx"],
                "states": {},
                "longest_run": 0,
                "_run": 0,
                "_last": None,
                "model_classes": {},
                "peak_drown_ema": 0.0,
                "peak_surface_distress_sec": 0.0,
                "peak_submerged_sec": 0.0,
            })
            entry["frames_present"] += 1
            entry["last_frame"] = record["frame_idx"]
            entry["states"][state["status"]] = entry["states"].get(state["status"], 0) + 1
            name = class_names.get(state.get("class_id", -1), str(state.get("class_id")))
            entry["model_classes"][name] = entry["model_classes"].get(name, 0) + 1
            entry["peak_drown_ema"] = max(entry["peak_drown_ema"], state.get("drown_ema", 0.0))
            entry["peak_surface_distress_sec"] = max(entry["peak_surface_distress_sec"],
                                                     state.get("surface_distress_sec", 0.0))
            entry["peak_submerged_sec"] = max(entry["peak_submerged_sec"], state.get("submerged_sec", 0.0))
            if entry["_last"] is not None and record["frame_idx"] == entry["_last"] + 1:
                entry["_run"] += 1
            else:
                entry["_run"] = 1
            entry["_last"] = record["frame_idx"]
            entry["longest_run"] = max(entry["longest_run"], entry["_run"])

    for entry in by_id.values():
        entry.pop("_run", None)
        entry.pop("_last", None)
        entry["longest_run_sec"] = round(entry["longest_run"] / clip["fps"], 2)

    events: Dict[str, int] = {}
    for record in records:
        for event in record["events"]:
            events[event["event_type"]] = events.get(event["event_type"], 0) + 1

    gt = clip["gt_classes"][0] if clip["gt_classes"] else "unknown"
    frames_with_state = sum(1 for r in records if r["states"])
    return {
        "name": clip["name"],
        "label": clip.get("label") or clip["name"],
        "frame_start": clip["frame_start"],
        "frame_end": clip["frame_end"],
        "frames_rendered": len(records),
        "fps": clip["fps"],
        "duration_sec": round(len(records) / clip["fps"], 2),
        "ground_truth_class": gt,
        "frames_with_a_track": frames_with_state,
        "track_coverage": round(frames_with_state / max(len(records), 1), 3),
        "canonical_ids": sorted(by_id.values(), key=lambda e: e["canonical_id"]),
        "events": events,
        "detector_summary": detector_summary,
    }


def stage_render(args, manifest: dict, payload: dict) -> int:
    class_names = {int(k): v for k, v in payload["meta"]["class_names"].items()}
    fps = args.fps or manifest.get("fps", 30.0)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    segments_dir = Path(args.segments)
    segments_dir.mkdir(parents=True, exist_ok=True)

    clips = [c for c in manifest["clips"] if not args.only or c["name"] in args.only]
    for clip in clips:
        clip["label"] = clip.get("label") or clip["name"].replace("-", " ")

    probe = cv2.VideoCapture(str(Path(args.clips).parent / manifest["clips"][0]["video"]))
    raw_w = int(probe.get(cv2.CAP_PROP_FRAME_WIDTH)) or 1920
    raw_h = int(probe.get(cv2.CAP_PROP_FRAME_HEIGHT)) or 1080
    probe.release()
    # Cards must match the size the pipeline processed at, or the concat demuxer
    # refuses the stream: the pipeline rescales every source to --max-output-width.
    width, height = RealtimeDrowningPipeline._processed_size(raw_w, raw_h, args.max_output_width)

    if args.assemble:
        ordered = sorted(segments_dir.glob("seg*.mp4"))
        if not ordered:
            raise SystemExit(f"no segments in {segments_dir}")
        concat_file = segments_dir / "concat.txt"
        concat_file.write_text("".join(f"file '{p}'\n" for p in ordered), encoding="utf-8")
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
             "-i", str(concat_file), "-c", "copy", "-movflags", "+faststart", str(out_path)],
            check=True,
        )
        clip_reports = []
        for clip in manifest["clips"]:
            record_set = payload["clips"].get(clip["name"])
            if record_set is None:
                continue
            clip["label"] = clip.get("label") or clip["name"].replace("-", " ")
            report = summarise(clip, record_set["frames"], record_set.get("detector_summary", {}), class_names)
            report["infer_sec"] = record_set.get("infer_sec")
            report["per_frame_sec"] = record_set.get("per_frame_sec")
            clip_reports.append(report)
        stats = {
            "video": str(out_path),
            "fps": fps,
            "meta": payload["meta"],
            "segments": [p.name for p in ordered],
            "clips": clip_reports,
        }
        Path(args.stats).write_text(json.dumps(stats, indent=2), encoding="utf-8")
        print(f"video: {out_path}")
        print(f"stats: {args.stats}")
        return 0

    work = Path(tempfile.mkdtemp(prefix="uddd-demo-"))
    try:
        title = segments_dir / "seg0000-title.mp4"
        if not title.exists() or args.force:
            title_dir = work / "seg00"
            title_dir.mkdir()
            title_lines = [args.model_line]
            conf_used = payload["meta"].get("conf")
            if conf_used is not None and abs(float(conf_used) - 0.25) > 1e-9:
                # One threshold for the whole video, and it is on screen: a lower one is
                # a choice, and a choice nobody can see is the thing that gets caught.
                title_lines.append(f"detections at confidence {float(conf_used):.2f} for every clip")
            card = caption_card(
                width, height,
                "Drowning detection on pool footage",
                title_lines,
            )
            for i in range(int(fps * 3)):
                card.save(title_dir / f"{i + 1:06d}.jpg", quality=92)
            encode(title_dir, title, fps, args.crf)
            print(f"title card: {title}")

        for clip_index, clip in enumerate(clips, start=1):
            record_set = payload["clips"].get(clip["name"])
            if record_set is None:
                raise SystemExit(f"no inferred states for {clip['name']}; run the infer stage first")
            records = record_set["frames"]
            video = Path(args.clips).parent / clip["video"]
            index = manifest["clips"].index(clip) + 1
            segment = segments_dir / f"seg{index:02d}02-{clip['name']}.mp4"

            card_segment = segments_dir / f"seg{index:02d}01-card.mp4"
            if not card_segment.exists() or args.force:
                card_dir = work / f"card{index:02d}"
                card_dir.mkdir()
                card = caption_card(
                    width, height,
                    f"Clip {index}: {clip['label']}",
                    [
                        f"UDDD frames {clip['frame_start']}-{clip['frame_end']} · {clip['frames']} consecutive frames · {fps:.0f} fps",
                        f"Ground truth for this take: {', '.join(clip['gt_classes'])}",
                        "Same pipeline as src/realtime_pipeline.py: no per-clip tuning.",
                    ],
                )
                for i in range(int(fps * 2)):
                    card.save(card_dir / f"{i + 1:06d}.jpg", quality=92)
                encode(card_dir, card_segment, fps, args.crf)

            if segment.exists() and not args.force:
                print(f"[{index}] {clip['name']}: segment already rendered, skipping")
                continue
            print(f"[{index}] {clip['name']}: {len(records)} frames")

            frames_dir = work / f"body{index:02d}"
            frames_dir.mkdir()
            capture = cv2.VideoCapture(str(video))
            flash: Optional[dict] = None
            flash_left = 0
            surface: Dict[int, str] = {}
            position = 0
            for record in records:
                ok, frame = capture.read()
                if not ok:
                    break
                # The states are in the pipeline's processed space, not the source's:
                # the pipeline rescales every frame to --max-output-width before it
                # detects. Drawing on the raw frame puts every box in the wrong place
                # and makes the segments a different size from the cards.
                frame = RealtimeDrowningPipeline._normalize_frame_resolution(frame, args.max_output_width)
                position += 1
                if record["events"]:
                    flash = record["events"][0]
                    flash_left = FLASH_FRAMES
                    for event in record["events"]:
                        if event["event_type"] in ("SURFACE_DROWNING_WARNING", "SURFACE_DROWNING_CRITICAL"):
                            surface[event["canonical_id"]] = event["event_type"]
                for state in record["states"]:
                    # The state machine clears its surface clock and its logged flags
                    # together, so a cleared clock means the event no longer stands.
                    if state["status"] == "ACTIVE" and state.get("surface_distress_sec", 0.0) == 0.0:
                        surface.pop(state["canonical_id"], None)
                if args.max_frames and position > args.max_frames:
                    break
                image = draw_frame(
                    frame, record, clip, position, class_names,
                    flash if flash_left > 0 else None, surface,
                )
                image.save(frames_dir / f"{position:06d}.jpg", quality=92)
                flash_left = max(0, flash_left - 1)
            capture.release()
            encode(frames_dir, segment, fps, args.crf)
            print(f"    {position} frames -> {segment.name}")

        end_card = segments_dir / "seg9999-end.mp4"
        if not end_card.exists() or args.force:
            end_dir = work / "seg99"
            end_dir.mkdir()
            card = caption_card(
                width, height,
                args.end_title,
                [args.end_line],
                accent=(248, 113, 113),
            )
            for i in range(int(fps * 3)):
                card.save(end_dir / f"{i + 1:06d}.jpg", quality=92)
            encode(end_dir, end_card, fps, args.crf)
            print(f"end card: {end_card}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


def main() -> int:
    repo = Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description="Render the UDDD demo video")
    ap.add_argument("stage", choices=["infer", "render"])
    ap.add_argument("--weights", help="UDDD-trained checkpoint (0 swimming, 1 struggling, 2 drowning)")
    ap.add_argument("--clips", default=str(repo / "demo" / "clips" / "manifest.json"))
    ap.add_argument("--states", default=str(repo / "demo" / "clips" / "states.json"))
    ap.add_argument("--out", default=str(repo / "demo" / "uddd_pool_demo.mp4"))
    ap.add_argument("--stats", default=str(repo / "demo" / "uddd_pool_demo_stats.json"))
    ap.add_argument("--tracker", default=str(repo / "configs" / "pool_bytetrack.yaml"))
    ap.add_argument("--imgsz", type=int, default=512)
    ap.add_argument("--conf", type=float, default=0.18)
    ap.add_argument("--fps", type=float, default=None, help="override the manifest fps")
    ap.add_argument("--crf", type=int, default=22)
    ap.add_argument("--max-output-width", type=int, default=1280,
                    help="the width the pipeline rescales each clip to before drawing")
    ap.add_argument("--class-names", default="swimming,struggling,drowning",
                    help="comma-separated names in the checkpoint's class order")
    ap.add_argument("--drown-classes", default="1,2",
                    help="class indices that feed the state machine's single drown signal")
    ap.add_argument("--model-line", default="yolov8s fine-tuned on UDDD · these clips are from the same UDDD recordings",
                    help="the one line on the opening card")
    ap.add_argument("--end-title", default="What this is not")
    ap.add_argument("--end-line",
                    default="Trained and evaluated on UDDD only: it does not transfer to unfamiliar pool footage.")
    ap.add_argument("--only", action="append", default=None, help="render only this clip name")
    ap.add_argument("--segments", default=str(repo / "demo" / "clips" / "segments"),
                    help="directory holding the rendered segments; re-running skips what is already there")
    ap.add_argument("--assemble", action="store_true", help="concatenate the segments and write the stats")
    ap.add_argument("--force", action="store_true", help="re-render segments that already exist")
    ap.add_argument("--max-frames", type=int, default=0, help="stop each clip after N frames (debug)")
    args = ap.parse_args()

    manifest = json.loads(Path(args.clips).read_text(encoding="utf-8"))
    if args.stage == "infer":
        if not args.weights:
            raise SystemExit("--weights is required for the infer stage")
        return stage_infer(args, manifest)
    payload = json.loads(Path(args.states).read_text(encoding="utf-8"))
    return stage_render(args, manifest, payload)


if __name__ == "__main__":
    raise SystemExit(main())
