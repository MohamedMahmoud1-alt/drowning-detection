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
import re
import subprocess
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from support import N8N_DIR

from sim.workflow import SimulatedWorkflow

DEPLOY = N8N_DIR / "deploy"
NODE = shutil.which("node")
PWSH = shutil.which("pwsh") or shutil.which("powershell")


class StubN8n(BaseHTTPRequestHandler):
    """The four endpoints the import script and the smoke test use."""

    workflows: list = []
    webhook_payloads: list = []
    webhook_reply = {"ok": True, "incident_id": "dd-smoke-003-01", "dispatched": True}
    activated: list = []
    #: When set, the list endpoint answers 401, like a wrong or rotated API key.
    unauthorized = False
    #: What the poller posts the button tap to, and how n8n answers it.
    ack_payloads: list = []
    ack_status = 200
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
        if self.path == "/webhook/telegram/ack":
            StubN8n.ack_payloads.append(body)
            return self._send(StubN8n.ack_status, {"ok": StubN8n.ack_status == 200})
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
        StubN8n.ack_payloads = []
        StubN8n.ack_status = 200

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
            "TELEGRAM_BOT_TOKEN": "test-bot-token",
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


class StubTelegram(BaseHTTPRequestHandler):
    """Telegram's two methods the poller uses, so it runs for real in a test."""

    updates: list = []
    calls: list = []
    offsets: list = []

    def _send(self, status: int, body) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:                                   # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        method = self.path.rsplit("/", 1)[-1]
        StubTelegram.calls.append(method)
        if method == "deleteWebhook":
            return self._send(200, {"ok": True, "result": True})
        if method == "getUpdates":
            offset = int(body.get("offset") or 0)
            StubTelegram.offsets.append(offset)
            batch = [u for u in StubTelegram.updates if u["update_id"] >= offset]
            StubTelegram.updates = [u for u in StubTelegram.updates if u["update_id"] < offset]
            return self._send(200, {"ok": True, "result": batch})
        return self._send(404, {"ok": False, "description": "not found"})

    def log_message(self, *args) -> None:
        pass


def a_tap(update_id: int, incident: str = "dd-sim-003-01") -> dict:
    """One button tap, shaped the way Telegram hands it over."""
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cbq-{update_id}",
            "from": {"id": 1001},
            "data": f"ack:{incident}:0123456789abcdef",
            "message": {"message_id": 10, "chat": {"id": 1001}},
        },
    }


