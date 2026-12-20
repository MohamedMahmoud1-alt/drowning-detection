"""Normalise any video into the format the drowning-detection pipeline expects.

The pipeline reads whatever OpenCV hands it, and then measures everything in
seconds: submersion timers, the ByteTrack buffer (120 frames, meant to be 4 s at
30 FPS), the event timestamps. A clip at 12 FPS, a phone video with a rotation
flag, or a 2.7K recording with the pool in one corner will run, but the numbers
it produces are not comparable with the ones in ``results/``. This tool makes
the input comparable: it fixes the frame rate and the frame size, optionally
crops to the water polygon, trims and splits, and writes a manifest recording
every change it made.

    python scripts/video_ingest.py --source phone.mov --size 1280x720 --fps 30 \\
        --start 00:00:12 --end 00:02:00 --clip-seconds 20 --overlap-seconds 2

It emits video clips (default) or image frames, plus ``ingest_manifest.json``
recording the source properties, every transformation with its parameters, and
the properties of each output. The manifest is the point of the tool: a result
measured on an ingested clip can be traced back to the transformation that
produced it, which is what makes two runs on two clips comparable at all.

What it does not fix is the subject of ``docs/INGEST.md``: normalising a video
does not change its domain. Footage from a phone on the pool deck is not footage
from the fixed camera the detector was trained on, and no amount of resizing
makes it so.

``--help`` works without torch, ultralytics or the checkpoint: nothing here
imports the GPU stack, and the only heavy dependency is OpenCV.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

# The project's own ROI code, imported rather than reimplemented: run_demo.parse_roi
# is the parser its CLI already documents ("x,y x,y ..." or colons), and
# detect_pool_water_roi is the colour segmentation --auto-roi uses. A second copy of
# this geometry would drift the first time one of them was fixed.
from run_demo import parse_roi  # noqa: E402
from submersion_detector import detect_pool_water_roi  # noqa: E402

MANIFEST_VERSION = 1
DEFAULT_CLIP_CODEC = "mp4v"          # what run_demo.py writes; playable without extra codecs
MIN_CROP_PX = 16                     # smaller than this is a typo in the polygon, not a crop
VFR_TOLERANCE = 0.10                 # +/-10% of the nominal frame interval counts as variable
TIMESTAMP_SAMPLES = 120
OUTPUT_PREFIX = "clip"


class IngestError(Exception):
    """A refusal with a message a student can act on.

    ``reason`` is a short machine-readable tag, ``message`` says what is wrong
    with the file, and ``hint`` says what to do about it. Every validation raises
    this rather than printing, so the checks are testable without a terminal.
    """

    def __init__(self, reason: str, message: str, hint: str = "") -> None:
        self.reason = reason
        self.message = message
        self.hint = hint
        super().__init__(message)

    def __str__(self) -> str:
        return f"{self.message}\n  hint: {self.hint}" if self.hint else self.message


# --------------------------------------------------------------------------- #
# Time and geometry
# --------------------------------------------------------------------------- #

def parse_timecode(text: str) -> float:
    """Seconds from ``12.5``, ``01:30`` or ``01:02:03.5``.

    Trim arguments are typed by hand, and "1:30" meaning ninety seconds is how
    people write it. A bare number is seconds, as the help says.
    """
    raw = str(text).strip()
    if not raw:
        raise IngestError("bad_timecode", "a time cannot be empty",
                          "use seconds (12.5) or mm:ss (01:30)")
    parts = raw.split(":")
    if len(parts) > 3:
        raise IngestError("bad_timecode", f"{raw!r} has more than three time fields",
                          "use ss, mm:ss or hh:mm:ss")
    try:
        values = [float(p) for p in parts]
    except ValueError as exc:
        raise IngestError("bad_timecode", f"{raw!r} is not a time: {exc}",
                          "use seconds (12.5) or mm:ss (01:30)") from exc
    if any(v < 0 for v in values):
        raise IngestError("bad_timecode", f"{raw!r} is negative",
                          "times are measured from the start of the file")
    seconds = 0.0
    for value in values:
        seconds = seconds * 60.0 + value
    return seconds


def even(value: int) -> int:
    """Largest even integer not above ``value``, minimum 2.

    The pipeline floors both dimensions to even numbers before inference
    (``RealtimeDrowningPipeline._processed_size``), so an odd-sized output would
    be resized again on the way in. Producing even frames here keeps the file the
    pipeline consumes the same size as the frames it processes.
    """
    return max(2, int(value) - (int(value) % 2))


def parse_size(text: str) -> Tuple[int, int]:
    """``WxH`` (``640x360``, ``1280X720``) as a pair of positive integers."""
    raw = str(text).lower().replace("*", "x").strip()
    if "x" not in raw:
        raise IngestError("bad_size", f"--size {text!r} is not WxH", "write it as 1280x720")
    left, right = raw.split("x", 1)
    try:
        width, height = int(left), int(right)
    except ValueError as exc:
        raise IngestError("bad_size", f"--size {text!r} is not WxH: {exc}",
                          "write it as 1280x720") from exc
    if width < 16 or height < 16:
        raise IngestError("bad_size", f"--size {width}x{height} is too small",
                          "the smallest useful size is 16x16")
    return width, height


def validate_polygon(polygon: Sequence[Tuple[float, float]]) -> None:
    """Refuse a water polygon that is outside the frame or encloses no area.

    ``parse_roi`` already guarantees three or more numeric points; this adds the
    two things it cannot know: whether the points are inside the frame, and
    whether the shape is degenerate (all points on one line).
    """
    if len(polygon) < 3:
        raise IngestError("bad_roi", "the ROI needs at least 3 points",
                          'example: --roi "0.1,0.2 0.9,0.2 0.9,0.9"')
    for index, (x, y) in enumerate(polygon):
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise IngestError(
                "roi_outside_frame",
                f"ROI point {index + 1} is ({x:g}, {y:g}), outside the frame",
                "normalised coordinates run 0..1 across the width and the height; "
                "a point at x=1.2 is off the right edge",
            )
    area = 0.0
    for i in range(len(polygon)):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % len(polygon)]
        area += x1 * y2 - x2 * y1
    if abs(area) / 2.0 < 1e-4:
        raise IngestError("degenerate_roi", "the ROI encloses no area",
                          "three points on one line cannot be a crop")


def crop_box_from_polygon(polygon: Sequence[Tuple[float, float]], width: int,
                          height: int) -> Tuple[int, int, int, int]:
    """The pixel rectangle containing the polygon: ``(x, y, w, h)``, clipped to the frame."""
    xs = [min(max(p[0], 0.0), 1.0) * width for p in polygon]
    ys = [min(max(p[1], 0.0), 1.0) * height for p in polygon]
    x1 = max(0, min(int(math.floor(min(xs))), width - 1))
    y1 = max(0, min(int(math.floor(min(ys))), height - 1))
    x2 = max(x1 + 1, min(int(math.ceil(max(xs))), width))
    y2 = max(y1 + 1, min(int(math.ceil(max(ys))), height))
    return x1, y1, x2 - x1, y2 - y1


@dataclass
class ResizePlan:
    """How a cropped frame becomes the target size, and what that costs.

    ``pad`` keeps the aspect ratio and adds bars; ``stretch`` fills the target and
    changes the aspect ratio. Either way the numbers go into the manifest, because
    a detection measured on a stretched frame is not comparable with one measured
    on a padded frame.
    """

    target_w: int
    target_h: int
    content_w: int
    content_h: int
    pad_x: int
    pad_y: int
    fit: str
    upscale: bool
    aspect_change_pct: float

    @property
    def interpolation(self) -> str:
        return "INTER_LINEAR" if self.upscale else "INTER_AREA"

    @property
    def aspect_preserved(self) -> bool:
        return self.fit == "pad"


def plan_resize(src_w: int, src_h: int, target_w: int, target_h: int, fit: str) -> ResizePlan:
    """Work out the content size and the bars for one crop -> target mapping."""
    # Compare the content that is actually resized with the source, not the target
    # with the source: padding a 800x200 frame into 640x360 shrinks it.
    src_aspect = src_w / max(src_h, 1)
    target_aspect = target_w / max(target_h, 1)
    aspect_change_pct = round(100.0 * (target_aspect / src_aspect - 1.0), 3)
    upscale = target_w > src_w or target_h > src_h
    if fit == "stretch":
        return ResizePlan(target_w, target_h, target_w, target_h, 0, 0, "stretch", upscale, aspect_change_pct)
    scale = min(target_w / src_w, target_h / src_h)
    content_w = max(2, min(target_w, even(int(round(src_w * scale)))))
    content_h = max(2, min(target_h, even(int(round(src_h * scale)))))
    upscale = content_w > src_w or content_h > src_h
    if target_w - content_w <= 2 and target_h - content_h <= 2:
        # A bar of one pixel is not a letterbox, it is rounding. Filling the frame
        # changes the aspect ratio by well under 1%, and that is recorded.
        content_w, content_h = target_w, target_h
        snapped_pct = round(100.0 * (target_aspect / src_aspect - 1.0), 3)
        return ResizePlan(target_w, target_h, content_w, content_h, 0, 0, "pad", upscale, snapped_pct)
    return ResizePlan(target_w, target_h, content_w, content_h,
                      (target_w - content_w) // 2, (target_h - content_h) // 2, "pad", upscale, 0.0)


def map_polygon_to_output(
    polygon: Sequence[Tuple[float, float]],
    crop: Tuple[int, int, int, int],
    plan: ResizePlan,
    source_size: Tuple[int, int],
) -> List[Tuple[float, float]]:
    """Re-express a source-frame polygon in the coordinates of the output frame.

    The result is what ``run_demo.py --roi`` wants for the ingested clip, so the
    pipeline draws and uses the same water region the crop was built around.
    """
    src_w, src_h = source_size
    cx, cy, cw, ch = crop
    sx = plan.content_w / max(cw, 1)
    sy = plan.content_h / max(ch, 1)
    out: List[Tuple[float, float]] = []
    for x, y in polygon:
        px = min(max((x * src_w - cx) * sx + plan.pad_x, 0.0), float(plan.target_w))
        py = min(max((y * src_h - cy) * sy + plan.pad_y, 0.0), float(plan.target_h))
        out.append((round(px / plan.target_w, 4), round(py / plan.target_h, 4)))
    return out


# --------------------------------------------------------------------------- #
# Reading the source
# --------------------------------------------------------------------------- #

def fourcc_name(capture: "cv2.VideoCapture") -> str:
    """The container's codec tag, e.g. ``h264`` or ``mp4v``, as a lower-case string."""
    code = int(capture.get(cv2.CAP_PROP_FOURCC) or 0)
    if code <= 0:
        return "unknown"
    return "".join(chr((code >> (8 * i)) & 0xFF) for i in range(4)).strip("\x00 ").lower() or "unknown"


