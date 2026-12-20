"""Checks on the committed workflow JSON itself.

The simulation proves the logic; it cannot prove the artifact. These tests read
``workflows/drowning-incident-alert.json`` and assert the properties the design
depends on: the six steps are present and wired, no credential is embedded,
every expression points at a node that exists, and the concurrency and
idempotency rules are in the SQL rather than in a comment.
"""
from __future__ import annotations

import json
import re
import unittest

from support import N8N_DIR

WORKFLOW = N8N_DIR / "workflows" / "drowning-incident-alert.json"
REF = re.compile(r"\$\('([^']+)'\)")


class WorkflowArtifactTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.raw = WORKFLOW.read_text()
        cls.workflow = json.loads(cls.raw)
        cls.nodes = cls.workflow["nodes"]
        cls.by_name = {n["name"]: n for n in cls.nodes}
        cls.connections = cls.workflow["connections"]

    # -- structure ---------------------------------------------------------
    def test_it_is_a_workflow_document(self) -> None:
        for key in ("name", "nodes", "connections", "settings", "active"):
            self.assertIn(key, self.workflow)
        self.assertFalse(self.workflow["active"], "a committed workflow must not be active on import")
        self.assertEqual(self.workflow["settings"]["executionOrder"], "v1")

    def test_node_names_and_ids_are_unique(self) -> None:
        names = [n["name"] for n in self.nodes]
        self.assertEqual(len(names), len(set(names)))
        ids = [n["id"] for n in self.nodes]
        self.assertEqual(len(ids), len(set(ids)))

    def test_every_connection_points_at_a_real_node(self) -> None:
        for source, entry in self.connections.items():
            self.assertIn(source, self.by_name)
            for output in entry["main"]:
                for link in output:
                    self.assertIn(link["node"], self.by_name, f"{source} -> {link['node']}")

    def test_every_node_reference_resolves(self) -> None:
        for node in self.nodes:
            for reference in REF.findall(json.dumps(node)):
                self.assertIn(reference, self.by_name, f"{node['name']} references {reference}")

    # -- no credentials in the artifact ------------------------------------
    def test_no_credential_material_is_embedded(self) -> None:
        self.assertNotIn('"credentials"', self.raw)
        for forbidden in ("xoxb-", "sk-", "bot_token", "apiKey\":", "BEGIN PRIVATE KEY"):
            self.assertNotIn(forbidden, self.raw)

    def test_every_node_that_needs_a_credential_says_which(self) -> None:
        needs = {"postgres", "googleSheets", "telegram", "telegramTrigger", "gmail", "httpRequest"}
        for node in self.nodes:
            kind = node["type"].split(".")[-1]
            if kind not in needs:
                continue
            notes = node.get("notes", "")
            self.assertIn("credential:", notes, f"{node['name']} does not name its credential")

    # -- the six steps -----------------------------------------------------
    def test_the_six_steps_are_present_and_wired(self) -> None:
        steps = {
            "1 webhook in": "Webhook: incident in",
            "2 sheet log": "Sheets: append OPEN",
            "3 lifeguard alert": "Telegram: send alert",
            "4 escalation": "Telegram: escalate supervisor",
            "5 ack close": "Sheets: close row",
            "6 video summary": "Gmail: run summary",
        }
        for label, name in steps.items():
            self.assertIn(name, self.by_name, f"missing step {label}")

        path = [
            ("Webhook: incident in", "Normalize incident"),
            ("Normalize incident", "Valid?"),
            ("Ledger: claim event", "Event is new?"),
            ("Ledger: upsert incident", "Decide dispatch"),
            ("Decide dispatch", "Needs an alert?"),
            ("Ledger: stamp dispatch", "Prepare alert media"),
            ("Prepare alert media", "Channel switch"),
            ("Telegram: send alert", "Alert delivered?"),
            ("Alert delivered?", "Ledger: alert sent"),
            ("Ledger: alert sent", "Wait: escalation window"),
            ("Wait: escalation window", "Sheets: read incident"),
            ("Sheets: read incident", "Sheet not closed?"),
            ("Sheet not closed?", "Ledger: claim escalation"),
            ("Ledger: claim escalation", "Escalation claimed?"),
            ("Escalation claimed?", "Escalation message"),
            ("Escalation message", "Telegram: escalate supervisor"),
            ("Telegram: escalate supervisor", "Gmail: escalate"),
            ("Telegram: ACK callback", "Verify callback"),
            ("Verify callback", "Callback valid?"),
            ("Callback valid?", "Ledger: claim ack"),
            ("Ledger: claim ack", "Ack accepted?"),
            ("Ack accepted?", "Telegram: answer callback"),
            ("Telegram: answer callback", "Gemini: incident summary"),
            ("Summary text", "Sheet row: closed"),
            ("Sheet row: closed", "Sheets: close row"),
            ("Sheets: close row", "Gmail: closing report"),
        ]
        for source, target in path:
            targets = [
                link["node"]
                for output in self.connections.get(source, {}).get("main", [])
                for link in output
            ]
            self.assertIn(target, targets, f"{source} -> {target} is not wired")

    # -- the rules the brief asks to get right -----------------------------
    def test_dedupe_is_a_database_constraint(self) -> None:
        query = self.by_name["Ledger: claim event"]["parameters"]["query"]
        self.assertIn("ON CONFLICT (event_key) DO NOTHING", query)
        self.assertIn("dd_incident_events", query)

    def test_the_escalation_window_starts_at_dispatch(self) -> None:
        stamp = self.by_name["Ledger: stamp dispatch"]["parameters"]["query"]
        self.assertIn("dispatched_at = now()", stamp)
        self.assertIn("escalate_due_at = now() +", stamp)
        self.assertIn("dispatched_at IS NULL", stamp)
        wait = self.by_name["Wait: escalation window"]["parameters"]
        self.assertEqual(wait["unit"], "seconds")
        self.assertIn("escalation_window_sec", wait["amount"],
                      "the Wait must read the configured window, not a literal")

    def test_the_window_is_configured_in_one_place(self) -> None:
        sources = [
            node["name"] for node in self.nodes
            if node["type"] != "n8n-nodes-base.stickyNote" and "ESCALATION_WINDOW_SEC" in json.dumps(node)
        ]
        self.assertEqual(sources, ["Decide dispatch"], f"the window is read in {sources}")

    def test_escalation_is_claimed_once(self) -> None:
        for name in ("Ledger: claim escalation", "Ledger: force escalation",
                     "Ledger: claim due incidents", "Ledger: claim ack"):
            query = self.by_name[name]["parameters"]["query"]
            self.assertIn("UPDATE dd_incidents", query, name)
            self.assertIn("RETURNING", query, name)
        self.assertIn("acked_at IS NULL", self.by_name["Ledger: claim ack"]["parameters"]["query"])
        self.assertIn("acked_at IS NULL", self.by_name["Ledger: claim escalation"]["parameters"]["query"])

    def test_sheet_writes_match_on_incident_id(self) -> None:
        for name, node in self.by_name.items():
            if node["type"].endswith("googleSheets") and node["parameters"].get("operation") == "update":
                self.assertEqual(node["parameters"]["columns"]["matchingColumns"], ["incident_id"], name)

    def test_a_duplicate_delivery_gets_a_200(self) -> None:
        body = self.by_name["Respond 200 duplicate"]["parameters"]["responseBody"]
        self.assertIn("duplicate", body)
        self.assertIn("200", json.dumps(self.by_name["Respond 200 duplicate"]["parameters"]["options"]))

    def test_the_ack_button_is_signed_and_limited(self) -> None:
        decide = self.by_name["Decide dispatch"]["parameters"]["jsCode"]
        self.assertIn("createHmac('sha256'", decide)
        self.assertIn("slice(0, 16)", decide)
        self.assertIn("> 64", decide, "the 64-byte callback_data limit must be enforced")
        verify = self.by_name["Verify callback"]["parameters"]["jsCode"]
        self.assertIn("timingSafeEqual", verify)
        self.assertIn("LIFEGUARD_CHAT_ID", verify, "the tap must be checked against the alerted chat")

    def test_the_watchdog_covers_a_lost_wait_node(self) -> None:
        trigger = self.by_name["Schedule: watchdog"]["parameters"]["rule"]["interval"][0]
        self.assertEqual(trigger["field"], "cronExpression")
        claim = self.by_name["Ledger: claim due incidents"]["parameters"]["query"]
        self.assertIn("escalate_due_at <= now()", claim)
        self.assertIn("escalation_sent_at IS NULL", claim, "a failed escalation must be retried")

    def test_both_channels_are_present(self) -> None:
        switch = self.by_name["Channel switch"]["parameters"]["rules"]["values"]
        keys = [rule["outputKey"] for rule in switch]
        self.assertEqual(keys, ["telegram", "whatsapp", "whatsapp"])
        self.assertIn("WAHA: send alert", self.by_name)
        self.assertIn("/api/sendImage", self.by_name["WAHA: send alert"]["parameters"]["url"])

    def test_the_alert_carries_the_swimmer_location_and_frame(self) -> None:
        caption = self.by_name["Normalize incident"]["parameters"]["jsCode"]
        for token in ("swimmer #", "Where:", "Incident:"):
            self.assertIn(token, caption)
        self.assertIn("image_b64", caption)
        photo = self.by_name["Telegram: send alert"]["parameters"]
        self.assertTrue(photo["binaryData"])

    def test_no_hard_coded_destination(self) -> None:
        normalize = self.by_name["Normalize incident"]["parameters"]["jsCode"]
        for key in ("LIFEGUARD_CHAT_ID", "SUPERVISOR_CHAT_ID", "SUPERVISOR_EMAIL"):
            self.assertIn(f"$env.{key}", normalize)
        for name in ("Telegram: escalate supervisor", "Gmail: escalate",
                     "Gmail: closing report", "Gmail: run summary"):
            self.assertIn("$env.", json.dumps(self.by_name[name]["parameters"]), name)
        # The lifeguard alert uses the value Normalize resolved, which is the same setting.
        self.assertIn("$json.lifeguard_chat", json.dumps(self.by_name["Telegram: send alert"]["parameters"]))
        # No numeric chat id anywhere in the artifact.
        for node in self.nodes:
            self.assertNotRegex(json.dumps(node), r'"(chatId|sendTo)":\s*"?-?\d{5,}')


if __name__ == "__main__":
    unittest.main(verbosity=2)
