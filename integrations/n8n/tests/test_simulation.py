"""End-to-end tests of the incident chain, driven by a clock we control.

Each test names the guarantee it proves. The four the brief asks for are
``test_escalation_fires_at_the_window_boundary``,
``test_ack_closes_the_incident``, ``test_late_ack_after_escalation_is_recorded``
and ``test_duplicate_delivery_is_deduplicated``; the rest guard the rules that
make those four hold under load, on the second channel, and when a service is
down.
"""
from __future__ import annotations

import unittest

from support import (
    LIFEGUARD_CHAT,
    SECRET,
    SUPERVISOR_CHAT,
    SUPERVISOR_EMAIL,
    callback_for,
    make_payload,
    make_workflow,
)

from ack_service.store import TokenStore
from sim.stubs import (
    STATUS_CLOSED_ACKED,
    STATUS_CLOSED_LATE_ACK,
    STATUS_CLOSED_SURFACED,
    STATUS_ESCALATED,
    STATUS_OPEN,
)
from sim.workflow import (
    ACK_ACCEPTED,
    ACK_ALREADY,
    ACK_EXPIRED_TOKEN,
    ACK_TOKEN_USED,
    ACK_UNKNOWN,
    ACK_WRONG_CHAT,
    INGEST_CLOSED_BY_PIPELINE,
    INGEST_CREATED,
    INGEST_DUPLICATE,
    INGEST_INVALID,
    INGEST_REPAIRED,
)


class SimulationTestCase(unittest.TestCase):
    """Shared fixture: a workflow on a manual clock with zero network latency."""

    config_overrides = {}

    def setUp(self) -> None:
        self.wf = make_workflow(**self.config_overrides)
        self.clock = self.wf.clock

    # -- helpers ------------------------------------------------------------
    def ingest(self, **kwargs):
        payload = make_payload(at=self.clock.now(), **kwargs)
        result = self.wf.ingest(payload)
        return payload, result

    def supervisor_messages(self):
        return self.wf.telegram.messages_to(SUPERVISOR_CHAT)

    def lifeguard_messages(self):
        return self.wf.telegram.messages_to(LIFEGUARD_CHAT)

    def escalation_emails(self):
        return [m for m in self.wf.mail.messages if m["kind"] == "escalation"]

    def closure_emails(self):
        return [m for m in self.wf.mail.messages if m["kind"] == "closure"]


