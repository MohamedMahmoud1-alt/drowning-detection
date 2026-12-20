"""The emitter side of the contract: payload shape, identity, retries, no-op mode."""
from __future__ import annotations

import base64
import json
import sys
import threading
import time
import unittest
from unittest import mock

from support import SECRET, make_payload  # noqa: F401  (import path setup)

import incident_emitter
from incident_emitter import EmitterConfig, IncidentEmitter, _Poster, build_payload, encode_frame_jpeg, synthetic_event


class FakeResponse:
    def __init__(self, body: bytes = b'{"ok":true}', status: int = 200) -> None:
        self._body = body
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


class FakePoster:
    """Stands in for the HTTP layer so the emitter's own logic is what is tested."""

    def __init__(self, results: list) -> None:
        self.results = list(results)
        self.posts = []

    def post(self, payload, url=None):
        self.posts.append({"payload": payload, "url": url})
        if len(self.results) > 1:
            return self.results.pop(0)
        return self.results[0]


class FakeFallback:
    def __init__(self) -> None:
        self.events = []

    def handle_event(self, event) -> bool:
        self.events.append(event)
        return True


class FakeFrame:
    """Just enough of a numpy array for the encoder: shape, size and slicing."""

    def __init__(self, height: int = 48, width: int = 64, data: bytes = b"\xff\xd8fake") -> None:
        self.shape = (height, width, 3)
        self.size = height * width * 3
        self._data = data

    def __getitem__(self, item: object) -> "FakeFrame":
        return FakeFrame(self.shape[0], self.shape[1], self._data)


class _Buffer:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def tobytes(self) -> bytes:
        return self._data


class FakeCv2:
    """Stands in for the two OpenCV calls the encoder makes."""

    INTER_AREA = 3
    IMWRITE_JPEG_QUALITY = 1

    def __init__(self, ok: bool = True) -> None:
        self.ok = ok

    def resize(self, image: object, size: object, interpolation: object = None) -> object:
        return image

    def imencode(self, ext: str, image: object, params: object = None):
        return self.ok, _Buffer(b"\xff\xd8jpeg")


def emitter_with(config: EmitterConfig, poster=None, fallback=None) -> IncidentEmitter:
    return IncidentEmitter(config=config, fallback=fallback, poster=poster)


class TestConfig(unittest.TestCase):
    def test_no_webhook_url_means_no_op(self) -> None:
        emitter = IncidentEmitter.from_env({})
        self.assertFalse(emitter.enabled)
        self.assertFalse(emitter.handle_event(synthetic_event()))
        self.assertEqual(emitter.stats()["queued"], 0)

    def test_redacted_config_never_prints_the_secret(self) -> None:
        config = EmitterConfig.from_env({
            "N8N_WEBHOOK_URL": "https://n8n.test/webhook/x",
            "ACK_BASE_URL": "https://ack.test",
            "ACK_SIGNING_SECRET": SECRET,
        })
        shown = json.dumps(config.redacted())
        self.assertNotIn(SECRET, shown)
        self.assertIn("https://ack.test", shown)

    def test_redacted_config_drops_the_webhook_path(self) -> None:
        """R2: an n8n webhook path is a bearer credential; a settings dump is not."""
        config = EmitterConfig.from_env({
            "N8N_WEBHOOK_URL": "https://n8n.test/webhook/7f3c-bearer-path",
            "N8N_SUMMARY_WEBHOOK_URL": "https://n8n.test/webhook/9a1b-summary-path",
            "ACK_BASE_URL": "https://ack.test",
        })
        shown = json.dumps(config.redacted())
        self.assertNotIn("7f3c-bearer-path", shown, "the webhook path was printed in full")
        self.assertNotIn("9a1b-summary-path", shown, "the summary webhook path was printed in full")
        self.assertIn("https://n8n.test", shown, "the host should still identify the target")
        self.assertEqual(config.redacted()["webhook_url"], "https://n8n.test/\u2026")

    def test_ack_link_requires_both_url_and_secret(self) -> None:
        self.assertFalse(EmitterConfig(webhook_url="x", ack_base_url="https://a").ack_link_enabled)
        self.assertTrue(EmitterConfig(webhook_url="x", ack_base_url="https://a", ack_signing_secret=SECRET).ack_link_enabled)