@dataclass
class SourceInfo:
    """What the file is, before anything is changed.

    Every field here is copied from the container, not inferred from the frames,
    because the manifest's job is to say what was actually handed to the tool.
    """

    path: str
    resolved_path: str
    width: int
    height: int
    fps: float
    frame_count: int
    duration_sec: float
    codec: str
    rotation_meta_deg: float
    backend: str
    timing_verified: bool
    variable_frame_rate: bool
    timestamp_jitter_sec: float
    timing_samples: int = 0

    def as_dict(self) -> Dict[str, object]:
        return {
            "path": self.path,
            "resolved_path": self.resolved_path,
            "width": self.width,
            "height": self.height,
            "fps": round(self.fps, 3),
            "frame_count": self.frame_count,
            "duration_sec": round(self.duration_sec, 3),
            "codec": self.codec,
            "rotation_metadata_deg": self.rotation_meta_deg,
            "backend": self.backend,
            "frame_timing": {
                "verified_constant": self.timing_verified,
                "variable_frame_rate": self.variable_frame_rate,
                "max_gap_deviation_sec": round(self.timestamp_jitter_sec, 4),
                "sampled_frames": self.timing_samples,
            },
        }


def open_source(path: Path) -> "cv2.VideoCapture":
    """Open the file, or explain why OpenCV cannot.

    ``isOpened()`` is the only honest test: OpenCV returns a capture object for a
    file it cannot decode, and the failure only shows up on the first ``read()``.
    """
    if not path.exists():
        raise IngestError("missing_input", f"no such file: {path}", "check the path; quotes help with spaces")
    if path.is_dir():
        raise IngestError("missing_input", f"{path} is a directory, not a video", "pass the video file itself")
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        capture.release()
        raise IngestError(
            "unreadable_video",
            f"OpenCV could not open {path.name}",
            "the file may use a codec this OpenCV build lacks (HEVC/H.265, ProRes, AV1) or be "
            "truncated; try `ffmpeg -i IN -c:v libx264 -pix_fmt yuv420p OUT.mp4` and ingest that",
        )
    return capture