class TestEscalationWindow(SimulationTestCase):
    def test_escalation_fires_at_the_window_boundary(self) -> None:
        """8.000 s escalates; 7.999 s does not. Measured from dispatch."""
        _, result = self.ingest()
        self.assertEqual(result.status, INGEST_CREATED)
        incident = self.wf.ledger.get(result.incident_id)
        self.assertIsNotNone(incident.dispatched_at)
        due = incident.escalate_due_at
        self.assertAlmostEqual(due - incident.dispatched_at, 8.0, places=6)

        self.clock.set(due - 0.001)
        tick = self.wf.tick()
        self.assertEqual(tick.escalated, [], "escalated 1 ms early")
        self.assertEqual(self.supervisor_messages(), [])
        self.assertEqual(self.escalation_emails(), [])

        self.clock.set(due)
        tick = self.wf.tick()
        self.assertEqual(tick.escalated, [result.incident_id])
        self.assertEqual(len(self.supervisor_messages()), 1)
        self.assertEqual(len(self.escalation_emails()), 1)
        self.assertEqual(self.wf.ledger.get(result.incident_id).status, STATUS_ESCALATED)

    def test_window_is_one_value_and_moves_with_it(self) -> None:
        """The window is a single configurable number, not a hard-coded 8."""
        wf = make_workflow(escalation_window_sec=4.0)
        payload = make_payload(at=wf.clock.now())
        result = wf.ingest(payload)
        due = wf.ledger.get(result.incident_id).escalate_due_at
        wf.clock.set(due - 0.001)
        self.assertEqual(wf.tick().escalated, [])
        wf.clock.set(due)
        self.assertEqual(wf.tick().escalated, [result.incident_id])

    def test_send_latency_does_not_shorten_the_window(self) -> None:
        """The window starts at the dispatch call, not at delivery confirmation."""
        wf = make_workflow(latency={"sheets": 0.35, "telegram": 0.12})
        started = wf.clock.now()
        payload = make_payload(at=started)
        result = wf.ingest(payload)
        incident = wf.ledger.get(result.incident_id)

        self.assertEqual(incident.dispatched_at, started, "dispatch stamp moved by a network call")
        self.assertAlmostEqual(incident.escalate_due_at - started, 8.0, places=6)
        # The send did take time, and that time is in the record: the alert left
        # 120 ms after the dispatch stamp, the sheet row landed after it.
        sent = wf.telegram.messages_to(LIFEGUARD_CHAT)[0]
        self.assertAlmostEqual(sent.sent_at - started, 0.12, places=6)
        self.assertAlmostEqual(wf.clock.now() - started, 0.12 + 0.35, places=6)

    def test_escalation_is_not_repeated_by_a_second_timer(self) -> None:
        """The Wait node and the watchdog both firing must page the supervisor once."""
        _, result = self.ingest()
        self.clock.set(self.wf.ledger.get(result.incident_id).escalate_due_at)
        self.assertEqual(len(self.wf.tick().escalated), 1)
        self.clock.advance(60)
        self.assertEqual(self.wf.tick().escalated, [])
        self.assertEqual(len(self.supervisor_messages()), 1)

    def test_failed_alert_escalates_immediately(self) -> None:
        """An alert nobody received cannot be waiting for an acknowledgement."""
        self.wf.telegram.fail_next = 1
        _, result = self.ingest()
        incident = self.wf.ledger.get(result.incident_id)
        self.assertFalse(result.alert_ok)
        self.assertEqual(incident.status, STATUS_ESCALATED)
        self.assertEqual(len(self.supervisor_messages()), 1)
        self.assertAlmostEqual(incident.escalated_at, incident.dispatched_at, places=6)


