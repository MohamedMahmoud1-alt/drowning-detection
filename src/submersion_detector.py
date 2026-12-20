import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np


@dataclass
class SubmersionConfig:
    """Every threshold the temporal engine uses, in one place.

    The defaults are the values this project ships and the ones `docs/ARCHITECTURE.md`
    documents. The pipeline builds a config per stream so that ``fps`` and the frame
    size match the source; everything else keeps its default unless a caller overrides
    it. Times are seconds, distances are pixels, and the rest are ratios, as named.
    """

    fps: float = 30.0
    frame_width: int = 1280
    frame_height: int = 720

    min_valid_track_sec: float = 0.50
    resurface_confirm_sec: float = 0.40
    reid_max_gap_sec: float = 6.00
    reid_base_radius_factor: float = 1.45
    reid_swim_speed_diag_sec: float = 1.15
    reid_min_scale_ratio: float = 0.28
    max_track_retention_sec: float = 18.0

    border_margin_ratio: float = 0.025
    border_box_factor: float = 0.35
    edge_reid_gap_sec: float = 3.00
    # A track counts as leaving through the frame edge only when it is also moving
    # at least this fast, in px/s, in the direction of that edge. Without it, a
    # swimmer who happens to be drawn near the border is marked as an exit.
    border_exit_speed_px_s: float = 15.0

    occlusion_iou_thresh: float = 0.20
    occlusion_dist_factor: float = 0.85
    occlusion_grace_sec: float = 2.50

    warning_sec_normal: float = 5.00
    critical_sec_normal: float = 10.00
    warning_sec_high_risk: float = 2.00
    critical_sec_high_risk: float = 4.50

    # Which model class indices count as the pipeline's single binary drown signal.
    # The project's own two-class model is 0=swim, 1=drown, so the default is (1,).
    # A three-class pool model (0=swimming, 1=struggling, 2=drowning) passes (1, 2):
    # see docs/UDDD-DEMO.md for why both non-swimming classes feed one signal.
    drown_class_ids: Tuple[int, ...] = (1,)

    surface_drown_thresh: float = 0.45
    surface_warning_sec: float = 2.50
    surface_critical_sec: float = 5.00

    drown_prior_thresh: float = 0.35
    ema_alpha: float = 0.30

    # --- VideoMAE behaviour-analysis fusion (see drowning_analysis.py) ---
    behavior_warning_thresh: float = 0.60    # P(threat) needed to count as "threatening movement"
    behavior_critical_thresh: float = 0.85
    behavior_warning_sec: float = 1.50       # ...sustained this long -> WARNING (>= 2 consecutive clips)
    behavior_critical_sec: float = 3.00      # ...sustained this long (and >= critical_thresh) -> CRITICAL
    behavior_stale_sec: float = 3.00         # no fresh VideoMAE result for this long -> score decays
    behavior_risk_weight: float = 0.80       # how strongly behaviour lifts the fused risk score
    water_roi_polygon: List[Tuple[float, float]] = field(
        default_factory=lambda: [(0.03, 0.08), (0.97, 0.08), (0.97, 0.96), (0.03, 0.96)]
    )


@dataclass
class SwimmerTrack:
    """One canonical swimmer and everything the state machine knows about them.

    Raw ByteTrack IDs are merged into a single ``SwimmerTrack`` (their IDs are kept in
    ``raw_ids``), so the fields here survive a swimmer disappearing behind another one
    or going under. ``status`` is the state-machine state and drives the HUD and the
    event catalogue; ``drown_ema``, ``sink_cue`` and ``conf_drop_cue`` are the three
    cues the transitions are computed from.
    """

    canonical_id: int
    first_frame: int
    first_sec: float
    last_frame: int
    last_sec: float
    last_bbox: Tuple[float, float, float, float]
    last_cx: float
    last_cy: float
    last_diag: float
    last_area: float

    vx: float = 0.0
    vy: float = 0.0
    drown_ema: float = 0.0
    max_drown_ema: float = 0.0          # highest drown_ema this swimmer ever reached
    sink_cue: float = 0.0
    conf_drop_cue: float = 0.0

    last_class_id: int = -1                  # detector class index on the last sighting
    last_confidence: float = 0.0             # detector confidence on the last sighting

    behavior_threat: float = 0.0             # latest VideoMAE P(threat), 0..1
    behavior_label: str = ""
    behavior_updated_sec: Optional[float] = None
    behavior_sec: float = 0.0                # how long the threat score stayed above the warning threshold
    behavior_level: str = "NONE"             # NONE | WARNING | CRITICAL
    max_behavior_threat: float = 0.0
    behavior_logged_warning: bool = False
    behavior_logged_critical: bool = False

    visible_frames: int = 0
    drown_frames: int = 0
    consec_visible_sec: float = 0.0
    surface_distress_sec: float = 0.0
    history: List[dict] = field(default_factory=list)
    raw_ids: List[int] = field(default_factory=list)

    status: str = "ACTIVE"
    disappear_reason: str = "NONE"
    occluder_id: Optional[int] = None
    missing_since_frame: Optional[int] = None
    missing_since_sec: Optional[float] = None
    submerged_sec: float = 0.0
    max_submerged_sec: float = 0.0
    risk_score: float = 0.0
    submersion_episodes: int = 0
    alert_logged_warning: bool = False
    alert_logged_critical: bool = False
    surface_logged_warning: bool = False
    surface_logged_critical: bool = False


