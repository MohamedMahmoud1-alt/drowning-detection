"""Incident webhook emitter for the drowning-detection pipeline.

Stage 3 emits a structured event stream (see the event catalogue in
``docs/ARCHITECTURE.md``). ``alerts.py`` turns some of those events into a
Telegram message. This module is the other consumer of the same stream: it
turns an event into an **incident payload** and POSTs it to the n8n workflow
that owns the rest of the response chain (Sheets log, lifeguard alert, ACK,
escalation, Gemini summary, closing report).

The split is deliberate. The pipeline knows what happened and where the swimmer
is; it does not know who is on shift, what the escalation window is, or what a
response time is. n8n owns that, so this module's whole job is to hand over a
complete, self-describing payload and to fail loudly when it cannot.

Design notes
------------
* **Environment only.** ``N8N_WEBHOOK_URL`` unset means the emitter is a no-op
  and the pipeline behaves exactly as it did before. No credential, secret or
  URL is stored in the repository.
* **The video loop never waits on the network.** Payloads go through a bounded
  queue drained by a daemon worker, the same pattern as ``alerts.py``. A slow
  or unreachable n8n costs nothing in frame latency.
* **Retries with backoff, and a fallback that is not the network.** Network
  errors, HTTP 429 and 5xx are retried with exponential backoff and jitter. If
  every attempt fails the emitter can hand the original event to a fallback
  notifier (in practice the existing ``TelegramAlerter``), because an incident
  that never reached n8n must not disappear silently.
* **One incident per swimmer episode, not one per event.** A warning followed
  by a critical alarm for the same swimmer is one incident whose state
  advanced. Each delivery still gets a unique ``event_key`` so n8n can
  deduplicate a repeated POST without losing the state change.

Payload contract
----------------
The JSON this module posts is the contract with ``integrations/n8n``. Its shape
is fixed by :func:`build_payload` and documented in
``integrations/n8n/README.md``; ``integrations/n8n/tests/test_emitter.py``
asserts every field the workflow reads.

Environment variables
---------------------
================================  ============================================  =========================
Variable                          Meaning                                       Default
================================  ============================================  =========================
``N8N_WEBHOOK_URL``               Incident webhook (n8n production URL)         unset -> emitter off
``N8N_SUMMARY_WEBHOOK_URL``       Video-summary webhook                         falls back to the above
``N8N_WEBHOOK_TIMEOUT_SEC``       HTTP timeout per attempt                      10
``N8N_WEBHOOK_RETRIES``           Attempts per payload, including the first     3
``N8N_INCIDENT_SOURCE_ID``        Camera / stream identifier                    ``pool_cam_01``
``N8N_POOL_NAME``                 Pool label shown to the lifeguard             ``main``
``N8N_POOL_LANES``                Lane count for the location label             6 (0 disables lanes)
``N8N_POOL_DEEP_END``             ``top``, ``bottom``, ``left`` or ``right``    ``top``
``ACK_BASE_URL``                  Public base URL of the ACK service            unset -> no ACK link
``ACK_SIGNING_SECRET``            HMAC secret shared with the ACK service       unset -> no ACK link
``N8N_IMAGE_MAX_WIDTH``           Longest side of the cropped frame, pixels     640
``N8N_IMAGE_QUALITY``             JPEG quality for the cropped frame            75

Command line
------------
::

    python src/incident_emitter.py --show-config   # resolved settings, secret redacted
    python src/incident_emitter.py --test          # POST one synthetic incident
"""
from __future__ import annotations

import argparse
import base64
import json
import logging
import os
import queue
import random
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

try:                                                  # the event catalogue lives in alerts.py
    from alerts import CRITICAL_EVENTS, WARNING_EVENTS, event_level
except ImportError:                                   # pragma: no cover - package import
    from .alerts import CRITICAL_EVENTS, WARNING_EVENTS, event_level

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1

#: Events that open or advance an incident.
INCIDENT_EVENTS = frozenset(CRITICAL_EVENTS | WARNING_EVENTS)

#: Events that close an incident without a human ACK.
RECOVERY_EVENT = "SURFACED_RECOVERY"
EXIT_EVENT = "BOUNDARY_EXIT"

KIND_INCIDENT = "incident"
KIND_SURFACED = "surfaced"
KIND_EXITED = "exited"
KIND_VIDEO_SUMMARY = "video_summary"

DEFAULT_TIMEOUT_SEC = 10.0
DEFAULT_RETRIES = 3
DEFAULT_IMAGE_MAX_WIDTH = 640
DEFAULT_IMAGE_QUALITY = 75


# --------------------------------------------------------------------------- env
def _env_str(env: Mapping[str, str], key: str, default: str = "") -> str:
    value = env.get(key)
    return default if value is None else str(value).strip()


