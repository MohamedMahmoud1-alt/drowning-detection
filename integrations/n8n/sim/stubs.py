"""Stubs for every external service in the incident chain, plus the ledger.

There is no WAHA session, no Gemini key, no Google project and no Telegram bot
wired to this workflow yet, so nothing here may touch a real service. Each stub
models the behaviour the workflow actually depends on, not the whole API:

* the **ledger** is the Postgres table pair the workflow treats as the source of
  truth (``dd_incidents`` and ``dd_incident_events``). Its methods are named
  after the SQL statement they stand in for, and the docstring of each gives
  that statement, so the simulation and the workflow JSON can be read side by
  side. This is where idempotency and concurrency are decided, and it is the
  only stub that has to be genuinely atomic;
* the **Sheets** stub appends without guarding against duplicates, exactly like
  the real API. That is deliberate: the test asserts that the workflow never
  produces the second row, so a guard inside the stub would hide the bug;
* every stub can fail on demand (``fail_next``) and every stub charges its
  latency to the clock, so "the alert was dispatched at t0" means t0 before the
  network cost, not after it.
"""
from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from .clock import Clock

# ---------------------------------------------------------------------------
# Ledger: dd_incidents + dd_incident_events
# ---------------------------------------------------------------------------

STATUS_OPEN = "OPEN"
STATUS_ESCALATED = "ESCALATED"
STATUS_CLOSED_ACKED = "CLOSED_ACKED"
STATUS_CLOSED_LATE_ACK = "CLOSED_LATE_ACK"
STATUS_CLOSED_MANUAL = "CLOSED_MANUAL"
STATUS_CLOSED_SURFACED = "CLOSED_SURFACED"
STATUS_CLOSED_EXITED = "CLOSED_EXITED"

CLOSED_STATUSES = frozenset({
    STATUS_CLOSED_ACKED,
    STATUS_CLOSED_LATE_ACK,
    STATUS_CLOSED_MANUAL,
    STATUS_CLOSED_SURFACED,
    STATUS_CLOSED_EXITED,
})


@dataclass
class LedgerIncident:
    """One row of ``dd_incidents``: the authority for this incident's state."""

    incident_id: str
    run_id: str
    swimmer_id: int
    event_type: str
    state: Optional[str]
    severity: str
    status: str
    created_at: float
    escalation_window_sec: float
    dispatched_at: Optional[float] = None
    escalate_due_at: Optional[float] = None
    first_event_at: float = 0.0
    last_event_at: float = 0.0
    alert_chat_id: Optional[str] = None
    alert_message_id: Optional[str] = None
    alert_sent_at: Optional[float] = None
    alert_error: Optional[str] = None
    sheet_row: Optional[int] = None
    sheet_synced: bool = False
    escalated_at: Optional[float] = None
    escalation_sent_at: Optional[float] = None
    acked_at: Optional[float] = None
    acked_by: Optional[str] = None
    ack_source: Optional[str] = None
    response_sec: Optional[float] = None
    surfaced_at: Optional[float] = None
    closed_at: Optional[float] = None
    close_reason: Optional[str] = None
    summary: Optional[str] = None
    event_count: int = 0
    payload: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_open(self) -> bool:
        return self.status in (STATUS_OPEN, STATUS_ESCALATED)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "incident_id": self.incident_id,
            "swimmer_id": self.swimmer_id,
            "event_type": self.event_type,
            "state": self.state,
            "severity": self.severity,
            "status": self.status,
            "dispatched_at": self.dispatched_at,
            "escalate_due_at": self.escalate_due_at,
            "escalated_at": self.escalated_at,
            "acked_at": self.acked_at,
            "response_sec": self.response_sec,
            "surfaced_at": self.surfaced_at,
            "closed_at": self.closed_at,
            "close_reason": self.close_reason,
        }


