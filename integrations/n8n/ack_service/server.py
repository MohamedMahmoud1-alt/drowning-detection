#!/usr/bin/env python3
"""Signed-link ACK endpoint.

This service exists for exactly one reason: **WhatsApp through WAHA cannot send
a button**. The ACK therefore has to be a URL in the message body, and a URL is
a public surface, so it needs three properties that a workflow alone cannot give
it:

1. **Unguessable.** The token is an HMAC over the incident id plus a 128-bit
   random id, so knowing the incident id and the exact issue time is not enough.
2. **Single use.** A SQLite (or Postgres) row with a unique constraint on the
   token id and on the incident id. n8n's Code node can compute an HMAC; it has
   no store that can make "once" true under concurrency, which is why this is a
   service and not a Code node.
3. **Bound to its incident.** The incident id comes from the verified token. The
   request never supplies one, so a token issued for incident A cannot close B.

Two-step interaction on purpose: ``GET /ack?t=...`` renders a confirmation page
and **does not spend the token**; ``POST /ack`` spends it. Link previewers,
mail scanners and messenger unfurlers issue GETs on URLs they find, and a
single-use token consumed by a robot would leave the lifeguard with a dead link.

Deployment, configuration and the hosting recommendation are in README.md next
to this file. Stdlib only: no dependency to install on a small box.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

HERE = pathlib.Path(__file__).resolve()
REPO_ROOT = HERE.parents[3]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))
if str(HERE.parents[1]) not in sys.path:
    sys.path.insert(0, str(HERE.parents[1]))

from ack_tokens import ExpiredToken, TokenClaims, TokenError, verify_token  # noqa: E402

try:                                                   # imported as a package by the tests
    from ack_service.store import (                    # noqa: E402
        CLAIM_ALREADY_USED,
        CLAIM_CONSUMED,
        CLAIM_INCIDENT_ALREADY_ACKED,
        TokenStore,
    )
except ImportError:                                    # pragma: no cover - script mode
    from store import (                                # type: ignore  # noqa: E402
        CLAIM_ALREADY_USED,
        CLAIM_CONSUMED,
        CLAIM_INCIDENT_ALREADY_ACKED,
        TokenStore,
    )

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{title}</title>
<style>
 body {{ font: 17px/1.45 system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
        margin: 0; padding: 28px; background: #0f172a; color: #e2e8f0; }}
 main {{ max-width: 30rem; margin: 0 auto; }}
 h1 {{ font-size: 1.35rem; margin: 0 0 .75rem; }}
 p {{ margin: .5rem 0; }}
 .muted {{ color: #94a3b8; font-size: .92rem; }}
 button {{ width: 100%; padding: 1rem; font-size: 1.1rem; font-weight: 600;
           border: 0; border-radius: .6rem; background: #22c55e; color: #052e16; }}
 button:disabled {{ background: #334155; color: #94a3b8; }}
 .warn {{ color: #fca5a5; }}
</style></head><body><main>
<h1>{title}</h1>
{body}
<p class="muted">{footer}</p>
</main></body></html>
"""


class Config:
    def __init__(self) -> None:
        self.secret = os.environ.get("ACK_SIGNING_SECRET", "").strip()
        self.n8n_url = os.environ.get("N8N_ACK_WEBHOOK_URL", "").strip()
        self.service_token = os.environ.get("ACK_SERVICE_TOKEN", "").strip()
        self.host = os.environ.get("ACK_LISTEN_HOST", "0.0.0.0")
        self.port = int(os.environ.get("ACK_LISTEN_PORT", "8080"))
        self.db_path = os.environ.get("ACK_STORE_PATH", "/var/lib/drowning-ack/acks.sqlite3")
        self.pool_label = os.environ.get("ACK_POOL_LABEL", "the pool")
        self.timeout = float(os.environ.get("ACK_FORWARD_TIMEOUT_SEC", "8"))

    def problems(self) -> list:
        issues = []
        if len(self.secret.encode()) < 16:
            issues.append("ACK_SIGNING_SECRET is missing or shorter than 16 bytes")
        if not self.n8n_url:
            issues.append("N8N_ACK_WEBHOOK_URL is not set")
        if not self.service_token:
            issues.append("ACK_SERVICE_TOKEN is not set")
        return issues

    def redacted(self) -> Dict[str, Any]:
        return {
            "listen": f"{self.host}:{self.port}",
            "signing_secret": "set" if self.secret else "missing",
            "n8n_ack_webhook": self.n8n_url or "missing",
            "service_token": "set" if self.service_token else "missing",
            "store": self.db_path,
            "forward_timeout_sec": self.timeout,
        }