def _env_float(env: Mapping[str, str], key: str, default: float, minimum: float = 0.0) -> float:
    raw = _env_str(env, key)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        log.warning("Ignoring %s=%r, not a number; using %s", key, raw, default)
        return default
    return value if value >= minimum else default


def _env_int(env: Mapping[str, str], key: str, default: int, minimum: int = 0) -> int:
    return int(_env_float(env, key, float(default), float(minimum)))


def _redact_url(url: str) -> str:
    """Keep the scheme and host, drop the path.

    An n8n webhook URL is a bearer credential: anyone holding the full path can
    post incidents to it. A settings dump that prints it in full is not redacted,
    whatever the function is called.
    """
    if not url:
        return "missing"
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return "<set>"
    if not parts.scheme or not parts.netloc:
        return "<set>"
    base = f"{parts.scheme}://{parts.netloc}"
    return base + "/\u2026" if parts.path not in ("", "/") else base


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    """Local-time ISO 8601 with an explicit offset, to the millisecond."""
    return moment.astimezone().isoformat(timespec="milliseconds")


# ------------------------------------------------------------------ pool layout
class PoolLayout:
    """Turns a normalized box centre into a phrase a lifeguard can act on.

    The pool is described as ``lanes`` columns across the frame plus a deep and
    a shallow end. This is an approximation calibrated once per camera: the
    frame is not the pool, so a real pool map (a homography onto metres) is a
    later improvement, and ``normalized_xy`` is included in the payload so the
    console can always show the exact spot on the image instead of the words.
    """

    def __init__(self, lanes: int = 6, deep_end: str = "top", pool_name: str = "main") -> None:
        self.lanes = max(0, int(lanes))
        self.deep_end = (deep_end or "top").strip().lower()
        if self.deep_end not in ("top", "bottom", "left", "right"):
            log.warning("Ignoring N8N_POOL_DEEP_END=%r; using 'top'", deep_end)
            self.deep_end = "top"
        self.pool_name = pool_name or "main"

    def describe(self, nx: float, ny: float) -> str:
        """Phrase a normalised box centre as ``pool: lane 3 of 6, deep end``."""
        nx = min(max(float(nx), 0.0), 1.0)
        ny = min(max(float(ny), 0.0), 1.0)
        parts: List[str] = []

        if self.lanes > 0:
            lane = min(self.lanes, int(nx * self.lanes) + 1)
            parts.append(f"lane {lane} of {self.lanes}")
        else:
            parts.append("mid-pool" if 0.25 <= nx <= 0.75 else ("left side" if nx < 0.25 else "right side"))

        # Depth end: the axis that runs deep-to-shallow, split at the middle.
        axis = ny if self.deep_end in ("top", "bottom") else nx
        near_deep = axis < 0.5 if self.deep_end in ("top", "left") else axis >= 0.5
        parts.append("deep end" if near_deep else "shallow end")
        return f"{self.pool_name}: " + ", ".join(parts)