class TestPayload(unittest.TestCase):
    def setUp(self) -> None:
        self.config = EmitterConfig(
            webhook_url="https://n8n.test/webhook/x",
            run_id="r1",
            source_id="pool_cam_01",
            source_video="pool_cam_01.mp4",
            ack_base_url="https://ack.test",
            ack_signing_secret=SECRET,
        )

    def test_every_field_the_workflow_reads_is_present(self) -> None:
        payload = build_payload(
            synthetic_event(3), self.config, incident_id="dd-r1-003-01",
            image={"mime": "image/jpeg", "b64": "AAA", "width": 10, "height": 10, "crop": [1, 2, 3, 4]},
            swimmer={"canonical_id": 3, "status": "SUBMERGED_CRITICAL", "box": [512, 288, 576, 352],
                     "confidence": 0.42, "frame_width": 1280, "frame_height": 720, "raw_ids": [12]},
        )
        for key in ("schema_version", "kind", "delivery_id", "event_key", "incident_id", "run_id",
                    "occurred_at", "occurred_at_epoch", "event_type", "state", "severity", "details",
                    "swimmer", "location", "source", "media", "ack"):
            self.assertIn(key, payload)
        self.assertEqual(payload["event_key"], "dd-r1-003-01:CRITICAL_DROWNING_ALARM:1")
        self.assertEqual(payload["severity"], "critical")
        self.assertEqual(payload["state"], "SUBMERGED_CRITICAL")
        self.assertEqual(payload["swimmer"]["box"], [512, 288, 576, 352])
        self.assertEqual(payload["source"]["video"], "pool_cam_01.mp4")
        self.assertEqual(payload["source"]["frame_idx"], 372)
        self.assertEqual(payload["media"]["frame"]["mime"], "image/jpeg")
        self.assertEqual(payload["media"]["clip"], {"path": None, "available": False})
        self.assertEqual(payload["location"]["zone"], "main: lane 3 of 6, deep end")
        self.assertAlmostEqual(payload["location"]["normalized_xy"][0], 544 / 1280, places=3)
        self.assertTrue(payload["ack"]["link"]["url"].startswith("https://ack.test/ack?t="))

    def test_no_image_means_no_photo_rather_than_a_broken_payload(self) -> None:
        payload = build_payload(synthetic_event(3), self.config, incident_id="dd-r1-003-01")
        self.assertIsNone(payload["media"]["frame"])

    def test_a_frame_that_is_not_an_image_returns_none(self) -> None:
        """R1: a stray object is "no image", not an AttributeError on the video thread."""
        for junk in (object(), "a frame", 17, [1, 2, 3], {"shape": None}):
            with self.subTest(junk=repr(junk)[:20]):
                self.assertIsNone(encode_frame_jpeg(junk))

    def test_a_frame_without_opencv_returns_none(self) -> None:
        with mock.patch.dict(sys.modules, {"cv2": None}):
            self.assertIsNone(encode_frame_jpeg(FakeFrame()))

    def test_jpeg_bytes_pass_through_unchanged(self) -> None:
        raw = b"\xff\xd8raw-jpeg-bytes"
        block = encode_frame_jpeg(raw)
        self.assertEqual(block["mime"], "image/jpeg")
        self.assertEqual(base64.b64decode(block["b64"]), raw, "bytes must round-trip, not be re-encoded")
        self.assertIsNone(block["width"])

    def test_a_real_frame_is_cropped_and_encoded(self) -> None:
        """The path that runs on a machine that installed requirements.txt."""
        with mock.patch.dict(sys.modules, {"cv2": FakeCv2()}):
            block = encode_frame_jpeg(FakeFrame(), box=(10, 10, 40, 40))
        self.assertIsNotNone(block)
        self.assertEqual(block["mime"], "image/jpeg")
        self.assertEqual(base64.b64decode(block["b64"]), b"\xff\xd8jpeg")
        self.assertEqual(block["width"], 64)

    def test_a_frame_that_fails_to_encode_returns_none(self) -> None:
        with mock.patch.dict(sys.modules, {"cv2": FakeCv2(ok=False)}):
            self.assertIsNone(encode_frame_jpeg(FakeFrame()))

    def test_warning_severity_maps_from_the_event_catalogue(self) -> None:
        payload = build_payload({"event_type": "SUBMERSION_WARNING", "canonical_id": 3},
                                self.config, incident_id="dd-r1-003-01")
        self.assertEqual(payload["severity"], "warning")

    def test_no_ack_link_when_the_service_is_not_configured(self) -> None:
        config = EmitterConfig(webhook_url="https://n8n.test/x", run_id="r1")
        payload = build_payload(synthetic_event(3), config, incident_id="dd-r1-003-01")
        self.assertIsNone(payload["ack"]["link"])