class AckService:
    """Verification, the single-use claim, and the forward to the workflow."""

    def __init__(self, config: Config, store: TokenStore) -> None:
        self.config = config
        self.store = store

    # -- verification ------------------------------------------------------
    def verify(self, token: str) -> Tuple[Optional[TokenClaims], Optional[str], str]:
        """Returns (claims, error_text, error_code)."""
        try:
            claims = verify_token(token, self.config.secret, now=time.time())
            return claims, None, ""
        except ExpiredToken:
            return None, "This acknowledgement link has expired.", "expired"
        except TokenError as exc:
            return None, f"This link is not valid ({exc.reason}).", exc.reason

    # -- the action --------------------------------------------------------
    def claim_and_forward(self, token: str, remote: str) -> Tuple[int, str, str]:
        """Spend the token, then tell n8n. Returns (http_status, title, body_html)."""
        claims, error, code = self.verify(token)
        if claims is None:
            status = 410 if code == "expired" else 400
            return status, "Link not accepted", f'<p class="warn">{html.escape(error or "")}</p>'

        outcome = self.store.claim(claims.jti, claims.incident_id, time.time(), source="link")
        if outcome == CLAIM_ALREADY_USED:
            return 200, "Already acknowledged", (
                "<p>This link has already been used. The first acknowledgement stands, "
                "and the response time has not been changed.</p>"
            )
        if outcome == CLAIM_INCIDENT_ALREADY_ACKED:
            return 200, "Already acknowledged", (
                f"<p>Incident <code>{html.escape(claims.incident_id)}</code> has already been "
                "acknowledged.</p>"
            )

        ok, detail = self._forward(claims, remote)
        if not ok:
            # Nothing downstream was recorded, so the token goes back and the
            # lifeguard can simply press again.
            self.store.release(claims.jti)
            return 503, "Could not record the acknowledgement", (
                f'<p class="warn">The safety workflow did not answer ({html.escape(detail)}).</p>'
                "<p>Press the link again, or call the supervisor.</p>"
            )

        response = detail.get("response_sec") if isinstance(detail, dict) else None
        shown = f"{float(response):.1f}s" if response is not None else "recorded"
        return 200, "Acknowledged", (
            f"<p>Incident <code>{html.escape(claims.incident_id)}</code> is closed.</p>"
            f"<p><strong>Response time: {shown}</strong></p>"
            "<p>The lifeguard and the supervisor have both been notified.</p>"
        )

    def _forward(self, claims: TokenClaims, remote: str) -> Tuple[bool, Any]:
        body = json.dumps({
            "incident_id": claims.incident_id,
            "jti": claims.jti,
            "acked_at": time.time(),
            "source": "whatsapp_link",
            "remote": remote,
            "swimmer_id": claims.swimmer_id,
            "event_type": claims.event_type,
        }).encode("utf-8")
        request = urllib.request.Request(
            self.config.n8n_url, data=body, method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Ack-Service-Token": self.config.service_token,
                "User-Agent": "drowning-ack-service",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.config.timeout) as response:
                raw = response.read().decode("utf-8") or "{}"
                try:
                    return True, json.loads(raw)
                except ValueError:
                    return True, {"raw": raw[:300]}
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            return False, f"{type(exc).__name__}: {exc}"


def make_handler(service: AckService, config: Config):
    class Handler(BaseHTTPRequestHandler):
        server_version = "drowning-ack/1.0"

        # -- plumbing ------------------------------------------------------
        def _send(self, status: int, title: str, body: str, footer: str = "") -> None:
            page = PAGE.format(title=html.escape(title), body=body,
                               footer=footer or f"{config.pool_label} · drowning detection")
            payload = page.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Robots-Tag", "noindex")
            self.end_headers()
            self.wfile.write(payload)

        def _json(self, status: int, body: Dict[str, Any]) -> None:
            payload = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _remote(self) -> str:
            forwarded = self.headers.get("X-Forwarded-For", "")
            return (forwarded.split(",")[0].strip() or self.client_address[0]) if forwarded else self.client_address[0]

        def log_message(self, fmt: str, *args: Any) -> None:
            # Never the query string: it carries the token. Method, path, status.
            status = args[1] if len(args) > 1 else "-"
            sys.stderr.write(f"{self.address_string()} {self.command} "
                             f"{urlparse(self.path).path} {status}\n")

        # -- routes --------------------------------------------------------
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/healthz":
                return self._json(200, {"ok": True})
            if parsed.path != "/ack":
                return self._send(404, "Not found", "<p>Nothing here.</p>")

            token = (parse_qs(parsed.query).get("t") or [""])[0]
            claims, error, code = service.verify(token)
            if claims is None:
                status = 410 if code == "expired" else 400
                return self._send(status, "Link not accepted",
                                  f'<p class="warn">{html.escape(error or "")}</p>')

            # Deliberately does NOT spend the token: a preview fetch must not
            # use up the lifeguard's acknowledgement.
            body = (
                f"<p>Swimmer #{html.escape(str(claims.swimmer_id or '?'))} · "
                f"{html.escape(claims.event_type or 'alert')}</p>"
                f"<p>Incident <code>{html.escape(claims.incident_id)}</code></p>"
                '<form method="post" action="/ack">'
                f'<input type="hidden" name="t" value="{html.escape(token, quote=True)}">'
                '<button type="submit">I am responding</button>'
                "</form>"
                '<p class="muted">Press once. A second press cannot change the recorded time.</p>'
            )
            return self._send(200, "Acknowledge this incident", body)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path != "/ack":
                return self._send(404, "Not found", "<p>Nothing here.</p>")
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 4096:
                return self._send(400, "Link not accepted", '<p class="warn">Empty request.</p>')
            raw = self.rfile.read(length).decode("utf-8", "replace")
            token = (parse_qs(raw).get("t") or [""])[0]
            if not token:
                try:
                    token = str(json.loads(raw).get("t") or "")
                except ValueError:
                    token = ""
            status, title, body = service.claim_and_forward(token, self._remote())
            return self._send(status, title, body)

    return Handler


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="Signed-link ACK endpoint for the drowning alert chain")
    parser.add_argument("--check", action="store_true", help="print the resolved configuration and exit")
    args = parser.parse_args(argv)

    config = Config()
    if args.check or config.problems():
        print(json.dumps(config.redacted(), indent=2))
        problems = config.problems()
        if problems:
            for problem in problems:
                print(f"missing: {problem}", file=sys.stderr)
            return 2
        if args.check:
            return 0

    pathlib.Path(config.db_path).parent.mkdir(parents=True, exist_ok=True)
    store = TokenStore(config.db_path)
    service = AckService(config, store)
    server = ThreadingHTTPServer((config.host, config.port), make_handler(service, config))
    print(json.dumps(config.redacted(), indent=2))
    print(f"listening on http://{config.host}:{config.port}/ack")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