def is_variable_frame_rate(deltas_sec: Sequence[float], nominal_fps: float,
                           tolerance: float = 0.25, min_fraction: float = 0.2) -> Tuple[bool, float]:
    """Whether inter-frame gaps wander around the nominal interval, and by how much.

    Returns ``(variable, worst_deviation_sec)``. A gap counts as an outlier when it
    is more than ``tolerance`` away from ``1 / nominal_fps``, and the file counts
    as variable only when at least ``min_fraction`` of the sampled gaps are
    outliers. Both parts matter: seeking to a frame is not exact on every backend,
    so a constant-rate file can show one bad gap, while a phone recording that
    drops frames to hold its rate shows many.

    It matters because the pipeline turns a frame index into seconds by dividing
    by one nominal fps, so uneven gaps become timing errors in the submersion
    timers rather than in the picture.
    """
    usable = [d for d in deltas_sec if d > 0]
    if len(usable) < 3 or nominal_fps <= 0:
        return False, 0.0
    nominal = 1.0 / nominal_fps
    deviations = [abs(d - nominal) for d in usable]
    outliers = [d for d in deviations if d > tolerance * nominal]
    worst = max(deviations)
    return (len(outliers) / len(usable)) >= min_fraction, worst


def sample_frame_timestamps(capture: "cv2.VideoCapture", frame_count: int,
                            samples: int = TIMESTAMP_SAMPLES) -> List[float]:
    """Frame timestamps (seconds) for the first ``samples`` frames, read in order.

    Sequential reads, not seeks: seeking to a frame number lands on the nearest
    keyframe on some backends, which shows up as a gap of a few hundred
    milliseconds in a perfectly constant-rate file. Decoding the first few seconds
    costs well under a second and reports the timestamps the decoder actually
    assigns. A backend that does not expose ``POS_MSEC`` returns zeros; the caller
    treats that as "cannot verify" rather than as "constant".
    """
    stamps: List[float] = []
    for _ in range(min(max(samples, 2), max(frame_count, 0))):
        ok, _frame = capture.read()
        if not ok:
            break
        stamps.append(float(capture.get(cv2.CAP_PROP_POS_MSEC) or 0.0) / 1000.0)
    return stamps


def probe_source(path: Path) -> SourceInfo:
    """Read the container properties and check the frame timing."""
    capture = open_source(path)
    try:
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
        frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        codec = fourcc_name(capture)
        rotation = float(capture.get(cv2.CAP_PROP_ORIENTATION_META) or 0.0)
        backend = capture.getBackendName() if hasattr(capture, "getBackendName") else "unknown"
        stamps = sample_frame_timestamps(capture, frame_count)
    finally:
        capture.release()

    if width <= 0 or height <= 0:
        raise IngestError(
            "unreadable_video",
            f"{path.name} reports no frame size",
            "the container may be a playlist or an audio-only file; check it with `ffprobe FILE`",
        )
    if not (fps > 0):
        raise IngestError(
            "unknown_frame_rate",
            f"{path.name} reports no frame rate",
            "re-mux it with `ffmpeg -i IN -c copy -r 30 OUT.mp4` or pass --fps to state the rate explicitly",
        )

    timing_verified = bool(stamps) and any(s > 0 for s in stamps)
    variable = False
    jitter = 0.0
    if timing_verified:
        deltas = [b - a for a, b in zip(stamps, stamps[1:])]
        variable, jitter = is_variable_frame_rate(deltas, fps)

    return SourceInfo(
        path=str(path),
        resolved_path=str(path.resolve()),
        width=width,
        height=height,
        fps=fps,
        frame_count=frame_count,
        duration_sec=(frame_count / fps) if frame_count > 0 else 0.0,
        codec=codec,
        rotation_meta_deg=rotation,
        backend=str(backend),
        timing_verified=timing_verified,
        variable_frame_rate=variable,
        timestamp_jitter_sec=jitter,
        timing_samples=len(stamps),
    )