class TestAck(SimulationTestCase):
    def test_ack_closes_the_incident(self) -> None:
        """A tap closes the incident, records the response time, and cancels escalation."""
        _, result = self.ingest()
        incident_id = result.incident_id
        dispatched = self.wf.ledger.get(incident_id).dispatched_at

        self.clock.set(dispatched + 3.2)
        ack = self.wf.ack_via_callback(
            callback_for(incident_id), chat_id=LIFEGUARD_CHAT, callback_query_id="cbq-1", from_user="lifeguard-1"
        )
        self.assertEqual(ack.status, ACK_ACCEPTED)
        self.assertAlmostEqual(ack.response_sec, 3.2, places=3)

        incident = self.wf.ledger.get(incident_id)
        self.assertEqual(incident.status, STATUS_CLOSED_ACKED)
        self.assertEqual(incident.close_reason, "lifeguard_ack")
        self.assertEqual(incident.ack_source, "telegram_callback")

        row = self.wf.sheets.get(incident_id)
        self.assertEqual(row["status"], STATUS_CLOSED_ACKED)
        self.assertAlmostEqual(float(row["response_sec"]), 3.2, places=3)
        self.assertIn("acknowledged after 3.2s", row["summary"])

        self.assertEqual(len(self.closure_emails()), 1)
        self.assertEqual(len(self.wf.telegram.answers), 1)
        self.assertIn("3.2s", self.wf.telegram.answers[0]["text"])

        # And the timer no longer fires for it.
        self.clock.set(dispatched + 9)
        self.assertEqual(self.wf.tick().escalated, [])
        self.assertEqual(self.supervisor_messages(), [])

    def test_second_tap_does_not_overwrite_the_first_response_time(self) -> None:
        _, result = self.ingest()
        incident_id = result.incident_id
        dispatched = self.wf.ledger.get(incident_id).dispatched_at

        self.clock.set(dispatched + 3.2)
        first = self.wf.ack_via_callback(callback_for(incident_id), chat_id=LIFEGUARD_CHAT, callback_query_id="cb-1")
        self.clock.set(dispatched + 6.9)
        second = self.wf.ack_via_callback(callback_for(incident_id), chat_id=LIFEGUARD_CHAT, callback_query_id="cb-2")

        self.assertEqual(first.status, ACK_ACCEPTED)
        self.assertEqual(second.status, ACK_ALREADY)
        self.assertAlmostEqual(second.response_sec, 3.2, places=3)
        incident = self.wf.ledger.get(incident_id)
        self.assertAlmostEqual(incident.response_sec, 3.2, places=3)
        self.assertEqual(len(self.closure_emails()), 1, "a second tap must not send a second report")
        self.assertEqual(
            self.wf.telegram.answers[1]["text"],
            f"Already acknowledged at {self.clock.hhmmss(dispatched + 3.2)}",
        )

    def test_late_ack_after_escalation_is_recorded(self) -> None:
        """The late ACK closes the incident and keeps the fact that it was escalated."""
        _, result = self.ingest()
        incident_id = result.incident_id
        dispatched = self.wf.ledger.get(incident_id).dispatched_at

        self.clock.set(dispatched + 8.0)
        self.assertEqual(self.wf.tick().escalated, [incident_id])
        escalated_at = self.wf.ledger.get(incident_id).escalated_at

        self.clock.set(dispatched + 20.0)
        ack = self.wf.ack_via_callback(callback_for(incident_id), chat_id=LIFEGUARD_CHAT, callback_query_id="cb-late")
        self.assertEqual(ack.status, ACK_ACCEPTED)
        self.assertTrue(ack.escalated)
        self.assertAlmostEqual(ack.response_sec, 20.0, places=3)

        incident = self.wf.ledger.get(incident_id)
        self.assertEqual(incident.status, STATUS_CLOSED_LATE_ACK)
        self.assertEqual(incident.close_reason, "lifeguard_ack_late")
        self.assertEqual(incident.escalated_at, escalated_at, "the escalation timestamp was rewritten")
        self.assertAlmostEqual(incident.acked_at, dispatched + 20.0, places=3)

        row = self.wf.sheets.get(incident_id)
        self.assertEqual(row["status"], STATUS_CLOSED_LATE_ACK)
        self.assertAlmostEqual(float(row["response_sec"]), 20.0, places=3)

        report = self.closure_emails()[0]
        self.assertIn("Response time: 20.000s", report["body"])
        self.assertIn("arrived after the supervisor escalation", report["body"])
        self.assertIn("Escalated: ", report["body"])
        self.assertEqual(len(self.escalation_emails()), 1, "the escalation email was sent twice")
        self.assertEqual(len(self.supervisor_messages()), 1)

    def test_ack_from_another_chat_is_rejected(self) -> None:
        _, result = self.ingest()
        ack = self.wf.ack_via_callback(callback_for(result.incident_id), chat_id="999999", callback_query_id="cb-x")
        self.assertEqual(ack.status, ACK_WRONG_CHAT)
        self.assertEqual(self.wf.ledger.get(result.incident_id).status, STATUS_OPEN)
        self.assertEqual(self.closure_emails(), [])

    def test_ack_for_an_unknown_incident_is_rejected(self) -> None:
        ack = self.wf.ack_via_callback(callback_for("dd-r1-003-99"), chat_id=LIFEGUARD_CHAT)
        self.assertEqual(ack.status, ACK_UNKNOWN)

    def test_forged_callback_data_is_rejected(self) -> None:
        _, result = self.ingest()
        forged = f"ack:{result.incident_id}:0000000000000000"
        ack = self.wf.ack_via_callback(forged, chat_id=LIFEGUARD_CHAT)
        self.assertEqual(ack.status, "REJECTED_CALLBACK")
        self.assertEqual(self.wf.ledger.get(result.incident_id).status, STATUS_OPEN)

    def test_gemini_outage_still_closes_the_incident(self) -> None:
        _, result = self.ingest()
        self.wf.gemini.fail_next = 1
        dispatched = self.wf.ledger.get(result.incident_id).dispatched_at
        self.clock.set(dispatched + 2.0)
        ack = self.wf.ack_via_callback(callback_for(result.incident_id), chat_id=LIFEGUARD_CHAT)
        self.assertEqual(ack.status, ACK_ACCEPTED)
        incident = self.wf.ledger.get(result.incident_id)
        self.assertEqual(incident.status, STATUS_CLOSED_ACKED)
        self.assertIn("Acknowledged after 2.0s", incident.summary)
        self.assertEqual(len(self.closure_emails()), 1)


