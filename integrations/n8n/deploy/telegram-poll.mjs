#!/usr/bin/env node
/**
 * Deliver Telegram button taps to a local n8n, without a public URL.
 *
 * Telegram can only call a webhook over public HTTPS, and a laptop running n8n
 * has no public address. So nothing is pushed to us: this asks Telegram for the
 * taps instead (getUpdates, outbound only, no open port, no tunnel, no URL that
 * changes when the machine reboots) and posts each one to the workflow's ACK
 * webhook on localhost.
 *
 * It replaces the Telegram Trigger node. The node sets a webhook on activation,
 * and Telegram refuses getUpdates while a webhook is set, so the two cannot run
 * together: this deletes any webhook on startup for exactly that reason.
 *
 *   node telegram-poll.mjs                 # run until Ctrl+C
 *   node telegram-poll.mjs --once          # one batch, then exit (smoke test)
 *   node telegram-poll.mjs --dry-run       # fetch, print, do not forward
 *
 * Environment (from deploy/.env, then the process):
 *   TELEGRAM_BOT_TOKEN     the bot the alerts come from
 *   N8N_URL                default http://localhost:5678
 *   ACK_WEBHOOK_PATH       default telegram/ack
 *   TELEGRAM_API_BASE      default https://api.telegram.org (tests point it elsewhere)
 *
 * An update is only confirmed to Telegram (offset advanced) after n8n accepted
 * it, so a tap is never lost to a restart or a momentary failure of n8n. That is
 * the whole point of this process: an acknowledgement that vanishes silently is
 * worse than no button at all.
 */
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const ENV_FILE = join(HERE, '.env');
const ONCE = process.argv.includes('--once');
const DRY_RUN = process.argv.includes('--dry-run');

function loadEnv() {
  if (!existsSync(ENV_FILE)) return {};
  const out = {};
  for (const line of readFileSync(ENV_FILE, 'utf8').split('\n')) {
    const m = line.match(/^\s*([A-Z0-9_]+)\s*=\s*(.*)$/);
    if (m) out[m[1]] = m[2].trim().replace(/^['"]|['"]$/g, '');
  }
  return out;
}

const env = { ...loadEnv(), ...process.env };
const TOKEN = env.TELEGRAM_BOT_TOKEN || '';
const API_BASE = (env.TELEGRAM_API_BASE || 'https://api.telegram.org').replace(/\/+$/, '');
const N8N_URL = (env.N8N_URL || 'http://localhost:5678').replace(/\/+$/, '');
const ACK_PATH = (env.ACK_WEBHOOK_PATH || 'telegram/ack').replace(/^\/+/, '');
const FORWARD_URL = `${N8N_URL}/webhook/${ACK_PATH}`;
const POLL_TIMEOUT = Number(env.TELEGRAM_POLL_TIMEOUT_SEC || 25);
const MAX_BACKOFF_MS = 30_000;

const log = (...args) => console.log('[poll]', ...args);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function fail(message, hint) {
  console.error(`\n  x ${message}`);
  if (hint) console.error(`    ${hint}`);
  process.exit(1);
}

if (!TOKEN) {
  fail('TELEGRAM_BOT_TOKEN is empty in deploy/.env',
    'Use the same bot token the n8n Telegram credential holds (from @BotFather).');
}

let stopping = false;
for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => {
    if (stopping) process.exit(0);
    stopping = true;
    log(`${signal}: finishing the current request and stopping`);
  });
}

async function telegram(method, params = {}) {
  const response = await fetch(`${API_BASE}/bot${TOKEN}/${method}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  });
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { raw: text }; }
  if (!response.ok || (data && data.ok === false)) {
    const description = (data && data.description) || response.statusText;
    const error = new Error(`${method} -> ${response.status} ${description}`);
    error.status = response.status;
    error.description = description;
    throw error;
  }
  return data;
}

/** Telegram keeps a webhook until it is deleted, and getUpdates refuses to run while one is set. */
async function clearWebhook() {
  try {
    const result = await telegram('deleteWebhook', { drop_pending_updates: false });
    log('webhook cleared (nothing was pushed to this machine before, and nothing is now)');
    return result;
  } catch (error) {
    fail(`could not clear the Telegram webhook: ${error.message}`,
      'Check TELEGRAM_BOT_TOKEN, and that this machine can reach api.telegram.org.');
  }
}

async function forward(update) {
  if (DRY_RUN) {
    log(`dry run: would forward update ${update.update_id} to ${FORWARD_URL}`);
    return true;
  }
  try {
    const response = await fetch(FORWARD_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(update),
    });
    if (response.ok) return true;
    const body = (await response.text()).slice(0, 200);
    log(`n8n answered ${response.status} for update ${update.update_id}: ${body}`);
    if (response.status === 404) {
      log('a 404 means the workflow is not active, so /webhook/telegram/ack is not registered:');
      log('  node import-workflow.mjs    (or activate it in the editor)');
    }
    return false;
  } catch (error) {
    log(`n8n is not reachable at ${FORWARD_URL}: ${error.message}`);
    return false;
  }
}

async function deliver(update) {
  const attempt = { delay: 1000 };
  for (;;) {
    if (await forward(update)) return true;
    if (ONCE || stopping) return false;
    log(`retrying update ${update.update_id} in ${attempt.delay / 1000}s (is n8n up?)`);
    await sleep(attempt.delay);
    attempt.delay = Math.min(attempt.delay * 2, MAX_BACKOFF_MS);
  }
}

async function main() {
  log(`forwarding taps to ${FORWARD_URL}`);
  if (!DRY_RUN) await clearWebhook();

  let offset = 0;
  while (!stopping) {
    let batch;
    try {
      batch = await telegram('getUpdates', {
        offset,
        timeout: POLL_TIMEOUT,
        allowed_updates: ['callback_query'],
      });
    } catch (error) {
      if (error.status === 409) {
        fail('Telegram says a webhook is set, so getUpdates is refused',
          'Delete it: the "Telegram: ACK callback" trigger must be a webhook node, not a trigger.\n' +
          '    Re-import the workflow (node import-workflow.mjs), then run this again.');
      }
      log(`getUpdates failed: ${error.message}; retrying in 5s`);
      await sleep(5000);
      continue;
    }

    const updates = (batch && batch.result) || [];
    for (const update of updates) {
      if (!update.callback_query) {
        offset = update.update_id + 1;              // nothing for the workflow to do
        continue;
      }
      const delivered = await deliver(update);
      if (!delivered) {
        log(`update ${update.update_id} was not delivered; it stays queued in Telegram`);
        if (ONCE) process.exitCode = 1;
        break;
      }
      offset = update.update_id + 1;                // confirmed: Telegram can forget it
      log(`update ${update.update_id} forwarded`);
    }
    if (ONCE) return;
    if (updates.length === 0) await sleep(250);
  }
  log('stopped');
}

main().catch((error) => {
  console.error(`\n  x ${error.message}`);
  process.exit(1);
});