@unittest.skipUnless(NODE, "node is not installed")
class TelegramPollerTestCase(unittest.TestCase):
    """The local replacement for the Telegram Trigger node, run against a stub Telegram."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.n8n = ThreadingHTTPServer(("127.0.0.1", 0), StubN8n)
        cls.telegram = ThreadingHTTPServer(("127.0.0.1", 0), StubTelegram)
        for server in (cls.n8n, cls.telegram):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.n8n_url = f"http://127.0.0.1:{cls.n8n.server_address[1]}"
        cls.telegram_url = f"http://127.0.0.1:{cls.telegram.server_address[1]}"

    @classmethod
    def tearDownClass(cls) -> None:
        for server in (cls.n8n, cls.telegram):
            server.shutdown()
            server.server_close()

    def setUp(self) -> None:
        StubN8n.ack_payloads = []
        StubN8n.ack_status = 200
        StubTelegram.updates = []
        StubTelegram.calls = []
        StubTelegram.offsets = []

    def env(self, **overrides: str) -> dict:
        merged = {
            "PATH": os.environ.get("PATH", ""),
            "N8N_URL": self.n8n_url,
            "TELEGRAM_API_BASE": self.telegram_url,
            "TELEGRAM_BOT_TOKEN": "test-bot-token",
            "TELEGRAM_POLL_TIMEOUT_SEC": "1",
        }
        merged.update(overrides)
        return merged

    def run_poll(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [NODE, str(DEPLOY / "telegram-poll.mjs"), *args],
            capture_output=True, text=True, timeout=60, env=self.env(**env), cwd=str(DEPLOY),
        )

    def test_a_tap_reaches_n8n_and_the_webhook_is_cleared_first(self) -> None:
        StubTelegram.updates = [a_tap(41)]
        result = self.run_poll("--once")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(StubTelegram.calls[0], "deleteWebhook",
                         "getUpdates is refused while a webhook is set, so it has to go first")
        self.assertEqual(len(StubN8n.ack_payloads), 1)
        self.assertEqual(StubN8n.ack_payloads[0]["callback_query"]["data"], "ack:dd-sim-003-01:0123456789abcdef")

    def test_a_batch_is_forwarded_in_order(self) -> None:
        StubTelegram.updates = [a_tap(51), a_tap(52, "dd-sim-007-01")]
        result = self.run_poll("--once")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual([p["update_id"] for p in StubN8n.ack_payloads], [51, 52])

    def test_a_tap_n8n_refused_is_not_confirmed_to_telegram(self) -> None:
        """The offset is what tells Telegram to forget an update. Advancing it on a
        failure would lose the acknowledgement silently, which is the one thing
        this process exists to prevent."""
        StubN8n.ack_status = 500
        StubTelegram.updates = [a_tap(61)]
        result = self.run_poll("--once")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(len(StubN8n.ack_payloads), 1, "it should have tried")
        self.assertIn("stays queued in Telegram", result.stdout)

    def test_it_keeps_retrying_while_n8n_is_down_instead_of_moving_on(self) -> None:
        StubN8n.ack_status = 503
        StubTelegram.updates = [a_tap(71)]
        process = subprocess.Popen(
            [NODE, str(DEPLOY / "telegram-poll.mjs")],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            env=self.env(), cwd=str(DEPLOY),
        )
        try:
            deadline = time.time() + 15
            while time.time() < deadline and len(StubN8n.ack_payloads) < 2:
                time.sleep(0.1)
            self.assertGreaterEqual(len(StubN8n.ack_payloads), 2, "it stopped retrying")
            self.assertEqual(set(StubTelegram.offsets), {0},
                             "the offset advanced past an undelivered tap")
        finally:
            process.terminate()
            process.wait(timeout=10)

    def test_updates_that_are_not_taps_are_skipped(self) -> None:
        StubTelegram.updates = [{"update_id": 81, "message": {"text": "hi", "chat": {"id": 1001}}}]
        result = self.run_poll("--once")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(StubN8n.ack_payloads, [])

    def test_it_refuses_to_start_without_a_bot_token(self) -> None:
        result = self.run_poll("--once", TELEGRAM_BOT_TOKEN="")
        self.assertEqual(result.returncode, 1)
        self.assertIn("TELEGRAM_BOT_TOKEN", result.stderr)
        self.assertEqual(StubTelegram.calls, [], "it should not call Telegram at all")


class LocalHostingTestCase(unittest.TestCase):
    """The kit has to work on a laptop with no public address. These pin the pieces."""

    def test_the_workflow_no_longer_depends_on_telegram_calling_us(self) -> None:
        workflow = json.loads((N8N_DIR / "workflows" / "drowning-incident-alert.json").read_text())
        triggers = [n for n in workflow["nodes"] if "telegramTrigger" in n["type"]]
        self.assertEqual(triggers, [], "a Telegram Trigger node sets a webhook and needs a public URL")
        entry = [n for n in workflow["nodes"] if n["name"] == "Telegram: ACK callback"][0]
        self.assertEqual(entry["type"], "n8n-nodes-base.webhook")
        self.assertEqual(entry["parameters"]["path"], "telegram/ack")
        self.assertEqual(entry["parameters"]["httpMethod"], "POST")

    def test_the_poller_and_the_workflow_agree_on_the_path(self) -> None:
        """Two files, one string. If they drift, every tap 404s and nobody finds out
        until a real incident."""
        workflow = json.loads((N8N_DIR / "workflows" / "drowning-incident-alert.json").read_text())
        entry = [n for n in workflow["nodes"] if n["name"] == "Telegram: ACK callback"][0]
        poller = (DEPLOY / "telegram-poll.mjs").read_text()
        default = re.search(r"ACK_WEBHOOK_PATH\s*\|\|\s*'([^']+)'", poller)
        self.assertIsNotNone(default, "the poller has no default ACK path")
        self.assertEqual(default.group(1), entry["parameters"]["path"])

    def test_the_verify_node_accepts_a_webhook_body(self) -> None:
        workflow = json.loads((N8N_DIR / "workflows" / "drowning-incident-alert.json").read_text())
        code = [n for n in workflow["nodes"] if n["name"] == "Verify callback"][0]["parameters"]["jsCode"]
        self.assertIn("raw.body", code, "a webhook node wraps the update in body")

    def test_compose_runs_the_poller_and_keeps_the_port_on_loopback(self) -> None:
        compose = (DEPLOY / "docker-compose.yml").read_text()
        self.assertIn("poller:", compose)
        self.assertIn("telegram-poll.mjs", compose)
        self.assertIn("127.0.0.1:", compose, "n8n must not listen on every interface on a laptop")
        self.assertNotIn('"${N8N_PORT:-5678}:5678"', compose)

    def test_the_template_declares_what_the_poller_needs(self) -> None:
        template = (DEPLOY / "env.template").read_text()
        self.assertIn("TELEGRAM_BOT_TOKEN=", template)
        self.assertIn("ACK_WEBHOOK_PATH=telegram/ack", template)

    def test_the_readme_explains_the_local_path(self) -> None:
        readme = (DEPLOY / "README.md").read_text()
        self.assertIn("telegram-poll.mjs", readme)
        self.assertIn("no public url", readme.lower())


FAKE_DOCKER = """#!/usr/bin/env python3
import os, sys
state = os.path.join(os.path.dirname(os.path.abspath(__file__)), "started")
args = sys.argv[1:]
if args[:1] == ["version"]:
    print("24.0.7")