def check_rotation(rotation_deg: float, allow: bool) -> List[str]:
    """Refuse a rotated file, or warn that OpenCV already applied the rotation.

    A phone writes the sensor's landscape frames plus a rotation flag. Some
    OpenCV builds apply the flag and some ignore it, so the same file can arrive
    portrait on one machine and landscape on another. Which one it is decides
    what the ROI coordinates mean, so the file is refused unless the caller says
    they have looked at it.
    """
    if abs(rotation_deg) < 1e-6:
        return []
    if not allow:
        raise IngestError(
            "rotation_flag",
            f"the container carries a rotation flag of {rotation_deg:g} degrees",
            "OpenCV applies it on some builds and ignores it on others, so the frame orientation "
            "is not certain. Transcode once with `ffmpeg -i IN -c:v libx264 -pix_fmt yuv420p OUT.mp4` "
            "(ffmpeg bakes the rotation in), or pass --allow-rotation if the ingested clip looks upright",
        )
    return [f"rotation metadata {rotation_deg:g} deg was present; frames were taken as OpenCV returned them"]


# --------------------------------------------------------------------------- #
# Planning: what will be done, decided before a single frame is written
# --------------------------------------------------------------------------- #

@dataclass
class IngestOptions:
    """Everything the command line decided, in one place.

    Kept separate from the argument parser so tests can build a plan directly
    without spelling out flags, and so the manifest can record the request.
    """

    source: Path
    out_dir: Path
    target_fps: Optional[float] = None
    size: Optional[Tuple[int, int]] = None
    fit: str = "pad"
    roi: Optional[List[Tuple[float, float]]] = None
    auto_roi: bool = False
    start_sec: float = 0.0
    end_sec: Optional[float] = None
    clip_seconds: Optional[float] = None
    overlap_seconds: float = 0.0
    emit: str = "clips"
    frame_format: str = "jpg"
    jpeg_quality: int = 95
    allow_upscale: bool = False
    allow_rotation: bool = False
    allow_vfr: bool = False
    allow_upsample_fps: bool = False


@dataclass
class Segment:
    """One output file: a slice of the output timeline."""

    index: int
    start_frame: int          # inclusive, in output frames
    end_frame: int            # exclusive
    source_start_sec: float
    source_end_sec: float

    @property
    def frames(self) -> int:
        return max(0, self.end_frame - self.start_frame)


def build_frame_map(first_src_idx: int, last_src_idx: int, src_fps: float,
                    start_sec: float, end_sec: float, target_fps: float) -> List[int]:
    """Source frame index for every output frame, nearest-neighbour in time.

    ``[first_src_idx, last_src_idx]`` is the decoded span that can contribute.
    Output frame ``k`` stands for source time ``start_sec + k / target_fps``, and
    the source frame shown is the last one captured at or before that time. Floor
    rather than round: rounding picks whichever frame happens to be nearer, which
    makes an up-sampled clip repeat some frames twice and others three times.
    Down-sampling drops frames, up-sampling repeats them evenly, and both are
    recorded in the manifest as the same transformation with different parameters.
    """
    if target_fps <= 0:
        raise IngestError("bad_fps", "the target frame rate must be positive", "e.g. --fps 30")
    if end_sec <= start_sec:
        return []
    span = end_sec - start_sec
    count = max(1, int(math.ceil(span * target_fps - 1e-9)))
    mapping: List[int] = []
    for k in range(count):
        t = start_sec + k / target_fps
        if t >= end_sec:
            break
        idx = int(math.floor(t * src_fps + 1e-9))
        mapping.append(min(max(idx, first_src_idx), last_src_idx))
    return mapping


def plan_segments(total_frames: int, target_fps: float, start_sec: float,
                  clip_seconds: Optional[float], overlap_seconds: float) -> List[Segment]:
    """Split the output timeline into clips, or return one segment for the whole run."""
    if total_frames <= 0:
        return []
    if not clip_seconds:
        return [Segment(0, 0, total_frames, start_sec, start_sec + total_frames / target_fps)]
    if overlap_seconds >= clip_seconds:
        raise IngestError(
            "bad_overlap",
            f"the overlap ({overlap_seconds:g}s) is not shorter than the clip ({clip_seconds:g}s)",
            "the overlap has to be smaller than the clip, or every clip would be identical",
        )
    clip_frames = max(1, int(round(clip_seconds * target_fps)))
    step_frames = max(1, int(round((clip_seconds - overlap_seconds) * target_fps)))
    segments: List[Segment] = []
    start = 0
    index = 0
    while start < total_frames:
        end = min(total_frames, start + clip_frames)
        segments.append(Segment(
            index=index,
            start_frame=start,
            end_frame=end,
            source_start_sec=round(start_sec + start / target_fps, 3),
            source_end_sec=round(start_sec + end / target_fps, 3),
        ))
        index += 1
        if end >= total_frames:
            break
        start += step_frames
    return segments