class Ledger:
    """In-memory stand-in for the two Postgres tables.

    Concurrency note: the real implementation gets its guarantees from Postgres
    (a primary key on ``event_key``, and single-statement ``UPDATE ... WHERE
    status = 'OPEN' RETURNING`` for every transition). Here a lock provides the
    same guarantee for the threads the tests use, and each method is a single
    critical section so no caller can observe a half-applied transition.
    """

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.incidents: Dict[str, LedgerIncident] = {}
        self.events: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.RLock()

    # -- dd_incident_events -------------------------------------------------
    def add_event(self, event_key: str, incident_id: str, event_type: str, occurred_at: float) -> bool:
        """``INSERT INTO dd_incident_events ... ON CONFLICT (event_key) DO NOTHING``.

        Returns True when the row was inserted, False when this exact delivery
        had already been seen. This is the deduplication primitive: a repeated
        POST of the same event cannot create a second incident or a second
        alert, because it never gets past this statement.
        """
        with self._lock:
            if event_key in self.events:
                return False
            self.events[event_key] = {
                "incident_id": incident_id,
                "event_type": event_type,
                "occurred_at": occurred_at,
                "received_at": self.clock.now(),
            }
            return True

    # -- dd_incidents -------------------------------------------------------
    def create_incident(self, payload: Dict[str, Any], window_sec: float) -> LedgerIncident:
        """``INSERT INTO dd_incidents ... ON CONFLICT (incident_id) DO NOTHING`` + a read.

        Note what is *not* set here: ``dispatched_at`` and ``escalate_due_at``.
        They are written by :meth:`set_dispatched` at the moment the alert is
        handed to the channel, because the escalation window runs from the
        dispatch, not from the row being created.
        """
        with self._lock:
            incident_id = payload["incident_id"]
            existing = self.incidents.get(incident_id)
            if existing is not None:
                return existing
            now = self.clock.now()
            incident = LedgerIncident(
                incident_id=incident_id,
                run_id=str(payload.get("run_id") or ""),
                swimmer_id=int((payload.get("swimmer") or {}).get("canonical_id") or 0),
                event_type=str(payload.get("event_type") or ""),
                state=payload.get("state"),
                severity=str(payload.get("severity") or "critical"),
                status=STATUS_OPEN,
                created_at=now,
                escalation_window_sec=float(window_sec),
                first_event_at=float(payload.get("occurred_at_epoch") or now),
                last_event_at=float(payload.get("occurred_at_epoch") or now),
                payload=dict(payload),
            )
            self.incidents[incident_id] = incident
            return incident

    def set_dispatched(self, incident_id: str, at: float, window_sec: float) -> Optional[LedgerIncident]:
        """``UPDATE dd_incidents SET dispatched_at = $2, escalate_due_at = $2 + $3::interval
           WHERE incident_id = $1 AND dispatched_at IS NULL RETURNING *``

        Written once, immediately before the channel send. ``dispatched_at IS
        NULL`` keeps a re-dispatch from extending a window that is already
        running: the first dispatch is the one the response time is measured
        from.
        """
        with self._lock:
            incident = self.incidents.get(incident_id)
            if incident is None or incident.dispatched_at is not None:
                return incident
            incident.dispatched_at = at
            incident.escalate_due_at = at + float(window_sec)
            incident.escalation_window_sec = float(window_sec)
            return incident

    def touch(self, incident_id: str, payload: Dict[str, Any]) -> Optional[LedgerIncident]:
        """``UPDATE dd_incidents SET last_event_at = $2, state = $3, severity = GREATEST(...)``."""
        with self._lock:
            incident = self.incidents.get(incident_id)
            if incident is None:
                return None
            incident.last_event_at = float(payload.get("occurred_at_epoch") or self.clock.now())
            incident.event_count += 1
            if payload.get("state"):
                incident.state = payload["state"]
            if payload.get("severity") == "critical":
                incident.severity = "critical"
            incident.event_type = str(payload.get("event_type") or incident.event_type)
            return incident

    def get(self, incident_id: str) -> Optional[LedgerIncident]:
        with self._lock:
            return self.incidents.get(incident_id)

    def mark_alert_sent(self, incident_id: str, chat_id: str, message_id: str, at: float) -> None:
        with self._lock:
            incident = self.incidents.get(incident_id)
            if incident is None:
                return
            incident.alert_chat_id = str(chat_id)
            incident.alert_message_id = str(message_id)
            incident.alert_sent_at = at
            incident.alert_error = None

    def mark_alert_failed(self, incident_id: str, error: str) -> None:
        with self._lock:
            incident = self.incidents.get(incident_id)
            if incident is not None:
                incident.alert_error = error

    def mark_sheet_synced(self, incident_id: str, row: int) -> None:
        with self._lock:
            incident = self.incidents.get(incident_id)
            if incident is None:
                return
            incident.sheet_synced = True
            incident.sheet_row = row

    def cas_escalate(
        self, incident_id: str, now: float, allow_surfaced: bool = False, force: bool = False
    ) -> Optional[LedgerIncident]:
        """The escalation claim.

        ``UPDATE dd_incidents SET status='ESCALATED', escalated_at=$2
           WHERE incident_id=$1 AND status='OPEN' AND acked_at IS NULL
             AND escalate_due_at <= $2
             AND (surfaced_at IS NULL OR $3)
          RETURNING *``

        Zero rows means somebody else got there first: the lifeguard
        acknowledged, the swimmer surfaced, or another timer already escalated.
        Either way this caller must not escalate, which is what stops a double
        supervisor page when the Wait node and the watchdog both fire.
        """
        with self._lock:
            incident = self.incidents.get(incident_id)
            if incident is None or incident.status != STATUS_OPEN:
                return None
            if incident.acked_at is not None:
                return None
            if incident.surfaced_at is not None and not allow_surfaced:
                return None
            if incident.escalate_due_at is None and not force:
                return None
            if not force and now < incident.escalate_due_at:
                return None
            incident.status = STATUS_ESCALATED
            incident.escalated_at = now
            return incident

    def mark_escalation_sent(self, incident_id: str, at: float) -> None:
        with self._lock:
            incident = self.incidents.get(incident_id)
            if incident is not None:
                incident.escalation_sent_at = at

    def cas_ack(self, incident_id: str, at: float, source: str, by: Optional[str],
                max_age_sec: float = 3600.0) -> Optional[LedgerIncident]:
        """The ACK claim.

        ``UPDATE dd_incidents
             SET acked_at = $2, acked_by = $3, ack_source = $4,
                 response_sec = EXTRACT(EPOCH FROM ($2::timestamptz - dispatched_at)),
                 status = CASE WHEN status = 'ESCALATED' THEN 'CLOSED_LATE_ACK' ELSE 'CLOSED_ACKED' END,
                 closed_at = $2, close_reason = 'lifeguard_ack'
           WHERE incident_id = $1 AND acked_at IS NULL
          RETURNING *``

        ``acked_at IS NULL`` is the whole idempotency rule for the ACK: a second
        tap, from a second token, on a second device, finds no row and therefore
        cannot move the first response time.

        The close reason keeps three cases apart that would otherwise all look
        like a normal acknowledgement: one that arrived after the escalation,
        one that arrived after a human closed the row in the sheet, and one that
        arrived so long after the alert that the number is not a response time
        any more (``max_age_sec``). The response time itself is never adjusted:
        hiding a slow answer would defeat the record.
        """
        with self._lock:
            incident = self.incidents.get(incident_id)
            if incident is None or incident.acked_at is not None:
                return None
            late = incident.status == STATUS_ESCALATED
            manual = incident.status == STATUS_CLOSED_MANUAL
            dispatched = incident.dispatched_at
            stale = dispatched is not None and (at - dispatched) > max_age_sec
            incident.acked_at = at
            incident.acked_by = by
            incident.ack_source = source
            incident.response_sec = round(max(0.0, at - dispatched), 3) if dispatched is not None else 0.0
            incident.status = STATUS_CLOSED_LATE_ACK if late else STATUS_CLOSED_ACKED
            incident.closed_at = at
            if late:
                incident.close_reason = "lifeguard_ack_late"
            elif manual:
                incident.close_reason = "lifeguard_ack_after_manual_close"
            elif stale:
                incident.close_reason = "lifeguard_ack_stale"
            else:
                incident.close_reason = "lifeguard_ack"
            return incident

    def mark_surfaced(self, incident_id: str, at: float) -> Optional[LedgerIncident]:
        """``UPDATE ... SET surfaced_at = $2 WHERE incident_id = $1 AND surfaced_at IS NULL RETURNING *``."""
        with self._lock:
            incident = self.incidents.get(incident_id)
            if incident is None or incident.surfaced_at is not None:
                return None
            incident.surfaced_at = at
            if incident.status == STATUS_OPEN:
                incident.status = STATUS_CLOSED_SURFACED
                incident.closed_at = at
                incident.close_reason = "swimmer_surfaced"
            return incident

    def mark_exited(self, incident_id: str, at: float) -> Optional[LedgerIncident]:
        with self._lock:
            incident = self.incidents.get(incident_id)
            if incident is None or incident.status != STATUS_OPEN:
                return None
            incident.status = STATUS_CLOSED_EXITED
            incident.closed_at = at
            incident.close_reason = "swimmer_left_frame"
            return incident

    def close_manual(self, incident_id: str, at: float, reason: str) -> Optional[LedgerIncident]:
        with self._lock:
            incident = self.incidents.get(incident_id)
            if incident is None or incident.status not in (STATUS_OPEN, STATUS_ESCALATED):
                return None
            incident.status = STATUS_CLOSED_MANUAL
            incident.closed_at = at
            incident.close_reason = reason
            return incident

    def set_summary(self, incident_id: str, summary: str) -> None:
        with self._lock:
            incident = self.incidents.get(incident_id)
            if incident is not None:
                incident.summary = summary

    # -- queries ------------------------------------------------------------
    def due(self, now: float) -> List[LedgerIncident]:
        """``SELECT * FROM dd_incidents WHERE status='OPEN' AND escalate_due_at <= $1``."""
        with self._lock:
            return [
                incident for incident in self.incidents.values()
                if incident.status == STATUS_OPEN
                and incident.acked_at is None
                and incident.escalate_due_at is not None
                and now >= incident.escalate_due_at
            ]

    def unsent_alerts(self, now: float, after_sec: float) -> List[LedgerIncident]:
        """``SELECT * FROM dd_incidents
             WHERE status='OPEN' AND alert_message_id IS NULL
               AND created_at <= $1 - $2::interval``

        The recovery path for a crash between the row and the send: an incident
        that exists but was never shown to anybody would otherwise sit OPEN
        forever with no timer and no alert.
        """
        with self._lock:
            return [
                incident for incident in self.incidents.values()
                if incident.status == STATUS_OPEN
                and incident.alert_message_id is None
                and now - incident.created_at >= after_sec
            ]

    def escalation_unsent(self) -> List[LedgerIncident]:
        """``SELECT * FROM dd_incidents WHERE status='ESCALATED' AND escalation_sent_at IS NULL``.

        The retry path: the claim happens before the sends, so a failed send
        leaves a row the watchdog picks up again instead of a supervisor who was
        never told and nobody who knows.
        """
        with self._lock:
            return [
                incident for incident in self.incidents.values()
                if incident.status == STATUS_ESCALATED and incident.escalation_sent_at is None
            ]

    def open_incidents(self) -> List[LedgerIncident]:
        with self._lock:
            return [incident for incident in self.incidents.values() if incident.is_open]

    def all_incidents(self) -> List[LedgerIncident]:
        with self._lock:
            return list(self.incidents.values())


