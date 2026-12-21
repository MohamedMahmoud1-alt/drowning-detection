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
#
# Safe to run again: an instance that is already up is left alone, and the import
# updates the workflow in place instead of creating a second one.
set -euo pipefail

cd "$(dirname "$0")"

MODE=auto
DO_IMPORT=1
for arg in "$@"; do
  case "$arg" in
    --docker) MODE=docker ;;
    --npx) MODE=npx ;;
    --no-import) DO_IMPORT=0 ;;
    -h|--help) sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

say() { printf '\n%s\n' "$*"; }
warn() { printf '\n! %s\n' "$*" >&2; }
die() { printf '\n  x %s\n' "$*" >&2; exit 1; }

env_value() { grep -E "^$1=" .env 2>/dev/null | head -1 | cut -d= -f2- | sed 's/[[:space:]]*$//' || true; }

# ------------------------------------------------------------------ .env first
if [ ! -f .env ]; then
  cp env.template .env
  say "Wrote deploy/.env from the template. Fill in these six, then run this again:"
  cat <<'EOF'

  LIFEGUARD_CHAT_ID     the lifeguard's Telegram chat id
  SUPERVISOR_CHAT_ID    your own chat id (the escalation)
  SUPERVISOR_EMAIL      where the escalation and the closing report go
  ACK_SIGNING_SECRET    python -c "import secrets; print(secrets.token_urlsafe(32))"
  N8N_ENCRYPTION_KEY    openssl rand -hex 32
  TELEGRAM_BOT_TOKEN    the bot the alerts come from (the poller needs it too)

  Leave ESCALATION_WINDOW_SEC at 15 unless you have read the latency table in
  ../README.md. Leave N8N_API_KEY empty to log in with N8N_EMAIL / N8N_PASSWORD
  instead, or paste a key from Settings -> n8n API.
EOF
  exit 0
fi

# ------------------------------------------------------------------- preflight
# Starting with an empty chat id produces a workflow whose first alert fails for
# a reason that looks unrelated, so stop here instead.
MISSING=()
for key in LIFEGUARD_CHAT_ID SUPERVISOR_CHAT_ID SUPERVISOR_EMAIL ACK_SIGNING_SECRET N8N_ENCRYPTION_KEY TELEGRAM_BOT_TOKEN; do
  [ -z "$(env_value "$key")" ] && MISSING+=("$key")
