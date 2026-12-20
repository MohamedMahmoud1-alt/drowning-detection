"""Telegram phone alerts for the drowning-detection pipeline.

Stage 3 already emits a structured event stream (see the event catalogue in
``docs/ARCHITECTURE.md``). This module turns the events that matter into one
Telegram message per event, so a critical alarm reaches a phone instead of
only the HUD and the JSON report.

Design notes
------------
* **Configuration comes from the environment only.** No token, chat id or
  credential is stored in the repository. If ``TELEGRAM_BOT_TOKEN`` or
  ``TELEGRAM_CHAT_ID`` is unset the alerter is a no-op and the pipeline runs
  exactly as it did before.
* **The video loop never waits on the network.** Messages go through a bounded
  queue drained by a daemon worker thread, so a slow or unreachable Telegram
  API costs nothing in frame latency. The queue drops its oldest message when
  it is full rather than growing without bound.
* **Retries use exponential backoff.** Network errors, HTTP 429 and 5xx are
  retried with backoff and jitter; Telegram's own ``retry_after`` is honoured.
  A 4xx other than 429 means the request itself is wrong (bad token, wrong
  chat id, bot blocked) and is not retried.
* **A repeating event cannot spam the phone.** Each ``(swimmer, event type)``
  pair has a cooldown, and a global sliding window caps the number of messages
  per minute.

Environment variables
---------------------
===============================  ==============================================  =======================
Variable                         Meaning                                         Default
===============================  ==============================================  =======================
``TELEGRAM_BOT_TOKEN``           Bot token from @BotFather                       unset → alerts off
``TELEGRAM_CHAT_ID``             Chat id that receives the alerts                unset → alerts off
``TELEGRAM_ALERT_LEVEL``         ``critical`` or ``warning``                     ``critical``
``TELEGRAM_ALERT_COOLDOWN_SEC``  Cooldown per swimmer and event type, seconds    ``60``
``TELEGRAM_ALERT_MAX_PER_MIN``   Global cap on messages per minute               ``10``
``TELEGRAM_ALERT_TIMEOUT_SEC``   HTTP timeout per attempt, seconds               ``10``
``TELEGRAM_ALERT_RETRIES``       Attempts per message, including the first       ``3``
``TELEGRAM_API_BASE``            API host, for tests or a local proxy            ``https://api.telegram.org``
===============================  ==============================================  =======================

Command line
------------
::

    python src/alerts.py --show-config   # resolved settings, token redacted
    python src/alerts.py --test          # send one real test alert and print the API reply
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import random
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

log = logging.getLogger(__name__)

#: Event types that mean someone is in immediate danger.
CRITICAL_EVENTS = frozenset({
    "CRITICAL_DROWNING_ALARM",
    "SURFACE_DROWNING_CRITICAL",
    "BEHAVIOR_THREAT_CRITICAL",
})

#: Event types worth a notification but not an alarm.
WARNING_EVENTS = frozenset({
    "SUBMERSION_WARNING",
    "SURFACE_DROWNING_WARNING",
    "BEHAVIOR_THREAT_WARNING",
})

VALID_LEVELS = ("critical", "warning")

DEFAULT_API_BASE = "https://api.telegram.org"


def event_level(event_type: Optional[str]) -> Optional[str]:
    """Return ``"critical"``, ``"warning"`` or ``None`` for an event type."""
    if event_type in CRITICAL_EVENTS:
        return "critical"
    if event_type in WARNING_EVENTS:
        return "warning"
    return None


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


class AlertConfig:
    """Resolved alert settings. Build it from the environment with :meth:`from_env`."""

    def __init__(
        self,
        bot_token: str = "",
        chat_id: str = "",
        min_level: str = "critical",
        cooldown_sec: float = 60.0,
        max_per_min: int = 10,
        timeout_sec: float = 10.0,
        retries: int = 3,
        api_base: str = DEFAULT_API_BASE,
        queue_size: int = 100,
    ) -> None:
        self.bot_token = bot_token
        self.chat_id = chat_id
        level = (min_level or "critical").strip().lower()
        if level not in VALID_LEVELS:
            log.warning("Ignoring TELEGRAM_ALERT_LEVEL=%r; using 'critical'", min_level)
            level = "critical"
        self.min_level = level
        self.cooldown_sec = max(0.0, float(cooldown_sec))
        self.max_per_min = max(1, int(max_per_min))
        self.timeout_sec = max(1.0, float(timeout_sec))
        self.retries = max(1, int(retries))
        self.api_base = (api_base or DEFAULT_API_BASE).rstrip("/")
        self.queue_size = max(1, int(queue_size))

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "AlertConfig":
        env = os.environ if env is None else env
        return cls(
            bot_token=_env_str(env, "TELEGRAM_BOT_TOKEN"),
            chat_id=_env_str(env, "TELEGRAM_CHAT_ID"),
            min_level=_env_str(env, "TELEGRAM_ALERT_LEVEL", "critical") or "critical",
            cooldown_sec=_env_float(env, "TELEGRAM_ALERT_COOLDOWN_SEC", 60.0),
            max_per_min=_env_int(env, "TELEGRAM_ALERT_MAX_PER_MIN", 10, minimum=1),
            timeout_sec=_env_float(env, "TELEGRAM_ALERT_TIMEOUT_SEC", 10.0, minimum=1.0),
            retries=_env_int(env, "TELEGRAM_ALERT_RETRIES", 3, minimum=1),
            api_base=_env_str(env, "TELEGRAM_API_BASE", DEFAULT_API_BASE) or DEFAULT_API_BASE,
        )

    @property
    def enabled(self) -> bool:
        """True only when both the token and the chat id are present."""
        return bool(self.bot_token and self.chat_id)

    def redacted(self) -> Dict[str, Any]:
        """Settings that are safe to print."""
        return {
            "enabled": self.enabled,
            "bot_token": "set" if self.bot_token else "missing",
            "chat_id": self.chat_id or "missing",
            "min_level": self.min_level,
            "cooldown_sec": self.cooldown_sec,
            "max_per_min": self.max_per_min,
            "timeout_sec": self.timeout_sec,
            "retries": self.retries,
            "api_base": self.api_base,
        }


def _format_timestamp(ev: Mapping[str, Any]) -> str:
    """Wall-clock time of the alert, with the stream time and frame for context."""
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    bits = [stamp]
    if ev.get("timestamp_sec") is not None:
        try:
            bits.append(f"stream t={float(ev['timestamp_sec']):.2f}s")
        except (TypeError, ValueError):
            pass
    if ev.get("frame_idx") is not None:
        bits.append(f"frame {ev['frame_idx']}")
    return " · ".join(bits)


def format_alert(ev: Mapping[str, Any], level: Optional[str] = None) -> str:
    """Render one event as the message body sent to Telegram (plain text)."""
    level = level or event_level(ev.get("event_type")) or "critical"
    icon = "\U0001F6A8" if level == "critical" else "\u26A0\uFE0F"
    swimmer = ev.get("canonical_id", "?")
    lines = [
        f"{icon} {level.upper()} — swimmer #{swimmer}",
        f"Swimmer ID: #{swimmer}",
        f"Risk level: {level}",
        f"Event: {ev.get('event_type', 'UNKNOWN')}",
        f"Time: {_format_timestamp(ev)}",
    ]
    duration = ev.get("submerged_duration_sec")
    try:
        if duration is not None and float(duration) > 0:
            lines.append(f"Underwater: {float(duration):.1f}s")
    except (TypeError, ValueError):
        pass
    details = str(ev.get("details") or "").strip()
    if details:
        lines.append(f"Details: {details}")
    return "\n".join(lines)


class TelegramAlerter:
    """Send drowning-pipeline events to a Telegram chat, off the video thread.

    ``handle_event`` is the only method the pipeline calls; it never blocks and
    never raises. Everything else exists for testing, shutdown and the CLI.
    """

    def __init__(self, config: Optional[AlertConfig] = None) -> None:
        self.config = config or AlertConfig()
        self._queue: "queue.Queue[Optional[str]]" = queue.Queue(maxsize=self.config.queue_size)
        self._worker: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._last_sent: Dict[Tuple[Any, Any], float] = {}
        self._recent_sends: list = []          # timestamps inside the rate-limit window
        self._sent_count = 0
        self._dropped_count = 0
        self._failed_count = 0
        #: Messages taken off the queue and not yet delivered. A single bool is not
        #: enough: between get() returning and the worker setting it there is a
        #: window where the queue is empty and nothing looks busy, which is exactly
        #: the moment flush() must not return.
        self._inflight = 0

    # ------------------------------------------------------------------ setup
    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "TelegramAlerter":
        """Build an alerter from the environment; a no-op when the variables are absent."""
        alerter = cls(AlertConfig.from_env(env))
        if not alerter.config.enabled:
            log.info("Telegram alerts are off: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are not both set.")
        return alerter

    @classmethod
    def disabled(cls) -> "TelegramAlerter":
        """An alerter that never sends anything (used by ``--no-alerts``)."""
        return cls(AlertConfig())

    @property
    def enabled(self) -> bool:
        """True when a message could actually be sent (token and chat id both set)."""
        return self.config.enabled

    # ------------------------------------------------------------- public API
    def handle_event(self, ev: Mapping[str, Any]) -> bool:
        """Queue one message if the event deserves one. Returns True when queued."""
        try:
            if not self.enabled or not isinstance(ev, Mapping):
                return False
            level = event_level(ev.get("event_type"))
            if level is None:
                return False
            if level == "warning" and self.config.min_level == "critical":
                return False
            if not self._would_send(ev):
                return False
            if not self._enqueue(format_alert(ev, level)):
                return False
            self._record_sent(ev)
            return True
        except Exception:                                    # never break the pipeline
            log.exception("Telegram alert handling failed for event %r", ev.get("event_type"))
            return False

    def send_text(self, text: str) -> bool:
        """Queue a free-form message (used by the test alert)."""
        if not self.enabled:
            return False
        return self._enqueue(text)

    def send_now(self, text: str) -> Dict[str, Any]:
        """Send one message synchronously and return the API result. For tests and setup."""
        if not self.enabled:
            return {"ok": False, "error": "alerts are not configured"}
        return self._deliver(text)

    def flush(self, timeout: float = 30.0) -> None:
        """Wait until the queue has drained and in-flight retries have finished."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._queue.empty() and self._inflight <= 0:
                return
            time.sleep(0.02)

    def close(self, timeout: float = 10.0) -> None:
        """Stop the worker, letting queued alerts finish first."""
        worker = self._worker
        if worker is None:
            self._stop.set()
            return
        # The sentinel is queued behind everything already waiting, so the worker
        # delivers the backlog and then breaks. Setting _stop first would make the
        # loop exit at the top of the next iteration and drop the backlog instead.
        try:
            self._queue.put(None, timeout=1.0)
        except queue.Full:
            pass
        worker.join(timeout=timeout)
        if worker.is_alive():                         # a slow retry is still running
            self._stop.set()
            worker.join(timeout=1.0)
        if not worker.is_alive():
            # Only forget the worker once it has actually exited. It can outlive the
            # timeout mid-retry, and clearing the handle then would let the next
            # handle_event() start a second worker on the same queue, sending every
            # message twice.
            self._worker = None
        self._stop.set()

    def stats(self) -> Dict[str, int]:
        """Queue depth and running counts, for a log line or the CLI."""
        return {
            "queued": self._queue.qsize(),
            "sent": self._sent_count,
            "dropped": self._dropped_count,
            "failed": self._failed_count,
        }

    # ---------------------------------------------------------------- internal
    def _would_send(self, ev: Mapping[str, Any]) -> bool:
        """Read-only check of the per-swimmer cooldown and the global per-minute cap.

        Nothing is recorded here. The cooldown used to be written before the message
        reached the queue, so an alert dropped by a full queue still started the
        cooldown and blocked the same swimmer and event for the next
        ``TELEGRAM_ALERT_COOLDOWN_SEC``. An alarm that was never sent must not
        suppress the next one.
        """
        now = time.time()
        key = (ev.get("canonical_id"), ev.get("event_type"))
        with self._lock:
            last = self._last_sent.get(key)
            if last is not None and now - last < self.config.cooldown_sec:
                log.debug("Cooldown: suppressing %s for swimmer %s", key[1], key[0])
                return False
            window = [t for t in self._recent_sends if now - t < 60.0]
            self._recent_sends = window
            if len(window) >= self.config.max_per_min:
                log.warning("Rate limit: dropping %s for swimmer %s", key[1], key[0])
                return False
        return True

    def _record_sent(self, ev: Mapping[str, Any]) -> None:
        """Start the cooldown for this swimmer and event, and count against the cap."""
        now = time.time()
        key = (ev.get("canonical_id"), ev.get("event_type"))
        with self._lock:
            self._last_sent[key] = now
            self._recent_sends.append(now)

    def _enqueue(self, text: str) -> bool:
        self._ensure_worker()
        with self._lock:
            try:
                self._queue.put_nowait(text)
                self._inflight += 1
                return True
            except queue.Full:
                try:                                         # drop the oldest, keep the newest
                    self._queue.get_nowait()
                    self._dropped_count += 1
                    self._inflight -= 1
                except queue.Empty:
                    pass
                try:
                    self._queue.put_nowait(text)
                    self._inflight += 1
                    return True
                except queue.Full:
                    self._dropped_count += 1
                    log.warning("Alert queue full; dropping message")
                    return False

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return
            self._stop.clear()
            self._worker = threading.Thread(target=self._run, name="telegram-alerts", daemon=True)
            self._worker.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                text = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if text is None:
                break
            try:
                self._deliver(text)
            finally:
                with self._lock:
                    self._inflight -= 1

    def _deliver(self, text: str) -> Dict[str, Any]:
        """Send one message, retrying transient failures with exponential backoff."""
        attempt = 0
        while True:
            attempt += 1
            ok, retry_after, result = self._post(text)
            if ok:
                self._sent_count += 1
                log.info("Telegram alert sent (%s)", result.get("message_id", "?"))
                return result
            if result.get("final") or attempt >= self.config.retries:
                self._failed_count += 1
                log.error("Telegram alert failed after %d attempts: %s", attempt, result.get("error"))
                return result
            delay = min(2.0 ** (attempt - 1), 30.0) + random.uniform(0, 0.25)
            if retry_after:
                delay = max(delay, float(retry_after))
            log.warning("Telegram send attempt %d failed (%s); retrying in %.1fs",
                        attempt, result.get("error"), delay)
            time.sleep(delay)

    def _post(self, text: str) -> Tuple[bool, Optional[float], Dict[str, Any]]:
        """One HTTP attempt. Returns ``(ok, retry_after_seconds, result)``."""
        url = f"{self.config.api_base}/bot{self.config.bot_token}/sendMessage"
        payload = json.dumps({
            "chat_id": self.config.chat_id,
            "text": text,
            "disable_web_page_preview": True,
        }).encode("utf-8")
        request = urllib.request.Request(
            url, data=payload, method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.config.timeout_sec) as response:
                body = json.loads(response.read().decode("utf-8") or "{}")
            if body.get("ok"):
                return True, None, {**body.get("result", {}), "ok": True}
            return False, None, {"ok": False, "error": body.get("description", "unknown error")}
        except urllib.error.HTTPError as exc:
            retry_after = None
            description = f"HTTP {exc.code}"
            try:
                body = json.loads(exc.read().decode("utf-8") or "{}")
                description = body.get("description", description)
                params = body.get("parameters") or {}
                retry_after = params.get("retry_after")
            except Exception:
                pass
            retryable = exc.code == 429 or exc.code >= 500
            result = {"ok": False, "error": f"{description} (HTTP {exc.code})", "http_status": exc.code}
            if not retryable:
                return False, None, {**result, "retryable": False, "final": True}
            return False, retry_after, result
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            return False, None, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