# ---------------------------------------------------------------------------
# Google Sheets
# ---------------------------------------------------------------------------

SHEET_HEADER = [
    "incident_id",
    "opened_at",
    "status",
    "severity",
    "swimmer_id",
    "state",
    "event_type",
    "location",
    "dispatched_at",
    "escalated_at",
    "acked_at",
    "response_sec",
    "closed_at",
    "close_reason",
    "acked_by",
    "summary",
    "run_id",
    "image_ref",
]


class SheetsUnavailable(RuntimeError):
    pass


class FakeSheets:
    """Append-and-update stub for the incident sheet.

    ``append`` deliberately does **not** deduplicate: the real API appends
    whatever it is given, and the workflow's guarantee is that it never asks
    twice for the same incident. ``update`` matches on ``incident_id`` the way
    the n8n node's ``matchingColumns`` does, so a concurrent incident's row is
    never touched.
    """

    def __init__(self, clock: Clock, latency: float = 0.0) -> None:
        self.clock = clock
        self.latency = latency
        self.rows: List[Dict[str, Any]] = []
        self.calls: List[str] = []
        self.fail_next = 0
        self._lock = threading.Lock()

    def _charge(self) -> None:
        if self.latency:
            self.clock.advance(self.latency)

    def append(self, row: Dict[str, Any]) -> int:
        self.calls.append(f"append:{row.get('incident_id')}")
        self._charge()
        with self._lock:
            if self.fail_next > 0:
                self.fail_next -= 1
                raise SheetsUnavailable("sheets append failed (injected)")
            self.rows.append(dict(row))
            return len(self.rows) - 1

    def update(self, incident_id: str, fields: Dict[str, Any]) -> int:
        self.calls.append(f"update:{incident_id}")
        self._charge()
        with self._lock:
            if self.fail_next > 0:
                self.fail_next -= 1
                raise SheetsUnavailable("sheets update failed (injected)")
            touched = 0
            for row in self.rows:
                if row.get("incident_id") == incident_id:
                    row.update(fields)
                    touched += 1
            return touched

    def get(self, incident_id: str) -> Optional[Dict[str, Any]]:
        self.calls.append(f"get:{incident_id}")
        with self._lock:
            for row in reversed(self.rows):
                if row.get("incident_id") == incident_id:
                    return dict(row)
        return None

    def rows_for(self, incident_id: str) -> List[Dict[str, Any]]:
        return [dict(row) for row in self.rows if row.get("incident_id") == incident_id]


# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------


@dataclass
class SentMessage:
    channel: str
    chat_id: str
    kind: str
    text: str
    message_id: str
    photo_b64: Optional[str] = None
    buttons: List[Dict[str, str]] = field(default_factory=list)
    sent_at: float = 0.0
    callback_data: Optional[str] = None


class TelegramUnavailable(RuntimeError):
    pass


class FakeTelegram:
    """Bot API stub: sendPhoto with an inline keyboard, sendMessage, answerCallbackQuery."""

    def __init__(self, clock: Clock, latency: float = 0.0) -> None:
        self.clock = clock
        self.latency = latency
        self.messages: List[SentMessage] = []
        self.answers: List[Dict[str, Any]] = []
        self.fail_next = 0
        self._ids = itertools.count(1000)

    def _charge(self) -> None:
        if self.latency:
            self.clock.advance(self.latency)

    def _next_id(self) -> str:
        return f"tg-{next(self._ids)}"

    def send_photo(
        self,
        chat_id: str,
        caption: str,
        photo_b64: Optional[str],
        buttons: Optional[List[Dict[str, str]]] = None,
        kind: str = "incident",
    ) -> SentMessage:
        self._charge()
        if self.fail_next > 0:
            self.fail_next -= 1
            raise TelegramUnavailable("sendPhoto failed (injected)")
        message = SentMessage(
            channel="telegram",
            chat_id=str(chat_id),
            kind=kind,
            text=caption,
            message_id=self._next_id(),
            photo_b64=photo_b64,
            buttons=list(buttons or []),
            sent_at=self.clock.now(),
            callback_data=(buttons or [{}])[0].get("callback_data") if buttons else None,
        )
        self.messages.append(message)
        return message

    def send_message(
        self,
        chat_id: str,
        text: str,
        buttons: Optional[List[Dict[str, str]]] = None,
        kind: str = "message",
    ) -> SentMessage:
        self._charge()
        if self.fail_next > 0:
            self.fail_next -= 1
            raise TelegramUnavailable("sendMessage failed (injected)")
        message = SentMessage(
            channel="telegram",
            chat_id=str(chat_id),
            kind=kind,
            text=text,
            message_id=self._next_id(),
            buttons=list(buttons or []),
            sent_at=self.clock.now(),
        )
        self.messages.append(message)
        return message

    def answer_callback(self, callback_query_id: str, text: str, show_alert: bool = False) -> None:
        self._charge()
        self.answers.append({
            "callback_query_id": callback_query_id,
            "text": text,
            "show_alert": show_alert,
            "at": self.clock.now(),
        })

    def messages_to(self, chat_id: str) -> List[SentMessage]:
        return [m for m in self.messages if m.chat_id == str(chat_id)]


