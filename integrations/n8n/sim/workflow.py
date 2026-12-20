"""The workflow's logic, as executable code, node for node.

``workflows/drowning-incident-alert.json`` is the artifact that gets imported
into n8n. This module is the same graph in Python so the timing and state rules
can be tested with a clock we control, which is the only way to prove "the
escalation fires at 8.000 s and not at 7.999 s" without waiting eight real
seconds per case.

Each method is named after the node it stands in for, and every place the
workflow depends on the database says which statement it is. If the JSON and
this file ever disagree, this file is what the tests prove and the JSON is what
runs, so they have to be changed together; ``tests/test_workflow_shape.py``
checks the JSON still contains the nodes these methods describe.

The four rules that matter most, and where they live:

1. **The window starts at dispatch.** :meth:`dispatch` stamps
   ``dispatched_at`` immediately before it calls the channel and derives
   ``escalate_due_at`` from that. Nothing later in the chain can move it, and
   delivery confirmation is never consulted.
2. **A duplicate delivery cannot create a second incident.** :meth:`ingest`
   starts with the ledger's ``INSERT ... ON CONFLICT (event_key) DO NOTHING``.
3. **Two incidents at once cannot corrupt each other.** Every state change is a
   single-statement claim on one row, keyed by ``incident_id``, and the Sheets
   write matches on that value instead of a row position.
4. **An ACK is recorded once.** ``UPDATE ... WHERE acked_at IS NULL`` is the
   only path that writes a response time.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ack_tokens import TokenError, build_callback_data, parse_callback_data, verify_token

from .channels import AlertChannel, AlertView, SendOutcome, build_channel, render_closure, render_escalation
from .clock import Clock
from .stubs import (
    CLOSED_STATUSES,
    STATUS_CLOSED_LATE_ACK,
    FakeGemini,
    FakeGmail,
    FakeSheets,
    FakeTelegram,
    FakeWaha,
    Ledger,
    LedgerIncident,
)

log = logging.getLogger(__name__)

# Ingest outcomes
INGEST_CREATED = "CREATED"
INGEST_UPDATED = "UPDATED"
INGEST_DUPLICATE = "DUPLICATE"
INGEST_INVALID = "INVALID"
INGEST_REPAIRED = "REPAIRED_PROJECTION"
INGEST_CLOSED_BY_PIPELINE = "CLOSED_BY_PIPELINE"
INGEST_UNKNOWN_INCIDENT = "UNKNOWN_INCIDENT"

# ACK outcomes
ACK_ACCEPTED = "ACKED"
ACK_ALREADY = "ALREADY_ACKED"
ACK_UNKNOWN = "UNKNOWN_INCIDENT"
ACK_WRONG_CHAT = "WRONG_CHAT"
ACK_BAD_CALLBACK = "REJECTED_CALLBACK"
ACK_BAD_TOKEN = "REJECTED_TOKEN"
ACK_EXPIRED_TOKEN = "EXPIRED_TOKEN"
ACK_TOKEN_USED = "TOKEN_ALREADY_USED"

REQUIRED_INCIDENT_FIELDS = ("incident_id", "event_key", "event_type", "severity", "swimmer")


@dataclass
class WorkflowConfig:
    """Everything the operator sets. The window is deliberately one value."""

    channel: str = "telegram"
    lifeguard_chat_id: str = "1001"
    supervisor_chat_id: str = "2002"
    supervisor_email: str = "supervisor@example.org"
    ack_signing_secret: str = "simulation-ack-secret-32-bytes-min"
    escalation_window_sec: float = 8.0
    surfaced_suppresses_escalation: bool = True
    escalate_on_dispatch_failure: bool = True
    redispatch_after_sec: float = 15.0
    #: An acknowledgement older than this is still recorded, but flagged: a tap
    #: on a week-old button is not a response time.
    ack_max_age_sec: float = 3600.0
    sheet_name: str = "Incidents"

    def __post_init__(self) -> None:
        if self.escalation_window_sec < 0:
            raise ValueError("escalation_window_sec must not be negative")
        if len(self.ack_signing_secret.encode()) < 16:
            raise ValueError("ack_signing_secret must be at least 16 bytes")


@dataclass
class IngestResult:
    status: str
    incident_id: Optional[str] = None
    dispatched: bool = False
    alert_ok: Optional[bool] = None
    reason: str = ""

    def __str__(self) -> str:                                      # pragma: no cover - logs
        return f"{self.status} {self.incident_id or ''} {self.reason}".strip()


@dataclass
class AckResult:
    status: str
    incident_id: Optional[str] = None
    response_sec: Optional[float] = None
    escalated: bool = False
    reason: str = ""

    def __str__(self) -> str:                                      # pragma: no cover - logs
        return f"{self.status} {self.incident_id or ''} {self.response_sec or ''}".strip()


@dataclass
class TickResult:
    escalated: List[str] = field(default_factory=list)
    resends: List[str] = field(default_factory=list)
    redispatched: List[str] = field(default_factory=list)


class SimulatedWorkflow:
    """The incident workflow with every external dependency injected."""

    def __init__(
        self,
        *,
        clock: Clock,
        ledger: Ledger,
        sheets: FakeSheets,
        telegram: FakeTelegram,
        waha: FakeWaha,
        gemini: FakeGemini,
        mail: FakeGmail,
        config: Optional[WorkflowConfig] = None,
        token_store: Optional[Any] = None,
    ) -> None:
        self.clock = clock
        self.ledger = ledger
        self.sheets = sheets
        self.telegram = telegram
        self.waha = waha
        self.gemini = gemini
        self.mail = mail
        self.config = config or WorkflowConfig()
        self.channel: AlertChannel = build_channel(self.config.channel, telegram=telegram, waha=waha)
        #: The ACK service's single-use store, when the channel needs a link.
        self.token_store = token_store
        self.log: List[str] = []

    # ------------------------------------------------------------------ helpers
    def _note(self, message: str) -> None:
        stamp = self.clock.hhmmss()
        self.log.append(f"{stamp} {message}")

    @staticmethod
    def validate(payload: Dict[str, Any]) -> Optional[str]:
        """Node "Normalize incident": the shape check before anything is written."""
        if not isinstance(payload, dict):
            return "payload is not an object"
        kind = payload.get("kind")
        if kind == "video_summary":
            return None if payload.get("summary") is not None else "summary is missing"
        for key in REQUIRED_INCIDENT_FIELDS:
            if payload.get(key) in (None, ""):
                return f"{key} is missing"
        swimmer = payload.get("swimmer") or {}
        if swimmer.get("canonical_id") is None:
            return "swimmer.canonical_id is missing"
        if kind in ("surfaced", "exited"):
            return None
        if str(payload.get("severity")) not in ("critical", "warning"):
            return f"severity {payload.get('severity')!r} is not critical or warning"
        return None

    def _view(self, incident: LedgerIncident, payload: Optional[Dict[str, Any]] = None) -> AlertView:
        payload = payload or incident.payload or {}
        media = (payload.get("media") or {}).get("frame") or {}
        location = payload.get("location") or {}
        swimmer = payload.get("swimmer") or {}
        link = ((payload.get("ack") or {}).get("link") or {}).get("url")
        occurred = payload.get("occurred_at_epoch")
        return AlertView(
            incident_id=incident.incident_id,
            swimmer_id=incident.swimmer_id,
            event_type=incident.event_type,
            state=incident.state,
            severity=incident.severity,
            zone=location.get("zone"),
            source_id=str((payload.get("source") or {}).get("source_id") or "pool_cam"),
            frame_idx=(payload.get("source") or {}).get("frame_idx"),
            occurred_hhmmss=self.clock.hhmmss(float(occurred) if occurred else self.clock.now()),
            dispatched_hhmmss=self.clock.hhmmss(incident.dispatched_at or self.clock.now()),
            submerged_sec=swimmer.get("submerged_sec"),
            confidence=swimmer.get("confidence"),
            risk_score=swimmer.get("risk_score"),
            details=str(payload.get("details") or ""),
            image_b64=media.get("b64"),
            ack_ttl_sec=int((payload.get("ack") or {}).get("ttl_sec") or 3600),
            ack_link=link,
            response_sec=incident.response_sec,
            escalated=incident.status == STATUS_CLOSED_LATE_ACK,
            summary=incident.summary,
        )

    def _sheet_row(self, incident: LedgerIncident, payload: Dict[str, Any]) -> Dict[str, Any]:
        location = (payload.get("location") or {})
        media = (payload.get("media") or {}).get("frame") or {}
        return {
            "incident_id": incident.incident_id,
            "opened_at": self.clock.iso(float(payload.get("occurred_at_epoch") or self.clock.now())),
            "status": incident.status,
            "severity": incident.severity,
            "swimmer_id": incident.swimmer_id,
            "state": incident.state,
            "event_type": incident.event_type,
            "location": location.get("zone"),
            "dispatched_at": self.clock.iso(incident.dispatched_at) if incident.dispatched_at else "",
            "escalated_at": "",
            "acked_at": "",
            "response_sec": "",
            "closed_at": "",
            "close_reason": "",
            "acked_by": "",
            "summary": "",
            "run_id": incident.run_id,
            "image_ref": media.get("crop") and "frame_crop" or "",
        }

    # -------------------------------------------------------------------- ingest
    def ingest(self, payload: Dict[str, Any]) -> IngestResult:
        """Nodes: Webhook -> Normalize -> Dedupe -> Ledger -> Sheets -> Dispatch."""
        problem = self.validate(payload)
        if problem:
            self._note(f"REJECTED payload: {problem}")
            return IngestResult(INGEST_INVALID, reason=problem)

        if payload.get("kind") == "video_summary":
            return self.video_summary(payload)

        incident_id = str(payload["incident_id"])
        event_key = str(payload["event_key"])
        kind = payload.get("kind") or "incident"
        now = self.clock.now()

        # Node "Dedupe – claim event": INSERT ... ON CONFLICT (event_key) DO NOTHING
        fresh = self.ledger.add_event(event_key, incident_id, str(payload["event_type"]),
                                      float(payload.get("occurred_at_epoch") or now))

        if kind in ("surfaced", "exited"):
            return self._close_from_pipeline(incident_id, kind, now)

        existing = self.ledger.get(incident_id)
        previous_severity = existing.severity if existing else None
        incident = self.ledger.create_incident(payload, self.config.escalation_window_sec)

        if not fresh:
            # A repeated delivery. If the first attempt got as far as the ledger
            # but not as far as the sheet, this is the retry that repairs it.
            if incident.sheet_synced:
                self._note(f"DUPLICATE delivery for {incident_id} ignored")
                return IngestResult(INGEST_DUPLICATE, incident_id)
            self._note(f"DUPLICATE delivery for {incident_id}: repairing the missing sheet row")
            self._append_sheet(incident, payload)
            return IngestResult(INGEST_REPAIRED, incident_id)

        if existing is not None:
            self.ledger.touch(incident_id, payload)
        self._note(f"INCIDENT {incident_id} {payload['event_type']} severity={payload['severity']}")

        needs_dispatch = (
            incident.alert_message_id is None
            or (payload["severity"] == "critical" and previous_severity != "critical")
        )
        if needs_dispatch:
            outcome = self.dispatch(incident, payload)
            if not outcome.ok and self.config.escalate_on_dispatch_failure:
                # The lifeguard was never told. Waiting out the window would be
                # waiting for an ACK to a message that does not exist.
                self._note(f"ALERT FAILED for {incident_id}: escalating immediately")
                self._escalate(incident, reason="alert_delivery_failed", force=True)

        if existing is None:
            self._append_sheet(incident, payload)
        else:
            # One row per incident: a severity upgrade updates it in place.
            self._update_sheet(
                incident,
                status=incident.status,
                severity=incident.severity,
                state=incident.state,
                event_type=incident.event_type,
            )
        return IngestResult(INGEST_CREATED if existing is None else INGEST_UPDATED,
                            incident_id, dispatched=needs_dispatch,
                            alert_ok=incident.alert_error is None)

    def _close_from_pipeline(self, incident_id: str, kind: str, now: float) -> IngestResult:
        """A SURFACED_RECOVERY or BOUNDARY_EXIT event closes the incident's timer."""
        incident = self.ledger.get(incident_id)
        if incident is None:
            self._note(f"{kind} event for unknown incident {incident_id}")
            return IngestResult(INGEST_UNKNOWN_INCIDENT, incident_id)
        if kind == "surfaced":
            updated = self.ledger.mark_surfaced(incident_id, now)
            self._note(f"SURFACED_RECOVERY for {incident_id}: escalation suppressed")
        else:
            updated = self.ledger.mark_exited(incident_id, now)
            self._note(f"BOUNDARY_EXIT for {incident_id}: incident closed")
        if updated is not None:
            self._update_sheet(updated, status=updated.status, closed_at=self.clock.iso(now),
                               close_reason=updated.close_reason or "")
        return IngestResult(INGEST_CLOSED_BY_PIPELINE, incident_id)

    # ------------------------------------------------------------------ dispatch
    def dispatch(self, incident: LedgerIncident, payload: Optional[Dict[str, Any]] = None) -> SendOutcome:
        """Node "Send alert". Stamps ``dispatched_at`` before the network call."""
        payload = payload or incident.payload or {}
        callback_data = None
        if self.channel.supports_inline_ack:
            callback_data = build_callback_data(self.config.ack_signing_secret, incident.incident_id)

        # The clock reading that starts the escalation window. It is taken
        # before the send, so a slow or failed send cannot buy the lifeguard
        # extra time, and delivery confirmation is never consulted.
        self.ledger.set_dispatched(incident.incident_id, self.clock.now(), self.config.escalation_window_sec)

        view = self._view(incident, payload)
        outcome = self.channel.send_alert(self.config.lifeguard_chat_id, view, callback_data)
        if outcome.ok:
            self.ledger.mark_alert_sent(incident.incident_id, str(outcome.chat_id), str(outcome.message_id),
                                        outcome.sent_at or self.clock.now())
            self._note(f"ALERT sent to lifeguard for {incident.incident_id} via {self.channel.name}")
        else:
            self.ledger.mark_alert_failed(incident.incident_id, outcome.error or "unknown error")
            self._note(f"ALERT FAILED for {incident.incident_id}: {outcome.error}")
        return outcome

    def _append_sheet(self, incident: LedgerIncident, payload: Dict[str, Any]) -> None:
        try:
            row_index = self.sheets.append(self._sheet_row(incident, payload))
        except Exception as exc:                                  # noqa: BLE001 - logged, retried by the duplicate path
            self._note(f"SHEET append failed for {incident.incident_id}: {exc}")
            return
        self.ledger.mark_sheet_synced(incident.incident_id, row_index)
        self._note(f"SHEET row {row_index} written OPEN for {incident.incident_id}")

    def _update_sheet(self, incident: LedgerIncident, **fields: Any) -> None:
        try:
            self.sheets.update(incident.incident_id, fields)
        except Exception as exc:                                  # noqa: BLE001
            self._note(f"SHEET update failed for {incident.incident_id}: {exc}")

    # -------------------------------------------------------------------- timers
    def tick(self) -> TickResult:
        """The Wait node's wake-up, plus the watchdog that catches a lost timer.

        In n8n the Wait node resumes the execution at ``escalate_due_at``; this
        is the same query the watchdog runs on a schedule, so a restarted n8n
        cannot silently drop an escalation.
        """
        result = TickResult()
        now = self.clock.now()

        for incident in self.ledger.due(now):
            outcome = self._escalate(incident, reason="window_elapsed")
            if outcome:
                result.escalated.append(incident.incident_id)

        for incident in self.ledger.escalation_unsent():
            self._send_escalation(incident)
            result.resends.append(incident.incident_id)

        for incident in self.ledger.unsent_alerts(now, self.config.redispatch_after_sec):
            self._note(f"WATCHDOG re-dispatching {incident.incident_id}: no alert on record")
            self.dispatch(incident)
            result.redispatched.append(incident.incident_id)

        return result

    def _escalate(self, incident: LedgerIncident, reason: str, force: bool = False) -> Optional[LedgerIncident]:
        """Node "Re-check and escalate"."""
        now = self.clock.now()

        # Step 4 as specified: re-check the sheet that the incident is still open.
        # A human who closed the row by hand is a human saying it is handled.
        row = self.sheets.get(incident.incident_id)
        if row is not None and str(row.get("status")) in CLOSED_STATUSES:
            self.ledger.close_manual(incident.incident_id, now, "closed_in_sheet")
            self._note(f"ESCALATION SKIPPED for {incident.incident_id}: sheet already says {row.get('status')}")
            return None

        claimed = self.ledger.cas_escalate(
            incident.incident_id,
            now,
            allow_surfaced=not self.config.surfaced_suppresses_escalation,
            force=force,
        )
        if claimed is None:
            self._note(f"ESCALATION SKIPPED for {incident.incident_id}: already handled ({reason})")
            return None

        self._note(f"ESCALATED {incident.incident_id} ({reason})")
        self._send_escalation(claimed)
        return claimed

    def _send_escalation(self, incident: LedgerIncident) -> None:
        view = self._view(incident)
        view.escalated = True
        text = render_escalation(view)

        channel_outcome = self.channel.send_text(self.config.supervisor_chat_id, text, kind="escalation")
        email_ok = True
        try:
            self.mail.send(
                self.config.supervisor_email,
                f"[drowning] escalation: swimmer #{incident.swimmer_id} not acknowledged",
                self._escalation_email_body(incident, text),
                kind="escalation",
            )
        except Exception as exc:                                  # noqa: BLE001
            email_ok = False
            self._note(f"ESCALATION EMAIL failed for {incident.incident_id}: {exc}")

        if channel_outcome.ok or email_ok:
            self.ledger.mark_escalation_sent(incident.incident_id, self.clock.now())
        self._update_sheet(
            incident,
            status=incident.status,
            escalated_at=self.clock.iso(incident.escalated_at or self.clock.now()),
        )
        self._note(
            f"ESCALATION sent for {incident.incident_id}: "
            f"chat={'ok' if channel_outcome.ok else 'failed'} email={'ok' if email_ok else 'failed'}"
        )

    def _escalation_email_body(self, incident: LedgerIncident, text: str) -> str:
        row = self.sheets.get(incident.incident_id) or {}
        return "\n".join([
            text,
            "",
            f"Sheet status at escalation: {row.get('status', 'unknown')}",
            f"Dispatched at: {self.clock.iso(incident.dispatched_at) if incident.dispatched_at else 'n/a'}",
            f"Window: {incident.escalation_window_sec:.0f}s from dispatch",
            f"Swimmer: #{incident.swimmer_id} · state {incident.state} · severity {incident.severity}",
            "",
            "This escalation is automatic. Acknowledge the incident in the alert thread to close it.",
        ])

    # ----------------------------------------------------------------------- ACK
    def ack(
        self,
        incident_id: str,
        *,
        at: Optional[float] = None,
        source: str = "telegram_callback",
        chat_id: Optional[str] = None,
        callback_query_id: Optional[str] = None,
        acked_by: Optional[str] = None,
    ) -> AckResult:
        """Nodes: validate -> claim -> answer the tap -> Gemini -> close -> report."""
        incident = self.ledger.get(incident_id)
        if incident is None:
            return AckResult(ACK_UNKNOWN, incident_id, reason="no such incident")

        if chat_id is not None and incident.alert_chat_id and str(chat_id) != str(incident.alert_chat_id):
            self._note(f"ACK REJECTED for {incident_id}: chat {chat_id} is not the alerted chat")
            return AckResult(ACK_WRONG_CHAT, incident_id,
                             reason=f"callback came from {chat_id}, alert went to {incident.alert_chat_id}")

        now = self.clock.now() if at is None else float(at)
        if incident.dispatched_at is not None and now < incident.dispatched_at:
            # Clock skew between the phone, the service and n8n. Never report a
            # negative response time; clamp to the dispatch instant.
            now = incident.dispatched_at

        claimed = self.ledger.cas_ack(
            incident_id, now, source, acked_by or f"chat:{chat_id or 'unknown'}", self.config.ack_max_age_sec
        )
        if claimed is None:
            existing = self.ledger.get(incident_id)
            self.channel.answer_callback(
                callback_query_id,
                f"Already acknowledged at {self.clock.hhmmss(existing.acked_at)}"
                if existing and existing.acked_at else "Already acknowledged",
            )
            self._note(f"ACK ignored for {incident_id}: already acknowledged")
            return AckResult(ACK_ALREADY, incident_id,
                             response_sec=existing.response_sec if existing else None,
                             reason="first acknowledgement stands")

        self.channel.answer_callback(callback_query_id, f"Acknowledged · {claimed.response_sec:.1f}s")
        self._note(f"ACK {incident_id} after {claimed.response_sec:.3f}s via {source}")

        summary, source_of_summary = self._summarize(claimed)
        self.ledger.set_summary(incident_id, summary)
        self._close(claimed, summary)
        self._note(f"CLOSED {incident_id} status={claimed.status} summary={source_of_summary}")
        return AckResult(ACK_ACCEPTED, incident_id, response_sec=claimed.response_sec,
                         escalated=claimed.status == STATUS_CLOSED_LATE_ACK)

    def ack_via_callback(self, callback_data: str, *, chat_id: str, callback_query_id: Optional[str] = None,
                         at: Optional[float] = None, from_user: Optional[str] = None) -> AckResult:
        """Telegram callback_query path: the incident id comes from the signed data."""
        try:
            incident_id = parse_callback_data(self.config.ack_signing_secret, callback_data)
        except TokenError as exc:
            self._note(f"ACK REJECTED: callback data failed verification ({exc.reason})")
            return AckResult(ACK_BAD_CALLBACK, reason=exc.reason)
        return self.ack(incident_id, at=at, source="telegram_callback", chat_id=chat_id,
                        callback_query_id=callback_query_id, acked_by=from_user)

    def ack_via_link(self, token: str, *, at: Optional[float] = None, remote: Optional[str] = None) -> AckResult:
        """Signed-link path, as the ACK service calls it (the WhatsApp adapter)."""
        now = self.clock.now() if at is None else float(at)
        try:
            claims = verify_token(token, self.config.ack_signing_secret, now=now)
        except TokenError as exc:
            self._note(f"ACK REJECTED: token failed verification ({exc.reason})")
            status = ACK_EXPIRED_TOKEN if exc.reason == "expired" else ACK_BAD_TOKEN
            return AckResult(status, reason=exc.reason)

        if self.token_store is not None:
            from ack_service.store import CLAIM_ALREADY_USED, CLAIM_CONSUMED, CLAIM_INCIDENT_ALREADY_ACKED  # noqa: PLC0415
            claim = self.token_store.claim(claims.jti, claims.incident_id, now, source="link")
            if claim == CLAIM_ALREADY_USED:
                self._note(f"ACK REJECTED: token already used for {claims.incident_id}")
                return AckResult(ACK_TOKEN_USED, claims.incident_id, reason="this link was already used")
            if claim == CLAIM_INCIDENT_ALREADY_ACKED:
                self._note(f"ACK REJECTED: incident {claims.incident_id} already acknowledged")
                return AckResult(ACK_ALREADY, claims.incident_id, reason="incident already acknowledged")
            if claim != CLAIM_CONSUMED:                            # pragma: no cover - defensive
                return AckResult(ACK_BAD_TOKEN, claims.incident_id, reason=claim)

        return self.ack(claims.incident_id, at=now, source="whatsapp_link",
                        acked_by=f"link:{remote or 'unknown'}")

    def _summarize(self, incident: LedgerIncident) -> Tuple[str, str]:
        """Gemini writes the summary; if it is unreachable the incident still closes."""
        context = {
            "incident_id": incident.incident_id,
            "swimmer_id": incident.swimmer_id,
            "event_type": incident.event_type,
            "state": incident.state,
            "severity": incident.severity,
            "location": (incident.payload.get("location") or {}).get("zone"),
            "response_sec": incident.response_sec,
            "status": incident.status,
            "escalated": incident.escalated_at is not None,
        }
        try:
            return self.gemini.summarize_incident(context), "gemini"
        except Exception as exc:                                  # noqa: BLE001
            self._note(f"GEMINI failed for {incident.incident_id}: {exc}; using the template summary")
            return (
                f"Swimmer #{incident.swimmer_id} triggered {incident.event_type} "
                f"({incident.severity}) at {context['location'] or 'the pool'}. "
                f"Acknowledged after {incident.response_sec:.1f}s; incident {incident.status}."
            ), "template"

    def _close(self, incident: LedgerIncident, summary: str) -> None:
        view = self._view(incident)
        view.summary = summary
        self._update_sheet(
            incident,
            status=incident.status,
            acked_at=self.clock.iso(incident.acked_at) if incident.acked_at else "",
            response_sec=incident.response_sec,
            closed_at=self.clock.iso(incident.closed_at) if incident.closed_at else "",
            close_reason=incident.close_reason or "",
            acked_by=incident.acked_by or "",
            summary=summary,
        )
        try:
            self.mail.send(
                self.config.supervisor_email,
                f"[drowning] swimmer #{incident.swimmer_id} closed: {incident.response_sec:.1f}s",
                self._closing_email_body(incident, summary),
                kind="closure",
            )
        except Exception as exc:                                  # noqa: BLE001
            self._note(f"CLOSING EMAIL failed for {incident.incident_id}: {exc}")
        self.channel.send_text(self.config.lifeguard_chat_id, render_closure(view), kind="closure")

    def _closing_email_body(self, incident: LedgerIncident, summary: str) -> str:
        lines = [
            f"Incident {incident.incident_id}",
            "",
            f"Swimmer: #{incident.swimmer_id}",
            f"Event: {incident.event_type} (state {incident.state})",
            f"Location: {(incident.payload.get('location') or {}).get('zone')}",
            f"Dispatched: {self.clock.iso(incident.dispatched_at) if incident.dispatched_at else 'n/a'}",
            f"Escalated: {self.clock.iso(incident.escalated_at) if incident.escalated_at else 'no'}",
            f"Acknowledged: {self.clock.iso(incident.acked_at) if incident.acked_at else 'n/a'}",
            f"Response time: {incident.response_sec:.3f}s",
            f"Closed as: {incident.status} ({incident.close_reason})",
            f"Acknowledged by: {incident.acked_by or 'n/a'} via {incident.ack_source or 'n/a'}",
            "",
            "Summary",
            "-------",
            summary,
        ]
        if incident.status == STATUS_CLOSED_LATE_ACK:
            lines.insert(6, "Note: the acknowledgement arrived after the supervisor escalation.")
        if incident.close_reason == "lifeguard_ack_after_manual_close":
            lines.insert(6, "Note: the row had already been closed by hand in the sheet.")
        if incident.close_reason == "lifeguard_ack_stale":
            lines.insert(6, "Note: this acknowledgement arrived more than an hour after the alert, "
                            "so the response time is recorded but is not a reaction time.")
        return "\n".join(lines)

    # ------------------------------------------------------------ video summary
    def video_summary(self, payload: Dict[str, Any]) -> IngestResult:
        """Step 6: one summary of the whole analysis run."""
        summary = payload.get("summary") or {}
        run_id = str(payload.get("run_id") or "run")
        context = {
            "source_video": (payload.get("source") or {}).get("video") or "unknown source",
            "events_total": summary.get("events_total"),
            "incidents_total": summary.get("incidents_total"),
            "duration_sec": summary.get("duration_sec"),
        }
        try:
            narrative, source = self.gemini.summarize_run(context), "gemini"
        except Exception as exc:                                  # noqa: BLE001
            self._note(f"GEMINI failed for run {run_id}: {exc}")
            narrative = (
                f"Analysis of {context['source_video']} finished with {context['events_total']} events "
                f"and {context['incidents_total']} incidents over {context['duration_sec']}s."
            )
            source = "template"

        body = "\n".join([
            f"Run {run_id}",
            f"Source: {context['source_video']}",
            f"Duration: {context['duration_sec']}s · events: {context['events_total']} · "
            f"incidents: {context['incidents_total']}",
            "",
            narrative,
            "",
            "Events",
            "------",
            *[
                f"{event.get('timestamp_sec')}s {event.get('event_type')} swimmer #{event.get('canonical_id')}"
                for event in (payload.get("events") or [])
            ],
        ])
        try:
            self.mail.send(self.config.supervisor_email,
                           f"[drowning] analysis complete: {context['source_video']}", body,
                           kind="run_summary")
        except Exception as exc:                                  # noqa: BLE001
            self._note(f"SUMMARY EMAIL failed for run {run_id}: {exc}")
        self._note(f"VIDEO SUMMARY sent for run {run_id} (summary from {source})")
        return IngestResult("SUMMARY_SENT", run_id, reason=source)


def build_workflow(
    *,
    clock: Clock,
    config: Optional[WorkflowConfig] = None,
    token_store: Optional[Any] = None,
    latency: Dict[str, float] = None,
) -> SimulatedWorkflow:
    """Wire a workflow with every stub, which is what the tests and the demo use."""
    latency = latency or {}
    ledger = Ledger(clock)
    sheets = FakeSheets(clock, latency=latency.get("sheets", 0.0))
    telegram = FakeTelegram(clock, latency=latency.get("telegram", 0.0))
    waha = FakeWaha(clock, latency=latency.get("waha", 0.0))
    gemini = FakeGemini(clock, latency=latency.get("gemini", 0.0))
    mail = FakeGmail(clock, latency=latency.get("gmail", 0.0))
    return SimulatedWorkflow(
        clock=clock,
        ledger=ledger,
        sheets=sheets,
        telegram=telegram,
        waha=waha,
        gemini=gemini,
        mail=mail,
        config=config or WorkflowConfig(),
        token_store=token_store,
    )
