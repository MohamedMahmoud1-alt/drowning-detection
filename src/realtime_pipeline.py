import math
import time
import logging
import warnings
import threading
from typing import Callable, Dict, Generator, List, Optional, Sequence, Tuple, Union

import cv2
import numpy as np
import torch
from ultralytics import YOLO

try:
    from submersion_detector import SubmersionConfig, SubmersionDetector, detect_pool_water_roi
except ImportError:
    from .submersion_detector import SubmersionConfig, SubmersionDetector, detect_pool_water_roi

try:  # optional: VideoMAE behaviour analysis (transformers is imported lazily inside)
    from drowning_analysis import VideoMAEConfig, VideoMAEThreatAnalyzer
except ImportError:
    try:
        from .drowning_analysis import VideoMAEConfig, VideoMAEThreatAnalyzer
    except ImportError:
        VideoMAEConfig = VideoMAEThreatAnalyzer = None

try:  # optional: Telegram phone alerts (stdlib only; a no-op when the env vars are unset)
    from alerts import TelegramAlerter
except ImportError:
    try:
        from .alerts import TelegramAlerter
    except ImportError:
        TelegramAlerter = None

try:  # optional: n8n incident webhook (stdlib only; a no-op when N8N_WEBHOOK_URL is unset)
    from incident_emitter import IncidentEmitter
except ImportError:
    try:
        from .incident_emitter import IncidentEmitter
    except ImportError:
        IncidentEmitter = None

warnings.filterwarnings("ignore", message=".*half.*deprecated.*")
logging.getLogger("ultralytics").setLevel(logging.ERROR)


class LatestFrameGrabber:
    """Reads a live source on its own thread and always hands over the newest frame.

    A camera or RTSP stream delivers frames whether or not anyone is ready for them.
    Reading it inline would make the pipeline fall behind the stream by an amount that
    never recovers; this reads continuously and discards everything but the latest
    frame, so the pipeline degrades by dropping frames instead. ``read_latest()``
    returns a copy, so the caller can hold it while the next frame arrives.
    """

    def __init__(self, source: Union[int, str]):
        self.cap = cv2.VideoCapture(source)
        if not self.cap.isOpened():
            raise RuntimeError(f"Unable to open live stream: {source}")
        self.fps = float(self.cap.get(cv2.CAP_PROP_FPS) or 30.0)
        self.width = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        self.height = int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        self._lock = threading.Lock()
        self._frame: Optional[np.ndarray] = None
        self._grabbed_idx: int = -1
        self._stopped = False
        self._thread = threading.Thread(target=self._reader_loop, daemon=True)
        self._thread.start()

    def _reader_loop(self):
        idx = 0
        while not self._stopped:
            ok, frame = self.cap.read()
            if not ok:
                self._stopped = True
                break
            with self._lock:
                self._frame = frame
                self._grabbed_idx = idx
            idx += 1

    def read_latest(self, last_processed_idx: int, timeout_sec: float = 2.0) -> Tuple[bool, Optional[np.ndarray], int]:
        """Return the newest frame that has not been processed yet.

        Blocks up to ``timeout_sec`` for one to arrive. Returns ``(ok, frame, index)``;
        ``ok`` is False when the source ended or the wait timed out, in which case the
        index is the one passed in.
        """
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            with self._lock:
                if self._frame is not None and self._grabbed_idx > last_processed_idx:
                    return True, self._frame.copy(), self._grabbed_idx
            if self._stopped:
                return False, None, last_processed_idx
            time.sleep(0.002)
        return False, None, last_processed_idx

    def release(self):
        """Stop the reader thread and release the capture device."""
        self._stopped = True
        self._thread.join(timeout=1.0)
        self.cap.release()