class TestIdempotency(SimulationTestCase):
    def test_duplicate_delivery_is_deduplicated(self) -> None:
        """The same webhook body twice: one incident, one row, one alert."""
        payload = make_payload(at=self.clock.now())
        first = self.wf.ingest(payload)
        second = self.wf.ingest(dict(payload))

        self.assertEqual(first.status, INGEST_CREATED)
        self.assertEqual(second.status, INGEST_DUPLICATE)
        self.assertEqual(len(self.wf.ledger.all_incidents()), 1)
        self.assertEqual(len(self.wf.sheets.rows_for(first.incident_id)), 1)
        self.assertEqual(len(self.lifeguard_messages()), 1)

    def test_duplicate_repairs_a_missing_sheet_row(self) -> None:
        """A crash between the ledger write and the sheet write is repaired by the retry."""
        payload = make_payload(at=self.clock.now())
        self.wf.sheets.fail_next = 1
        first = self.wf.ingest(payload)
        self.assertEqual(first.status, INGEST_CREATED)
        self.assertEqual(self.wf.sheets.rows_for(first.incident_id), [])

        second = self.wf.ingest(dict(payload))
        self.assertEqual(second.status, INGEST_REPAIRED)
        self.assertEqual(len(self.wf.sheets.rows_for(first.incident_id)), 1)
        self.assertEqual(len(self.lifeguard_messages()), 1, "the repair must not re-alert")

    def test_two_incidents_at_once_do_not_corrupt_each_other(self) -> None:
        """Interleaved incidents keep separate rows, timers and ACKs."""
        payload_a, result_a = self.ingest(swimmer=3)
        self.clock.advance(1.5)
        payload_b, result_b = self.ingest(swimmer=7)

        self.assertNotEqual(result_a.incident_id, result_b.incident_id)
        self.assertEqual(len(self.wf.sheets.rows), 2)
        self.assertEqual(self.wf.sheets.get(result_a.incident_id)["swimmer_id"], 3)
        self.assertEqual(self.wf.sheets.get(result_b.incident_id)["swimmer_id"], 7)

        # A escalates first; B is untouched.
        due_a = self.wf.ledger.get(result_a.incident_id).escalate_due_at
        self.clock.set(due_a)
        self.assertEqual(self.wf.tick().escalated, [result_a.incident_id])
        self.assertEqual(self.wf.ledger.get(result_b.incident_id).status, STATUS_OPEN)

        # B is acknowledged; A stays escalated.
        self.clock.set(due_a + 2)
        ack = self.wf.ack_via_callback(callback_for(result_b.incident_id), chat_id=LIFEGUARD_CHAT)
        self.assertEqual(ack.status, ACK_ACCEPTED)
        self.assertEqual(self.wf.ledger.get(result_a.incident_id).status, STATUS_ESCALATED)
        self.assertEqual(self.wf.sheets.get(result_b.incident_id)["status"], STATUS_CLOSED_ACKED)
        self.assertEqual(self.wf.sheets.get(result_a.incident_id)["status"], STATUS_ESCALATED)

        # B's own timer must not fire either.
        self.clock.set(self.wf.ledger.get(result_b.incident_id).escalate_due_at + 5)
        self.assertEqual(self.wf.tick().escalated, [])

    def test_a_warning_then_a_critical_is_one_incident(self) -> None:
        """A severity upgrade advances the incident instead of opening a second one."""
        warning = make_payload(event_type="SUBMERSION_WARNING", state="SUBMERGED_WARNING", at=self.clock.now())
        self.wf.ingest(warning)
        incident_id = warning["incident_id"]
        self.clock.advance(2.0)
        critical = make_payload(event_type="CRITICAL_DROWNING_ALARM", revision=1, at=self.clock.now())
        result = self.wf.ingest(critical)

        self.assertEqual(result.incident_id, incident_id)
        self.assertEqual(len(self.wf.ledger.all_incidents()), 1)
        self.assertEqual(len(self.wf.sheets.rows_for(incident_id)), 1)
        self.assertEqual(len(self.lifeguard_messages()), 2, "the critical alarm deserves its own message")
        incident = self.wf.ledger.get(incident_id)
        self.assertEqual(incident.severity, "critical")
        self.assertEqual(incident.event_type, "CRITICAL_DROWNING_ALARM")
        self.assertEqual(
            self.wf.ledger.get(incident_id).dispatched_at,
            self.wf.ledger.get(incident_id).dispatched_at,
        )

    def test_invalid_payload_is_rejected_before_anything_is_written(self) -> None:
        result = self.wf.ingest({"kind": "incident", "incident_id": "x"})
        self.assertEqual(result.status, INGEST_INVALID)
        self.assertEqual(self.wf.ledger.all_incidents(), [])
        self.assertEqual(self.wf.sheets.rows, [])