# ---------------------------------------------------------------------------
# WhatsApp via WAHA
# ---------------------------------------------------------------------------


class WahaUnavailable(RuntimeError):
    pass


class FakeWaha:
    """``POST /api/sendImage`` and ``POST /api/sendText`` stub.

    WAHA has no buttons, so a message from this channel carries no
    ``callback_data``; the ACK is the signed link inside the text. The stub
    therefore records no buttons, which is what the adapter tests assert on.
    """

    def __init__(self, clock: Clock, latency: float = 0.0) -> None:
        self.clock = clock
        self.latency = latency
        self.messages: List[SentMessage] = []
        self.fail_next = 0
        self._ids = itertools.count(5000)

    def _charge(self) -> None:
        if self.latency:
            self.clock.advance(self.latency)

    def send_image(self, chat_id: str, text: str, image_b64: Optional[str], kind: str = "incident") -> SentMessage:
        self._charge()
        if self.fail_next > 0:
            self.fail_next -= 1
            raise WahaUnavailable("sendImage failed (injected)")
        message = SentMessage(
            channel="waha",
            chat_id=str(chat_id),
            kind=kind,
            text=text,
            message_id=f"waha-{next(self._ids)}",
            photo_b64=image_b64,
            sent_at=self.clock.now(),
        )
        self.messages.append(message)
        return message

    def send_text(self, chat_id: str, text: str, kind: str = "message") -> SentMessage:
        self._charge()
        if self.fail_next > 0:
            self.fail_next -= 1
            raise WahaUnavailable("sendText failed (injected)")
        message = SentMessage(
            channel="waha",
            chat_id=str(chat_id),
            kind=kind,
            text=text,
            message_id=f"waha-{next(self._ids)}",
            sent_at=self.clock.now(),
        )
        self.messages.append(message)
        return message

    def messages_to(self, chat_id: str) -> List[SentMessage]:
        return [m for m in self.messages if m.chat_id == str(chat_id)]


