"""One alert-channel interface, two implementations.

The incident payload is channel-independent: the workflow builds one
:class:`AlertView` and hands it to whichever channel is configured. What
differs between the channels is only how the ACK is presented, and that
difference is real, not cosmetic:

* **Telegram** sends the frame as a photo with an inline keyboard button. The
  button carries ``ack:<incident>:<signature>`` in ``callback_data``, and the
  tap comes back to the workflow as a ``callback_query`` update. There is no URL
  to click and no page to host, and the ACK arrives in under a second.
* **WhatsApp via WAHA** has no buttons, so the ACK has to be a signed link in
  the message body, served by ``integrations/n8n/ack_service``. That path needs
  a public HTTPS endpoint, which is exactly why it is the adapter and not the
  primary.

Both implementations expose the same three sends (alert, escalation, closure)
and the same optional callback answer, so the workflow does not branch on
channel except to build the ACK affordance.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .stubs import FakeTelegram, FakeWaha, SentMessage


@dataclass
class AlertView:
    """Everything a message needs, already resolved by the workflow."""

    incident_id: str
    swimmer_id: int
    event_type: str
    state: Optional[str]
    severity: str
    zone: Optional[str]
    source_id: str
    frame_idx: Optional[int]
    occurred_hhmmss: str
    dispatched_hhmmss: str
    submerged_sec: Optional[float] = None
    confidence: Optional[float] = None
    risk_score: Optional[float] = None
    details: str = ""
    image_b64: Optional[str] = None
    ack_ttl_sec: int = 3600
    ack_link: Optional[str] = None
    response_sec: Optional[float] = None
    escalated: bool = False
    summary: Optional[str] = None

    @property
    def has_image(self) -> bool:
        return bool(self.image_b64)


@dataclass
class SendOutcome:
    ok: bool
    message_id: Optional[str] = None
    error: Optional[str] = None
    sent_at: float = 0.0
    chat_id: Optional[str] = None
    message: Optional[SentMessage] = None


# --------------------------------------------------------------------- rendering
def _icon(severity: str) -> str:
    return "\U0001F6A8" if severity == "critical" else "\u26A0\uFE0F"


def render_incident(view: AlertView) -> str:
    """The alert body. Short on purpose: it is read on a phone, at a pool."""
    lines = [
        f"{_icon(view.severity)} {view.severity.upper()} · swimmer #{view.swimmer_id}",
        f"Where: {view.zone or 'pool, position in the attached frame'}",
    ]
    if view.submerged_sec:
        lines.append(f"Underwater: {view.submerged_sec:.1f}s")
    lines.append(f"Event: {view.event_type}" + (f" ({view.state})" if view.state else ""))
    if view.confidence is not None:
        try:
            lines.append(f"Confidence: {float(view.confidence):.0%} · risk {float(view.risk_score or 0):.2f}")
        except (TypeError, ValueError):
            pass
    lines.append(f"At: {view.occurred_hhmmss} · {view.source_id} frame {view.frame_idx}")
    lines.append(f"Incident: {view.incident_id}")
    return "\n".join(lines)


def render_escalation(view: AlertView) -> str:
    return "\n".join([
        f"\U0001F6A8 ESCALATION · no acknowledgement",
        f"Swimmer #{view.swimmer_id} · {view.zone or 'pool'}",
        f"Event: {view.event_type}" + (f" ({view.state})" if view.state else ""),
        f"Alert dispatched at {view.dispatched_hhmmss}, still open.",
        f"Incident: {view.incident_id}",
    ])


def render_closure(view: AlertView) -> str:
    head = "Late acknowledgement" if view.escalated else "Acknowledged"
    lines = [
        f"\u2705 {head} · swimmer #{view.swimmer_id}",
        f"Response time: {view.response_sec:.1f}s",
        f"Incident: {view.incident_id}",
    ]
    if view.summary:
        lines.append("")
        lines.append(view.summary)
    return "\n".join(lines)


# ----------------------------------------------------------------------- channel
class AlertChannel(ABC):
    """What the workflow needs from a channel. Nothing else is assumed."""

    name: str = "unknown"
    #: True when the channel can carry a real button whose tap comes back to us.
    supports_inline_ack: bool = False

    @abstractmethod
    def send_alert(self, chat_id: str, view: AlertView, callback_data: Optional[str] = None) -> SendOutcome:
        """Send the incident alert to one recipient."""

    @abstractmethod
    def send_text(self, chat_id: str, text: str, kind: str = "message") -> SendOutcome:
        """Send a plain message (escalation, closure, or an operator note)."""

    def answer_callback(self, callback_query_id: Optional[str], text: str, show_alert: bool = False) -> bool:
        """Acknowledge a button tap. No-op for channels without buttons."""
        return False


class TelegramChannel(AlertChannel):
    """Working channel: the bot the repository already has."""

    name = "telegram"
    supports_inline_ack = True

    def __init__(self, telegram: FakeTelegram) -> None:
        self.telegram = telegram

    def send_alert(self, chat_id: str, view: AlertView, callback_data: Optional[str] = None) -> SendOutcome:
        caption = render_incident(view)
        buttons: List[Dict[str, str]] = []
        if callback_data:
            buttons = [{"text": "\u2705 I'm responding", "callback_data": callback_data}]
        try:
            if view.has_image:
                message = self.telegram.send_photo(chat_id, caption, view.image_b64, buttons, kind="incident")
            else:
                message = self.telegram.send_message(chat_id, caption, buttons, kind="incident")
        except Exception as exc:                                  # noqa: BLE001 - surfaced to the caller
            return SendOutcome(ok=False, error=f"{type(exc).__name__}: {exc}", chat_id=str(chat_id))
        return SendOutcome(ok=True, message_id=message.message_id, sent_at=message.sent_at,
                           chat_id=str(chat_id), message=message)

    def send_text(self, chat_id: str, text: str, kind: str = "message") -> SendOutcome:
        try:
            message = self.telegram.send_message(chat_id, text, kind=kind)
        except Exception as exc:                                  # noqa: BLE001
            return SendOutcome(ok=False, error=f"{type(exc).__name__}: {exc}", chat_id=str(chat_id))
        return SendOutcome(ok=True, message_id=message.message_id, sent_at=message.sent_at,
                           chat_id=str(chat_id), message=message)

    def answer_callback(self, callback_query_id: Optional[str], text: str, show_alert: bool = False) -> bool:
        if not callback_query_id:
            return False
        self.telegram.answer_callback(callback_query_id, text, show_alert)
        return True


class WahaChannel(AlertChannel):
    """Adapter: WhatsApp through WAHA, no buttons, ACK by signed link.

    Not required to run. It exists so the channel interface has a second real
    implementation and so the signed-token path stays tested while Telegram is
    the channel in use.
    """

    name = "whatsapp_waha"
    supports_inline_ack = False

    def __init__(self, waha: FakeWaha) -> None:
        self.waha = waha

    def send_alert(self, chat_id: str, view: AlertView, callback_data: Optional[str] = None) -> SendOutcome:
        if not view.ack_link:
            # Refusing loudly is better than sending an alert nobody can acknowledge.
            return SendOutcome(
                ok=False,
                error="WAHA has no buttons and the payload carries no ACK link: "
                      "set ACK_BASE_URL and ACK_SIGNING_SECRET in the emitter",
                chat_id=str(chat_id),
            )
        text = render_incident(view) + f"\n\nAcknowledge: {view.ack_link}"
        try:
            message = self.waha.send_image(chat_id, text, view.image_b64, kind="incident")
        except Exception as exc:                                  # noqa: BLE001
            return SendOutcome(ok=False, error=f"{type(exc).__name__}: {exc}", chat_id=str(chat_id))
        return SendOutcome(ok=True, message_id=message.message_id, sent_at=message.sent_at,
                           chat_id=str(chat_id), message=message)

    def send_text(self, chat_id: str, text: str, kind: str = "message") -> SendOutcome:
        try:
            message = self.waha.send_text(chat_id, text, kind=kind)
        except Exception as exc:                                  # noqa: BLE001
            return SendOutcome(ok=False, error=f"{type(exc).__name__}: {exc}", chat_id=str(chat_id))
        return SendOutcome(ok=True, message_id=message.message_id, sent_at=message.sent_at,
                           chat_id=str(chat_id), message=message)


def build_channel(name: str, *, telegram: FakeTelegram, waha: FakeWaha) -> AlertChannel:
    """Factory the workflow uses, mirroring the ``CHANNEL`` variable in n8n."""
    key = (name or "telegram").strip().lower()
    if key in ("telegram", "tg"):
        return TelegramChannel(telegram)
    if key in ("whatsapp", "waha", "whatsapp_waha"):
        return WahaChannel(waha)
    raise ValueError(f"unknown alert channel {name!r}")