class TestIncidentIdentity(unittest.TestCase):
    def setUp(self) -> None:
        self.config = EmitterConfig(webhook_url="https://n8n.test/x", run_id="r1")
        self.emitter = emitter_with(self.config, poster=FakePoster([{"ok": True}]))

    def test_a_warning_and_a_critical_are_one_incident(self) -> None:
        warning = self.emitter.build_for_event({"event_type": "SUBMERSION_WARNING", "canonical_id": 3})
        critical = self.emitter.build_for_event({"event_type": "CRITICAL_DROWNING_ALARM", "canonical_id": 3})
        self.assertEqual(warning["incident_id"], critical["incident_id"])
        self.assertEqual(warning["event_key"], "dd-r1-003-01:SUBMERSION_WARNING:1")
        self.assertEqual(critical["event_key"], "dd-r1-003-01:CRITICAL_DROWNING_ALARM:1")
        self.assertEqual(critical["severity"], "critical")

    def test_a_repeated_event_type_gets_a_new_event_key(self) -> None:
        first = self.emitter.build_for_event({"event_type": "SUBMERSION_WARNING", "canonical_id": 3})
        second = self.emitter.build_for_event({"event_type": "SUBMERSION_WARNING", "canonical_id": 3})
        self.assertNotEqual(first["event_key"], second["event_key"])
        self.assertEqual(second["event_key"], "dd-r1-003-01:SUBMERSION_WARNING:2")

    def test_two_swimmers_are_two_incidents(self) -> None:
        a = self.emitter.build_for_event({"event_type": "CRITICAL_DROWNING_ALARM", "canonical_id": 3})
        b = self.emitter.build_for_event({"event_type": "CRITICAL_DROWNING_ALARM", "canonical_id": 7})
        self.assertNotEqual(a["incident_id"], b["incident_id"])

    def test_recovery_closes_the_episode_and_a_new_one_starts_after_it(self) -> None:
        first = self.emitter.build_for_event({"event_type": "CRITICAL_DROWNING_ALARM", "canonical_id": 3})
        recovery = self.emitter.build_for_event({"event_type": "SURFACED_RECOVERY", "canonical_id": 3})
        second = self.emitter.build_for_event({"event_type": "CRITICAL_DROWNING_ALARM", "canonical_id": 3})
        self.assertEqual(recovery["kind"], "surfaced")
        self.assertEqual(recovery["incident_id"], first["incident_id"])
        self.assertNotEqual(second["incident_id"], first["incident_id"])
        self.assertTrue(second["incident_id"].endswith("-02"))

    def test_informational_events_produce_nothing(self) -> None:
        self.assertIsNone(self.emitter.build_for_event({"event_type": "SUBMERSION_START", "canonical_id": 3}))
        self.assertIsNone(self.emitter.build_for_event({"event_type": "BOUNDARY_EXIT", "canonical_id": 3}))