STATUS_COLORS_BGR = {
    "ACTIVE": (50, 235, 110),             # Electric Lime (high contrast over blue water)
    "SURFACE_DISTRESS": (0, 140, 255),    # Bright Orange
    "OCCLUDED": (0, 230, 255),            # Vivid Yellow
    "SUBMERGED_NORMAL": (0, 140, 255),    # Bright Orange
    "SUBMERGED_WARNING": (45, 20, 255),   # Crimson Red
    "SUBMERGED_CRITICAL": (30, 0, 235),   # Deep Alarm Red
    "EXITED": (180, 180, 180),            # Neutral Gray
}


def draw_realtime_hud(
    frame: np.ndarray,
    states: List[dict],
    frame_idx: int,
    ts_sec: float,
    inst_fps: float,
    latency_ms: float,
    water_roi_polygon: Optional[Sequence[Tuple[float, float]]] = None,
    show_behavior: bool = False,
) -> np.ndarray:
    """Draw the annotated frame: boxes, status colours, a ring for submerged swimmers, the banner.

    Returns a new image; the input frame is not modified. The colours are the ones in
    ``STATUS_COLORS_BGR``, and a swimmer whose status is ``ACTIVE`` is still drawn as
    in distress when the model or the behaviour layer says so, because that is the
    case the detector can see and the state machine has not escalated yet.
    """
    out_h, out_w = frame.shape[:2]
    canvas = frame.copy()

    if water_roi_polygon and len(water_roi_polygon) >= 3:
        pts = np.array([[int(x * out_w), int(y * out_h)] for x, y in water_roi_polygon], dtype=np.int32)
        cv2.polylines(canvas, [pts], isClosed=True, color=(50, 235, 110), thickness=1, lineType=cv2.LINE_AA)

    submerged_cnt = 0
    crit_cnt = 0

    for st in states:
        status = st["status"]
        color = STATUS_COLORS_BGR.get(status, (50, 235, 110))
        cid = st["canonical_id"]

        if status == "ACTIVE":
            x1, y1 = int(st["x1"]), int(st["y1"])
            x2, y2 = int(st["x2"]), int(st["y2"])
            surf_sec = st.get("surface_distress_sec", 0.0)
            b_level = st.get("behavior_level", "NONE")
            b_prob = st.get("behavior_threat", 0.0)
            is_critical = surf_sec >= 5.0 or b_level == "CRITICAL"
            is_distress = st["drown_ema"] >= 0.45 or surf_sec >= 2.0 or b_level != "NONE"
            if is_distress:
                color = STATUS_COLORS_BGR["SUBMERGED_CRITICAL"] if is_critical else STATUS_COLORS_BGR["SURFACE_DISTRESS"]
                if is_critical:
                    crit_cnt += 1
            cv2.rectangle(canvas, (x1 - 1, y1 - 1), (x2 + 1, y2 + 1), (15, 23, 42), 3)
            cv2.rectangle(canvas, (x1, y1), (x2, y2), color, 2)

            if surf_sec >= 2.0 or st["drown_ema"] >= 0.45:
                state_tag = f"DISTRESS {surf_sec:.1f}s"
            elif b_level != "NONE":
                state_tag = f"THREAT {b_prob:.0%}"
            else:
                state_tag = f"risk:{st['risk_score']:.2f}"
            if show_behavior and b_level == "NONE" and surf_sec < 2.0:
                state_tag += f" AI:{b_prob:.2f}"
            label = f"ID:{cid} | {state_tag}"
            cv2.rectangle(canvas, (x1, max(0, y1 - 22)), (x1 + len(label) * 8 + 8, y1), color, -1)
            fg = (255, 255, 255) if is_critical else (15, 23, 42)
            cv2.putText(canvas, label, (x1 + 4, max(15, y1 - 5)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.48, fg, 2, cv2.LINE_AA)

        elif status.startswith("SUBMERGED") or status == "OCCLUDED":
            if status.startswith("SUBMERGED"):
                submerged_cnt += 1
            if status == "SUBMERGED_CRITICAL":
                crit_cnt += 1

            px, py = int(st["pred_cx"]), int(st["pred_cy"])
            radius = 18 + int(5 * math.sin(frame_idx * 0.35)) if status.startswith("SUBMERGED") else 14
            cv2.circle(canvas, (px, py), radius + 2, (15, 23, 42), 4)
            cv2.circle(canvas, (px, py), radius, color, 2)
            cv2.line(canvas, (px - 9, py), (px + 9, py), color, 2)
            cv2.line(canvas, (px, py - 9), (px, py + 9), color, 2)

            tag = (
                f"ID:{cid} | OCCLUDED"
                if status == "OCCLUDED"
                else f"ID:{cid} | {status.replace('SUBMERGED_', '')}: {st['submerged_sec']:.1f}s"
            )
            tx = max(8, min(out_w - 250, px - 60))
            ty = max(32, py - radius - 8)
            cv2.rectangle(canvas, (tx, ty - 20), (tx + len(tag) * 8 + 10, ty + 4), color, -1)
            fg = (255, 255, 255) if ("WARNING" in status or "CRITICAL" in status) else (15, 23, 42)
            cv2.putText(canvas, tag, (tx + 5, ty - 3),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.48, fg, 2, cv2.LINE_AA)

    overlay = canvas.copy()
    cv2.rectangle(overlay, (12, 12), (520, 86), (15, 23, 42), -1)
    cv2.addWeighted(overlay, 0.82, canvas, 0.18, 0, canvas)

    banner = "CRITICAL ALARM" if crit_cnt > 0 else ("SUBMERGED" if submerged_cnt > 0 else "LIVE CLEAR")
    banner_bgr = (45, 20, 255) if crit_cnt > 0 else ((0, 140, 255) if submerged_cnt > 0 else (50, 235, 110))
    cv2.putText(canvas, f"LIVE t={ts_sec:5.2f}s | {inst_fps:4.1f} FPS ({latency_ms:4.1f}ms) | {banner}",
                (20, 38), cv2.FONT_HERSHEY_SIMPLEX, 0.50, banner_bgr, 2, cv2.LINE_AA)
    info = (f"Active: {sum(1 for s in states if s['status'] == 'ACTIVE')} | "
            f"Submerged: {submerged_cnt} | Critical: {crit_cnt}")
    if show_behavior:
        info += f" | AI threats: {sum(1 for s in states if s.get('behavior_level', 'NONE') != 'NONE')}"
    cv2.putText(canvas, info,
                (20, 68), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (241, 245, 249), 1, cv2.LINE_AA)
    return canvas


class RealtimeDrowningPipeline:
    """Stages 1-4 wired together: capture, detection, tracking, temporal engine, output.

    Construct it once per process (it loads the checkpoint and warms the GPU), then
    call :meth:`stream` for each source. Everything optional is off unless asked for:
    Stage 4 needs ``behavior_model_path``, Telegram needs ``TELEGRAM_BOT_TOKEN`` and
    ``TELEGRAM_CHAT_ID`` in the environment, and the n8n incident webhook needs
    ``N8N_WEBHOOK_URL``. With none of them set the pipeline is detection, tracking,
    the state machine and the HUD.
    """

    def __init__(
        self,
        weights_path: str,
        tracker_cfg: str = "bytetrack.yaml",
        imgsz: int = 640,
        conf_thresh: float = 0.18,
        iou_thresh: float = 0.50,
        min_box_area_ratio: float = 0.00012,
        water_roi_polygon: Optional[List[Tuple[float, float]]] = None,
        auto_detect_water_roi: bool = False,
        draw_water_roi: bool = True,
        device: Optional[Union[int, str]] = None,
        behavior_model_path: Optional[str] = None,
        behavior_cfg: Optional["VideoMAEConfig"] = None,
        notifier: Optional[object] = None,
        incident_emitter: Optional[object] = None,
        disable_incidents: bool = False,
        class_names: Optional[Dict[int, str]] = None,
        drown_class_ids: Optional[Sequence[int]] = None,
        draw_hud: bool = True,
    ):
        self.device = (0 if torch.cuda.is_available() else "cpu") if device is None else device
        self.use_half = (self.device != "cpu") and torch.cuda.is_available() and not str(weights_path).endswith(".engine")
        self.model = YOLO(weights_path)
        self.tracker_cfg = tracker_cfg
        self.imgsz = imgsz
        self.conf_thresh = conf_thresh
        self.iou_thresh = iou_thresh
        self.min_box_area_ratio = min_box_area_ratio
        self.water_roi_polygon = water_roi_polygon or [(0.03, 0.08), (0.97, 0.08), (0.97, 0.96), (0.03, 0.96)]
        self.auto_detect_water_roi = auto_detect_water_roi
        self.draw_water_roi = draw_water_roi
        # The project's own checkpoint is 0=swim, 1=drown. A checkpoint with a
        # different head (UDDD is 0=swimming, 1=struggling, 2=drowning) passes its
        # own names and the class indices that mean "in distress"; the tracker, the
        # canonical-id layer and the state machine are unchanged either way.
        self.class_names = dict(class_names) if class_names else {0: "swim", 1: "drown"}
        self.drown_class_ids = tuple(drown_class_ids) if drown_class_ids else (1,)
        self.draw_hud = draw_hud

        # Warm up GPU kernels so frame 0 has no cold-start latency spike
        dummy = np.zeros((self.imgsz, self.imgsz, 3), dtype=np.uint8)
        with torch.inference_mode():
            for _ in range(2):
                self.model.predict(source=dummy, imgsz=self.imgsz, device=self.device, half=self.use_half, verbose=False)

        # Optional VideoMAE behaviour analysis (movement -> P(threat)); pipeline works unchanged without it.
        self.behavior: Optional["VideoMAEThreatAnalyzer"] = None
        if behavior_model_path or behavior_cfg:
            if VideoMAEThreatAnalyzer is None:
                raise ImportError("drowning_analysis.py not found next to realtime_pipeline.py")
            cfg = behavior_cfg or VideoMAEConfig(model_path=behavior_model_path, device=self.device)
            self.behavior = VideoMAEThreatAnalyzer(cfg)

        # Phone alerts (Telegram). Built from the environment unless a notifier is passed in;
        # with TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID unset it is a no-op and nothing changes.
        self._owns_notifier = notifier is None
        if notifier is None and TelegramAlerter is not None:
            notifier = TelegramAlerter.from_env()
        self.notifier = notifier

        # Incident webhook to n8n: the stateful half of the response chain (sheet log,
        # ACK, escalation, closing report). Built per stream, because it needs the
        # source name and the fps. A no-op when N8N_WEBHOOK_URL is unset, and the
        # Telegram alerter above is its fallback if the hand-off fails.
        self._incident_emitter = incident_emitter
        self._owns_emitter = incident_emitter is None
        self.disable_incidents = disable_incidents
        self.incident_emitter = incident_emitter

    @staticmethod
    def _enrich_event(ev: dict, states: dict, frame: np.ndarray, roi) -> dict:
        """Add the per-frame facts an incident payload needs but the event lacks.

        The detector's event carries the swimmer id, the state and the evidence,
        but not the box or the frame size; the payload needs the box to crop the
        image and to say where in the pool the swimmer is.
        """
        st = states.get(ev.get("canonical_id")) or {}
        enriched = dict(ev)
        if "x1" in st:
            enriched["box"] = [st["x1"], st["y1"], st["x2"], st["y2"]]
        enriched["status"] = st.get("status")
        enriched["drown_ema"] = st.get("drown_ema")
        enriched["risk_score"] = st.get("risk_score")
        enriched["frame_width"] = int(frame.shape[1])
        enriched["frame_height"] = int(frame.shape[0])
        enriched["water_roi_polygon"] = roi
        return enriched

    @staticmethod
    def _processed_size(width: int, height: int, max_width: int) -> Tuple[int, int]:
        """The (width, height) a frame is processed at: at most ``max_width``, both even.

        This is the single place the size is decided. ``stream()`` takes ``frame_area``
        for the minimum-box-area filter from it and ``_normalize_frame_resolution()``
        resizes to it, so the area the filter divides by is the area the boxes were
        measured in. Computing it twice is how the two drift apart and silently change
        which boxes are dropped.
        """
        scale = min(1.0, max_width / max(width, 1)) if max_width > 0 else 1.0
        out_w = int(round(width * scale))
        out_h = int(round(height * scale))
        return out_w - (out_w % 2), out_h - (out_h % 2)

    @staticmethod
    def _normalize_frame_resolution(frame: np.ndarray, max_width: int) -> np.ndarray:
        """Resize a frame to the processed size, preserving the aspect ratio."""
        h, w = frame.shape[:2]
        if max_width > 0 and w > max_width:
            new_w, new_h = RealtimeDrowningPipeline._processed_size(w, h, max_width)
            return cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_AREA)
        return frame

    def _extract_detections(self, res, frame_area: int) -> List[dict]:
        detections = []
        if res.boxes is None or res.boxes.id is None:
            return detections

        xyxy = res.boxes.xyxy.cpu().numpy()
        tids = res.boxes.id.int().cpu().tolist()
        cids = res.boxes.cls.int().cpu().tolist()
        confs = res.boxes.conf.cpu().tolist()

        for box, tid, cid, conf in zip(xyxy, tids, cids, confs):
            x1, y1, x2, y2 = map(float, box)
            w, h = max(0.0, x2 - x1), max(0.0, y2 - y1)
            if (w * h) / frame_area < self.min_box_area_ratio:
                continue
            detections.append({
                "track_id": int(tid),
                "class_id": int(cid),
                "class_name": self.class_names.get(int(cid), str(cid)),
                "confidence": float(conf),
                "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                "cx": (x1 + x2) / 2.0,
                "cy": (y1 + y2) / 2.0,
            })
        return detections

    def stream(
        self,
        source: Union[int, str],
        frame_stride: int = 1,
        realtime_pacing: bool = False,
        max_output_width: int = 1280,
        on_alert: Optional[Callable[[dict], None]] = None,
    ) -> Generator[dict, None, None]:
        """Run the pipeline over one source and yield one packet per processed frame.

        ``source`` is a video path, a camera index, or an ``rtsp://``/``http(s)://`` URL.
        Each packet carries the annotated frame, the per-swimmer states, the events that
        fired on that frame, and the frame's latency and throughput. ``on_alert`` is
        called with every event before the packet is yielded. Live sources are read
        newest-frame-only and drop frames rather than falling behind; file sources can
        be paced to their native fps with ``realtime_pacing`` or run as fast as the GPU
        allows. The generator owns the alerting side-channels: it flushes and closes
        them when the source ends, so the events from the last seconds still go out.
        """
        is_live_camera = isinstance(source, int) or (
            isinstance(source, str) and source.lower().startswith(("rtsp://", "http://", "https://"))
        )

        if is_live_camera:
            grabber = LatestFrameGrabber(source)
            fps = grabber.fps
            raw_w, raw_h = grabber.width, grabber.height
        else:
            cap = cv2.VideoCapture(str(source))
            if not cap.isOpened():
                raise RuntimeError(f"Could not open video source: {source}")
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
            raw_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            raw_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

        proc_w, proc_h = self._processed_size(raw_w, raw_h, max_output_width)

        emitter = self._incident_emitter
        if emitter is None and IncidentEmitter is not None and not self.disable_incidents:
            emitter = IncidentEmitter.from_env(fallback=self.notifier, source_video=str(source), fps=fps)
        self.incident_emitter = emitter

        detector = None
        active_roi = self.water_roi_polygon
        frame_area = max(proc_w * proc_h, 1)
        stream_wall_start = time.perf_counter()
        last_processed = -1
        dropped_frames = 0
        if self.behavior is not None:
            # live / paced streams: background worker (never blocks the video loop);
            # offline as-fast-as-possible: inline inference so results line up with video time
            self.behavior.reset(async_mode=is_live_camera or realtime_pacing)

        try:
            with torch.inference_mode():
                while True:
                    if is_live_camera:
                        ok, raw_frame, f_idx = grabber.read_latest(last_processed)
                        if not ok or raw_frame is None:
                            break
                        if last_processed >= 0 and f_idx > last_processed + 1:
                            dropped_frames += (f_idx - last_processed - 1)
                        last_processed = f_idx
                        ts_sec = time.perf_counter() - stream_wall_start
                    else:
                        ok, raw_frame = cap.read()
                        if not ok:
                            break
                        f_idx = last_processed + 1
                        last_processed = f_idx
                        ts_sec = f_idx / fps

                    if frame_stride > 1 and (f_idx % frame_stride != 0):
                        continue

                    frame = self._normalize_frame_resolution(raw_frame, max_output_width)

                    if detector is None:
                        if self.auto_detect_water_roi:
                            active_roi = detect_pool_water_roi(frame, fallback_polygon=self.water_roi_polygon)
                        detector = SubmersionDetector(
                            SubmersionConfig(
                                fps=fps,
                                frame_width=frame.shape[1],
                                frame_height=frame.shape[0],
                                water_roi_polygon=active_roi,
                                drown_class_ids=self.drown_class_ids,
                            )
                        )

                    t_frame_start = time.perf_counter()

                    res = self.model.track(
                        source=frame,
                        tracker=self.tracker_cfg,
                        persist=True,
                        imgsz=self.imgsz,
                        conf=self.conf_thresh,
                        iou=self.iou_thresh,
                        device=self.device,
                        half=self.use_half,
                        verbose=False,
                    )[0]

                    detections = self._extract_detections(res, frame_area)
                    if self.behavior is not None:
                        detector.update_behavior(self.behavior.get_scores(ts_sec), ts_sec)
                    states, new_events = detector.step(f_idx, detections, timestamp_sec=ts_sec)
                    if self.behavior is not None:
                        self.behavior.update(frame, states, ts_sec)

                    state_by_id = {st["canonical_id"]: st for st in states}
                    for ev in new_events:
                        if on_alert is not None:
                            on_alert(ev)
                        if self.notifier is not None:
                            self.notifier.handle_event(ev)
                        if emitter is not None:
                            emitter.handle_event(
                                self._enrich_event(ev, state_by_id, frame, active_roi), frame=frame
                            )

                    infer_ms = (time.perf_counter() - t_frame_start) * 1000.0
                    inst_fps = 1000.0 / max(infer_ms, 1e-3)
                    annotated = frame if not self.draw_hud else draw_realtime_hud(
                        frame,
                        states,
                        f_idx,
                        ts_sec,
                        inst_fps,
                        infer_ms,
                        water_roi_polygon=active_roi if self.draw_water_roi else None,
                        show_behavior=self.behavior is not None,
                    )

                    if not is_live_camera and realtime_pacing:
                        target_elapsed = ts_sec
                        actual_elapsed = time.perf_counter() - stream_wall_start
                        if target_elapsed > actual_elapsed:
                            time.sleep(target_elapsed - actual_elapsed)

                    yield {
                        "frame_idx": f_idx,
                        "source_fps": round(fps, 3),
                        "timestamp_sec": round(ts_sec, 3),
                        "latency_ms": round(infer_ms, 2),
                        "inst_fps": round(inst_fps, 1),
                        "dropped_frames": dropped_frames,
                        "water_roi_polygon": active_roi,
                        "states": states,
                        "new_events": new_events,
                        "annotated_frame": annotated,
                        "behavior_scores": self.behavior.get_scores(ts_sec) if self.behavior is not None else {},
                        "detector": detector,
                    }
        finally:
            if self.behavior is not None:
                self.behavior.stop()
            if emitter is not None and self._owns_emitter:
                emitter.flush(timeout=5.0)
                emitter.close()
            if self.notifier is not None and self._owns_notifier:
                # Flush before closing: close() stops the worker, and an alert that
                # was still queued when the stream ended would never be sent.
                self.notifier.flush(timeout=5.0)
                self.notifier.close()
            if is_live_camera:
                grabber.release()
            else:
                cap.release()