# ---------------------------------------------------------------------------
# Gemini and Gmail
# ---------------------------------------------------------------------------


class GeminiUnavailable(RuntimeError):
    pass


class FakeGemini:
    """Deterministic stand-in for the incident-summary prompt."""

    def __init__(self, clock: Clock, latency: float = 0.0, fail_next: int = 0) -> None:
        self.clock = clock
        self.latency = latency
        self.fail_next = fail_next
        self.calls: List[Dict[str, Any]] = []

    def summarize_incident(self, incident: Dict[str, Any]) -> str:
        self.calls.append(dict(incident))
        if self.latency:
            self.clock.advance(self.latency)
        if self.fail_next > 0:
            self.fail_next -= 1
            raise GeminiUnavailable("gemini request failed (injected)")
        response = incident.get("response_sec")
        return (
            f"Swimmer #{incident.get('swimmer_id')} triggered {incident.get('event_type')} "
            f"({incident.get('severity')}) at {incident.get('location')}. "
            f"The lifeguard acknowledged after {response}s and the incident was closed as "
            f"{incident.get('status')}."
        )

    def summarize_run(self, summary: Dict[str, Any]) -> str:
        self.calls.append({"kind": "run", **summary})
        if self.latency:
            self.clock.advance(self.latency)
        if self.fail_next > 0:
            self.fail_next -= 1
            raise GeminiUnavailable("gemini request failed (injected)")
        return (
            f"The analysis of {summary.get('source_video')} produced {summary.get('events_total')} events "
            f"and {summary.get('incidents_total')} incidents over {summary.get('duration_sec')}s."
        )


class GmailUnavailable(RuntimeError):
    pass


class FakeGmail:
    def __init__(self, clock: Clock, latency: float = 0.0) -> None:
        self.clock = clock
        self.latency = latency
        self.messages: List[Dict[str, Any]] = []
        self.fail_next = 0
        self._ids = itertools.count(9000)

    def send(self, to: str, subject: str, body: str, kind: str = "message") -> str:
        if self.latency:
            self.clock.advance(self.latency)
        if self.fail_next > 0:
            self.fail_next -= 1
            raise GmailUnavailable("gmail send failed (injected)")
        message_id = f"gm-{next(self._ids)}"
        self.messages.append({
            "id": message_id,
            "to": to,
            "subject": subject,
            "body": body,
            "kind": kind,
            "sent_at": self.clock.now(),
        })
        return message_id
