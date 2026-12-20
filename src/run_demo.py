"""Command-line demo for the drowning-detection pipeline.

Runs Stages 1-3 (and Stage 4 if a behaviour checkpoint is given) over a video
file, a camera index or an RTSP/HTTP stream, and writes:

  * an annotated MP4 with the HUD burned in
  * a JSON report with per-frame telemetry, every event, and a per-swimmer summary

Examples
--------
    python src/run_demo.py --weights best.pt --source pool_clip.mp4
    python src/run_demo.py --weights best.pt --source 0 --display
    python src/run_demo.py --weights best.pt --source rtsp://cam/stream \
        --behavior-model runs/videomae_drown
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import List, Union

import cv2

SRC_DIR = Path(__file__).resolve().parent
REPO_ROOT = SRC_DIR.parent
sys.path.insert(0, str(SRC_DIR))

# realtime_pipeline is imported inside main(), not here: it pulls in torch and
# ultralytics, and importing it at module level made `--help` fail on any machine
# without the GPU stack instead of printing the options.

DEFAULT_TRACKER = REPO_ROOT / "configs" / "pool_bytetrack.yaml"

# A rectangle just inside the frame. Override with --roi "x1,y1 x2,y2 ..." in
# normalised coordinates when the water basin does not fill the frame, or use
# --auto-roi to let the colour segmentation find it.
FULL_FRAME_ROI = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]


def parse_roi(text: str) -> List[tuple]:
    """Parse a normalised polygon written either as ``x:y x:y ...`` or ``x,y x,y ...``.

    Both separators are accepted. The help text has always shown the comma form
    while the parser only split on ``:``, so following the documented example
    raised ValueError instead of parsing.
    """
    try:
        values = [float(token) for token in text.replace(",", " ").replace(":", " ").split()]
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"--roi contains a value that is not a number: {exc}") from exc
    if len(values) % 2:
        raise argparse.ArgumentTypeError("--roi needs an even number of coordinates (x and y per point)")
    points = list(zip(values[0::2], values[1::2]))
    if len(points) < 3:
        raise argparse.ArgumentTypeError(
            "--roi needs at least 3 points, e.g. --roi \"0.1,0.2 0.9,0.2 0.9,0.9\" or --roi \"0.1:0.2 0.9:0.2 0.9:0.9\""
        )
    return points


def main() -> int:
    """Run the pipeline over one source and write the annotated video and the JSON report."""
    ap = argparse.ArgumentParser(description="Real-time drowning and submersion detection")
    ap.add_argument("--weights", required=True, help="YOLO checkpoint with classes {0: swim, 1: drown}")
    ap.add_argument("--source", required=True, help="video file, camera index, or rtsp/http URL")
    ap.add_argument("--tracker", default=str(DEFAULT_TRACKER), help="ByteTrack config (default: configs/pool_bytetrack.yaml)")
    ap.add_argument("--behavior-model", default=None, help="VideoMAE checkpoint directory to enable Stage 4")
    ap.add_argument(
        "--roi", type=parse_roi, default=None,
        help='water polygon in normalised coordinates, "x1,y1 x2,y2 ..." (colons work too)',
    )
    ap.add_argument("--auto-roi", action="store_true", help="detect the water polygon by colour segmentation")
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--conf", type=float, default=0.18)
    ap.add_argument("--output", default="outputs/demo.mp4", help="annotated video path (empty string to skip)")
    ap.add_argument("--report", default="outputs/demo_report.json", help="JSON report path (empty string to skip)")
    ap.add_argument("--max-frames", type=int, default=0, help="stop after N frames (0 = whole source)")
    ap.add_argument("--realtime", action="store_true", help="pace a file source to its native FPS")
    ap.add_argument("--display", action="store_true", help="show the annotated stream in a window")
    ap.add_argument("--no-alerts", action="store_true", help="disable Telegram phone alerts even if the env vars are set")
    args = ap.parse_args()

    # Imported after argparse so that --help works without torch and ultralytics.
    from realtime_pipeline import RealtimeDrowningPipeline, TelegramAlerter

    source: Union[int, str] = int(args.source) if args.source.isdigit() else args.source

    # Telegram alerts read their settings from the environment and are a no-op when
    # TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are unset. See src/alerts.py.
    if args.no_alerts or TelegramAlerter is None:
        notifier = TelegramAlerter.disabled() if TelegramAlerter is not None else None
    else:
        notifier = TelegramAlerter.from_env()
    alerts_on = bool(notifier is not None and notifier.enabled)
    print(f"Telegram alerts: {'on' if alerts_on else 'off'}"
          + (f" (level: {notifier.config.min_level})" if alerts_on else ""))

    pipeline = RealtimeDrowningPipeline(
        weights_path=args.weights,
        tracker_cfg=args.tracker,
        imgsz=args.imgsz,
        conf_thresh=args.conf,
        water_roi_polygon=args.roi or FULL_FRAME_ROI,
        auto_detect_water_roi=args.auto_roi,
        draw_water_roi=bool(args.roi or args.auto_roi),
        behavior_model_path=args.behavior_model,
        notifier=notifier,
    )

    writer = None
    out_path = Path(args.output) if args.output else None
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)

    telemetry = []
    events = []
    detector = None
    started = time.perf_counter()

    def on_alert(ev: dict) -> None:
        events.append(ev)
        print(f"[ALERT] t={ev['timestamp_sec']:7.2f}s  {ev['event_type']:<24} swimmer #{ev['canonical_id']}  {ev['details']}")

    try:
        for packet in pipeline.stream(
            source=source,
            realtime_pacing=args.realtime,
            on_alert=on_alert,
        ):
            frame = packet["annotated_frame"]
            detector = packet["detector"]
            telemetry.append({
                "frame_idx": packet["frame_idx"],
                "timestamp_sec": packet["timestamp_sec"],
                "latency_ms": packet["latency_ms"],
                "inst_fps": packet["inst_fps"],
                "active_swimmers": sum(1 for s in packet["states"] if s["status"] == "ACTIVE"),
                "submerged_swimmers": sum(1 for s in packet["states"] if s["status"].startswith("SUBMERGED")),
            })

            if writer is None and out_path is not None:
                h, w = frame.shape[:2]
                writer = cv2.VideoWriter(str(out_path), cv2.VideoWriter_fourcc(*"mp4v"), packet["source_fps"], (w, h))
            if writer is not None:
                writer.write(frame)

            if args.display:
                cv2.imshow("Drowning detection", frame)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break

            if args.max_frames and len(telemetry) >= args.max_frames:
                break
    finally:
        if writer is not None:
            writer.release()
        if args.display:
            cv2.destroyAllWindows()
        if notifier is not None:
            # An alert queued in the last frames of the clip must still go out.
            notifier.flush(timeout=5.0)
            notifier.close()

    elapsed = time.perf_counter() - started
    latencies = [t["latency_ms"] for t in telemetry]
    report = {
        "source": str(source),
        "frames_processed": len(telemetry),
        "mean_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
        "p95_latency_ms": round(sorted(latencies)[int(0.95 * (len(latencies) - 1))], 2) if latencies else 0.0,
        "mean_throughput_fps": round(len(telemetry) / elapsed, 1) if elapsed > 0 else 0.0,
        "total_events": len(events),
        "telegram_alerts": "on" if alerts_on else "off",
        "events": events,
        "swimmers": detector.build_summary() if detector is not None else {},
    }

    if out_path is not None:
        print(f"Annotated video: {out_path}")
    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Report: {report_path}")

    print(f"{report['frames_processed']} frames · {report['mean_latency_ms']} ms/frame · "
          f"{report['mean_throughput_fps']} FPS · {report['total_events']} events")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
