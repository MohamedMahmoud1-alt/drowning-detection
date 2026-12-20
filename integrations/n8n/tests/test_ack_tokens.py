"""The ACK token contract: unguessable, single use, bound to one incident."""
from __future__ import annotations

import unittest

from support import SECRET

import ack_tokens
from ack_tokens import (
    BadSignature,
    ExpiredToken,
    MalformedToken,
    NotYetValid,
    TokenError,
    build_callback_data,
    callback_signature,
    issue_token,
    parse_callback_data,
    verify_token,
)

INCIDENT = "dd-r1-003-01"


class TestLinkToken(unittest.TestCase):
    def test_round_trip(self) -> None:
        token = issue_token(SECRET, INCIDENT, swimmer_id=3, event_type="CRITICAL_DROWNING_ALARM",
                            issued_at=1000.0, ttl_sec=600)
        claims = verify_token(token, SECRET, now=1100.0)
        self.assertEqual(claims.incident_id, INCIDENT)
        self.assertEqual(claims.swimmer_id, 3)
        self.assertEqual(claims.event_type, "CRITICAL_DROWNING_ALARM")
        self.assertAlmostEqual(claims.expires_at, 1600.0)

    def test_each_token_is_unique(self) -> None:
        """Two tokens for the same incident differ, so neither is guessable from the other."""
        a = issue_token(SECRET, INCIDENT, issued_at=1000.0)
        b = issue_token(SECRET, INCIDENT, issued_at=1000.0)
        self.assertNotEqual(a, b)
        self.assertNotEqual(verify_token(a, SECRET, now=1000.0).jti, verify_token(b, SECRET, now=1000.0).jti)

    def test_tampered_claims_are_rejected(self) -> None:
        token = issue_token(SECRET, INCIDENT, issued_at=1000.0, ttl_sec=600)
        version, body, sig = token.split(".")
        # Re-encode a body that names a different incident, keeping the signature.
        other_body = b'{"iid":"dd-r1-007-01","jti":"x","iat":1000,"exp":1600}'
        forged = ".".join([version, ack_tokens._b64e(other_body), sig])
        with self.assertRaises(BadSignature):
            verify_token(forged, SECRET, now=1000.0)

    def test_tampered_signature_is_rejected(self) -> None:
        token = issue_token(SECRET, INCIDENT, issued_at=1000.0)
        version, body, _sig = token.split(".")
        with self.assertRaises(BadSignature):
            verify_token(".".join([version, body, ack_tokens._b64e(b"0" * 32)]), SECRET, now=1000.0)

    def test_another_secret_cannot_verify(self) -> None:
        token = issue_token(SECRET, INCIDENT, issued_at=1000.0)
        with self.assertRaises(BadSignature):
            verify_token(token, "a-different-secret-32-bytes-long", now=1000.0)

    def test_expired_token_is_rejected(self) -> None:
        token = issue_token(SECRET, INCIDENT, issued_at=1000.0, ttl_sec=60)
        with self.assertRaises(ExpiredToken):
            verify_token(token, SECRET, now=1061.0)

    def test_future_token_is_rejected(self) -> None:
        token = issue_token(SECRET, INCIDENT, issued_at=5000.0, ttl_sec=600)
        with self.assertRaises(NotYetValid):
            verify_token(token, SECRET, now=1000.0)

    def test_malformed_tokens_are_rejected(self) -> None:
        for bad in ("", "v1", "v1.a", "v2.abc.def", "v1..", "v1.!!!.???"):
            with self.assertRaises(TokenError, msg=bad):
                verify_token(bad, SECRET, now=1000.0)

    def test_short_secret_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            issue_token("short", INCIDENT)

    def test_incident_is_only_ever_taken_from_the_token(self) -> None:
        """The verifier has no parameter for an incident id, so a caller cannot name one."""
        import inspect

        params = set(inspect.signature(verify_token).parameters)
        self.assertEqual(params, {"token", "secret", "now", "expected_audience", "clock_skew_sec"})
        token = issue_token(SECRET, INCIDENT, issued_at=1000.0)
        self.assertEqual(verify_token(token, SECRET, now=1000.0).incident_id, INCIDENT)

    def test_audience_can_be_pinned(self) -> None:
        token = issue_token(SECRET, INCIDENT, issued_at=1000.0, audience="lifeguard")
        self.assertEqual(verify_token(token, SECRET, now=1000.0, expected_audience="lifeguard").audience, "lifeguard")
        with self.assertRaises(MalformedToken):
            verify_token(token, SECRET, now=1000.0, expected_audience="supervisor")


class TestCallbackData(unittest.TestCase):
    def test_round_trip(self) -> None:
        data = build_callback_data(SECRET, INCIDENT)
        self.assertTrue(data.startswith("ack:"))
        self.assertEqual(parse_callback_data(SECRET, data), INCIDENT)

    def test_fits_the_telegram_limit(self) -> None:
        data = build_callback_data(SECRET, "dd-20261220T120000Z-abcdef-012-01")
        self.assertLessEqual(len(data.encode()), 64)

    def test_an_over_long_incident_id_is_refused_rather_than_truncated(self) -> None:
        with self.assertRaises(ValueError):
            build_callback_data(SECRET, "dd-" + "x" * 80)

    def test_signature_is_not_transferable_to_another_incident(self) -> None:
        data = build_callback_data(SECRET, INCIDENT)
        _, _, signature = data.split(":")
        with self.assertRaises(BadSignature):
            parse_callback_data(SECRET, f"ack:dd-r1-007-01:{signature}")

    def test_wrong_prefix_and_extra_parts_are_rejected(self) -> None:
        sig = callback_signature(SECRET, INCIDENT)
        with self.assertRaises(MalformedToken):
            parse_callback_data(SECRET, f"close:{INCIDENT}:{sig}")
        with self.assertRaises(MalformedToken):
            parse_callback_data(SECRET, f"ack:{INCIDENT}:{sig}:extra")


if __name__ == "__main__":
    unittest.main(verbosity=2)