done
if [ ${#MISSING[@]} -gt 0 ]; then
  warn "these are still empty in deploy/.env:"
  printf '    %s\n' "${MISSING[@]}" >&2
  die "fill them in and run this again"
fi
SECRET_LEN=$(env_value ACK_SIGNING_SECRET | wc -c | tr -d ' ')
[ "$SECRET_LEN" -lt 17 ] && warn "ACK_SIGNING_SECRET is short; use 32+ characters (it signs the ACK button)"
if [ -z "$(env_value N8N_API_KEY)" ] && { [ -z "$(env_value N8N_EMAIL)" ] || [ -z "$(env_value N8N_PASSWORD)" ]; }; then
  warn "no N8N_API_KEY and no N8N_EMAIL / N8N_PASSWORD: the import will not be able to authenticate."
  warn "Start n8n, create an API key in Settings -> n8n API, put it in .env, then run this again."
fi

# ------------------------------------------------------------------- pick mode
if [ "$MODE" = auto ]; then
  if docker compose version >/dev/null 2>&1 || docker-compose version >/dev/null 2>&1; then
    MODE=docker
  else
    MODE=npx
  fi
fi

if [ "$MODE" = docker ]; then
  if docker compose version >/dev/null 2>&1; then
    COMPOSE="docker compose"
  elif command -v docker-compose >/dev/null 2>&1; then
    COMPOSE="docker-compose"
    warn "using the old docker-compose binary; 'docker compose' is the supported one"
  else
    die "docker compose is not available; try ./up.sh --npx"
  fi
fi

# --------------------------------------------------------------- http client
if command -v curl >/dev/null 2>&1; then
  FETCH() { curl -fsS "$1"; }
elif command -v wget >/dev/null 2>&1; then
  FETCH() { wget -qO- "$1"; }
else
  die "need curl or wget to check that n8n came up"
fi

PORT=$(env_value N8N_PORT); PORT=${PORT:-5678}
# Respect an explicit N8N_URL (a hostname, a proxy, a tunnel) instead of
# assuming localhost.
N8N_URL="${N8N_URL:-http://localhost:${PORT}}"

port_in_use() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }

wait_for_health() {
  local max="$1" waited=0
  say "Waiting for n8n on ${N8N_URL} (up to ${max}s) ..."
  while [ "$waited" -lt "$max" ]; do
    if FETCH "${N8N_URL}/healthz" >/dev/null 2>&1; then
      say "n8n is up after ${waited}s."
      return 0
    fi
    sleep 5
    waited=$((waited + 5))
    if [ $((waited % 30)) -eq 0 ]; then
      printf '  ... %ss\n' "$waited"
    fi
  done
  return 1
}

# ------------------------------------------------------------------- start it
if [ "$MODE" = docker ]; then
  if [ -n "$($COMPOSE ps -q n8n 2>/dev/null || true)" ]; then
    say "n8n is already running (docker); leaving it up."
  else
    port_in_use "$PORT" && die "port ${PORT} is already in use by something else.
    Set N8N_PORT=5679 in .env, or stop the process using it (lsof -i :${PORT})."
    say "Starting n8n and Postgres with $COMPOSE ..."
    $COMPOSE up -d
  fi
  WAIT_MAX=${N8N_WAIT_SEC:-120}
else
  command -v node >/dev/null 2>&1 || die "node is not installed and Docker is not available; install one of them"
  command -v npx >/dev/null 2>&1 || die "npx is not available"
  if [ -f n8n.pid ] && kill -0 "$(cat n8n.pid)" 2>/dev/null; then
    say "n8n is already running (pid $(cat n8n.pid)); leaving it up."
  else
    port_in_use "$PORT" && die "port ${PORT} is already in use by something else.
    Set N8N_PORT=5679 in .env, or stop the process using it (lsof -i :${PORT})."
    if ! grep -qE '^DB_POSTGRESDB_HOST=.+' .env; then
      warn "No DB_POSTGRESDB_HOST in .env, so n8n will use SQLite for its own data."
      warn "That is fine for n8n, but the workflow's ledger still needs a Postgres it"
      warn "can reach: set the Postgres credential's host when you attach it."
    fi
    say "Starting n8n with npx. The first run downloads n8n and can take a few minutes."
    set -a; . ./.env; set +a
    nohup npx --yes n8n start > n8n.log 2>&1 &
    echo $! > n8n.pid
    say "n8n is starting in the background (pid $(cat n8n.pid), log: deploy/n8n.log)"
  fi
  WAIT_MAX=${N8N_WAIT_SEC:-600}
fi

if ! wait_for_health "$WAIT_MAX"; then
  warn "n8n did not answer /healthz after ${WAIT_MAX}s."
  if [ "$MODE" = docker ]; then
    warn "last lines of the n8n container log:"
    $COMPOSE logs --tail 20 n8n 2>&1 | sed 's/^/    /' || true
  else
    warn "last lines of deploy/n8n.log:"
    tail -20 n8n.log 2>/dev/null | sed 's/^/    /' || true
  fi
  die "giving up"
fi

# --------------------------------------------------------------------- import
if [ "$DO_IMPORT" = 1 ]; then
  command -v node >/dev/null 2>&1 || die "node is needed for the import script"
  N8N_URL="${N8N_URL}" node import-workflow.mjs
fi

say "Next:"
cat <<EOF

  1. Open ${N8N_URL} and finish the owner account if you have not.
  2. Attach the four credentials the import listed (each node's note names its
     own). Google Sheets and Gmail also need an OAuth client whose redirect URL
     is  \${WEBHOOK_URL}rest/oauth2-credential/callback
  3. Check that the ACK button can be pressed: the poller collects the taps, so
     it has to be running. On the docker path it started with the stack:

       docker compose ps            # poller must say Up
       docker compose logs -f poller   # shows each tap as it is forwarded
  4. Fire a synthetic incident:

       node smoke-test.mjs

     It prints what you should see on your phone, in order.
EOF