def test_alert_text() -> str:
    """Body of the ``--test`` message: a delivery check, followed by a sample alarm."""
    sample = format_alert({
        "event_type": "CRITICAL_DROWNING_ALARM",
        "canonical_id": 3,
        "frame_idx": 372,
        "timestamp_sec": 12.4,
        "submerged_duration_sec": 12.42,
        "details": "CRITICAL: Swimmer #3 underwater 12.42s (limit=10.0s, drown_prior=0.71).",
    }, "critical")
    return (
        "TEST — Telegram alerts are working.\n"
        "This is a delivery check from src/alerts.py for the drowning-detection pipeline, "
        "not a real drowning event.\n\n"
        "A real critical alert looks like this:\n"
        + sample
    )


def main(argv: Optional[Iterable[str]] = None) -> int:
    """CLI: print the resolved settings, or send one real test alert."""
    ap = argparse.ArgumentParser(description="Telegram alerting for the drowning-detection pipeline")
    ap.add_argument("--show-config", action="store_true", help="print resolved settings (token redacted)")
    ap.add_argument("--test", action="store_true", help="send one real test alert and print the API reply")
    ap.add_argument("--message", default=None, help="custom body for --test")
    args = ap.parse_args(list(argv) if argv is not None else None)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    alerter = TelegramAlerter.from_env()

    if args.show_config or not (args.test):
        print(json.dumps(alerter.config.redacted(), indent=2))
    if not alerter.enabled:
        if args.test:
            print("Alerts are not configured: set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.", file=sys.stderr)
            return 2
        return 0

    if args.test:
        text = args.message or test_alert_text()
        result = alerter.send_now(text)
        print(json.dumps(result, indent=2))
        if result.get("ok"):
            print("--- message sent ---")
            print(text)
            return 0
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