def transform_frame(frame: np.ndarray, crop: Optional[Tuple[int, int, int, int]],
                    plan: ResizePlan) -> np.ndarray:
    """Crop, resize and pad one frame, in that order.

    The order is fixed and is the order the manifest lists, so a detection box
    from the output can be mapped back to the source frame by undoing the same
    three steps.
    """
    if crop is not None:
        x, y, w, h = crop
        frame = frame[y:y + h, x:x + w]
    interpolation = cv2.INTER_LINEAR if plan.upscale else cv2.INTER_AREA
    content = cv2.resize(frame, (plan.content_w, plan.content_h), interpolation=interpolation)
    if plan.pad_x == 0 and plan.pad_y == 0 and plan.content_w == plan.target_w and plan.content_h == plan.target_h:
        return content
    canvas = np.zeros((plan.target_h, plan.target_w, 3), dtype=np.uint8)
    canvas[plan.pad_y:plan.pad_y + plan.content_h, plan.pad_x:plan.pad_x + plan.content_w] = content
    return canvas


@dataclass
class IngestPlan:
    """The decided run: source, target, geometry, segments and every transformation."""

    options: IngestOptions
    source: SourceInfo
    target_fps: float
    target_size: Tuple[int, int]
    crop: Optional[Tuple[int, int, int, int]]
    resize: ResizePlan
    polygon: Optional[List[Tuple[float, float]]]
    frame_map: List[int]
    segments: List[Segment]
    transformations: List[Dict[str, object]]
    warnings: List[str]


def _first_frame(path: Path, at_sec: float) -> np.ndarray:
    """One frame at ``at_sec``, used only to find the water polygon automatically."""
    capture = open_source(path)
    try:
        if at_sec > 0:
            capture.set(cv2.CAP_PROP_POS_MSEC, at_sec * 1000.0)
        ok, frame = capture.read()
    finally:
        capture.release()
    if not ok or frame is None:
        raise IngestError(
            "unreadable_video",
            f"could not decode a frame at {at_sec:.2f}s from {path.name}",
            "try a smaller --start, or transcode the file with ffmpeg first",
        )
    return frame