def main() -> None:
    import argparse
    import json

    ap = argparse.ArgumentParser(description="Real-time drowning detection (YOLO + tracking + VideoMAE)")
    ap.add_argument("--source", required=True, help="video file, camera index, or rtsp/http URL")
    ap.add_argument("--weights", required=True, help="YOLO weights (classes: 0=swim, 1=drown)")
    ap.add_argument("--behavior-model", default=None, help="VideoMAE checkpoint dir from drowning_analysis.py train")
    ap.add_argument("--auto-roi", action="store_true", help="auto-detect the pool water polygon")
    ap.add_argument("--no-display", action="store_true")
    ap.add_argument("--no-alerts", action="store_true", help="disable Telegram phone alerts even if the env vars are set")
    ap.add_argument("--no-incidents", action="store_true", help="disable the n8n incident webhook even if N8N_WEBHOOK_URL is set")
    args = ap.parse_args()

    source: Union[int, str] = int(args.source) if args.source.isdigit() else args.source
    notifier = TelegramAlerter.disabled() if (args.no_alerts and TelegramAlerter is not None) else None
    pipe = RealtimeDrowningPipeline(
        weights_path=args.weights,
        auto_detect_water_roi=args.auto_roi,
        behavior_model_path=args.behavior_model,
        notifier=notifier,
        disable_incidents=args.no_incidents,
    )
    print(f"Telegram alerts: {'on' if pipe.notifier is not None and pipe.notifier.enabled else 'off'}")
    print(f"n8n incidents:   {'on' if (IncidentEmitter is not None and not args.no_incidents and IncidentEmitter.from_env().enabled) else 'off'}")
    last = None
    try:
        for out in pipe.stream(source, realtime_pacing=True,
                               on_alert=lambda ev: print(f"[ALERT] t={ev['timestamp_sec']:.2f}s {ev['event_type']}: {ev['details']}")):
            last = out
            if not args.no_display:
                cv2.imshow("Drowning detection", out["annotated_frame"])
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break
    finally:
        cv2.destroyAllWindows()
    if last is not None:
        summary = last["detector"].build_summary()
        print(json.dumps(summary, indent=2))
        emitter = getattr(pipe, "incident_emitter", None)
        if emitter is not None and emitter.enabled:
            events = last["detector"].events
            counts: dict = {}
            for ev in events:
                counts[ev["event_type"]] = counts.get(ev["event_type"], 0) + 1
            emitter.emit_video_summary({
                "source_video": str(source),
                "duration_sec": round(last["timestamp_sec"], 2),
                "events_total": len(events),
                "incidents_total": len({
                    ev["canonical_id"] for ev in events
                    if ev["event_type"] in ("CRITICAL_DROWNING_ALARM", "SURFACE_DROWNING_CRITICAL",
                                            "SUBMERSION_WARNING", "SURFACE_DROWNING_WARNING",
                                            "BEHAVIOR_THREAT_WARNING", "BEHAVIOR_THREAT_CRITICAL")
                }),
                "counts_by_type": counts,
                "swimmers": summary["swimmers"],
            }, events)
            emitter.flush(timeout=10.0)
            print(f"Video summary posted to n8n: {emitter.stats()}")


if __name__ == "__main__":
    main()