def compute_iou(box_a: Tuple[float, float, float, float], box_b: Tuple[float, float, float, float]) -> float:
    """Intersection over union of two ``(x1, y1, x2, y2)`` boxes, in ``[0, 1]``."""
    ax1, ay1, ax2, ay2 = box_a
    bx1, by1, bx2, by2 = box_b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    denom = area_a + area_b - inter
    return inter / denom if denom > 0.0 else 0.0


def point_in_polygon(px: float, py: float, polygon: Sequence[Tuple[float, float]]) -> bool:
    """Ray-casting point-in-polygon test, in the same normalised space as the polygon.

    A polygon with fewer than three points cannot enclose anything, and the default
    ROI is a rectangle, so a degenerate polygon returns ``True`` (treat the whole
    frame as water) rather than marking every swimmer as having left the pool.
    """
    if len(polygon) < 3:
        return True
    inside = False
    n = len(polygon)
    j = n - 1
    for i in range(n):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        # Ray cast towards +x. The denominator must keep its sign: an edge that
        # runs upward (yj < yi) crosses the ray on the other side of the edge, and
        # taking abs() mirrors the intersection point about xi. The guard on the
        # next line already guarantees yj != yi, so the division is safe.
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside


def detect_pool_water_roi(
    frame_bgr: np.ndarray,
    fallback_polygon: Optional[List[Tuple[float, float]]] = None,
) -> List[Tuple[float, float]]:
    """Find the water surface by colour and return it as a normalised polygon.

    Segments the pool-blue hue range, keeps the largest contour, and simplifies its
    convex hull to a handful of points. Falls back to ``fallback_polygon`` (or the
    default rectangle) whenever the frame is empty, no contour covers at least a
    quarter of the frame, or the hull is too simple to be a pool. It is a heuristic
    for one camera geometry, not a calibration: see ``docs/EVALUATION.md``.
    """
    fallback = fallback_polygon or [(0.03, 0.08), (0.97, 0.08), (0.97, 0.96), (0.03, 0.96)]
    if frame_bgr is None or frame_bgr.size == 0:
        return fallback
    h, w = frame_bgr.shape[:2]
    hsv = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HSV)
    # Pool water hue range (cyan-blue to turquoise) with moderate-to-high saturation/value
    mask = cv2.inRange(hsv, np.array([75, 35, 50], dtype=np.uint8), np.array([135, 255, 255], dtype=np.uint8))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)

    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return fallback
    largest = max(contours, key=cv2.contourArea)
    if cv2.contourArea(largest) < 0.25 * (w * h):
        return fallback

    hull = cv2.convexHull(largest)
    eps = 0.02 * cv2.arcLength(hull, True)
    approx = cv2.approxPolyDP(hull, eps, True)
    if len(approx) < 4:
        return fallback

    poly = [
        (round(float(np.clip(pt[0][0] / w, 0.01, 0.99)), 4), round(float(np.clip(pt[0][1] / h, 0.01, 0.99)), 4))
        for pt in approx
    ]
    return poly