class TestSurfacedRecovery(SimulationTestCase):
    def test_surfaced_recovery_suppresses_escalation(self) -> None:
        payload, result = self.ingest()
        incident_id = result.incident_id
        self.clock.advance(2.0)
        surfaced = make_payload(
            event_type="SURFACED_RECOVERY", kind="surfaced", incident_id=incident_id,
            state="ACTIVE", at=self.clock.now(),
        )
        close = self.wf.ingest(surfaced)
        self.assertEqual(close.status, INGEST_CLOSED_BY_PIPELINE)

        self.clock.set(self.wf.ledger.get(incident_id).escalate_due_at + 1)
        self.assertEqual(self.wf.tick().escalated, [])
        self.assertEqual(self.supervisor_messages(), [])
        self.assertEqual(self.wf.ledger.get(incident_id).status, STATUS_CLOSED_SURFACED)
        self.assertEqual(self.wf.sheets.get(incident_id)["status"], STATUS_CLOSED_SURFACED)

    def test_ack_after_surfacing_still_records_the_response(self) -> None:
        """The swimmer came up, the lifeguard also tapped: both facts are kept."""
        _, result = self.ingest()
        incident_id = result.incident_id
        dispatched = self.wf.ledger.get(incident_id).dispatched_at
        self.clock.set(dispatched + 1.0)
        self.wf.ingest(make_payload(event_type="SURFACED_RECOVERY", kind="surfaced",
                                    incident_id=incident_id, at=self.clock.now()))
        self.clock.set(dispatched + 4.0)
        ack = self.wf.ack_via_callback(callback_for(incident_id), chat_id=LIFEGUARD_CHAT)
        self.assertEqual(ack.status, ACK_ACCEPTED)
        incident = self.wf.ledger.get(incident_id)
        self.assertAlmostEqual(incident.response_sec, 4.0, places=3)
        self.assertEqual(incident.close_reason, "lifeguard_ack")


