"""Shared setup for the integration tests: import paths and payload builders.

The payloads the tests feed the workflow are built by the *real*
``src/incident_emitter.py``, not by hand. That is deliberate: the emitter and
the workflow are two halves of one contract, and a test that hand-rolls a
payload would keep passing after the contract changed.
"""
from __future__ import annotations

import pathlib
import sys
from datetime import datetime, timezone
from typing import Any, Dict, Optional

_HERE = pathlib.Path(__file__).resolve()
REPO_ROOT = _HERE.parents[3]
N8N_DIR = _HERE.parents[1]
for _path in (str(REPO_ROOT / "src"), str(N8N_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from ack_tokens import build_callback_data  # noqa: E402
from incident_emitter import EmitterConfig, build_payload  # noqa: E402
from sim.channels import build_channel  # noqa: E402
from sim.clock import DEFAULT_EPOCH, ManualClock  # noqa: E402
from sim.stubs import (  # noqa: E402
    FakeGemini,
    FakeGmail,
    FakeSheets,
    FakeTelegram,
    FakeWaha,
    Ledger,
)
from sim.workflow import WorkflowConfig, build_workflow  # noqa: E402

#: The secret every simulated component shares. Long enough to pass the
#: minimum-length check in ack_tokens.
SECRET = "simulation-ack-secret-32-bytes-min"

LIFEGUARD_CHAT = "1001"
SUPERVISOR_CHAT = "2002"
SUPERVISOR_EMAIL = "supervisor@example.org"


def make_config(**overrides: Any) -> WorkflowConfig:
    values: Dict[str, Any] = dict(
        channel="telegram",
        lifeguard_chat_id=LIFEGUARD_CHAT,
        supervisor_chat_id=SUPERVISOR_CHAT,
        supervisor_email=SUPERVISOR_EMAIL,
        ack_signing_secret=SECRET,
        escalation_window_sec=8.0,
    )
    values.update(overrides)
    return WorkflowConfig(**values)


def make_workflow(clock: Optional[ManualClock] = None, latency: Optional[Dict[str, float]] = None,
                  token_store: Any = None, **config_overrides: Any):
    clock = clock or ManualClock()
    workflow = build_workflow(
        clock=clock,
        config=make_config(**config_overrides),
        token_store=token_store,
        latency=latency or {},
    )
    return workflow


def make_payload(
    *,
    swimmer: int = 3,
    event_type: str = "CRITICAL_DROWNING_ALARM",
    incident_id: Optional[str] = None,
    run_id: str = "r1",
    revision: int = 1,
    kind: str = "incident",
    state: str = "SUBMERGED_CRITICAL",
    submerged_sec: float = 10.2,
    at: Optional[float] = None,
    image: bool = True,
    ack_link: bool = True,
    frame_idx: int = 372,
) -> Dict[str, Any]:
    """One webhook body, built by the real emitter."""
    config = EmitterConfig(
        webhook_url="https://n8n.test/webhook/drowning/incident",
        run_id=run_id,
        source_id="pool_cam_01",
        source_video="pool_cam_01.mp4",
        pool_name="main",
        pool_lanes=6,
        pool_deep_end="top",
        ack_base_url="https://ack.example.org" if ack_link else "",
        ack_signing_secret=SECRET if ack_link else "",
        ack_ttl_sec=3600,
    )
    event = {
        "event_type": event_type,
        "canonical_id": swimmer,
        "frame_idx": frame_idx,
        "timestamp_sec": round((at or DEFAULT_EPOCH) % 1000, 2),
        "submerged_duration_sec": submerged_sec,
        "details": f"{event_type}: swimmer #{swimmer}",
        "status": state,
        "box": [512.0, 288.0, 576.0, 352.0],
        "confidence": 0.42,
        "drown_ema": 0.71,
        "risk_score": 0.93,
    }
    swimmer_view = {
        "canonical_id": swimmer,
        "status": state,
        "box": [512.0, 288.0, 576.0, 352.0],
        "confidence": 0.42,
        "drown_ema": 0.71,
        "risk_score": 0.93,
        "frame_width": 1280,
        "frame_height": 720,
    }
    frame = (
        {"mime": "image/jpeg", "b64": "ZmFrZS1qcGVn", "width": 640, "height": 360, "crop": [480, 250, 610, 390]}
        if image else None
    )
    delivered = datetime.fromtimestamp(at, timezone.utc) if at is not None else None
    return build_payload(
        event,
        config,
        incident_id=incident_id or f"dd-{run_id}-{swimmer:03d}-01",
        kind=kind,
        revision=revision,
        image=frame,
        clip={"path": None, "available": False},
        swimmer=swimmer_view,
        delivered_at=delivered,
    )


def callback_for(incident_id: str) -> str:
    return build_callback_data(SECRET, incident_id)


__all__ = [
    "DEFAULT_EPOCH",
    "LIFEGUARD_CHAT",
    "N8N_DIR",
    "REPO_ROOT",
    "SECRET",
    "SUPERVISOR_CHAT",
    "SUPERVISOR_EMAIL",
    "build_channel",
    "callback_for",
    "FakeGemini",
    "FakeGmail",
    "FakeSheets",
    "FakeTelegram",
    "FakeWaha",
    "Ledger",
    "ManualClock",
    "make_config",
    "make_payload",
    "make_workflow",
]
