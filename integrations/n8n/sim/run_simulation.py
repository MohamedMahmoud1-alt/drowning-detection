#!/usr/bin/env python3
"""Walk the whole incident chain on a clock you can move, and print the timeline.

Run from the repository root::

    python integrations/n8n/sim/run_simulation.py

Every number below comes from the simulation: the latencies are the ones the
stubs charge to the clock, so the timestamps show where the eight seconds
actually go. Nothing here touches a real service.
"""
from __future__ import annotations

import pathlib
import sys

HERE = pathlib.Path(__file__).resolve()
REPO = HERE.parents[3]
N8N = HERE.parents[1]
for path in (str(N8N), str(REPO / "src")):
    if path not in sys.path:
        sys.path.insert(0, path)

from ack_tokens import build_callback_data, issue_token  # noqa: E402
from sim.clock import ManualClock  # noqa: E402
from ack_service.store import TokenStore  # noqa: E402
from sim.workflow import WorkflowConfig, build_workflow  # noqa: E402

SECRET = "simulation-ack-secret-32-bytes-min"
LIFEGUARD = "1001"
SUPERVISOR = "2002"

#: Modelled cost of each hop, in seconds. These are the numbers a real
#: deployment should replace with measurements (see the README's latency table).
LATENCY = {
    "sheets": 0.35,      # Google Sheets append/update
    "telegram": 0.12,    # Bot API sendPhoto, message accepted by Telegram
    "gemini": 1.60,      # one generateContent round trip
    "gmail": 0.45,       # Gmail send
}

PAYLOAD = {
    "schema_version": 1,
    "kind": "incident",
    "delivery_id": "d-0001",
    "event_key": "dd-r1-003-01:CRITICAL_DROWNING_ALARM:1",
    "incident_id": "dd-r1-003-01",
    "run_id": "r1",
    "event_type": "CRITICAL_DROWNING_ALARM",
    "state": "SUBMERGED_CRITICAL",
    "severity": "critical",
    "details": "CRITICAL: Swimmer #3 underwater 10.20s (limit=10.0s, drown_prior=0.71).",
    "occurred_at": "2026-12-20T12:00:00.000+02:00",
    "occurred_at_epoch": 1797768000.0,
    "swimmer": {
        "canonical_id": 3, "raw_ids": [12, 19], "box": [512.0, 288.0, 576.0, 352.0],
        "confidence": 0.42, "drown_ema": 0.71, "risk_score": 0.93, "submerged_sec": 10.2,
    },
    "location": {
        "pool": "main", "zone": "main: lane 3 of 6, deep end",
        "normalized_xy": [0.425, 0.444], "pixel_xy": [544.0, 320.0],
        "frame_size": [1280, 720], "water_roi_polygon": None,
    },
    "source": {"source_id": "pool_cam_01", "video": "pool_cam_01.mp4", "fps": 30.0,
               "frame_idx": 372, "stream_sec": 12.4},
    "media": {"frame": {"mime": "image/jpeg", "b64": "ZmFrZS1qcGVn", "width": 640,
                        "height": 360, "crop": [480, 250, 610, 390]},
              "clip": {"path": None, "available": False}},
    "ack": {"mode": "inline_callback", "ttl_sec": 3600, "link": None},
}


def workflow(channel: str = "telegram", store=None):
    clock = ManualClock()
    config = WorkflowConfig(
        channel=channel,
        lifeguard_chat_id=LIFEGUARD,
        supervisor_chat_id=SUPERVISOR,
        supervisor_email="supervisor@example.org",
        ack_signing_secret=SECRET,
        escalation_window_sec=8.0,
    )
    return build_workflow(clock=clock, config=config, token_store=store, latency=LATENCY)


def header(title: str) -> None:
    print()
    print(title)
    print("=" * len(title))


def dump(wf, note: str = "") -> None:
    for line in wf.log:
        print(f"  {line}")
    if note:
        print(f"  {note}")


def scenario_fast_ack() -> None:
    header("A. The lifeguard taps the button 3.2 s after the alert")
    wf = workflow()
    start = wf.clock.now()
    result = wf.ingest(dict(PAYLOAD))
    incident = wf.ledger.get(result.incident_id)
    print(f"  dispatched_at = t0 ({wf.clock.iso(incident.dispatched_at)})")
    print(f"  escalate_due_at = t0 + {incident.escalate_due_at - incident.dispatched_at:.3f}s")
    wf.clock.set(incident.dispatched_at + 3.2)
    ack = wf.ack_via_callback(build_callback_data(SECRET, result.incident_id),
                              chat_id=LIFEGUARD, callback_query_id="cbq-1", from_user="lifeguard-1")
    print(f"  ack -> {ack.status}, response_sec={ack.response_sec:.3f}")
    wf.clock.set(incident.escalate_due_at + 5)
    tick = wf.tick()
    print(f"  timers after the window: escalated={tick.escalated or 'none'}")
    print(f"  final status: {wf.ledger.get(result.incident_id).status}")
    print(f"  closing emails: {len([m for m in wf.mail.messages if m['kind'] == 'closure'])}")
    dump(wf)