class TestWhatsAppAdapter(SimulationTestCase):
    """The second channel: no buttons, so the ACK is a signed link."""

    config_overrides = {"channel": "whatsapp_waha"}

    def setUp(self) -> None:
        self.store = TokenStore()
        self.wf = make_workflow(token_store=self.store, **self.config_overrides)
        self.clock = self.wf.clock

    def test_waha_sends_a_signed_link_and_the_link_closes_the_incident(self) -> None:
        _, result = self.ingest()
        message = self.wf.waha.messages_to(LIFEGUARD_CHAT)[0]
        self.assertEqual(message.buttons, [], "WAHA cannot carry a button")
        self.assertIn("Acknowledge: https://ack.example.org/ack?t=", message.text)
        token = message.text.split("t=")[-1].strip()

        dispatched = self.wf.ledger.get(result.incident_id).dispatched_at
        self.clock.set(dispatched + 5.5)
        ack = self.wf.ack_via_link(token, remote="197.1.2.3")
        self.assertEqual(ack.status, ACK_ACCEPTED)
        self.assertAlmostEqual(ack.response_sec, 5.5, places=3)
        self.assertEqual(self.wf.ledger.get(result.incident_id).status, STATUS_CLOSED_ACKED)

    def test_replayed_link_is_rejected(self) -> None:
        _, result = self.ingest()
        token = self.wf.waha.messages_to(LIFEGUARD_CHAT)[0].text.split("t=")[-1].strip()
        self.clock.advance(2)
        self.assertEqual(self.wf.ack_via_link(token).status, ACK_ACCEPTED)
        self.clock.advance(1)
        replay = self.wf.ack_via_link(token)
        self.assertEqual(replay.status, ACK_TOKEN_USED)
        self.assertAlmostEqual(self.wf.ledger.get(result.incident_id).response_sec, 2.0, places=3)

    def test_second_token_for_the_same_incident_is_refused(self) -> None:
        from ack_tokens import issue_token

        _, result = self.ingest()
        token = self.wf.waha.messages_to(LIFEGUARD_CHAT)[0].text.split("t=")[-1].strip()
        self.clock.advance(2)
        self.wf.ack_via_link(token)
        other = issue_token(SECRET, result.incident_id, issued_at=self.clock.now(), ttl_sec=600)
        self.assertEqual(self.wf.ack_via_link(other).status, ACK_ALREADY)

    def test_expired_link_is_rejected(self) -> None:
        _, result = self.ingest()
        token = self.wf.waha.messages_to(LIFEGUARD_CHAT)[0].text.split("t=")[-1].strip()
        self.clock.advance(3601)
        self.assertEqual(self.wf.ack_via_link(token).status, ACK_EXPIRED_TOKEN)
        self.assertEqual(self.wf.ledger.get(result.incident_id).status, STATUS_OPEN)

    def test_waha_refuses_to_send_without_a_link(self) -> None:
        """A WhatsApp alert nobody can acknowledge must fail loudly, not silently."""
        payload = make_payload(at=self.clock.now(), ack_link=False)
        result = self.wf.ingest(payload)
        self.assertFalse(result.alert_ok)
        self.assertIn("no ACK link", self.wf.ledger.get(result.incident_id).alert_error)


class TestVideoSummary(SimulationTestCase):
    def test_analysis_summary_is_emailed_once(self) -> None:
        payload = {
            "schema_version": 1,
            "kind": "video_summary",
            "delivery_id": "d-1",
            "event_key": "summary:r1",
            "run_id": "r1",
            "occurred_at_epoch": self.clock.now(),
            "source": {"source_id": "pool_cam_01", "video": "pool_cam_01.mp4", "fps": 30.0},
            "summary": {"events_total": 11, "incidents_total": 2, "duration_sec": 524.0},
            "events": [
                {"timestamp_sec": 12.4, "event_type": "SUBMERSION_START", "canonical_id": 3},
                {"timestamp_sec": 40.1, "event_type": "SURFACED_RECOVERY", "canonical_id": 3},
            ],
        }
        result = self.wf.ingest(payload)
        self.assertEqual(result.status, "SUMMARY_SENT")
        summaries = [m for m in self.wf.mail.messages if m["kind"] == "run_summary"]
        self.assertEqual(len(summaries), 1)
        self.assertEqual(summaries[0]["to"], SUPERVISOR_EMAIL)
        self.assertIn("pool_cam_01.mp4", summaries[0]["subject"])
        self.assertIn("SUBMERSION_START", summaries[0]["body"])