class TestDelivery(unittest.TestCase):
    def test_retries_transient_failures_then_succeeds(self) -> None:
        config = EmitterConfig(webhook_url="https://n8n.test/x", retries=3)
        poster = _Poster(config)
        attempts = {"n": 0}

        def fake_attempt(url, body, payload):
            attempts["n"] += 1
            if attempts["n"] < 3:
                return False, None, {"error": "HTTP 503", "http_status": 503}
            return True, None, {"status": 200, "response": {"ok": True}}

        with mock.patch.object(_Poster, "_attempt", side_effect=fake_attempt), \
                mock.patch.object(incident_emitter.time, "sleep"):
            result = poster.post({"event_key": "k"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["attempts"], 3)

    def test_a_client_error_is_final(self) -> None:
        config = EmitterConfig(webhook_url="https://n8n.test/x", retries=3)
        poster = _Poster(config)
        with mock.patch.object(_Poster, "_attempt",
                               return_value=(False, None, {"error": "HTTP 401", "final": True})):
            result = poster.post({"event_key": "k"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["attempts"], 1)

    def test_the_request_carries_an_idempotency_key_and_the_body(self) -> None:
        config = EmitterConfig(webhook_url="https://n8n.test/webhook/x")
        poster = _Poster(config)
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["request"] = request
            captured["body"] = request.data
            return FakeResponse()

        with mock.patch.object(incident_emitter.urllib.request, "urlopen", side_effect=fake_urlopen):
            result = poster.post({"event_key": "dd-r1-003-01:CRITICAL:1", "incident_id": "dd-r1-003-01"})

        self.assertTrue(result["ok"])
        self.assertEqual(captured["request"].get_header("X-idempotency-key"), "dd-r1-003-01:CRITICAL:1")
        self.assertEqual(json.loads(captured["body"])["incident_id"], "dd-r1-003-01")

    def test_a_failed_delivery_falls_back_to_the_direct_notifier(self) -> None:
        config = EmitterConfig(webhook_url="https://n8n.test/x", retries=1)
        fallback = FakeFallback()
        emitter = emitter_with(config, poster=FakePoster([{"ok": False, "error": "down"}]), fallback=fallback)
        emitter.handle_event(synthetic_event(3))
        emitter.flush(timeout=5)
        emitter.close()
        self.assertEqual(len(fallback.events), 1)
        self.assertEqual(fallback.events[0]["event_type"], "CRITICAL_DROWNING_ALARM")
        self.assertEqual(emitter.stats()["fallbacks"], 1)

    def test_emit_now_reports_the_failure(self) -> None:
        config = EmitterConfig(webhook_url="https://n8n.test/x", retries=1)
        emitter = emitter_with(config, poster=FakePoster([{"ok": False, "error": "down"}]))
        payload = emitter.build_for_event(synthetic_event(3))
        result = emitter.emit_now(payload)
        self.assertFalse(result["ok"])
        self.assertEqual(emitter.stats()["failed"], 1)


class BlockingPoster:
    """A poster that holds the worker inside a request until the test lets go."""

    def __init__(self, release: threading.Event) -> None:
        self.started = threading.Event()
        self.release = release
        self.posts = []

    def post(self, payload, url=None):
        self.started.set()
        self.release.wait(5)
        self.posts.append(payload)
        return {"ok": True}


class TestBackpressure(unittest.TestCase):
    """A queue that fills up must page somebody, not lose the alarm."""

    def test_a_full_queue_falls_back_instead_of_dropping(self) -> None:
        release = threading.Event()
        poster = BlockingPoster(release)
        fallback = FakeFallback()
        config = EmitterConfig(webhook_url="https://n8n.test/x", queue_size=1)
        emitter = IncidentEmitter(config=config, fallback=fallback, poster=poster)

        self.assertTrue(emitter.handle_event(synthetic_event(3)))
        self.assertTrue(poster.started.wait(2), "the worker never started")
        self.assertTrue(emitter.handle_event(synthetic_event(7)), "second event should queue")
        self.assertFalse(emitter.handle_event(synthetic_event(9)), "third event should not queue")

        self.assertEqual(len(fallback.events), 1, "the dropped alert did not reach the fallback")
        self.assertEqual(fallback.events[0]["canonical_id"], 9)
        self.assertEqual(emitter.stats()["dropped"], 1)

        release.set()
        emitter.flush(timeout=5)
        emitter.close()

    def test_a_broken_event_still_reaches_the_fallback(self) -> None:
        fallback = FakeFallback()
        emitter = emitter_with(EmitterConfig(webhook_url="https://n8n.test/x"),
                               poster=FakePoster([{"ok": True}]), fallback=fallback)
        bad = {"event_type": "CRITICAL_DROWNING_ALARM", "canonical_id": "not-a-number"}
        self.assertFalse(emitter.handle_event(bad))
        self.assertEqual(len(fallback.events), 1)
        self.assertEqual(fallback.events[0]["event_type"], "CRITICAL_DROWNING_ALARM")

    def test_close_does_not_leave_a_second_worker_draining_the_queue(self) -> None:
        release = threading.Event()
        poster = BlockingPoster(release)
        emitter = emitter_with(EmitterConfig(webhook_url="https://n8n.test/x"), poster=poster)

        emitter.handle_event(synthetic_event(3))
        self.assertTrue(poster.started.wait(2))
        emitter.close(timeout=0.05)                    # worker is still inside the request
        self.assertIsNotNone(emitter._worker, "close forgot a worker that is still alive")

        emitter._ensure_worker()                       # must not spawn a competitor
        workers = [t for t in threading.enumerate() if t.name == "n8n-incidents"]
        self.assertEqual(len(workers), 1, f"{len(workers)} workers are draining one queue")

        release.set()
        emitter._stop.clear()
        emitter.close(timeout=5)

    def test_close_delivers_the_backlog_instead_of_dropping_it(self) -> None:
        """R3: close() used to set the stop flag first, abandoning the queue."""
        release = threading.Event()
        poster = BlockingPoster(release)
        emitter = emitter_with(EmitterConfig(webhook_url="https://n8n.test/x"), poster=poster)

        for swimmer in range(1, 5):
            self.assertTrue(emitter.handle_event(synthetic_event(swimmer)))
        self.assertTrue(poster.started.wait(2), "the worker never started")

        threading.Timer(0.1, release.set).start()      # let the in-flight request finish
        emitter.close(timeout=10)

        self.assertEqual(len(poster.posts), 4, "the end-of-stream backlog was dropped by close()")
        self.assertEqual(emitter.stats()["pending"], 0)

    def test_flush_waits_for_the_payload_in_flight(self) -> None:
        """R3: flush() used to race a busy flag the worker clears between items."""
        release = threading.Event()
        poster = BlockingPoster(release)
        emitter = emitter_with(EmitterConfig(webhook_url="https://n8n.test/x"), poster=poster)

        emitter.handle_event(synthetic_event(3))
        self.assertTrue(poster.started.wait(2))

        threading.Timer(0.15, release.set).start()
        emitter.flush(timeout=5)

        self.assertEqual(len(poster.posts), 1, "flush returned with a payload still in flight")
        self.assertEqual(emitter.stats()["pending"], 0)
        emitter.close(timeout=5)

    def test_the_video_thread_never_waits_on_the_network(self) -> None:
        """handle_event must return while the worker is stuck in a request."""
        release = threading.Event()
        poster = BlockingPoster(release)
        emitter = emitter_with(EmitterConfig(webhook_url="https://n8n.test/x"), poster=poster)

        started = time.monotonic()
        for swimmer in range(1, 6):
            emitter.handle_event(synthetic_event(swimmer))
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.5, f"handle_event blocked for {elapsed:.2f}s")

        release.set()
        emitter.flush(timeout=5)
        emitter.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