def scenario_escalation() -> None:
    header("B. Nobody acknowledges: the escalation fires at the boundary")
    wf = workflow()
    result = wf.ingest(dict(PAYLOAD))
    incident = wf.ledger.get(result.incident_id)
    due = incident.escalate_due_at
    wf.clock.set(due - 0.001)
    print(f"  at t0 + 7.999: escalated={wf.tick().escalated or 'none'}")
    wf.clock.set(due)
    print(f"  at t0 + 8.000: escalated={wf.tick().escalated}")
    print(f"  supervisor messages: {len(wf.telegram.messages_to(SUPERVISOR))}")
    print(f"  escalation emails:  {len([m for m in wf.mail.messages if m['kind'] == 'escalation'])}")
    print(f"  final status: {wf.ledger.get(result.incident_id).status}")
    dump(wf)


def scenario_late_ack() -> None:
    header("C. The acknowledgement arrives 20 s in, after the escalation")
    wf = workflow()
    result = wf.ingest(dict(PAYLOAD))
    incident = wf.ledger.get(result.incident_id)
    wf.clock.set(incident.escalate_due_at)
    wf.tick()
    wf.clock.set(incident.dispatched_at + 20.0)
    ack = wf.ack_via_callback(build_callback_data(SECRET, result.incident_id),
                              chat_id=LIFEGUARD, callback_query_id="cbq-late")
    closed = wf.ledger.get(result.incident_id)
    print(f"  ack -> {ack.status}, response_sec={ack.response_sec:.3f}, escalated={ack.escalated}")
    print(f"  status={closed.status} escalated_at={wf.clock.hhmmss(closed.escalated_at)} "
          f"acked_at={wf.clock.hhmmss(closed.acked_at)}")
    print(f"  supervisor pages: {len(wf.telegram.messages_to(SUPERVISOR))} (must stay 1)")
    dump(wf)


def scenario_duplicate() -> None:
    header("D. The same delivery arrives twice")
    wf = workflow()
    first = wf.ingest(dict(PAYLOAD))
    second = wf.ingest(dict(PAYLOAD))
    print(f"  first  -> {first.status}")
    print(f"  second -> {second.status}")
    print(f"  incidents={len(wf.ledger.all_incidents())} sheet_rows={len(wf.sheets.rows)} "
          f"alerts={len(wf.telegram.messages_to(LIFEGUARD))}")
    dump(wf)


def scenario_waha() -> None:
    header("E. The WhatsApp adapter: no buttons, so the ACK is a signed link")
    store = TokenStore()
    wf = workflow(channel="whatsapp_waha", store=store)
    # With WAHA the ACK is a link, so the payload carries one, signed by the emitter.
    token = issue_token(SECRET, PAYLOAD["incident_id"], swimmer_id=3,
                        event_type="CRITICAL_DROWNING_ALARM", issued_at=wf.clock.now(), ttl_sec=3600)
    payload = dict(PAYLOAD)
    payload["ack"] = {"mode": "link", "ttl_sec": 3600,
                      "link": {"url": f"https://ack.example.org/ack?t={token}", "token": token}}
    result = wf.ingest(payload)
    message = wf.waha.messages_to(LIFEGUARD)[0]
    print(f"  channel={message.channel} buttons={len(message.buttons)}")
    print("  link line: " + [line for line in message.text.splitlines() if "Acknowledge" in line][0])
    incident = wf.ledger.get(result.incident_id)
    wf.clock.set(incident.dispatched_at + 6.0)
    print(f"  first press  -> {wf.ack_via_link(token).status}")
    print(f"  second press -> {wf.ack_via_link(token).status}")
    print(f"  final status: {wf.ledger.get(result.incident_id).status}")
    dump(wf)


def main() -> int:
    print("Incident chain, simulated. Latencies charged to the clock:")
    for name, seconds in LATENCY.items():
        print(f"  {name:9s} {seconds * 1000:6.0f} ms")
    scenario_fast_ack()
    scenario_escalation()
    scenario_late_ack()
    scenario_duplicate()
    scenario_waha()
    print()
    print("Nothing above contacted a real service.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