class TestReviewFixes(SimulationTestCase):
    """The cases the review found the chain did not distinguish."""

    def test_a_payload_without_a_frame_still_alerts_with_the_button(self) -> None:
        """The photo path cannot send without binary; the text path must carry the ACK."""
        payload = make_payload(at=self.clock.now(), image=False)
        result = self.wf.ingest(payload)
        self.assertEqual(result.status, INGEST_CREATED)
        messages = self.lifeguard_messages()
        self.assertEqual(len(messages), 1)
        self.assertIsNone(messages[0].photo_b64, "a text-only alert sent a photo")
        self.assertEqual(len(messages[0].buttons), 1, "the text alert lost the ACK button")
        self.assertIn("ack:", messages[0].buttons[0]["callback_data"])

    def test_ack_after_a_manual_close_keeps_both_facts(self) -> None:
        """A human closed the row, then the lifeguard tapped: both are recorded."""
        _, result = self.ingest()
        incident_id = result.incident_id
        dispatched = self.wf.ledger.get(incident_id).dispatched_at

        # Somebody closes the row by hand before the window elapses.
        self.wf.sheets.update(incident_id, {"status": "CLOSED_MANUAL"})
        self.clock.set(dispatched + 8.0)
        self.assertEqual(self.wf.tick().escalated, [], "escalated an incident a human had closed")
        self.assertEqual(self.wf.ledger.get(incident_id).status, "CLOSED_MANUAL")

        self.clock.set(dispatched + 9.5)
        ack = self.wf.ack_via_callback(callback_for(incident_id), chat_id=LIFEGUARD_CHAT)
        self.assertEqual(ack.status, ACK_ACCEPTED)
        incident = self.wf.ledger.get(incident_id)
        self.assertEqual(incident.close_reason, "lifeguard_ack_after_manual_close")
        self.assertAlmostEqual(incident.response_sec, 9.5, places=3)
        self.assertIn("closed by hand", self.closure_emails()[0]["body"])

    def test_a_stale_ack_is_recorded_and_flagged_not_hidden(self) -> None:
        """A tap on an old message is a real tap but not a reaction time."""
        _, result = self.ingest()
        incident_id = result.incident_id
        dispatched = self.wf.ledger.get(incident_id).dispatched_at

        self.clock.set(dispatched + 7200)
        ack = self.wf.ack_via_callback(callback_for(incident_id), chat_id=LIFEGUARD_CHAT)
        self.assertEqual(ack.status, ACK_ACCEPTED)
        incident = self.wf.ledger.get(incident_id)
        self.assertEqual(incident.close_reason, "lifeguard_ack_stale")
        self.assertAlmostEqual(incident.response_sec, 7200.0, places=3,
                               msg="the number must stay honest, not be clamped")
        self.assertIn("more than an hour", self.closure_emails()[0]["body"])

    def test_two_incidents_for_the_same_swimmer_are_independent(self) -> None:
        """Two episodes of one swimmer: separate rows, separate timers, separate ACKs."""
        first = make_payload(swimmer=3, incident_id="dd-r1-003-01", at=self.clock.now())
        second = make_payload(swimmer=3, incident_id="dd-r1-003-02", at=self.clock.now())
        self.wf.ingest(first)
        self.clock.advance(1.0)
        self.wf.ingest(second)

        self.assertEqual(len(self.wf.sheets.rows), 2)
        self.assertEqual(len(self.lifeguard_messages()), 2)

        dispatched_a = self.wf.ledger.get("dd-r1-003-01").dispatched_at
        self.clock.set(dispatched_a + 3.0)
        self.assertEqual(self.wf.ack_via_callback(callback_for("dd-r1-003-01"),
                                                  chat_id=LIFEGUARD_CHAT).status, ACK_ACCEPTED)
        self.assertEqual(self.wf.ledger.get("dd-r1-003-01").status, STATUS_CLOSED_ACKED)
        self.assertEqual(self.wf.ledger.get("dd-r1-003-02").status, STATUS_OPEN,
                         "acking one episode closed the other")

        self.clock.set(self.wf.ledger.get("dd-r1-003-02").escalate_due_at)
        self.assertEqual(self.wf.tick().escalated, ["dd-r1-003-02"])
        self.assertEqual(self.wf.sheets.get("dd-r1-003-01")["status"], STATUS_CLOSED_ACKED)
        self.assertEqual(self.wf.sheets.get("dd-r1-003-02")["status"], STATUS_ESCALATED)


if __name__ == "__main__":
    unittest.main(verbosity=2)
