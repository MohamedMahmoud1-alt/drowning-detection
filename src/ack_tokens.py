"""Signed ACK tokens for the drowning-alert response chain.

Two things in the response chain need to prove "this came from the alert we
sent, for this incident, once":

* the **signed link** (``https://ack.example.org/ack?t=...``), used by any
  channel that cannot send a real button. WhatsApp via WAHA is the case in
  point: there is no button in WAHA, so the ACK has to be a URL in the message
  body;
* the **inline-button callback data** (``ack:<incident>:<sig>``), used by
  Telegram, where callback data is limited to 64 bytes and travels inside the
  Telegram update rather than over a public URL.

Both are HMAC-SHA256 over the incident id with a secret shared only by the
signer and the verifier. Neither carries a secret of its own, and neither can be
made to name a different incident: the incident id is inside the signed
material, and the verifier never takes an incident id from the request body.

Stdlib only, on purpose: the emitter, the ACK service and the tests all import
this module and none of them should need a dependency for it.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional

TOKEN_VERSION = "v1"
CALLBACK_PREFIX = "ack"
CALLBACK_SIG_HEX = 16                     # 8 bytes of HMAC, in hex
TELEGRAM_CALLBACK_DATA_MAX = 64           # Bot API limit, bytes
MIN_SECRET_LEN = 16


class TokenError(Exception):
    """Base class for a token that must not be honoured."""

    reason = "invalid"

    def __init__(self, message: str = "", **details: Any) -> None:
        super().__init__(message or self.reason)
        self.details = details


class MalformedToken(TokenError):
    reason = "malformed"


class BadSignature(TokenError):
    reason = "bad_signature"


class ExpiredToken(TokenError):
    reason = "expired"


class NotYetValid(TokenError):
    reason = "not_yet_valid"


@dataclass(frozen=True)
class TokenClaims:
    """The verified contents of an ACK token."""

    incident_id: str
    jti: str
    issued_at: float
    expires_at: float
    swimmer_id: Optional[int] = None
    event_type: Optional[str] = None
    audience: str = "lifeguard"

    def as_dict(self) -> Dict[str, Any]:
        return {
            "incident_id": self.incident_id,
            "jti": self.jti,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "swimmer_id": self.swimmer_id,
            "event_type": self.event_type,
            "audience": self.audience,
        }


# --------------------------------------------------------------------- helpers
def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def _require_secret(secret: str) -> bytes:
    if not secret:
        raise ValueError("an ACK signing secret is required")
    raw = secret.encode("utf-8")
    if len(raw) < MIN_SECRET_LEN:
        raise ValueError(f"the ACK signing secret must be at least {MIN_SECRET_LEN} bytes")
    return raw


def _mac(secret: bytes, message: bytes) -> bytes:
    return hmac.new(secret, message, hashlib.sha256).digest()


# ------------------------------------------------------------------ link token
def issue_token(
    secret: str,
    incident_id: str,
    swimmer_id: Optional[int] = None,
    event_type: Optional[str] = None,
    issued_at: Optional[float] = None,
    ttl_sec: int = 3600,
    audience: str = "lifeguard",
    jti: Optional[str] = None,
) -> str:
    """Build a signed ACK token for one incident.

    ``jti`` is random per issued token (128 bits), which is what makes the
    token unguessable even for an attacker who knows the incident id and the
    exact issue time. Single use is enforced by the store, not by the token:
    the store keeps a unique index on ``jti`` and on ``incident_id``, so the
    same token cannot be replayed and a second token for the same incident
    cannot produce a second ACK.
    """
    key = _require_secret(secret)
    if not incident_id:
        raise ValueError("incident_id is required")
    issued = float(issued_at if issued_at is not None else time.time())
    claims = {
        "v": TOKEN_VERSION,
        "iid": str(incident_id),
        "jti": jti or secrets.token_hex(16),
        "iat": round(issued, 3),
        "exp": round(issued + float(ttl_sec), 3),
        "aud": audience,
    }
    if swimmer_id is not None:
        claims["sid"] = int(swimmer_id)
    if event_type:
        claims["ev"] = str(event_type)
    body = json.dumps(claims, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signing_input = f"{TOKEN_VERSION}.{_b64e(body)}".encode("ascii")
    return f"{TOKEN_VERSION}.{_b64e(body)}.{_b64e(_mac(key, signing_input))}"


def verify_token(
    token: str,
    secret: str,
    now: Optional[float] = None,
    expected_audience: Optional[str] = None,
    clock_skew_sec: float = 60.0,
) -> TokenClaims:
    """Verify signature, version and validity window. Raises :class:`TokenError`.

    Signature is checked before anything in the body is trusted, and the
    comparison is constant time.
    """
    key = _require_secret(secret)
    if not token or not isinstance(token, str):
        raise MalformedToken("empty token")

    parts = token.split(".")
    if len(parts) != 3:
        raise MalformedToken("a token has exactly three parts")
    version, body_b64, sig_b64 = parts
    if version != TOKEN_VERSION:
        raise MalformedToken(f"unsupported token version {version!r}")

    try:
        provided = _b64d(sig_b64)
    except (binascii.Error, ValueError) as exc:
        raise MalformedToken(f"signature is not base64url: {exc}") from exc

    expected = _mac(key, f"{version}.{body_b64}".encode("ascii"))
    if not hmac.compare_digest(provided, expected):
        raise BadSignature("signature does not match")

    try:
        claims = json.loads(_b64d(body_b64).decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise MalformedToken(f"claims are not readable: {exc}") from exc

    for field in ("iid", "jti", "iat", "exp"):
        if field not in claims:
            raise MalformedToken(f"claim {field!r} is missing")

    moment = float(now if now is not None else time.time())
    if moment > float(claims["exp"]):
        raise ExpiredToken("the ACK window for this incident has closed",
                           expires_at=claims["exp"], now=moment)
    if float(claims["iat"]) - clock_skew_sec > moment:
        raise NotYetValid("token is dated in the future", issued_at=claims["iat"], now=moment)

    audience = str(claims.get("aud") or "lifeguard")
    if expected_audience and audience != expected_audience:
        raise MalformedToken(f"token audience {audience!r} is not {expected_audience!r}")

    return TokenClaims(
        incident_id=str(claims["iid"]),
        jti=str(claims["jti"]),
        issued_at=float(claims["iat"]),
        expires_at=float(claims["exp"]),
        swimmer_id=int(claims["sid"]) if claims.get("sid") is not None else None,
        event_type=claims.get("ev"),
        audience=audience,
    )


def expires_iso(claims: TokenClaims) -> str:
    return datetime.fromtimestamp(claims.expires_at, timezone.utc).astimezone().isoformat(timespec="seconds")


# -------------------------------------------------------- telegram callback data
def callback_signature(secret: str, incident_id: str) -> str:
    """Short signature for Telegram ``callback_data`` (64-byte limit).

    The same algorithm is implemented in the workflow's Code node in
    JavaScript; ``tests/test_token_parity.py`` runs both and compares, so the
    two sides cannot drift without a test failing.
    """
    key = _require_secret(secret)
    digest = _mac(key, incident_id.encode("utf-8")).hex()
    return digest[:CALLBACK_SIG_HEX]


def build_callback_data(secret: str, incident_id: str) -> str:
    """``ack:<incident>:<sig>``, checked against Telegram's 64-byte limit."""
    data = f"{CALLBACK_PREFIX}:{incident_id}:{callback_signature(secret, incident_id)}"
    if len(data.encode("utf-8")) > TELEGRAM_CALLBACK_DATA_MAX:
        raise ValueError(
            f"callback_data is {len(data.encode('utf-8'))} bytes, over Telegram's "
            f"{TELEGRAM_CALLBACK_DATA_MAX}-byte limit; shorten the incident id"
        )
    return data


def parse_callback_data(secret: str, data: str) -> str:
    """Verify callback data and return the incident id it names.

    Raises :class:`MalformedToken` or :class:`BadSignature`. The incident id is
    taken from the verified data, never from anything else in the update.
    """
    if not data or not isinstance(data, str):
        raise MalformedToken("empty callback data")
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != CALLBACK_PREFIX:
        raise MalformedToken("callback data is not an ack callback")
    _, incident_id, signature = parts
    expected = callback_signature(secret, incident_id)
    if not hmac.compare_digest(signature, expected):
        raise BadSignature("callback signature does not match")
    return incident_id
