"""The deploy scripts, run against a stub n8n.

He runs these blind, on his own laptop, against a real n8n that nobody here can
reach. So the two scripts are exercised against a stub that answers the same
endpoints, and the smoke payload is fed back through the workflow's own
validation to prove the thing it posts is the thing the workflow accepts.
"""
from __future__ import annotations

import json
import os
import pathlib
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
    #: When set, the list endpoint answers 401, like a wrong or rotated API key.
    unauthorized = False
    #: When set, a create carrying node keys n8n does not know is rejected once.
    reject_full_bodies = 0
    rejected_bodies: list = []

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
            if StubN8n.unauthorized:
                return self._send(401, {"message": "unauthorized"})
            return self._send(200, {"data": StubN8n.workflows, "nextCursor": None})
        return self._send(404, {"message": "not found"})

    def do_POST(self) -> None:                                   # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")

        if self.path == "/api/v1/workflows":
            if StubN8n.reject_full_bodies > 0 and any("webhookId" in n for n in body.get("nodes", [])):
                StubN8n.reject_full_bodies -= 1
                StubN8n.rejected_bodies.append(body)
                return self._send(400, {"message": "request/body/nodes/0 must NOT have additional properties"})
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
        StubN8n.unauthorized = False
        StubN8n.reject_full_bodies = 0
        StubN8n.rejected_bodies = []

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
        try:
            import yaml
        except ImportError:                    # PyYAML is not in requirements.txt
            self.skipTest("PyYAML is not installed; this static check needs a YAML parser")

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

    # -- the failures a stranger will hit -----------------------------------
    def test_import_reports_a_rejected_api_key(self) -> None:
        StubN8n.unauthorized = True
        result = self.run_node("import-workflow.mjs")
        self.assertEqual(result.returncode, 1)
        self.assertIn("rejected the API key", result.stderr)
        self.assertIn("Settings -> n8n API", result.stderr)

    def test_import_retries_without_node_extras_when_the_api_rejects_them(self) -> None:
        """A version that refuses `webhookId` must not stop the import."""
        StubN8n.reject_full_bodies = 1
        result = self.run_node("import-workflow.mjs")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("after stripping node extras", result.stdout)
        self.assertEqual(StubN8n.activated, ["wf-new"])
        retried = StubN8n.rejected_bodies and result
        self.assertTrue(retried)


@unittest.skipUnless(NODE, "node is not installed")
class UpScriptTestCase(unittest.TestCase):
    """up.sh, run for real in a throwaway copy of integrations/n8n."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), StubN8n)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        import shutil
        import tempfile

        StubN8n.workflows = []
        StubN8n.activated = []
        StubN8n.unauthorized = False
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="deploy-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.deploy = self.tmp / "n8n" / "deploy"
        shutil.copytree(N8N_DIR, self.tmp / "n8n")

    def write_env(self, **overrides: str) -> None:
        values = {
            "LIFEGUARD_CHAT_ID": "1001",
            "SUPERVISOR_CHAT_ID": "2002",
            "SUPERVISOR_EMAIL": "supervisor@example.org",
            "ACK_SIGNING_SECRET": "simulation-ack-secret-32-bytes-min",
            "N8N_ENCRYPTION_KEY": "0" * 64,
            "N8N_API_KEY": "test-api-key",
            "N8N_PORT": str(self.port),
            "N8N_WAIT_SEC": "10",
        }
        values.update(overrides)
        (self.deploy / ".env").write_text(
            "\n".join(f"{k}={v}" for k, v in values.items()) + "\n"
        )

    def run_up(self, *args: str) -> subprocess.CompletedProcess:
        env = {"PATH": os.environ.get("PATH", ""), "N8N_URL": self.base, "HOME": str(self.tmp)}
        return subprocess.run(
            ["bash", str(self.deploy / "up.sh"), *args],
            capture_output=True, text=True, timeout=120, env=env, cwd=str(self.deploy),
        )

    def test_first_run_writes_env_and_stops(self) -> None:
        result = self.run_up()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Wrote deploy/.env", result.stdout)
        self.assertTrue((self.deploy / ".env").exists())
        self.assertIn("LIFEGUARD_CHAT_ID", result.stdout)

    def test_it_refuses_to_start_with_an_empty_required_value(self) -> None:
        self.write_env(LIFEGUARD_CHAT_ID="", SUPERVISOR_EMAIL="")
        result = self.run_up()
        self.assertEqual(result.returncode, 1)
        self.assertIn("still empty", result.stderr)
        self.assertIn("LIFEGUARD_CHAT_ID", result.stderr)
        self.assertIn("SUPERVISOR_EMAIL", result.stderr)
        self.assertNotIn("Starting n8n", result.stdout)

    def test_it_refuses_a_port_that_is_already_taken(self) -> None:
        import socket

        holder = socket.socket()
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        self.addCleanup(holder.close)
        self.write_env(N8N_PORT=str(holder.getsockname()[1]))
        result = self.run_up("--npx")
        self.assertEqual(result.returncode, 1)
        self.assertIn("already in use", result.stderr)
        self.assertIn("N8N_PORT=5679", result.stderr)

    def test_a_second_run_leaves_a_running_instance_alone_and_imports(self) -> None:
        """The npx path must not start a second n8n when one is already up."""
        self.write_env()
        (self.deploy / "n8n.pid").write_text(str(os.getpid()))     # a live process
        result = self.run_up("--npx")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already running", result.stdout)
        self.assertNotIn("Starting n8n with npx", result.stdout)
        self.assertIn("created:", result.stdout)                   # the import still ran
        self.assertEqual(StubN8n.activated, ["wf-new"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