elif args[:1] == ["compose"]:
    rest = args[1:]
    if rest[:1] == ["version"]:
        print("Docker Compose version v2.24.5")
    elif rest[:1] == ["ps"]:
        if os.path.exists(state):
            print("container123")
    elif rest[:1] == ["up"]:
        print("[fake docker] starting postgres, n8n, poller")
        open(state, "w").close()
    elif rest[:1] == ["logs"]:
        print("[fake docker] n8n log line")
else:
    print("[fake docker] " + " ".join(args))
"""


@unittest.skipUnless(NODE and PWSH and os.name == "posix",
                     "needs PowerShell and node on a POSIX host")
class WindowsUpScriptTestCase(unittest.TestCase):
    """up.ps1, run for real. It is the script the person operating this will use,
    and it cannot be exercised on the machine that wrote it any other way."""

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
        import shutil as _shutil
        import tempfile

        StubN8n.workflows = []
        StubN8n.activated = []
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="deploy-win-"))
        self.addCleanup(_shutil.rmtree, self.tmp, True)
        _shutil.copytree(N8N_DIR, self.tmp / "n8n")
        self.deploy = self.tmp / "n8n" / "deploy"
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        fake = self.bin / "docker"
        fake.write_text(FAKE_DOCKER)
        fake.chmod(0o755)

    def write_env(self, **overrides: str) -> None:
        values = {
            "LIFEGUARD_CHAT_ID": "1001",
            "SUPERVISOR_CHAT_ID": "2002",
            "SUPERVISOR_EMAIL": "supervisor@example.org",
            "ACK_SIGNING_SECRET": "simulation-ack-secret-32-bytes-min",
            "N8N_ENCRYPTION_KEY": "0" * 64,
            "TELEGRAM_BOT_TOKEN": "test-bot-token",
            "N8N_API_KEY": "test-api-key",
            "N8N_PORT": str(self.port),
            "N8N_URL": self.base,
            "N8N_WAIT_SEC": "10",
        }
        values.update(overrides)
        body = chr(10).join(f"{k}={v}" for k, v in values.items()) + chr(10)
        (self.deploy / ".env").write_text(body)

    def run_ps(self, path_prefix: str | None = None) -> subprocess.CompletedProcess:
        env = {
            "PATH": f"{path_prefix}{os.pathsep}{os.environ.get('PATH', '')}" if path_prefix else os.environ.get("PATH", ""),
            "HOME": str(self.tmp),
        }
        return subprocess.run(
            [PWSH, "-NoProfile", "-File", str(self.deploy / "up.ps1")],
            capture_output=True, text=True, timeout=120, env=env, cwd=str(self.deploy),
        )

    def test_it_starts_imports_and_says_what_is_left(self) -> None:
        self.write_env()
        result = self.run_ps(str(self.bin))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("docker compose", result.stdout)
        self.assertIn("created:", result.stdout)
        self.assertIn("ack webhook", result.stdout)
        self.assertIn("poller is running", result.stdout)

    def test_a_second_run_leaves_the_stack_alone(self) -> None:
        self.write_env()
        self.run_ps(str(self.bin))
        result = self.run_ps(str(self.bin))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("already running", result.stdout)

    def test_it_refuses_to_start_with_an_empty_required_value(self) -> None:
        self.write_env(LIFEGUARD_CHAT_ID="", TELEGRAM_BOT_TOKEN="")
        result = self.run_ps(str(self.bin))
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("still empty", result.stdout)
        self.assertIn("LIFEGUARD_CHAT_ID", result.stdout)
        self.assertIn("TELEGRAM_BOT_TOKEN", result.stdout)
        self.assertNotIn("Starting n8n", result.stdout)

    def test_first_run_writes_env_and_stops(self) -> None:
        result = self.run_ps(str(self.bin))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("Wrote deploy", result.stdout)
        self.assertTrue((self.deploy / ".env").exists())

    def test_it_says_so_when_docker_is_not_running(self) -> None:
        self.write_env()
        result = self.run_ps(None)                       # no fake docker on PATH
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("Docker Desktop", result.stdout)

    def test_the_windows_script_checks_what_the_shell_one_checks(self) -> None:
        """They are two files; a check added to one and forgotten in the other is
        the kind of drift nobody notices until the install half-works."""
        ps1 = (DEPLOY / "up.ps1").read_text()
        for key in ("LIFEGUARD_CHAT_ID", "SUPERVISOR_CHAT_ID", "SUPERVISOR_EMAIL",
                    "ACK_SIGNING_SECRET", "N8N_ENCRYPTION_KEY", "TELEGRAM_BOT_TOKEN"):
            self.assertIn(key, ps1, f"up.ps1 does not check {key}")
        for step in ("docker compose up -d", "healthz", "import-workflow.mjs", "N8N_PORT=5679"):
            self.assertIn(step, ps1, f"up.ps1 does not do {step}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