def plan_ingest(options: IngestOptions) -> IngestPlan:
    """Validate the request against the file and decide every parameter.

    All the refusals live here, before any output is created, so a bad ROI or an
    unreadable codec leaves no half-written directory behind.
    """
    warnings: List[str] = []
    source = probe_source(options.source)

    warnings.extend(check_rotation(source.rotation_meta_deg, options.allow_rotation))
    if source.variable_frame_rate and not options.allow_vfr:
        raise IngestError(
            "variable_frame_rate",
            f"{options.source.name} does not have a constant frame rate "
            f"(gaps vary by up to {source.timestamp_jitter_sec * 1000:.0f} ms)",
            "the pipeline converts frame numbers to seconds with one nominal fps, so a variable-rate "
            "file gives it wrong timings; convert to constant rate with "
            "`ffmpeg -i IN -r 30 -fps_mode cfr -c:v libx264 -pix_fmt yuv420p OUT.mp4`, "
            "or pass --allow-vfr to ingest it anyway (recorded in the manifest)",
        )
    if source.variable_frame_rate:
        warnings.append("variable frame rate accepted with --allow-vfr; pipeline timings will drift")
    if not source.timing_verified:
        warnings.append("this backend does not expose frame timestamps; constant frame rate could not be verified")

    duration = source.duration_sec or 0.0
    start = max(0.0, options.start_sec)
    if start >= duration and duration > 0:
        raise IngestError(
            "empty_trim",
            f"--start {start:g}s is at or past the end of a {duration:.2f}s file",
            "trim inside the clip, or drop --start",
        )
    end = duration if options.end_sec is None else options.end_sec
    if end <= start:
        raise IngestError(
            "empty_trim",
            f"the trim is empty: start {start:g}s, end {end:g}s",
            "--end has to be later than --start",
        )
    trim_clamped = False
    if duration > 0 and end > duration:
        end = duration
        trim_clamped = True
        warnings.append(f"--end was past the end of the file and was clamped to {duration:.2f}s")

    target_fps = float(options.target_fps or source.fps)
    if target_fps <= 0:
        raise IngestError("bad_fps", f"--fps {target_fps:g} is not a frame rate", "e.g. --fps 30")
    if target_fps > source.fps * 1.01:
        message = (f"target {target_fps:g} FPS is above the source's {source.fps:g} FPS: "
                   f"frames will be repeated, which adds no motion")
        if not options.allow_upsample_fps:
            warnings.append(message + " (allowed; recorded as nearest-neighbour duplication)")
        else:
            warnings.append(message)

    if options.size is None:
        target_size = (even(source.width), even(source.height))
        if target_size != (source.width, source.height):
            warnings.append(
                f"source size {source.width}x{source.height} is odd; output is {target_size[0]}x{target_size[1]} "
                "because the pipeline floors dimensions to even numbers"
            )
    else:
        target_size = (even(options.size[0]), even(options.size[1]))
        if target_size != tuple(options.size):
            warnings.append(f"--size was adjusted to even dimensions: {target_size[0]}x{target_size[1]}")
        if target_size[0] > source.width or target_size[1] > source.height:
            message = (f"the target {target_size[0]}x{target_size[1]} is larger than the source "
                       f"{source.width}x{source.height}: this would upscale")
            if not options.allow_upscale:
                raise IngestError(
                    "target_larger_than_source",
                    message,
                    "upscaling cannot add detail the camera did not record; use a target no larger than "
                    f"{source.width}x{source.height}, or pass --allow-upscale if you want it anyway "
                    "(recorded in the manifest)",
                )
            warnings.append(message + " (allowed with --allow-upscale)")

    polygon = options.roi
    roi_source = "manual"
    if polygon is None and options.auto_roi:
        polygon = detect_pool_water_roi(_first_frame(options.source, start))
        roi_source = "auto"
        if polygon == [(0.03, 0.08), (0.97, 0.08), (0.97, 0.96), (0.03, 0.96)]:
            warnings.append("auto-ROI found no water and fell back to the default rectangle; no crop applied")
            polygon = None
    if polygon is not None:
        validate_polygon(polygon)

    crop = None
    if polygon is not None:
        candidate = crop_box_from_polygon(polygon, source.width, source.height)
        if candidate[2] < MIN_CROP_PX or candidate[3] < MIN_CROP_PX:
            raise IngestError(
                "tiny_crop",
                f"the ROI crop would be {candidate[2]}x{candidate[3]} px, smaller than {MIN_CROP_PX} px",
                "check the polygon; a decimal comma instead of a decimal point collapses the ROI",
            )
        if candidate != (0, 0, source.width, source.height):
            crop = candidate
        else:
            warnings.append("the ROI covers the whole frame, so no crop was applied")

    crop_w, crop_h = (crop[2], crop[3]) if crop else (source.width, source.height)
    resize = plan_resize(crop_w, crop_h, target_size[0], target_size[1], options.fit)
    if resize.aspect_change_pct and abs(resize.aspect_change_pct) > 0.5:
        warnings.append(
            f"--fit stretch changes the aspect ratio by {resize.aspect_change_pct:+.1f}%: "
            "boxes and swimmer shapes are distorted in the output"
        )
    if resize.pad_x or resize.pad_y:
        warnings.append(
            f"letterboxed: {resize.pad_x}px bars left/right and {resize.pad_y}px top/bottom "
            f"(content {resize.content_w}x{resize.content_h} inside {resize.target_w}x{resize.target_h})"
        )

    last_idx = max(0, (source.frame_count or 0) - 1)
    frame_map = build_frame_map(0, last_idx, source.fps, start, end, target_fps)
    if not frame_map:
        raise IngestError("empty_trim", "the trim selected no frames", "check --start and --end against the file length")
    segments = plan_segments(len(frame_map), target_fps, start, options.clip_seconds, options.overlap_seconds)

    transformations: List[Dict[str, object]] = [{
        "name": "trim",
        "params": {
            "start_sec": round(start, 3),
            "end_sec": round(end, 3),
            "requested_end_sec": None if options.end_sec is None else round(options.end_sec, 3),
            "clamped_to_file_end": trim_clamped,
        },
    }]
    if crop is not None:
        transformations.append({
            "name": "roi_crop",
            "params": {
                "polygon_source": [[round(x, 4), round(y, 4)] for x, y in (polygon or [])],
                "polygon_origin": roi_source,
                "crop_box_px": {"x": crop[0], "y": crop[1], "w": crop[2], "h": crop[3]},
                "polygon_in_output": [[x, y] for x, y in map_polygon_to_output(polygon or [], crop, resize, (source.width, source.height))],
                "note": "polygon_in_output is what run_demo.py --roi expects for this output",
            },
        })
    transformations.append({
        "name": "resize",
        "params": {
            "from": f"{crop_w}x{crop_h}",
            "to": f"{resize.target_w}x{resize.target_h}",
            "content": f"{resize.content_w}x{resize.content_h}",
            "fit": resize.fit,
            "aspect_ratio_preserved": resize.aspect_preserved,
            "aspect_ratio_change_pct": resize.aspect_change_pct,
            "pad_px": {"x": resize.pad_x, "y": resize.pad_y},
            "upscaled": resize.upscale,
            "interpolation": resize.interpolation,
        },
    })
    transformations.append({
        "name": "resample_fps",
        "params": {
            "from": round(source.fps, 3),
            "to": round(target_fps, 3),
            "method": "nearest-source-frame",
            "dropped_or_repeated": "dropped" if target_fps < source.fps else (
                "repeated" if target_fps > source.fps * 1.01 else "none"),
        },
    })
    if options.clip_seconds:
        transformations.append({
            "name": "split",
            "params": {
                "clip_seconds": options.clip_seconds,
                "overlap_seconds": options.overlap_seconds,
                "clips": len(segments),
            },
        })

    return IngestPlan(
        options=options,
        source=source,
        target_fps=target_fps,
        target_size=target_size,
        crop=crop,
        resize=resize,
        polygon=polygon,
        frame_map=frame_map,
        segments=segments,
        transformations=transformations,
        warnings=warnings,
    )


# --------------------------------------------------------------------------- #
# Writing
# --------------------------------------------------------------------------- #

def _segment_video_path(out_dir: Path, segment: Segment, segments_total: int) -> Path:
    if segments_total == 1:
        return out_dir / f"{OUTPUT_PREFIX}.mp4"
    return out_dir / f"{OUTPUT_PREFIX}_{segment.index:03d}.mp4"


