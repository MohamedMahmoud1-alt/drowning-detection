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
            ("Prepare alert media", "Has image?"),
            ("Has image?", "Channel switch"),
            ("Has image?", "Channel switch (text)"),
            ("Channel switch (text)", "Telegram: send alert (text)"),
            ("Channel switch (text)", "WAHA: send alert (text)"),
            ("Telegram: send alert (text)", "Alert delivered?"),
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

    # -- node parameter shapes, checked against n8n-nodes-base 3.6.6 ----------
    def test_telegram_send_node_shape(self) -> None:
        """replyMarkup and inlineKeyboard are top-level; caption is in additionalFields."""
        params = self.by_name["Telegram: send alert"]["parameters"]
        self.assertEqual(params["operation"], "sendPhoto")
        self.assertTrue(params["binaryData"])
        self.assertEqual(params["binaryPropertyName"], "data")
        self.assertEqual(params["replyMarkup"], "inlineKeyboard")
        self.assertIn("caption", params["additionalFields"])
        self.assertNotIn("replyMarkup", params["additionalFields"])
        button = params["inlineKeyboard"]["rows"][0]["row"]["buttons"][0]
        self.assertIn("callback_data", button["additionalFields"])
        self.assertEqual(button["additionalFields"]["callback_data"],
                         "={{ $json.callback_data }}")

    def test_telegram_answer_query_shape(self) -> None:
        """The option is show_alert, and queryId is top-level."""
        for name in ("Telegram: answer callback", "Telegram: answer already acked",
                     "Telegram: answer rejected"):
            params = self.by_name[name]["parameters"]
            self.assertEqual(params["resource"], "callback")
            self.assertEqual(params["operation"], "answerQuery")
            self.assertIn("queryId", params)
            self.assertIn("show_alert", params["additionalFields"], name)
            self.assertNotIn("showAlert", params["additionalFields"], name)

    def test_sheets_read_filter_shape(self) -> None:
        params = self.by_name["Sheets: read incident"]["parameters"]
        self.assertEqual(params["operation"], "read")
        flt = params["filtersUI"]["values"][0]
        self.assertEqual(flt["lookupColumn"], "incident_id")
        self.assertIn("lookupValue", flt)

    def test_postgres_query_parameters_are_passed_as_replacements(self) -> None:
        for name, node in self.by_name.items():
            if not node["type"].endswith("postgres"):
                continue
            params = node["parameters"]
            self.assertEqual(params["operation"], "executeQuery", name)
            if "$1" in params["query"]:
                self.assertIn("queryReplacement", params.get("options", {}), name)

    def test_node_type_versions_exist_in_the_installed_package(self) -> None:
        """Versions verified against n8n-nodes-base 3.6.6's own version arrays."""
        expected = {
            "telegram": 1.2, "telegramTrigger": 1.1, "googleSheets": 4.5, "gmail": 2.1,
            "postgres": 2.4, "wait": 1.1, "scheduleTrigger": 1.2, "if": 2.2, "switch": 3,
            "webhook": 2, "respondToWebhook": 1.1, "code": 2, "httpRequest": 4.2,
        }
        for node in self.nodes:
            short = node["type"].split(".")[-1]
            if short == "stickyNote":
                continue
            self.assertIn(short, expected, short)
            self.assertEqual(node["typeVersion"], expected[short], node["name"])

    # -- review fixes ------------------------------------------------------
    def test_a_payload_without_a_frame_still_alerts(self) -> None:
        """The photo node cannot send without binary, so there is a text path."""
        self.assertIn("Has image?", self.by_name)
        self.assertIn("Telegram: send alert (text)", self.by_name)
        self.assertIn("WAHA: send alert (text)", self.by_name)
        text_node = self.by_name["Telegram: send alert (text)"]["parameters"]
        self.assertEqual(text_node["operation"], "sendMessage")
        self.assertEqual(text_node["replyMarkup"], "inlineKeyboard",
                         "the text alert must carry the same ACK button")
        self.assertIn("inlineKeyboard", text_node)
        self.assertIn("callback_data", json.dumps(text_node["inlineKeyboard"]))
        # And the photo node is only reached when there is a frame.
        photo_branch = [l["node"] for l in self.connections["Has image?"]["main"][0]]
        text_branch = [l["node"] for l in self.connections["Has image?"]["main"][1]]
        self.assertEqual(photo_branch, ["Channel switch"])
        self.assertEqual(text_branch, ["Channel switch (text)"])

    def test_no_sheets_node_uses_define_below_without_a_schema(self) -> None:
        """n8n throws at run time for defineBelow with an empty schema."""
        for name, node in self.by_name.items():
            if not node["type"].endswith("googleSheets"):
                continue
            columns = node["parameters"].get("columns")
            if not columns or columns.get("mappingMode") != "defineBelow":
                continue
            self.assertTrue(columns.get("schema"), f"{name} uses defineBelow with an empty schema")

    def test_append_does_not_carry_matching_columns(self) -> None:
        for name, node in self.by_name.items():
            if not node["type"].endswith("googleSheets"):
                continue
            params = node["parameters"]
            if params.get("operation") != "append":
                continue
            self.assertNotIn("matchingColumns", params["columns"],
                             f"{name}: matchingColumns belongs to update/appendOrUpdate")

    def test_every_update_names_the_column_to_match_on(self) -> None:
        for name, node in self.by_name.items():
            if not node["type"].endswith("googleSheets"):
                continue
            params = node["parameters"]
            if params.get("operation") != "update":
                continue
            self.assertEqual(params["columns"].get("matchingColumns"), ["incident_id"], name)

    def test_the_ack_claim_distinguishes_the_three_late_cases(self) -> None:
        query = self.by_name["Ledger: claim ack"]["parameters"]["query"]
        for reason in ("lifeguard_ack_late", "lifeguard_ack_after_manual_close", "lifeguard_ack_stale"):
            self.assertIn(reason, query)
        self.assertIn("ACK_MAX_AGE_SEC", json.dumps(self.by_name["Ledger: claim ack"]["parameters"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
