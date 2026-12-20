#!/usr/bin/env bash
# One command to get from a fresh clone to a workflow that answers its webhook.
#
#   ./up.sh              # docker compose if Docker is available, else npx n8n
#   ./up.sh --docker     # force the docker path
#   ./up.sh --npx        # force the npx path (needs your own Postgres)
#   ./up.sh --no-import  # start n8n only
#
# Docker is the default because the workflow needs a real Postgres: the dedupe
# is a primary key and the escalation claim is a single UPDATE, so a fake store
# will not do. docker-compose brings n8n and that Postgres in one command. The
# npx path works on a machine without Docker but then Postgres is your problem
# (see README.md).
set -euo pipefail

cd "$(dirname "$0")"

MODE=auto
DO_IMPORT=1
for arg in "$@"; do
  case "$arg" in
    --docker) MODE=docker ;;
    --npx) MODE=npx ;;
    --no-import) DO_IMPORT=0 ;;
    -h|--help) sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

say() { printf '\n%s\n' "$*"; }
warn() { printf '\n! %s\n' "$*" >&2; }
die() { printf '\n  x %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------- .env first
if [ ! -f .env ]; then
  cp env.template .env
  say "Wrote deploy/.env from the template. Fill in these five, then run this again:"
  cat <<'EOF'

  LIFEGUARD_CHAT_ID     the lifeguard's Telegram chat id
  SUPERVISOR_CHAT_ID    your own chat id (the escalation)
  SUPERVISOR_EMAIL      where the escalation and the closing report go
  ACK_SIGNING_SECRET    python -c "import secrets; print(secrets.token_urlsafe(32))"
  N8N_ENCRYPTION_KEY    openssl rand -hex 32

  Leave ESCALATION_WINDOW_SEC at 15 unless you have read the latency table in
  ../README.md. Leave N8N_API_KEY empty to log in with N8N_EMAIL / N8N_PASSWORD
  instead, or paste a key from Settings -> n8n API.
EOF
  exit 0
fi

# ------------------------------------------------------------------- pick mode
if [ "$MODE" = auto ]; then
  if docker compose version >/dev/null 2>&1; then MODE=docker; else MODE=npx; fi
fi

if [ "$MODE" = docker ]; then
  docker compose version >/dev/null 2>&1 || die "docker compose is not available; try ./up.sh --npx"
  say "Starting n8n and Postgres with docker compose..."
  docker compose up -d
  PORT=$(grep -E '^N8N_PORT=' .env | cut -d= -f2); PORT=${PORT:-5678}
else
  command -v node >/dev/null 2>&1 || die "node is not installed and Docker is not available; install one of them"
  command -v npx >/dev/null 2>&1 || die "npx is not available"
  say "Starting n8n with npx (no Docker)..."
  if ! grep -qE '^DB_POSTGRESDB_HOST=.+' .env; then
    warn "No DB_POSTGRESDB_HOST in .env, so n8n will use SQLite for its own data."
    warn "That is fine for n8n, but the workflow's ledger still needs a Postgres it"
    warn "can reach: set the Postgres credential's host when you attach it."
  fi
  set -a; . ./.env; set +a
  nohup npx --yes n8n start > n8n.log 2>&1 &
  echo $! > n8n.pid
  PORT=${N8N_PORT:-5678}
  say "n8n is starting in the background (pid $(cat n8n.pid), log: deploy/n8n.log)"
fi

# --------------------------------------------------------------------- health
say "Waiting for n8n on http://localhost:${PORT} ..."
for i in $(seq 1 60); do
  if curl -fsS "http://localhost:${PORT}/healthz" >/dev/null 2>&1; then
    say "n8n is up."
    break
  fi
  sleep 2
  if [ "$i" = 60 ]; then
    warn "n8n did not answer /healthz after 120 s."
    [ "$MODE" = npx ] && warn "last lines of deploy/n8n.log:" && tail -20 n8n.log || true
    die "giving up"
  fi
done

# --------------------------------------------------------------------- import
if [ "$DO_IMPORT" = 1 ]; then
  command -v node >/dev/null 2>&1 || die "node is needed for the import script"
  N8N_URL="http://localhost:${PORT}" node import-workflow.mjs
fi

say "Next:"
cat <<EOF

  1. Open http://localhost:${PORT} and finish the owner account if you have not.
  2. Attach the four credentials the import listed (each node's note names its
     own). Google Sheets and Gmail also need an OAuth client whose redirect URL
     is  \${WEBHOOK_URL}rest/oauth2-credential/callback
  3. Make the ACK button reachable. Telegram has to call this machine, and it
     cannot call localhost. Either run a tunnel:

       cloudflared tunnel --url http://localhost:${PORT}

     and put the https URL in WEBHOOK_URL in .env, then \`docker compose up -d\`
     again (or restart n8n), or deploy on a host with a real hostname.
  4. Fire a synthetic incident:

       node smoke-test.mjs

     It prints what you should see on your phone, in order.
EOF