def run_ingest(plan: IngestPlan, quiet: bool = False) -> Dict[str, object]:
    """Decode once, transform each kept frame once, write the outputs and the manifest."""
    options = plan.options
    out_dir = options.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    wanted: Dict[int, List[int]] = {}
    for out_idx, src_idx in enumerate(plan.frame_map):
        wanted.setdefault(src_idx, []).append(out_idx)

    # An output frame inside an overlap belongs to both clips, so this is a list per
    # frame rather than one segment: writing it once would leave the second clip short.
    segments_for_out: List[List[int]] = [[] for _ in plan.frame_map]
    for segment in plan.segments:
        for out_idx in range(segment.start_frame, segment.end_frame):
            segments_for_out[out_idx].append(segment.index)

    writers: Dict[int, "cv2.VideoWriter"] = {}
    outputs: List[Dict[str, object]] = []
    frames_written = 0
    written_per_segment: Dict[int, int] = {s.index: 0 for s in plan.segments}

    def open_writer(segment: Segment) -> "cv2.VideoWriter":
        if options.emit == "frames":
            raise AssertionError("frames mode writes images, not videos")
        path = _segment_video_path(out_dir, segment, len(plan.segments))
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*DEFAULT_CLIP_CODEC),
                                 plan.target_fps, plan.target_size)
        if not writer.isOpened():
            raise IngestError(
                "writer_failed",
                f"OpenCV could not create {path.name}",
                "the mp4v encoder is missing from this OpenCV build; try --emit frames instead",
            )
        writers[segment.index] = writer
        return writer

    capture = open_source(options.source)
    try:
        src_idx = 0
        while True:
            ok, frame = capture.read()
            if not ok or frame is None:
                break
            out_indices = wanted.get(src_idx)
            src_idx += 1
            if not out_indices:
                continue
            transformed = transform_frame(frame, plan.crop, plan.resize)
            for out_idx in out_indices:
                for segment_index in segments_for_out[out_idx]:
                    segment = plan.segments[segment_index]
                    if options.emit == "frames":
                        name = f"frame_{out_idx:06d}.{options.frame_format}"
                        params: List[int] = []
                        if options.frame_format in ("jpg", "jpeg"):
                            params = [cv2.IMWRITE_JPEG_QUALITY, int(options.jpeg_quality)]
                        if not cv2.imwrite(str(out_dir / name), transformed, params):
                            raise IngestError(
                                "writer_failed",
                                f"could not write {name}",
                                "check that the output directory is writable and has space",
                            )
                    else:
                        writer = writers.get(segment.index) or open_writer(segment)
                        writer.write(transformed)
                    written_per_segment[segment.index] += 1
                    frames_written += 1
            if frames_written and not quiet and frames_written % 300 == 0:
                print(f"  {frames_written}/{len(plan.frame_map)} frames", flush=True)
    finally:
        capture.release()
        for writer in writers.values():
            writer.release()

    for segment in plan.segments:
        count = written_per_segment[segment.index]
        entry: Dict[str, object] = {
            "kind": "frames" if options.emit == "frames" else "video",
            "frames": count,
            "fps": round(plan.target_fps, 3),
            "width": plan.target_size[0],
            "height": plan.target_size[1],
            "source_start_sec": segment.source_start_sec,
            "source_end_sec": segment.source_end_sec,
        }
        if options.emit == "frames":
            entry["directory"] = str(out_dir)
            entry["pattern"] = f"frame_*.{options.frame_format}"
            entry["format"] = options.frame_format
        else:
            entry["path"] = str(_segment_video_path(out_dir, segment, len(plan.segments)))
            entry["codec"] = DEFAULT_CLIP_CODEC
        outputs.append(entry)

    manifest: Dict[str, object] = {
        "manifest_version": MANIFEST_VERSION,
        "tool": "scripts/video_ingest.py",
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": plan.source.as_dict(),
        "request": {
            "target_fps": options.target_fps,
            "size": None if options.size is None else f"{options.size[0]}x{options.size[1]}",
            "fit": options.fit,
            "roi": None if options.roi is None else [[round(x, 4), round(y, 4)] for x, y in options.roi],
            "auto_roi": options.auto_roi,
            "start_sec": options.start_sec,
            "end_sec": options.end_sec,
            "clip_seconds": options.clip_seconds,
            "overlap_seconds": options.overlap_seconds,
            "emit": options.emit,
        },
        "target": {
            "fps": round(plan.target_fps, 3),
            "width": plan.target_size[0],
            "height": plan.target_size[1],
            "fit": plan.resize.fit,
            "output_frames": len(plan.frame_map),
        },
        "transformations": plan.transformations,
        "outputs": outputs,
        "warnings": plan.warnings,
        "frame_mapping": {
            "method": "nearest-source-frame",
            "note": "output frame k stands for source time start_sec + k / target_fps; "
                    "the source frame nearest that time was kept",
        },
    }
    manifest_path = out_dir / "ingest_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    manifest["manifest_path"] = str(manifest_path)
    return manifest


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #

def _time_arg(text: str) -> float:
    try:
        return parse_timecode(text)
    except IngestError as exc:
        raise argparse.ArgumentTypeError(str(exc).replace("\n  hint: ", " (")) from exc


def _size_arg(text: str) -> Tuple[int, int]:
    try:
        return parse_size(text)
    except IngestError as exc:
        raise argparse.ArgumentTypeError(str(exc).replace("\n  hint: ", " (")) from exc


def _roi_arg(text: str) -> List[Tuple[float, float]]:
    try:
        return parse_roi(text)
    except argparse.ArgumentTypeError:
        raise
    except IngestError as exc:
        raise argparse.ArgumentTypeError(str(exc).replace("\n  hint: ", " (")) from exc


