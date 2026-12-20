"""The ACK endpoint over real HTTP: no consume on GET, one consume on POST.

This is the WhatsApp adapter's path, tested through sockets rather than by
calling methods, because the properties that matter here are HTTP properties:
a preview fetch must not spend the token, a second POST must not overwrite the
first acknowledgement, and a failed forward must give the token back.
"""
from __future__ import annotations

import io
import json
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from support import SECRET

from ack_service.server import AckService, Config, make_handler
from ack_service.store import TokenStore
from ack_tokens import issue_token

INCIDENT = "dd-r1-003-01"


class FakeN8n(BaseHTTPRequestHandler):
    """Stands in for the workflow's ACK webhook."""

    received: list = []
    status = 200
    body = {"ok": True, "response_sec": 6.2}

    def do_POST(self) -> None:                                  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        FakeN8n.received.append({"body": payload, "token": self.headers.get("X-Ack-Service-Token")})
        raw = json.dumps(FakeN8n.body).encode()
        self.send_response(FakeN8n.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args) -> None:
        pass


class AckServerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        FakeN8n.received = []
        FakeN8n.status = 200
        FakeN8n.body = {"ok": True, "response_sec": 6.2}

        self.n8n = ThreadingHTTPServer(("127.0.0.1", 0), FakeN8n)
        threading.Thread(target=self.n8n.serve_forever, daemon=True).start()
        n8n_url = f"http://127.0.0.1:{self.n8n.server_address[1]}/webhook/drowning/ack"

        env = {
            "ACK_SIGNING_SECRET": SECRET,
            "N8N_ACK_WEBHOOK_URL": n8n_url,
            "ACK_SERVICE_TOKEN": "service-token-for-tests",
            "ACK_STORE_PATH": ":memory:",
        }
        with mock.patch.dict(os.environ, env):
            self.config = Config()
        self.store = TokenStore(":memory:")
        service = AckService(self.config, self.store)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service, self.config))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        # The service logs the method, path and status (never the query string,
        # which carries the token). Keep that noise out of the test output.
        self._stderr = mock.patch.object(sys, "stderr", io.StringIO())
        self._stderr.start()

    def tearDown(self) -> None:
        self._stderr.stop()
        for server in (self.server, self.n8n):
            server.shutdown()
            server.server_close()
        self.store.close()

    # -- helpers -----------------------------------------------------------
    def token(self, **kwargs):
        params = {"issued_at": time.time() - 30, "ttl_sec": 3600}
        params.update(kwargs)
        return issue_token(SECRET, params.pop("incident_id", INCIDENT), **params)

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=10) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    def post(self, token):
        data = urllib.parse.urlencode({"t": token}).encode()
        request = urllib.request.Request(self.base + "/ack", data=data, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    # -- tests -------------------------------------------------------------
    def test_health(self) -> None:
        status, body = self.get("/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True})

    def test_a_preview_fetch_does_not_spend_the_token(self) -> None:
        token = self.token()
        status, body = self.get(f"/ack?t={token}")
        self.assertEqual(status, 200)
        self.assertIn("I am responding", body)
        self.assertEqual(FakeN8n.received, [], "a GET must not acknowledge anything")
        self.assertIsNone(self.store.first_ack(INCIDENT))

    def test_the_first_press_acknowledges_and_forwards(self) -> None:
        token = self.token()
        status, body = self.post(token)
        self.assertEqual(status, 200)
        self.assertIn("Acknowledged", body)
        self.assertIn("6.2s", body)
        self.assertEqual(len(FakeN8n.received), 1)
        forwarded = FakeN8n.received[0]
        self.assertEqual(forwarded["body"]["incident_id"], INCIDENT)
        self.assertEqual(forwarded["body"]["source"], "whatsapp_link")
        self.assertEqual(forwarded["token"], "service-token-for-tests")
        self.assertIsNotNone(self.store.first_ack(INCIDENT))

    def test_the_second_press_changes_nothing(self) -> None:
        token = self.token()
        self.post(token)
        status, body = self.post(token)
        self.assertEqual(status, 200)
        self.assertIn("already been used", body)
        self.assertEqual(len(FakeN8n.received), 1, "the workflow must not be told twice")

    def test_a_token_for_another_incident_is_a_different_incident(self) -> None:
        """The incident id comes from the token, so a token cannot name a second one."""
        token = self.token(incident_id="dd-r1-007-02")
        self.post(token)
        self.assertEqual(FakeN8n.received[0]["body"]["incident_id"], "dd-r1-007-02")
        self.assertIsNone(self.store.first_ack(INCIDENT))

    def test_a_tampered_token_is_refused(self) -> None:
        token = self.token()
        version, body, sig = token.split(".")
        status, html = self.post(f"{version}.{body}.{'0' * 43}")
        self.assertEqual(status, 400)
        self.assertEqual(FakeN8n.received, [])

    def test_an_expired_token_is_refused(self) -> None:
        token = self.token(issued_at=time.time() - 7200, ttl_sec=3600)
        status, html = self.post(token)
        self.assertEqual(status, 410)
        self.assertIn("expired", html.lower())
        self.assertEqual(FakeN8n.received, [])

    def test_a_failed_forward_gives_the_token_back(self) -> None:
        FakeN8n.status = 500
        FakeN8n.body = {"error": "workflow down"}
        token = self.token()
        status, body = self.post(token)
        # A 5xx from the workflow is an HTTPError, so the forward failed, the claim
        # was released, and the lifeguard is asked to press again.
        self.assertEqual(status, 503)
        self.assertIn("Press the link again", body)
        self.assertIsNone(self.store.first_ack(INCIDENT))
        FakeN8n.status = 200
        FakeN8n.body = {"ok": True, "response_sec": 9.9}
        status, body = self.post(token)
        self.assertEqual(status, 200)
        self.assertIn("9.9s", body)


if __name__ == "__main__":
    unittest.main(verbosity=2)