# ---------------------------------------------------------------------- images
def encode_frame_jpeg(
    frame: Any,
    box: Optional[Sequence[float]] = None,
    max_width: int = DEFAULT_IMAGE_MAX_WIDTH,
    quality: int = DEFAULT_IMAGE_QUALITY,
    margin: float = 0.35,
) -> Optional[Dict[str, Any]]:
    """Crop the swimmer out of ``frame`` and return a JPEG block for the payload.

    ``frame`` is a BGR numpy array (as everywhere else in this project) or bytes
    that are already a JPEG. Returns ``None`` when there is no usable image, so
    the workflow can send a text-only alert rather than fail.

    OpenCV is imported here rather than at module level: the emitter is used by
    the simulation and by tests, where no image stack is installed.
    """
    if frame is None:
        return None

    if isinstance(frame, (bytes, bytearray)):
        return {
            "mime": "image/jpeg",
            "b64": base64.b64encode(bytes(frame)).decode("ascii"),
            "width": None,
            "height": None,
            "crop": None,
        }

    # Anything that is not an image array is "no image", not an exception. This
    # runs on the video thread, and the only reason a stray AttributeError did
    # not break the pipeline was handle_event's blanket handler: the machine that
    # had followed requirements.txt failed here instead of returning None.
    shape = getattr(frame, "shape", None)
    if not shape or len(shape) < 2:
        log.debug("Ignoring a frame with no shape (%s); the payload carries no image", type(frame).__name__)
        return None
    try:
        height, width = int(shape[0]), int(shape[1])
    except (TypeError, ValueError):
        log.debug("Ignoring a frame whose shape is not numeric; the payload carries no image")
        return None
    if height <= 0 or width <= 0:
        return None

    try:
        import cv2                                                    # noqa: PLC0415
    except ImportError:                                    # pragma: no cover - image stack absent
        log.warning("OpenCV is not installed; the incident payload will carry no frame")
        return None
    crop = [0, 0, width, height]
    if box is not None and len(box) == 4:
        x1, y1, x2, y2 = (float(v) for v in box)
        bw, bh = max(x2 - x1, 1.0), max(y2 - y1, 1.0)
        pad_x, pad_y = margin * bw, margin * bh
        crop = [
            int(max(0, min(width - 1, x1 - pad_x))),
            int(max(0, min(height - 1, y1 - pad_y))),
            int(max(1, min(width, x2 + pad_x))),
            int(max(1, min(height, y2 + pad_y))),
        ]
    cx1, cy1, cx2, cy2 = crop
    try:
        patch = frame[cy1:cy2, cx1:cx2]
    except (TypeError, IndexError, KeyError) as exc:
        log.debug("Could not crop the frame (%s); the payload carries no image", exc)
        return None
    if patch is None or getattr(patch, "size", 0) == 0:
        return None

    if max_width > 0 and patch.shape[1] > max_width:
        scale = max_width / float(patch.shape[1])
        patch = cv2.resize(
            patch,
            (int(round(patch.shape[1] * scale)), int(round(patch.shape[0] * scale))),
            interpolation=cv2.INTER_AREA,
        )

    ok, buffer = cv2.imencode(".jpg", patch, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        return None
    return {
        "mime": "image/jpeg",
        "b64": base64.b64encode(buffer.tobytes()).decode("ascii"),
        "width": int(patch.shape[1]),
        "height": int(patch.shape[0]),
        "crop": crop,
    }


# ---------------------------------------------------------------------- config
class EmitterConfig:
    """Resolved emitter settings. Build it from the environment with :meth:`from_env`."""

    def __init__(
        self,
        webhook_url: str = "",
        summary_webhook_url: str = "",
        timeout_sec: float = DEFAULT_TIMEOUT_SEC,
        retries: int = DEFAULT_RETRIES,
        queue_size: int = 100,
        source_id: str = "pool_cam_01",
        pool_name: str = "main",
        pool_lanes: int = 6,
        pool_deep_end: str = "top",
        source_video: str = "",
        fps: float = 30.0,
        ack_base_url: str = "",
        ack_signing_secret: str = "",
        ack_ttl_sec: int = 3600,
        image_max_width: int = DEFAULT_IMAGE_MAX_WIDTH,
        image_quality: int = DEFAULT_IMAGE_QUALITY,
        run_id: str = "",
    ) -> None:
        self.webhook_url = (webhook_url or "").strip()
        self.summary_webhook_url = (summary_webhook_url or "").strip() or self.webhook_url
        self.timeout_sec = max(1.0, float(timeout_sec))
        self.retries = max(1, int(retries))
        self.queue_size = max(1, int(queue_size))
        self.source_id = source_id or "pool_cam_01"
        self.pool_name = pool_name or "main"
        self.pool_lanes = max(0, int(pool_lanes))
        self.pool_deep_end = pool_deep_end or "top"
        self.source_video = source_video or ""
        self.fps = float(fps) if fps else 30.0
        self.ack_base_url = (ack_base_url or "").rstrip("/")
        self.ack_signing_secret = ack_signing_secret or ""
        self.ack_ttl_sec = max(60, int(ack_ttl_sec))
        self.image_max_width = max(0, int(image_max_width))
        self.image_quality = min(100, max(10, int(image_quality)))
        #: Groups every incident from this process into one analysis run. A
        #: restart starts a new run, which is what the video-summary mode wants.
        self.run_id = run_id or f"{_utc_now().strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}"

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "EmitterConfig":
        """Read every setting from the environment; see ``integrations/n8n/env.example``."""
        env = os.environ if env is None else env
        return cls(
            webhook_url=_env_str(env, "N8N_WEBHOOK_URL"),
            summary_webhook_url=_env_str(env, "N8N_SUMMARY_WEBHOOK_URL"),
            timeout_sec=_env_float(env, "N8N_WEBHOOK_TIMEOUT_SEC", DEFAULT_TIMEOUT_SEC, minimum=1.0),
            retries=_env_int(env, "N8N_WEBHOOK_RETRIES", DEFAULT_RETRIES, minimum=1),
            source_id=_env_str(env, "N8N_INCIDENT_SOURCE_ID", "pool_cam_01") or "pool_cam_01",
            pool_name=_env_str(env, "N8N_POOL_NAME", "main") or "main",
            pool_lanes=_env_int(env, "N8N_POOL_LANES", 6),
            pool_deep_end=_env_str(env, "N8N_POOL_DEEP_END", "top") or "top",
            source_video=_env_str(env, "N8N_SOURCE_VIDEO"),
            fps=_env_float(env, "N8N_SOURCE_FPS", 30.0, minimum=0.1),
            ack_base_url=_env_str(env, "ACK_BASE_URL"),
            ack_signing_secret=_env_str(env, "ACK_SIGNING_SECRET"),
            ack_ttl_sec=_env_int(env, "ACK_TOKEN_TTL_SEC", 3600, minimum=60),
            image_max_width=_env_int(env, "N8N_IMAGE_MAX_WIDTH", DEFAULT_IMAGE_MAX_WIDTH),
            image_quality=_env_int(env, "N8N_IMAGE_QUALITY", DEFAULT_IMAGE_QUALITY, minimum=10),
        )

    @property
    def enabled(self) -> bool:
        """True when a webhook URL is configured; otherwise the emitter is a no-op."""
        return bool(self.webhook_url)

    @property
    def ack_link_enabled(self) -> bool:
        """The signed-link ACK path needs both a public base URL and the secret."""
        return bool(self.ack_base_url and self.ack_signing_secret)

    def redacted(self) -> Dict[str, Any]:
        """Settings that are safe to print: secrets and webhook paths removed."""
        return {
            "enabled": self.enabled,
            "webhook_url": _redact_url(self.webhook_url),
            "summary_webhook_url": _redact_url(self.summary_webhook_url),
            "timeout_sec": self.timeout_sec,
            "retries": self.retries,
            "source_id": self.source_id,
            "pool": {"name": self.pool_name, "lanes": self.pool_lanes, "deep_end": self.pool_deep_end},
            "source_video": self.source_video or None,
            "ack_link": {
                "enabled": self.ack_link_enabled,
                "base_url": self.ack_base_url or "missing",
                "signing_secret": "set" if self.ack_signing_secret else "missing",
                "ttl_sec": self.ack_ttl_sec,
            },
            "run_id": self.run_id,
        }


# --------------------------------------------------------------------- payload
def build_payload(
    event: Mapping[str, Any],
    config: EmitterConfig,
    incident_id: str,
    kind: str = KIND_INCIDENT,
    revision: int = 1,
    image: Optional[Dict[str, Any]] = None,
    clip: Optional[Dict[str, Any]] = None,
    swimmer: Optional[Mapping[str, Any]] = None,
    delivered_at: Optional[datetime] = None,
    dispatch_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Build the JSON body posted to n8n for one incident event.

    ``delivered_at`` is when this POST is being built and ``dispatch_at`` is
    when the incident's first alert was handed to the channel. They are the
    same for the opening event and differ afterwards, and the workflow uses
    ``dispatch_at`` (never the time it received the POST) as the start of the
    escalation window.
    """
    now = delivered_at or _utc_now()
    event_type = str(event.get("event_type") or "UNKNOWN")
    level = event_level(event_type) or "critical"
    swimmer = dict(swimmer or {})

    frame_w = int(swimmer.get("frame_width") or 0) or None
    frame_h = int(swimmer.get("frame_height") or 0) or None
    box = swimmer.get("box") or event.get("box")
    canonical_id = swimmer.get("canonical_id", event.get("canonical_id"))

    nx = ny = None
    if box and len(box) == 4 and frame_w and frame_h:
        nx = round(((float(box[0]) + float(box[2])) / 2.0) / frame_w, 4)
        ny = round(((float(box[1]) + float(box[3])) / 2.0) / frame_h, 4)

    layout = PoolLayout(config.pool_lanes, config.pool_deep_end, config.pool_name)
    zone = layout.describe(nx, ny) if (nx is not None and ny is not None) else None

    payload: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "kind": kind,
        "delivery_id": str(uuid.uuid4()),
        "event_key": f"{incident_id}:{event_type}:{int(revision)}",
        "incident_id": incident_id,
        "run_id": config.run_id,
        "occurred_at": _iso(now),
        "occurred_at_epoch": round(now.timestamp(), 3),
        "dispatched_at": _iso(dispatch_at or now),
        "dispatched_at_epoch": round((dispatch_at or now).timestamp(), 3),
        "event_type": event_type,
        "state": swimmer.get("status") or event.get("status"),
        "severity": level,
        "details": str(event.get("details") or ""),
        "swimmer": {
            "canonical_id": canonical_id,
            "raw_ids": list(swimmer.get("raw_ids") or []),
            "box": list(box) if box else None,
            "confidence": swimmer.get("confidence", event.get("confidence")),
            "drown_ema": swimmer.get("drown_ema", event.get("drown_ema")),
            "risk_score": swimmer.get("risk_score", event.get("risk_score")),
            "submerged_sec": event.get("submerged_duration_sec"),
            "surface_distress_sec": swimmer.get("surface_distress_sec"),
            "behavior_threat": swimmer.get("behavior_threat"),
            "behavior_level": swimmer.get("behavior_level"),
        },
        "location": {
            "pool": config.pool_name,
            "zone": zone,
            "normalized_xy": [nx, ny] if nx is not None else None,
            "pixel_xy": (
                [round((float(box[0]) + float(box[2])) / 2.0, 1), round((float(box[1]) + float(box[3])) / 2.0, 1)]
                if box else None
            ),
            "frame_size": [frame_w, frame_h],
            "water_roi_polygon": swimmer.get("water_roi_polygon"),
        },
        "source": {
            "source_id": config.source_id,
            "video": config.source_video or None,
            "fps": config.fps,
            "frame_idx": event.get("frame_idx"),
            "stream_sec": event.get("timestamp_sec"),
        },
        "media": {
            "frame": image,
            "clip": clip or {"path": None, "available": False},
        },
        "ack": {
            "mode": "inline_callback",
            "ttl_sec": config.ack_ttl_sec,
            "link": None,
        },
    }

    if kind == KIND_INCIDENT and config.ack_link_enabled:
        payload["ack"]["link"] = _build_ack_link(config, incident_id, event_type, canonical_id, now)

    return payload


def _build_ack_link(
    config: EmitterConfig,
    incident_id: str,
    event_type: str,
    canonical_id: Any,
    issued_at: datetime,
) -> Dict[str, Any]:
    """Signed, single-use ACK URL for channels that cannot send a real button.

    Signing lives here rather than in n8n so the secret is in exactly one place
    per side: the emitter signs, the ACK service verifies (see
    ``integrations/n8n/ack_service``). Telegram does not use this path; it sends
    an inline button whose callback data is signed by the workflow.
    """
    try:
        from ack_tokens import issue_token                   # noqa: PLC0415
    except ImportError:                                       # pragma: no cover
        try:
            from .ack_tokens import issue_token              # noqa: PLC0415
        except ImportError:
            log.error("ACK_BASE_URL is set but src/ack_tokens.py is missing; no ACK link will be sent")
            return {"error": "ack_tokens not importable"}

    token = issue_token(
        secret=config.ack_signing_secret,
        incident_id=incident_id,
        swimmer_id=canonical_id,
        event_type=event_type,
        issued_at=issued_at.timestamp(),
        ttl_sec=config.ack_ttl_sec,
    )
    return {
        "url": f"{config.ack_base_url}/ack?t={token}",
        "token": token,
        "expires_at": _iso(datetime.fromtimestamp(issued_at.timestamp() + config.ack_ttl_sec, timezone.utc)),
    }


# ---------------------------------------------------------------------- poster
class _Poster:
    """One HTTP POST with retries. Separated from the emitter so tests can call it directly."""

    def __init__(self, config: EmitterConfig) -> None:
        self.config = config

    def post(self, payload: Mapping[str, Any], url: Optional[str] = None) -> Dict[str, Any]:
        """POST once, retrying transient failures; returns ``ok``, ``final`` and the reply."""
        target = url or self.config.webhook_url
        if not target:
            return {"ok": False, "final": True, "error": "no webhook URL configured"}
        body = json.dumps(payload).encode("utf-8")
        attempt = 0
        last: Dict[str, Any] = {}
        while True:
            attempt += 1
            ok, retry_after, result = self._attempt(target, body, payload)
            if ok:
                return {**result, "ok": True, "attempts": attempt}
            last = {**result, "ok": False, "attempts": attempt}
            if result.get("final") or attempt >= self.config.retries:
                return last
            delay = min(2.0 ** (attempt - 1), 30.0) + random.uniform(0, 0.25)
            if retry_after:
                delay = max(delay, float(retry_after))
            log.warning(
                "n8n webhook attempt %d/%d failed (%s); retrying in %.1fs",
                attempt, self.config.retries, result.get("error"), delay,
            )
            time.sleep(delay)

    def _attempt(self, url: str, body: bytes, payload: Mapping[str, Any]) -> Tuple[bool, Optional[float], Dict[str, Any]]:
        request = urllib.request.Request(
            url, data=body, method="POST",
            headers={
                "Content-Type": "application/json",
                # Stable across retries of the same payload: lets the receiving
                # side drop a re-delivery at the transport level as well.
                "X-Idempotency-Key": str(payload.get("event_key", "")),
                "User-Agent": "drowning-detection/incident-emitter",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.config.timeout_sec) as response:
                raw = response.read().decode("utf-8") or "{}"
                try:
                    data = json.loads(raw)
                except ValueError:
                    data = {"raw": raw[:500]}
                return True, None, {"status": response.status, "response": data}
        except urllib.error.HTTPError as exc:
            description = f"HTTP {exc.code}"
            retry_after = None
            try:
                data = json.loads(exc.read().decode("utf-8") or "{}")
                description = str(data.get("message") or description)
                retry_after = (data.get("parameters") or {}).get("retry_after")
            except Exception:
                pass
            retryable = exc.code == 429 or exc.code >= 500
            result = {"error": f"{description} (HTTP {exc.code})", "http_status": exc.code}
            if not retryable:
                return False, None, {**result, "retryable": False, "final": True}
            return False, retry_after, result
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            return False, None, {"error": f"{type(exc).__name__}: {exc}"}


# --------------------------------------------------------------------- emitter
class IncidentEmitter:
    """Posts pipeline events to n8n, off the video thread.

    ``handle_event`` is the only method the pipeline calls. It never blocks and
    never raises; the worst case is a logged failure and, when a fallback
    notifier is configured, a Telegram message so the alarm still reaches
    somebody.
    """

    def __init__(
        self,
        config: Optional[EmitterConfig] = None,
        fallback: Optional[object] = None,
        poster: Optional[_Poster] = None,
    ) -> None:
        self.config = config or EmitterConfig()
        self.fallback = fallback
        self._poster = poster or _Poster(self.config)
        self._queue: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue(maxsize=self.config.queue_size)
        self._worker: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        #: swimmer canonical_id -> {"incident_id", "episode", "opened_at", "severity", "events": {type: count}}
        self._open: Dict[Any, Dict[str, Any]] = {}
        self._episodes: Dict[Any, int] = {}
        self._sent = 0
        self._failed = 0
        self._dropped = 0
        self._fallbacks = 0
        #: Payloads queued or in flight. Flush waits for this to reach zero
        #: instead of watching a "busy" flag a worker can clear between items.
        self._pending = 0

    # ------------------------------------------------------------------ setup
    @classmethod
    def from_env(
        cls,
        env: Optional[Mapping[str, str]] = None,
        fallback: Optional[object] = None,
        source_video: str = "",
        fps: float = 30.0,
    ) -> "IncidentEmitter":
        """Build an emitter from the environment; a no-op when ``N8N_WEBHOOK_URL`` is unset.

        ``fallback`` is the notifier that receives the original event when the
        hand-off cannot be delivered, so a dead workflow still pages somebody.
        """
        config = EmitterConfig.from_env(env)
        if source_video:
            config.source_video = source_video
        if fps:
            config.fps = fps
        emitter = cls(config, fallback=fallback)
        if not emitter.config.enabled:
            log.info("n8n incident webhook is off: N8N_WEBHOOK_URL is not set.")
        return emitter

    @classmethod
    def disabled(cls) -> "IncidentEmitter":
        """An emitter that never posts anything (used by ``--no-incidents``)."""
        return cls(EmitterConfig())

    @property
    def enabled(self) -> bool:
        """True when a webhook URL is configured."""
        return self.config.enabled

    # -------------------------------------------------------------- public API
    def handle_event(self, event: Mapping[str, Any], frame: Any = None, clip: Optional[Dict[str, Any]] = None) -> bool:
        """Queue one incident payload if the event deserves one. Returns True when queued.

        Never raises and never blocks: this runs on the video thread. If the
        payload cannot be built at all (a malformed event, an image stack that
        threw), the raw event goes to the fallback notifier rather than
        disappearing: a warning that cannot be turned into a payload is still a
        warning.
        """
        try:
            if not self.enabled or not isinstance(event, Mapping):
                return False
            payload = self.build_for_event(event, frame=frame, clip=clip)
            if payload is None:
                return False
            return self._enqueue(payload)
        except Exception:                                        # never break the pipeline
            log.exception("Incident emitter failed for event %r", event.get("event_type"))
            self._fallback_for_event(event)
            return False

    def build_for_event(
        self,
        event: Mapping[str, Any],
        frame: Any = None,
        clip: Optional[Dict[str, Any]] = None,
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """Turn one pipeline event into a payload, or ``None`` if it needs no incident.

        This is where the incident's identity is decided: a warning and the
        critical alarm that follows it for the same swimmer are the *same*
        incident (so the sheet has one row and the escalation clock is not
        restarted), while a new submersion episode after a recovery is a new one.
        """
        event_type = str(event.get("event_type") or "")
        swimmer_id = event.get("canonical_id")
        if swimmer_id is None:
            return None

        moment = now or _utc_now()
        state = dict(self._open.get(swimmer_id) or {})
        image = encode_frame_jpeg(
            frame,
            box=event.get("box"),
            max_width=self.config.image_max_width,
            quality=self.config.image_quality,
        )

        if event_type in INCIDENT_EVENTS:
            if not state:
                episode = self._episodes.get(swimmer_id, 0) + 1
                self._episodes[swimmer_id] = episode
                incident_id = f"dd-{self.config.run_id}-{int(swimmer_id):03d}-{episode:02d}"
                state = {
                    "incident_id": incident_id,
                    "episode": episode,
                    "opened_at": moment,
                    "severity": event_level(event_type),
                    "events": {},
                }
                self._open[swimmer_id] = state
            counts = state["events"]
            counts[event_type] = counts.get(event_type, 0) + 1
            if event_level(event_type) == "critical":
                state["severity"] = "critical"
            return build_payload(
                event, self.config,
                incident_id=state["incident_id"],
                kind=KIND_INCIDENT,
                revision=counts[event_type],
                image=image,
                clip=clip,
                swimmer=self._swimmer_view(event),
                delivered_at=moment,
                dispatch_at=state["opened_at"],
            )

        if event_type in (RECOVERY_EVENT, EXIT_EVENT) and state:
            kind = KIND_SURFACED if event_type == RECOVERY_EVENT else KIND_EXITED
            payload = build_payload(
                event, self.config,
                incident_id=state["incident_id"],
                kind=kind,
                image=image,
                clip=clip,
                swimmer=self._swimmer_view(event),
                delivered_at=moment,
                dispatch_at=state["opened_at"],
            )
            self._open.pop(swimmer_id, None)
            return payload

        return None

    def emit_video_summary(self, summary: Mapping[str, Any], events: Optional[Sequence[Mapping[str, Any]]] = None) -> bool:
        """Post the end-of-analysis summary (step 6 of the workflow)."""
        if not self.enabled:
            return False
        now = _utc_now()
        payload = {
            "schema_version": SCHEMA_VERSION,
            "kind": KIND_VIDEO_SUMMARY,
            "delivery_id": str(uuid.uuid4()),
            "event_key": f"summary:{self.config.run_id}",
            "run_id": self.config.run_id,
            "occurred_at": _iso(now),
            "occurred_at_epoch": round(now.timestamp(), 3),
            "source": {
                "source_id": self.config.source_id,
                "video": self.config.source_video or None,
                "fps": self.config.fps,
            },
            "summary": dict(summary),
            "events": [dict(e) for e in (events or [])],
        }
        return self._enqueue(payload, url=self.config.summary_webhook_url)

    def emit_now(self, payload: Mapping[str, Any]) -> Dict[str, Any]:
        """Post one payload synchronously. For tests, setup and the CLI."""
        result = self._poster.post(payload)
        if result.get("ok"):
            self._sent += 1
        else:
            self._failed += 1
            log.error("Incident %s was not delivered to n8n: %s",
                      payload.get("incident_id"), result.get("error"))
        return result

    def flush(self, timeout: float = 30.0) -> None:
        """Wait until every queued payload has been attempted.

        Counts outstanding work rather than polling a "busy" flag: a flag can be
        cleared between two items, so a flush could return with a payload still
        in flight.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if self._pending == 0:
                    return
            time.sleep(0.02)
        with self._lock:
            remaining = self._pending
        if remaining:
            log.warning("Incident flush timed out with %d payload(s) still queued or in flight", remaining)

    def close(self, timeout: float = 10.0) -> None:
        """Stop the worker, delivering the backlog first.

        The sentinel is queued *behind* whatever is still waiting. Setting the
        stop flag first, as this used to, told the worker to abandon the backlog,
        and the incidents at the end of a run are exactly the ones nobody would
        notice missing.

        The worker is only forgotten once it has actually exited. It can still be
        alive after the timeout, mid-retry against a dead webhook, and clearing
        the handle then would let the next ``handle_event`` start a second worker
        that drains the same queue, sending every incident twice.
        """
        worker = self._worker
        if worker is None:
            return
        try:
            self._queue.put(None, timeout=timeout)          # behind the backlog
        except queue.Full:
            # Nothing can be queued, so the worker is stuck in a request. Ask it
            # to stop after the current item.
            self._stop.set()
            log.warning("Incident queue did not drain within %.1fs; abandoning the backlog", timeout)
        worker.join(timeout=timeout)
        if worker.is_alive():
            self._stop.set()
            log.warning("Incident worker still running after %.1fs; it will exit after the current retry",
                        timeout)
        else:
            self._worker = None

    def stats(self) -> Dict[str, int]:
        """Queue depth and running counts, including open incidents and fallbacks used."""
        return {
            "queued": self._queue.qsize(),
            "pending": self._pending,
            "sent": self._sent,
            "failed": self._failed,
            "dropped": self._dropped,
            "fallbacks": self._fallbacks,
            "open_incidents": len(self._open),
        }

    # ---------------------------------------------------------------- internal
    def _swimmer_view(self, event: Mapping[str, Any]) -> Dict[str, Any]:
        """Fields the payload needs that the event stream does not carry itself."""
        return {
            "canonical_id": event.get("canonical_id"),
            "status": event.get("status"),
            "box": event.get("box"),
            "confidence": event.get("confidence"),
            "drown_ema": event.get("drown_ema"),
            "risk_score": event.get("risk_score"),
            "raw_ids": event.get("raw_ids"),
            "frame_width": event.get("frame_width"),
            "frame_height": event.get("frame_height"),
            "water_roi_polygon": event.get("water_roi_polygon"),
        }

    def _enqueue(self, payload: Dict[str, Any], url: Optional[str] = None) -> bool:
        """Queue a payload, or page through the fallback if the queue is full.

        Deliberately does not drop the oldest entry to make room. For a stream of
        log lines that would be right; here the oldest entry is the one that
        opened the incident, so dropping it could leave n8n holding a
        `surfaced` event for an incident it never saw while the alarm itself is
        gone. A full queue means the webhook is not keeping up, which is exactly
        the condition the fallback exists for.
        """
        self._ensure_worker()
        item = {"payload": payload, "url": url}
        with self._lock:
            self._pending += 1
        try:
            self._queue.put_nowait(item)
            return True
        except queue.Full:
            with self._lock:
                self._pending -= 1
            self._dropped += 1
            log.error(
                "Incident queue is full (%d waiting) and %s could not be queued; "
                "using the fallback notifier",
                self.config.queue_size, payload.get("incident_id"),
            )
            self._offer_fallback(payload)
            return False

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return
            self._stop.clear()
            self._worker = threading.Thread(target=self._run, name="n8n-incidents", daemon=True)
            self._worker.start()

    def _run(self) -> None:
        while True:
            if self._stop.is_set():
                # Emergency stop only: the graceful path ends at the sentinel,
                # which sits behind the backlog.
                return
            try:
                item = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                return
            try:
                result = self._poster.post(item["payload"], url=item.get("url"))
                if result.get("ok"):
                    self._sent += 1
                else:
                    self._failed += 1
                    log.error("Incident %s was not delivered to n8n: %s",
                              item["payload"].get("incident_id"), result.get("error"))
                    self._offer_fallback(item["payload"])
            except Exception:                                    # pragma: no cover - defensive
                self._failed += 1
                log.exception("Incident delivery raised for %s", item["payload"].get("incident_id"))
            finally:
                with self._lock:
                    self._pending -= 1

    def _fallback_for_event(self, event: Mapping[str, Any]) -> None:
        """Page through the fallback notifier with the raw event."""
        if self.fallback is None:
            return
        try:
            self.fallback.handle_event(event)
            self._fallbacks += 1
            log.warning("Fell back to the direct notifier for %r", event.get("event_type"))
        except Exception:                                        # pragma: no cover
            log.exception("Fallback notifier failed for %r", event.get("event_type"))

    def _offer_fallback(self, payload: Mapping[str, Any]) -> None:
        """A failed hand-off must still page someone, using the old alert path."""
        if self.fallback is None or payload.get("kind") != KIND_INCIDENT:
            return
        event = {
            "event_type": payload.get("event_type"),
            "canonical_id": (payload.get("swimmer") or {}).get("canonical_id"),
            "frame_idx": (payload.get("source") or {}).get("frame_idx"),
            "timestamp_sec": (payload.get("source") or {}).get("stream_sec"),
            "submerged_duration_sec": (payload.get("swimmer") or {}).get("submerged_sec"),
            "details": payload.get("details"),
        }
        try:
            self.fallback.handle_event(event)
            self._fallbacks += 1
            log.warning("Fell back to the direct notifier for incident %s", payload.get("incident_id"))
        except Exception:                                        # pragma: no cover
            log.exception("Fallback notifier failed for incident %s", payload.get("incident_id"))


# ------------------------------------------------------------------------- CLI
def synthetic_event(swimmer_id: int = 3) -> Dict[str, Any]:
    """One realistic CRITICAL_DROWNING_ALARM event, for ``--test`` and the payload tests."""
    return {
        "event_type": "CRITICAL_DROWNING_ALARM",
        "canonical_id": swimmer_id,
        "frame_idx": 372,
        "timestamp_sec": 12.4,
        "submerged_duration_sec": 12.42,
        "status": "SUBMERGED_CRITICAL",
        "box": [512.0, 288.0, 576.0, 352.0],
        "confidence": 0.42,
        "drown_ema": 0.71,
        "risk_score": 0.93,
        "frame_width": 1280,
        "frame_height": 720,
        "details": f"CRITICAL: Swimmer #{swimmer_id} underwater 12.42s (limit=10.0s, drown_prior=0.71).",
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI: print the resolved settings, or POST one synthetic incident to the webhook."""
    ap = argparse.ArgumentParser(description="Post drowning-pipeline incidents to the n8n workflow")
    ap.add_argument("--show-config", action="store_true", help="print resolved settings (secret redacted)")
    ap.add_argument("--test", action="store_true", help="POST one synthetic incident to the configured webhook")
    args = ap.parse_args(list(argv) if argv is not None else None)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    emitter = IncidentEmitter.from_env()

    if args.show_config or not args.test:
        print(json.dumps(emitter.config.redacted(), indent=2))
    if not emitter.enabled:
        if args.test:
            print("The incident webhook is not configured: set N8N_WEBHOOK_URL.", file=sys.stderr)
            return 2
        return 0

    if args.test:
        payload = emitter.build_for_event(synthetic_event())
        print(json.dumps({k: v for k, v in payload.items() if k != "media"}, indent=2))
        result = emitter.emit_now(payload)
        print(json.dumps(result, indent=2))
        return 0 if result.get("ok") else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
