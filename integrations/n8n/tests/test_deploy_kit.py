"""The deploy scripts, run against a stub n8n.

He runs these blind, on his own laptop, against a real n8n that nobody here can
reach. So the two scripts are exercised against a stub that answers the same
endpoints, and the smoke payload is fed back through the workflow's own
validation to prove the thing it posts is the thing the workflow accepts.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from support import N8N_DIR

from sim.workflow import SimulatedWorkflow

DEPLOY = N8N_DIR / "deploy"
NODE = shutil.which("node")


class StubN8n(BaseHTTPRequestHandler):
    """The four endpoints the import script and the smoke test use."""

    workflows: list = []
    webhook_payloads: list = []
    webhook_reply = {"ok": True, "incident_id": "dd-smoke-003-01", "dispatched": True}
    activated: list = []

    def _send(self, status: int, body) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:                                    # noqa: N802
        if self.path == "/healthz":
            return self._send(200, {"status": "ok"})
        if self.path.startswith("/api/v1/workflows"):
            return self._send(200, {"data": StubN8n.workflows, "nextCursor": None})
        return self._send(404, {"message": "not found"})

    def do_POST(self) -> None:                                   # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")

        if self.path == "/api/v1/workflows":
            workflow = {"id": "wf-new", "name": body.get("name"), "active": False}
            StubN8n.workflows.append(workflow)
            return self._send(200, workflow)
        if self.path.endswith("/activate"):
            workflow_id = self.path.split("/")[-2]
            StubN8n.activated.append(workflow_id)
            return self._send(200, {"id": workflow_id, "active": True})
        if self.path == "/webhook/drowning/incident":
            StubN8n.webhook_payloads.append(body)
            return self._send(202, StubN8n.webhook_reply)
        return self._send(404, {"message": "not found"})

    def do_PUT(self) -> None:                                    # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        workflow_id = self.path.rsplit("/", 1)[-1]
        return self._send(200, {"id": workflow_id, "name": body.get("name"), "active": False})

    def log_message(self, *args) -> None:
        pass


@unittest.skipUnless(NODE, "node is not installed")
class DeployKitTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), StubN8n)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        StubN8n.workflows = []
        StubN8n.webhook_payloads = []
        StubN8n.activated = []
        StubN8n.webhook_reply = {"ok": True, "incident_id": "dd-smoke-003-01", "dispatched": True}

    def run_node(self, script: str, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        merged = {
            "PATH": os.environ.get("PATH", ""),
            "N8N_URL": self.base,
            "N8N_API_KEY": "test-api-key",
            "N8N_WEBHOOK_URL": f"{self.base}/webhook/drowning/incident",
            "ESCALATION_WINDOW_SEC": "15",
        }
        merged.update(env or {})
        return subprocess.run(
            [NODE, str(DEPLOY / script), *args],
            capture_output=True, text=True, timeout=90, env=merged, cwd=str(DEPLOY),
        )

    # -- import -------------------------------------------------------------
    def test_import_creates_and_activates_the_workflow(self) -> None:
        result = self.run_node("import-workflow.mjs")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("created:", result.stdout)
        self.assertIn("active:   yes", result.stdout)
        self.assertIn("/webhook/drowning/incident", result.stdout)
        self.assertEqual(StubN8n.activated, ["wf-new"])
        # It prints what still needs a credential.
        for credential in ("Postgres (drowning-ledger)", "Google Sheets (drowning-sheets)",
                           "Telegram (drowning-bot)", "Gmail (drowning-mail)"):
            self.assertIn(credential, result.stdout)

    def test_import_updates_an_existing_workflow_instead_of_duplicating_it(self) -> None:
        StubN8n.workflows = [{"id": "wf-existing", "name": "Drowning incident response", "active": True}]
        result = self.run_node("import-workflow.mjs")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("updated:  workflow wf-existing", result.stdout)
        self.assertEqual(StubN8n.activated, ["wf-existing"])
        self.assertEqual(len(StubN8n.workflows), 1, "a second workflow was created")

    def test_import_dry_run_touches_nothing(self) -> None:
        result = self.run_node("import-workflow.mjs", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("dry run", result.stdout)
        self.assertEqual(StubN8n.workflows, [])
        self.assertEqual(StubN8n.activated, [])

    def test_import_without_any_auth_says_exactly_what_to_do(self) -> None:
        result = self.run_node("import-workflow.mjs", env={"N8N_API_KEY": ""})
        self.assertEqual(result.returncode, 1)
        self.assertIn("N8N_API_KEY", result.stderr)
        self.assertIn("Settings -> n8n API", result.stderr)

    def test_import_reports_an_unreachable_n8n(self) -> None:
        result = self.run_node("import-workflow.mjs", env={"N8N_URL": "http://127.0.0.1:9"})
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot reach n8n", result.stderr)

    # -- smoke test ---------------------------------------------------------
    def test_smoke_payload_is_one_the_workflow_accepts(self) -> None:
        result = self.run_node("smoke-test.mjs")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(StubN8n.webhook_payloads), 1)

        payload = StubN8n.webhook_payloads[0]
        self.assertIsNone(SimulatedWorkflow.validate(payload),
                          "the smoke payload would be rejected by the workflow")
        self.assertEqual(payload["kind"], "incident")
        self.assertEqual(payload["severity"], "critical")
        self.assertEqual(payload["swimmer"]["canonical_id"], 3)
        self.assertTrue(payload["media"]["frame"]["b64"], "the smoke test sends no image")
        self.assertIn("lane 3", payload["location"]["zone"])

        # And the workflow's own ingest accepts it end to end.
        from support import make_workflow
        workflow = make_workflow()
        self.assertEqual(workflow.ingest(payload).status, "CREATED")

    def test_smoke_test_explains_what_to_expect_on_the_phone(self) -> None:
        result = self.run_node("smoke-test.mjs")
        for phrase in ("Telegram photo", "Google Sheet", "closing report", "ESCALATION"):
            self.assertIn(phrase, result.stdout)

    def test_smoke_test_handles_the_duplicate_answer(self) -> None:
        StubN8n.webhook_reply = {"ok": True, "duplicate": True}
        result = self.run_node("smoke-test.mjs")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("duplicate delivery", result.stdout)

    def test_smoke_test_no_image_flag(self) -> None:
        result = self.run_node("smoke-test.mjs", "--no-image")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(StubN8n.webhook_payloads[0]["media"]["frame"])

    def test_smoke_test_explains_a_404(self) -> None:
        result = self.run_node("smoke-test.mjs", env={"N8N_WEBHOOK_URL": f"{self.base}/nope"})
        self.assertEqual(result.returncode, 1)
        self.assertIn("is the workflow active?", result.stderr)

    # -- static checks ------------------------------------------------------
    def test_the_compose_file_and_the_template_agree(self) -> None:
        import yaml

        compose = yaml.safe_load((DEPLOY / "docker-compose.yml").read_text())
        template = (DEPLOY / "env.template").read_text()
        declared = set()
        for line in template.splitlines():
            if "=" in line and not line.strip().startswith("#"):
                declared.add(line.split("=", 1)[0].strip())
        for service in ("postgres", "n8n"):
            self.assertIn(service, compose["services"])
        # Every variable the compose file substitutes must be declared in the template.
        import re
        for used in re.findall(r"\$\{([A-Z0-9_]+)", (DEPLOY / "docker-compose.yml").read_text()):
            self.assertIn(used, declared, f"{used} is used by compose but missing from env.template")
        for required in ("ESCALATION_WINDOW_SEC=15", "ACK_SIGNING_SECRET=", "LIFEGUARD_CHAT_ID="):
            self.assertIn(required, template)


if __name__ == "__main__":
    unittest.main(verbosity=2)