class SubmersionDetector:
    """Stage 3: canonical swimmer identities and the temporal state machine.

    Feed it one frame of detections at a time with :meth:`step`. It merges fragmented
    raw tracker IDs into canonical swimmers, rejects noise tracks, classifies a
    disappearance as an exit, an occlusion or a submersion, runs the warning and
    critical timers, and returns the per-swimmer state plus any events that fired on
    that frame. It is pure Python and numpy: no torch, no video, no network, which is
    why the unit tests can drive it frame by frame.
    """

    def __init__(self, config: Optional[SubmersionConfig] = None):
        self.cfg = config or SubmersionConfig()
        self.tracks: Dict[int, SwimmerTrack] = {}
        self.raw_to_canonical: Dict[int, int] = {}
        self.next_canonical_id: int = 1
        self.events: List[dict] = []

    def _is_inside_water(self, bbox: Tuple[float, float, float, float]) -> bool:
        anchor_x = ((bbox[0] + bbox[2]) * 0.5) / max(float(self.cfg.frame_width), 1.0)
        anchor_y = ((bbox[1] + bbox[3]) * 0.5) / max(float(self.cfg.frame_height), 1.0)
        return point_in_polygon(anchor_x, anchor_y, self.cfg.water_roi_polygon)

    def _is_high_risk_swimmer(self, trk: SwimmerTrack) -> bool:
        return (
            (trk.drown_ema >= self.cfg.drown_prior_thresh)
            or (trk.drown_ema >= 0.22 and trk.sink_cue >= 0.50)
            or (trk.behavior_threat >= self.cfg.behavior_warning_thresh)
        )

    def _behavior_effect(self, trk: SwimmerTrack) -> float:
        """VideoMAE threat probability re-scaled so that <=0.30 (normal swimming noise) contributes nothing."""
        return max(0.0, min(1.0, (trk.behavior_threat - 0.30) / 0.70))

    def _predict_position(self, trk: SwimmerTrack, dt_sec: float) -> Tuple[float, float]:
        damping = (1.0 - math.exp(-0.6 * max(dt_sec, 0.0))) / 0.6 if dt_sec > 0 else 0.0
        pred_cx = min(max(trk.last_cx + trk.vx * damping, 0.0), float(self.cfg.frame_width))
        pred_cy = min(max(trk.last_cy + trk.vy * damping, 0.0), float(self.cfg.frame_height))
        return pred_cx, pred_cy

    def _match_lost_track(
        self,
        cx: float,
        cy: float,
        area: float,
        current_sec: float,
        already_matched: set,
    ) -> Optional[int]:
        best_cid = None
        best_cost = float("inf")

        for cid, trk in self.tracks.items():
            if cid in already_matched or trk.status == "ACTIVE" or trk.missing_since_sec is None:
                continue
            if trk.disappear_reason in ("NOISE", "DECK_EXIT"):
                continue

            dt = current_sec - trk.missing_since_sec
            max_gap = self.cfg.edge_reid_gap_sec if trk.disappear_reason == "EXITED" else self.cfg.reid_max_gap_sec
            if dt <= 0.0 or dt > max_gap:
                continue

            pred_cx, pred_cy = self._predict_position(trk, dt)
            dist = math.hypot(cx - pred_cx, cy - pred_cy)
            max_radius = (
                self.cfg.reid_base_radius_factor * trk.last_diag
                + self.cfg.reid_swim_speed_diag_sec * trk.last_diag * dt
            )
            if dist > max_radius:
                continue

            scale_ratio = min(area, trk.last_area) / max(area, trk.last_area, 1e-6)
            if scale_ratio < self.cfg.reid_min_scale_ratio:
                continue

            cost = (dist / max(max_radius, 1.0)) + 0.25 * (1.0 - scale_ratio)
            if cost < best_cost:
                best_cost = cost
                best_cid = cid

        return best_cid

    def _check_boundary_exit(self, trk: SwimmerTrack) -> bool:
        x1, y1, x2, y2 = trk.last_bbox
        w, h = max(x2 - x1, 1.0), max(y2 - y1, 1.0)
        W, H = float(self.cfg.frame_width), float(self.cfg.frame_height)

        margin_x = max(self.cfg.border_margin_ratio * W, self.cfg.border_box_factor * w)
        margin_y = max(self.cfg.border_margin_ratio * H, self.cfg.border_box_factor * h)

        speed = self.cfg.border_exit_speed_px_s
        at_border = (
            (x1 <= margin_x and trk.vx <= speed)
            or (x2 >= W - margin_x and trk.vx >= -speed)
            or (y1 <= margin_y and trk.vy <= speed)
            or (y2 >= H - margin_y and trk.vy >= -speed)
        )
        if not at_border:
            return False
        if self._is_high_risk_swimmer(trk):
            return False
        return True

    def _check_occlusion(self, trk: SwimmerTrack, active_tracks: List[SwimmerTrack]) -> Optional[int]:
        best_occluder = None
        best_score = 0.0
        for other in active_tracks:
            if other.canonical_id == trk.canonical_id:
                continue
            iou = compute_iou(trk.last_bbox, other.last_bbox)
            dist = math.hypot(trk.last_cx - other.last_cx, trk.last_cy - other.last_cy)
            max_diag = max(trk.last_diag, other.last_diag, 1.0)
            if iou >= self.cfg.occlusion_iou_thresh or dist <= self.cfg.occlusion_dist_factor * max_diag:
                score = iou + max(0.0, 1.0 - dist / max_diag)
                if score > best_score:
                    best_score = score
                    best_occluder = other.canonical_id
        return best_occluder

    def _is_occluder_still_blocking(self, trk: SwimmerTrack, dt_missing: float) -> bool:
        if trk.occluder_id is None or trk.occluder_id not in self.tracks:
            return False
        occ = self.tracks[trk.occluder_id]
        if occ.status != "ACTIVE":
            return False
        pred_cx, pred_cy = self._predict_position(trk, dt_missing)
        dist = math.hypot(occ.last_cx - pred_cx, occ.last_cy - pred_cy)
        max_diag = max(trk.last_diag, occ.last_diag, 1.0)
        return dist <= self.cfg.occlusion_dist_factor * max_diag

    def _update_pre_submersion_cues(self, trk: SwimmerTrack):
        if len(trk.history) < 3:
            return
        recent = trk.history[-min(10, len(trk.history)):]
        h_start = recent[0]["y2"] - recent[0]["y1"]
        h_end = recent[-1]["y2"] - recent[-1]["y1"]
        shrink_rate = max(0.0, (h_start - h_end) / max(h_start, 1.0))
        downward_norm = max(0.0, min(1.0, trk.vy / max(trk.last_diag, 1.0)))
        trk.sink_cue = round(min(1.0, 0.6 * shrink_rate + 0.4 * downward_norm), 4)

        if len(recent) >= 4:
            c_early = sum(r["confidence"] for r in recent[:2]) / 2.0
            c_late = sum(r["confidence"] for r in recent[-2:]) / 2.0
            trk.conf_drop_cue = round(max(0.0, min(1.0, (c_early - c_late) * 2.0)), 4)

    def _compute_risk_score(self, trk: SwimmerTrack) -> float:
        high_risk = self._is_high_risk_swimmer(trk)
        crit_thresh = self.cfg.critical_sec_high_risk if high_risk else self.cfg.critical_sec_normal

        if trk.status == "ACTIVE":
            surface_time_factor = min(1.0, trk.surface_distress_sec / max(self.cfg.surface_critical_sec, 0.5))
            base_surface = 0.75 * trk.drown_ema + 0.25 * trk.sink_cue
            fused = max(base_surface * 0.70, surface_time_factor)
            # noisy-OR fusion with the VideoMAE movement analysis
            fused = 1.0 - (1.0 - fused) * (1.0 - self.cfg.behavior_risk_weight * self._behavior_effect(trk))
            return round(min(1.0, fused), 4)
        if trk.disappear_reason in ("EXITED", "NOISE", "DECK_EXIT"):
            return 0.0
        if trk.status == "OCCLUDED":
            return round(min(0.40, 0.45 * trk.drown_ema + 0.15 * self._behavior_effect(trk)), 4)

        time_factor = min(1.0, trk.submerged_sec / max(crit_thresh, 0.5))
        prior_boost = (
            0.25 * trk.drown_ema + 0.10 * trk.sink_cue + 0.05 * trk.conf_drop_cue
            + 0.20 * self._behavior_effect(trk)
        )
        return round(min(1.0, 0.85 * time_factor + prior_boost), 4)

    def update_behavior(self, scores: Dict[int, dict], now_sec: float) -> None:
        """
        Feed VideoMAE results in (call once per frame, BEFORE step()).
        `scores` maps canonical_id -> {"prob": float, "label": str, "ts_sec": float}
        as returned by VideoMAEThreatAnalyzer.get_scores().
        """
        for cid, s in scores.items():
            trk = self.tracks.get(int(cid))
            if trk is None:
                continue
            ts = float(s.get("ts_sec", now_sec))
            if trk.behavior_updated_sec is not None and ts <= trk.behavior_updated_sec:
                continue                                    # not a new inference result
            trk.behavior_threat = max(0.0, min(1.0, float(s["prob"])))
            trk.behavior_label = str(s.get("label", ""))
            trk.behavior_updated_sec = ts

    def _update_behavior_alerts(
        self, trk: SwimmerTrack, cid: int, frame_idx: int, now_sec: float,
        dt: float, frame_dt: float, new_events: List[dict],
    ) -> None:
        cfg = self.cfg
        step = min(max(dt, frame_dt), 0.5)

        # No fresh result for a while (swimmer too small / analyzer lagging) -> do not keep a stale alarm alive.
        if trk.behavior_updated_sec is not None and now_sec - trk.behavior_updated_sec > cfg.behavior_stale_sec:
            trk.behavior_threat *= math.exp(-step / 1.5)
        trk.max_behavior_threat = max(trk.max_behavior_threat, trk.behavior_threat)

        if trk.status != "ACTIVE" or not self._is_inside_water(trk.last_bbox):
            return

        if trk.behavior_threat >= cfg.behavior_warning_thresh:
            trk.behavior_sec += step
        else:
            trk.behavior_sec = max(0.0, trk.behavior_sec - frame_dt * 1.5)
            if trk.behavior_sec == 0.0:
                trk.behavior_logged_warning = False
                trk.behavior_logged_critical = False

        crit = trk.behavior_threat >= cfg.behavior_critical_thresh and trk.behavior_sec >= cfg.behavior_critical_sec
        warn = trk.behavior_threat >= cfg.behavior_warning_thresh and trk.behavior_sec >= cfg.behavior_warning_sec
        if crit:
            trk.behavior_level = "CRITICAL"
        elif warn or (trk.behavior_level != "NONE" and trk.behavior_sec > 0.0):
            trk.behavior_level = "WARNING"          # hysteresis: decays gradually instead of flickering
        else:
            trk.behavior_level = "NONE"

        if crit and not trk.behavior_logged_critical:
            trk.behavior_logged_critical = True
            trk.behavior_logged_warning = True
            ev_type, tag = "BEHAVIOR_THREAT_CRITICAL", "CRITICAL"
        elif warn and not trk.behavior_logged_warning:
            trk.behavior_logged_warning = True
            ev_type, tag = "BEHAVIOR_THREAT_WARNING", "WARNING"
        else:
            return
        ev = {
            "event_type": ev_type,
            "canonical_id": cid,
            "frame_idx": frame_idx,
            "timestamp_sec": round(now_sec, 3),
            "submerged_duration_sec": 0.0,
            "details": (
                f"{tag} BEHAVIOUR: VideoMAE rates Swimmer #{cid}'s movement as threatening "
                f"(p={trk.behavior_threat:.2f}, class='{trk.behavior_label}') for {trk.behavior_sec:.1f}s."
            ),
        }
        self.events.append(ev)
        new_events.append(ev)

    def _step_detections(self, frame_idx: int, detections: List[dict], now_sec: float) -> Tuple[set, List[dict]]:
        matched_canonicals = set()
        new_events: List[dict] = []
        frame_dt = 1.0 / max(self.cfg.fps, 1.0)

        for det in detections:
            raw_id = int(det["track_id"])
            bbox = (float(det["x1"]), float(det["y1"]), float(det["x2"]), float(det["y2"]))
            cx, cy = float(det["cx"]), float(det["cy"])
            w, h = max(1.0, bbox[2] - bbox[0]), max(1.0, bbox[3] - bbox[1])
            diag = math.hypot(w, h)
            area = w * h
            cid_class = int(det["class_id"])
            conf = float(det["confidence"])

            canon_id = self.raw_to_canonical.get(raw_id)
            if canon_id is not None and canon_id in matched_canonicals:
                canon_id = None

            if canon_id is None:
                stitched_id = self._match_lost_track(cx, cy, area, now_sec, matched_canonicals)
                if stitched_id is not None:
                    canon_id = stitched_id
                    self.raw_to_canonical[raw_id] = canon_id
                    trk = self.tracks[canon_id]
                    if raw_id not in trk.raw_ids:
                        trk.raw_ids.append(raw_id)
                else:
                    canon_id = self.next_canonical_id
                    self.next_canonical_id += 1
                    self.raw_to_canonical[raw_id] = canon_id
                    self.tracks[canon_id] = SwimmerTrack(
                        canonical_id=canon_id,
                        first_frame=frame_idx,
                        first_sec=now_sec,
                        last_frame=frame_idx,
                        last_sec=now_sec,
                        last_bbox=bbox,
                        last_cx=cx,
                        last_cy=cy,
                        last_diag=diag,
                        last_area=area,
                        drown_ema=1.0 if cid_class in self.cfg.drown_class_ids else 0.0,
                        raw_ids=[raw_id],
                    )

            trk = self.tracks[canon_id]
            matched_canonicals.add(canon_id)

            dt = now_sec - trk.last_sec
            a = self.cfg.ema_alpha
            if trk.visible_frames > 0 and 0.0 < dt <= 1.0:
                trk.vx = a * ((cx - trk.last_cx) / dt) + (1.0 - a) * trk.vx
                trk.vy = a * ((cy - trk.last_cy) / dt) + (1.0 - a) * trk.vy

            trk.drown_ema = a * (1.0 if cid_class in self.cfg.drown_class_ids else 0.0) + (1.0 - a) * trk.drown_ema
            trk.max_drown_ema = max(trk.max_drown_ema, trk.drown_ema)
            trk.last_frame = frame_idx
            trk.last_sec = now_sec
            trk.last_bbox = bbox
            trk.last_cx = cx
            trk.last_cy = cy
            trk.last_diag = diag
            trk.last_area = area
            trk.visible_frames += 1
            trk.last_class_id = cid_class
            trk.last_confidence = conf
            if cid_class in self.cfg.drown_class_ids:
                trk.drown_frames += 1

            # Resurface debounce: require continuous visibility before clearing disappearance state
            if trk.missing_since_sec is not None:
                trk.consec_visible_sec += frame_dt
                if trk.consec_visible_sec >= self.cfg.resurface_confirm_sec:
                    if trk.status.startswith("SUBMERGED") and trk.submerged_sec >= 1.0:
                        ev = {
                            "event_type": "SURFACED_RECOVERY",
                            "canonical_id": canon_id,
                            "frame_idx": frame_idx,
                            "timestamp_sec": round(now_sec, 3),
                            "submerged_duration_sec": round(trk.submerged_sec, 3),
                            "details": f"Swimmer #{canon_id} confirmed surfaced after {trk.submerged_sec:.2f}s underwater.",
                        }
                        self.events.append(ev)
                        new_events.append(ev)
                    trk.status = "ACTIVE"
                    trk.disappear_reason = "NONE"
                    trk.occluder_id = None
                    trk.missing_since_frame = None
                    trk.missing_since_sec = None
                    trk.submerged_sec = 0.0
                    trk.consec_visible_sec = 0.0
                    trk.alert_logged_warning = False
                    trk.alert_logged_critical = False
            else:
                trk.status = "ACTIVE"
                trk.disappear_reason = "NONE"

            if trk.status == "ACTIVE" and self._is_inside_water(bbox):
                if trk.drown_ema >= self.cfg.surface_drown_thresh:
                    trk.surface_distress_sec += min(max(dt, frame_dt), 0.5)
                    if trk.surface_distress_sec >= self.cfg.surface_critical_sec and not trk.surface_logged_critical:
                        trk.surface_logged_critical = True
                        ev = {
                            "event_type": "SURFACE_DROWNING_CRITICAL",
                            "canonical_id": canon_id,
                            "frame_idx": frame_idx,
                            "timestamp_sec": round(now_sec, 3),
                            "submerged_duration_sec": 0.0,
                            "details": (
                                f"CRITICAL SURFACE DISTRESS: Swimmer #{canon_id} struggling on surface "
                                f"for {trk.surface_distress_sec:.1f}s (drown_ema={trk.drown_ema:.2f})."
                            ),
                        }
                        self.events.append(ev)
                        new_events.append(ev)
                    elif trk.surface_distress_sec >= self.cfg.surface_warning_sec and not trk.surface_logged_warning:
                        trk.surface_logged_warning = True
                        ev = {
                            "event_type": "SURFACE_DROWNING_WARNING",
                            "canonical_id": canon_id,
                            "frame_idx": frame_idx,
                            "timestamp_sec": round(now_sec, 3),
                            "submerged_duration_sec": 0.0,
                            "details": (
                                f"WARNING SURFACE DISTRESS: Swimmer #{canon_id} distress posture "
                                f"for {trk.surface_distress_sec:.1f}s."
                            ),
                        }
                        self.events.append(ev)
                        new_events.append(ev)
                else:
                    trk.surface_distress_sec = max(0.0, trk.surface_distress_sec - frame_dt * 1.5)
                    if trk.surface_distress_sec == 0.0:
                        trk.surface_logged_warning = False
                        trk.surface_logged_critical = False

            self._update_behavior_alerts(trk, canon_id, frame_idx, now_sec, dt, frame_dt, new_events)

            trk.history.append({
                "frame_idx": frame_idx,
                "timestamp_sec": now_sec,
                "x1": bbox[0], "y1": bbox[1], "x2": bbox[2], "y2": bbox[3],
                "cx": cx, "cy": cy, "class_id": cid_class, "confidence": conf,
            })
            if len(trk.history) > 60:
                trk.history.pop(0)

            self._update_pre_submersion_cues(trk)
            trk.risk_score = self._compute_risk_score(trk)

        return matched_canonicals, new_events

    def step(self, frame_idx: int, detections: List[dict], timestamp_sec: float) -> Tuple[List[dict], List[dict]]:
        """Advance the state machine by one frame.

        ``detections`` are the boxes for this frame, each with ``track_id``,
        ``class_id``, ``confidence`` and ``x1, y1, x2, y2`` (see
        ``RealtimeDrowningPipeline._extract_detections``). Returns ``(states, events)``:
        one state dict per live swimmer for the HUD and the report, and the events that
        fired on this frame only, each with its type, timestamp, swimmer id and the
        evidence behind it.
        """
        now_sec = float(timestamp_sec)
        matched_canonicals, new_events = self._step_detections(frame_idx, detections, now_sec)
        frame_states: List[dict] = []

        active_now = [self.tracks[cid] for cid in matched_canonicals]
        for cid, trk in list(self.tracks.items()):
            if cid in matched_canonicals:
                continue

            trk.consec_visible_sec = 0.0

            if trk.missing_since_frame is None:
                trk.missing_since_frame = frame_idx
                trk.missing_since_sec = now_sec
                visible_dur = trk.last_sec - trk.first_sec

                if visible_dur < self.cfg.min_valid_track_sec and trk.drown_frames < 3:
                    trk.status = "NOISE"
                    trk.disappear_reason = "NOISE"
                elif not self._is_inside_water(trk.last_bbox):
                    trk.status = "EXITED"
                    trk.disappear_reason = "DECK_EXIT"
                elif self._check_boundary_exit(trk):
                    trk.status = "EXITED"
                    trk.disappear_reason = "EXITED"
                    ev = {
                        "event_type": "BOUNDARY_EXIT",
                        "canonical_id": cid,
                        "frame_idx": frame_idx,
                        "timestamp_sec": round(now_sec, 3),
                        "submerged_duration_sec": 0.0,
                        "details": f"Swimmer #{cid} exited frame boundary.",
                    }
                    self.events.append(ev)
                    new_events.append(ev)
                else:
                    occluder_id = self._check_occlusion(trk, active_now)
                    if occluder_id is not None:
                        trk.status = "OCCLUDED"
                        trk.occluder_id = occluder_id
                        trk.disappear_reason = f"OCCLUDED_BY_{occluder_id}"
                    else:
                        trk.status = "SUBMERGED_NORMAL"
                        trk.disappear_reason = "INTERIOR_SUBMERSION"
                        trk.submersion_episodes += 1
                        ev = {
                            "event_type": "SUBMERSION_START",
                            "canonical_id": cid,
                            "frame_idx": frame_idx,
                            "timestamp_sec": round(now_sec, 3),
                            "submerged_duration_sec": 0.0,
                            "details": f"Swimmer #{cid} submerged inside pool (drown_prior={trk.drown_ema:.2f}).",
                        }
                        self.events.append(ev)
                        new_events.append(ev)

            missing_dur = max(0.0, now_sec - trk.missing_since_sec)
            if trk.disappear_reason in ("NOISE", "EXITED", "DECK_EXIT"):
                trk.submerged_sec = 0.0
                trk.risk_score = 0.0
                continue

            if trk.status == "OCCLUDED":
                still_blocked = self._is_occluder_still_blocking(trk, missing_dur)
                if still_blocked and missing_dur <= self.cfg.occlusion_grace_sec:
                    trk.submerged_sec = 0.0
                    trk.risk_score = self._compute_risk_score(trk)
                else:
                    trk.status = "SUBMERGED_NORMAL"
                    trk.disappear_reason = "OCCLUSION_ESCALATED_TO_SUBMERSION"
                    trk.submersion_episodes += 1

            if trk.status.startswith("SUBMERGED"):
                trk.submerged_sec = max(0.0, missing_dur)
                trk.max_submerged_sec = max(trk.max_submerged_sec, trk.submerged_sec)

                high_risk = self._is_high_risk_swimmer(trk)
                warn_thresh = self.cfg.warning_sec_high_risk if high_risk else self.cfg.warning_sec_normal
                crit_thresh = self.cfg.critical_sec_high_risk if high_risk else self.cfg.critical_sec_normal

                if trk.submerged_sec >= crit_thresh:
                    trk.status = "SUBMERGED_CRITICAL"
                    if not trk.alert_logged_critical:
                        trk.alert_logged_critical = True
                        ev = {
                            "event_type": "CRITICAL_DROWNING_ALARM",
                            "canonical_id": cid,
                            "frame_idx": frame_idx,
                            "timestamp_sec": round(now_sec, 3),
                            "submerged_duration_sec": round(trk.submerged_sec, 3),
                            "details": (
                                f"CRITICAL: Swimmer #{cid} underwater {trk.submerged_sec:.2f}s "
                                f"(limit={crit_thresh:.1f}s, drown_prior={trk.drown_ema:.2f})."
                            ),
                        }
                        self.events.append(ev)
                        new_events.append(ev)
                elif trk.submerged_sec >= warn_thresh:
                    trk.status = "SUBMERGED_WARNING"
                    if not trk.alert_logged_warning:
                        trk.alert_logged_warning = True
                        ev = {
                            "event_type": "SUBMERSION_WARNING",
                            "canonical_id": cid,
                            "frame_idx": frame_idx,
                            "timestamp_sec": round(now_sec, 3),
                            "submerged_duration_sec": round(trk.submerged_sec, 3),
                            "details": (
                                f"WARNING: Swimmer #{cid} underwater {trk.submerged_sec:.2f}s "
                                f"(limit={warn_thresh:.1f}s)."
                            ),
                        }
                        self.events.append(ev)
                        new_events.append(ev)
                else:
                    trk.status = "SUBMERGED_NORMAL"

                trk.risk_score = self._compute_risk_score(trk)

        for cid, trk in sorted(self.tracks.items()):
            if trk.status == "NOISE":
                continue
            missing_dur = 0.0 if trk.missing_since_sec is None else max(0.0, now_sec - trk.missing_since_sec)
            if trk.status == "EXITED" and missing_dur > 0.5:
                continue
            if missing_dur > self.cfg.max_track_retention_sec:
                continue

            pred_cx, pred_cy = (
                (trk.last_cx, trk.last_cy)
                if trk.status == "ACTIVE"
                else self._predict_position(trk, missing_dur)
            )
            frame_states.append({
                "frame_idx": frame_idx,
                "timestamp_sec": round(now_sec, 3),
                "canonical_id": cid,
                "status": trk.status,
                "disappear_reason": trk.disappear_reason,
                "submerged_sec": round(trk.submerged_sec, 3),
                "surface_distress_sec": round(trk.surface_distress_sec, 3),
                "risk_score": trk.risk_score,
                "drown_ema": round(trk.drown_ema, 3),
                "class_id": trk.last_class_id,
                "confidence": round(trk.last_confidence, 3),
                "sink_cue": trk.sink_cue,
                "behavior_threat": round(trk.behavior_threat, 3),
                "behavior_level": trk.behavior_level,
                "behavior_label": trk.behavior_label,
                "behavior_sec": round(trk.behavior_sec, 3),
                "x1": round(trk.last_bbox[0], 2),
                "y1": round(trk.last_bbox[1], 2),
                "x2": round(trk.last_bbox[2], 2),
                "y2": round(trk.last_bbox[3], 2),
                "pred_cx": round(pred_cx, 2),
                "pred_cy": round(pred_cy, 2),
            })

        return frame_states, new_events

    def build_summary(self) -> dict:
        """Per-swimmer summary of the whole run, as it appears in the JSON report.

        Counts the raw tracker IDs that were merged, the canonical swimmers kept and
        the noise tracks rejected, then one record per swimmer: how long they were
        visible, their peak and final ``drown_ema``, their episodes, and their final
        status. ``peak_drown_ema`` is the maximum the swimmer ever reached and
        ``final_drown_ema`` the value at the end, so a swimmer whose score spiked and
        decayed is not reported as never having risen.
        """
        valid = [t for t in self.tracks.values() if t.status != "NOISE"]
        return {
            "raw_bytetrack_ids": len(self.raw_to_canonical),
            "canonical_valid_swimmers": len(valid),
            "rejected_noise_tracks": len(self.tracks) - len(valid),
            "total_events": len(self.events),
            "swimmers": [
                {
                    "canonical_id": t.canonical_id,
                    "merged_raw_ids": t.raw_ids,
                    "first_seen_sec": round(t.first_sec, 3),
                    "last_seen_sec": round(t.last_sec, 3),
                    "visible_frames": t.visible_frames,
                    "drown_frames": t.drown_frames,
                    "final_status": t.status,
                    "disappear_reason": t.disappear_reason,
                    "submersion_episodes": t.submersion_episodes,
                    "max_submerged_sec": round(t.max_submerged_sec, 3),
                    "peak_drown_ema": round(t.max_drown_ema, 3),
                    "final_drown_ema": round(t.drown_ema, 3),
                    "peak_behavior_threat": round(t.max_behavior_threat, 3),
                    "final_risk_score": t.risk_score,
                }
                for t in sorted(valid, key=lambda x: x.canonical_id)
            ],
        }