def build_parser() -> argparse.ArgumentParser:
    """The command line. Kept in a function so tests can parse without running."""
    ap = argparse.ArgumentParser(
        prog="video_ingest.py",
        description="Convert any video into the format the drowning-detection pipeline expects, "
                    "and write a manifest of every change made.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""examples:
  # 1280x720 at 30 FPS, whole file, one clip
  python scripts/video_ingest.py --source pool.mp4 --size 1280x720 --fps 30

  # crop to the water polygon, trim 12s..2min, 20s clips with 2s overlap
  python scripts/video_ingest.py --source phone.mov --roi "0.05,0.10 0.95,0.10 0.95,0.95 0.05,0.95" \\
      --start 00:00:12 --end 00:02:00 --clip-seconds 20 --overlap-seconds 2

  # let the project's colour segmentation find the water, then crop to it
  python scripts/video_ingest.py --source deck_cam.mp4 --auto-roi --size 640x360

  # image frames instead of clips, for building a labelled dataset
  python scripts/video_ingest.py --source pool.mp4 --fps 2 --emit frames

The manifest at <out>/ingest_manifest.json records the source properties, every
transformation with its parameters, and each output's properties. docs/INGEST.md
explains when to use this and what it does not fix.
""",
    )
    ap.add_argument("--source", required=True, help="input video: any format OpenCV can decode")
    ap.add_argument("--out", default="outputs/ingest", help="output directory (default: outputs/ingest)")
    ap.add_argument("--fps", type=float, default=None,
                    help="target frame rate (default: keep the source's)")
    ap.add_argument("--size", type=_size_arg, default=None,
                    help="target size as WxH, e.g. 1280x720 (default: keep the source size, rounded to even)")
    ap.add_argument("--fit", choices=("pad", "stretch"), default="pad",
                    help="pad keeps the aspect ratio and adds bars; stretch fills the target and distorts (default: pad)")
    ap.add_argument("--roi", type=_roi_arg, default=None,
                    help='water polygon in normalised coordinates, "x1,y1 x2,y2 ..."; cropped to its bounding box')
    ap.add_argument("--auto-roi", action="store_true",
                    help="find the water polygon with the project's colour segmentation (src/submersion_detector.py)")
    ap.add_argument("--start", type=_time_arg, default=0.0, help="trim start: seconds or mm:ss (default: 0)")
    ap.add_argument("--end", type=_time_arg, default=None, help="trim end: seconds or mm:ss (default: end of file)")
    ap.add_argument("--clip-seconds", type=float, default=None,
                    help="split the output into clips this long (default: one output for the whole trim)")
    ap.add_argument("--overlap-seconds", type=float, default=0.0,
                    help="overlap between consecutive clips (default: 0)")
    ap.add_argument("--emit", choices=("clips", "frames"), default="clips",
                    help="write video clips or numbered image frames (default: clips)")
    ap.add_argument("--frame-format", choices=("jpg", "png"), default="jpg",
                    help="image format for --emit frames (default: jpg)")
    ap.add_argument("--jpeg-quality", type=int, default=95, help="JPEG quality 1-100 for --emit frames (default: 95)")
    ap.add_argument("--allow-upscale", action="store_true",
                    help="allow a target larger than the source (recorded in the manifest)")
    ap.add_argument("--allow-rotation", action="store_true",
                    help="ingest a file whose container carries a rotation flag (recorded in the manifest)")
    ap.add_argument("--allow-vfr", action="store_true",
                    help="ingest a variable-frame-rate file (recorded; pipeline timings will drift)")
    ap.add_argument("--allow-upsample-fps", action="store_true",
                    help="silence the note about repeating frames when --fps is above the source's")
    ap.add_argument("--quiet", action="store_true", help="print only errors")
    return ap


def options_from_args(args: argparse.Namespace) -> IngestOptions:
    """Turn parsed arguments into the options dataclass the planner takes."""
    return IngestOptions(
        source=Path(args.source),
        out_dir=Path(args.out),
        target_fps=args.fps,
        size=args.size,
        fit=args.fit,
        roi=args.roi,
        auto_roi=args.auto_roi,
        start_sec=args.start,
        end_sec=args.end,
        clip_seconds=args.clip_seconds,
        overlap_seconds=args.overlap_seconds,
        emit=args.emit,
        frame_format=args.frame_format,
        jpeg_quality=args.jpeg_quality,
        allow_upscale=args.allow_upscale,
        allow_rotation=args.allow_rotation,
        allow_vfr=args.allow_vfr,
        allow_upsample_fps=args.allow_upsample_fps,
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run one ingest. Returns 0 on success, 2 on a refusal with a readable message."""
    ap = build_parser()
    args = ap.parse_args(argv)
    options = options_from_args(args)
    try:
        plan = plan_ingest(options)
        if not args.quiet:
            src = plan.source
            print(f"source  {options.source}  {src.width}x{src.height} @ {src.fps:.3f} FPS  "
                  f"{src.frame_count} frames  {src.codec}")
            print(f"target  {plan.target_size[0]}x{plan.target_size[1]} @ {plan.target_fps:.3f} FPS  "
                  f"fit={plan.resize.fit}  frames={len(plan.frame_map)}  outputs={len(plan.segments)}")
            for line in plan.warnings:
                print(f"  note: {line}")
        manifest = run_ingest(plan, quiet=args.quiet)
    except IngestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not args.quiet:
        for entry in manifest["outputs"]:  # type: ignore[index]
            where = entry.get("path") or entry.get("directory")
            print(f"wrote  {where}  ({entry['frames']} frames, {entry['width']}x{entry['height']} @ {entry['fps']} FPS)")
        print(f"manifest  {manifest['manifest_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
