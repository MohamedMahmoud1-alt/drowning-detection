# Signed-link ACK endpoint

Only needed for the WhatsApp adapter. With `CHANNEL=telegram` the ACK is an
inline button and this service does not run.

A WhatsApp message cannot carry a button through WAHA, so the acknowledgement has
to be a URL in the message body. A public URL needs three things that a workflow
cannot give it: it must be unguessable, spendable once, and bound to one
incident. `server.py` provides them and nothing else: about 350 lines, standard
library only.

## Why this is a service and not an n8n Code node

The brief assumed n8n could not verify a signature without a Code node. It can:
`require('crypto')` is available in a Code node, and the Telegram path signs and
verifies HMACs there today.

What n8n cannot do is make **"once"** true. Two people can press the same link at
the same moment, and n8n has no store where a write either wins or loses. A
database constraint does, so the service is: a token store with a unique index on
the token id and on the incident id, plus a forward to the workflow once the
claim succeeds. If you already run Postgres, the same two constraints move there
unchanged; SQLite is here because one small process beside one pool does not need
more.

## Where to host it

Anywhere that gives it a stable HTTPS hostname and a persistent disk:

- **A small VPS** (1 vCPU, 512 MB is enough) behind Caddy or nginx for TLS. The
  simplest option and the one that keeps the store local.
- **Google Cloud Run / Fly.io / Render**, with a mounted volume for the SQLite
  file, or Postgres if the service must scale past one instance. Note that
  Cloud Run scales to zero and back with an empty filesystem unless a volume is
  mounted, which would silently reset the used-token table.
- **Not on the same box as n8n if that box is not reachable from the phone's
  network.** The link is pressed from a phone at a pool, over mobile data.

It does not need to be fast: one press, a few rows. It does need to be up, and it
needs the same `ACK_SIGNING_SECRET` the emitter used to sign.

## Configuration

| Variable | Meaning |
| --- | --- |
| `ACK_SIGNING_SECRET` | 32+ random bytes, identical to the emitter's. Signs and verifies the token. |
| `N8N_ACK_WEBHOOK_URL` | The workflow's ACK webhook (`/webhook/drowning/ack`). |
| `ACK_SERVICE_TOKEN` | Sent as `X-Ack-Service-Token`; the workflow's header auth checks it. |
| `ACK_LISTEN_HOST`, `ACK_LISTEN_PORT` | Default `0.0.0.0:8080`. |
| `ACK_STORE_PATH` | SQLite file, default `/var/lib/drowning-ack/acks.sqlite3`. |
| `ACK_FORWARD_TIMEOUT_SEC` | Default `8`. |
| `ACK_POOL_LABEL` | Shown in the page footer. |

```bash
python integrations/n8n/ack_service/server.py --check     # resolved config, secret redacted
python integrations/n8n/ack_service/server.py             # serve
```

## What the lifeguard sees

1. `GET /ack?t=<token>` shows "Acknowledge this incident" with the swimmer, the
   event and the incident id, and one button. **Nothing is spent yet.** A link
   preview, a scanner or a messenger unfurler can fetch this page without
   burning the acknowledgement.
2. `POST /ack` spends the token, forwards to the workflow, and answers with the
   response time the workflow recorded.
3. A second press says "already acknowledged" and changes nothing.
4. If the workflow is unreachable the claim is released and the page says to
   press again, rather than leaving a dead link and a silent incident.

## What it does not do

- It does not verify that the person pressing is a lifeguard. The token is the
  credential, and it travelled through WhatsApp. A shared phone at the pool is
  the expected case; a forwarded message is the risk, and the mitigation is the
  short token lifetime (`ACK_TOKEN_TTL_SEC`, default 3600) plus the fact that a
  second press cannot overwrite the first.
- It does not rate limit. Put it behind a proxy that does, or accept that a
  forged token is rejected by HMAC before any work happens.
- It does not log tokens. The access log prints the method, the path and the
  status, never the query string, because the query string is the credential.
