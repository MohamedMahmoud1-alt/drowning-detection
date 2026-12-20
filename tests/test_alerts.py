"""The Telegram alerter's queue discipline: shutdown and the cooldown.

These run without a network: ``_post`` is replaced, so the tests exercise the
queue, the worker and the rate limiting rather than urllib.
"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from alerts import AlertConfig, TelegramAlerter, format_alert


def critical_event(swimmer: int = 3) -> dict:
    return {
        "event_type": "CRITICAL_DROWNING_ALARM",
        "canonical_id": swimmer,
        "frame_idx": 372,
        "timestamp_sec": 12.4,
        "submerged_duration_sec": 12.42,
        "details": f"CRITICAL: Swimmer #{swimmer} underwater 12.42s (limit=10.0s).",
    }


class RecordingAlerter(TelegramAlerter):
    """An alerter whose transport records what it was asked to send."""

    def __init__(self, delay: float = 0.0, **kwargs) -> None:
        super().__init__(AlertConfig(bot_token="test-token", chat_id="42", **kwargs))
        self.delay = delay
        self.sent: list = []

    def _post(self, text):
        time.sleep(self.delay)
        self.sent.append(text)
        return True, None, {"ok": True, "message_id": len(self.sent)}


class TestShutdownDrains(unittest.TestCase):
    def test_close_delivers_what_is_already_queued(self) -> None:
        """``close()`` promises to let queued alerts finish; it used to drop them.

        ``_run`` is ``while not self._stop.is_set()``, so setting the stop flag
        before the sentinel made the loop exit at the top of the next iteration.
        Every message still in the queue was lost, which in a stream is exactly
        the alerts from the last seconds of the clip.
        """
        alerter = RecordingAlerter(delay=0.02)
        for swimmer in range(5):
            self.assertTrue(alerter.handle_event(critical_event(swimmer)))

        alerter.close(timeout=10.0)

        self.assertEqual(len(alerter.sent), 5, "queued alerts were dropped on close")
        self.assertEqual(alerter.stats()["queued"], 0)

    def test_flush_waits_for_a_message_already_taken_off_the_queue(self) -> None:
        alerter = RecordingAlerter(delay=0.2)
        alerter.handle_event(critical_event(1))
        time.sleep(0.02)                     # worker has it; the queue now looks empty

        started = time.perf_counter()
        alerter.flush(timeout=5.0)
        waited = time.perf_counter() - started

        self.assertEqual(len(alerter.sent), 1)
        self.assertGreater(waited, 0.05, "flush returned while a send was still in flight")
        alerter.close()


    def test_close_does_not_forget_a_worker_that_is_still_running(self) -> None:
        """A worker that outlives the join must stay referenced.

        Clearing ``_worker`` while the thread is still mid-retry lets the next
        ``handle_event`` call ``_ensure_worker``, which starts a second thread
        draining the same queue: every message is then sent twice.
        """
        alerter = RecordingAlerter(delay=1.2)  # longer than the two joins in close()
        alerter.handle_event(critical_event(1))
        time.sleep(0.05)                       # the worker is inside _post

        alerter.close(timeout=0.05)            # both joins expire before the send returns

        self.assertIsNotNone(alerter._worker, "the still-running worker was forgotten")
        alerter.flush(timeout=5.0)
        alerter.close(timeout=5.0)
        self.assertEqual(len(alerter.sent), 1)


class TestCooldown(unittest.TestCase):
    def test_a_dropped_alert_does_not_start_the_cooldown(self) -> None:
        """A message that never reached the queue must not suppress the next one.

        The cooldown and the rate-limit slot used to be recorded *before*
        ``_enqueue``, so when the queue was full the alarm was dropped and then
        the same swimmer and event were suppressed for the whole
        ``TELEGRAM_ALERT_COOLDOWN_SEC`` on top of it.
        """
        alerter = RecordingAlerter(cooldown_sec=60.0)
        ev = critical_event(3)

        alerter._enqueue = lambda text: False            # queue full, nothing accepted
        self.assertFalse(alerter.handle_event(ev))
        self.assertEqual(alerter._last_sent, {}, "a dropped alert started the cooldown")

        alerter._enqueue = lambda text: True             # queue drained
        self.assertTrue(alerter.handle_event(ev), "the retry was suppressed by a cooldown that never happened")

    def test_a_delivered_alert_does_start_the_cooldown(self) -> None:
        alerter = RecordingAlerter(cooldown_sec=60.0)
        ev = critical_event(3)
        self.assertTrue(alerter.handle_event(ev))
        self.assertFalse(alerter.handle_event(ev), "the repeat should be inside the cooldown")
        self.assertEqual(alerter.stats()["sent"] + alerter.stats()["queued"], 1)
        alerter.flush(timeout=5.0)
        alerter.close()

    def test_the_global_cap_still_counts_only_what_was_queued(self) -> None:
        alerter = RecordingAlerter(cooldown_sec=0.0, max_per_min=2)
        self.assertTrue(alerter.handle_event(critical_event(1)))
        self.assertTrue(alerter.handle_event(critical_event(2)))
        self.assertFalse(alerter.handle_event(critical_event(3)), "the third alert is over the cap")
        alerter.flush(timeout=5.0)
        alerter.close()


class TestFormatting(unittest.TestCase):
    def test_a_critical_event_formats_with_its_evidence(self) -> None:
        text = format_alert(critical_event(3), "critical")
        self.assertIn("swimmer #3", text)
        self.assertIn("CRITICAL_DROWNING_ALARM", text)
        self.assertIn("12.4s", text)
        self.assertIn("frame 372", text)


if __name__ == "__main__":
    unittest.main()
