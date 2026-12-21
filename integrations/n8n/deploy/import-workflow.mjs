#!/usr/bin/env node
/**
 * Push the workflow into a running n8n over its REST API, then activate it.
 *
 * No hand-importing, no dragging files into a browser. Idempotent: if a workflow
 * with the same name already exists it is updated in place, so re-running this
 * after a change is safe.
 *
 *   node import-workflow.mjs                 # uses .env
 *   node import-workflow.mjs --dry-run       # show what it would do
 *   N8N_URL=http://host:5678 N8N_API_KEY=... node import-workflow.mjs
 *
 * Auth: an n8n API key (Settings -> n8n API -> Create an API key) is the
 * supported way. If no key is set, it falls back to logging in with the owner
 * email and password, which uses n8n's internal REST API and may break on a
 * future version; a warning says so.
 */
import { readFileSync, existsSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const WORKFLOW_FILE = join(HERE, '..', 'workflows', 'drowning-incident-alert.json');
const ENV_FILE = join(HERE, '.env');
const DRY_RUN = process.argv.includes('--dry-run');

// --------------------------------------------------------------------- config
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
const N8N_URL = (env.N8N_URL || env.WEBHOOK_URL || 'http://localhost:5678').replace(/\/+$/, '');
const API_KEY = env.N8N_API_KEY || '';
const EMAIL = env.N8N_EMAIL || '';
const PASSWORD = env.N8N_PASSWORD || '';

// ------------------------------------------------------------------- helpers
const log = (...args) => console.log(...args);
const fail = (message, hint) => {
  console.error(`\n  x ${message}`);
  if (hint) console.error(`    ${hint}`);
  process.exit(1);
};

let cookie = '';

async function api(path, { method = 'GET', body, useInternal = false } = {}) {
  const headers = { 'Content-Type': 'application/json' };
  if (useInternal) {
    if (cookie) headers.Cookie = cookie;
  } else if (API_KEY) {
    headers['X-N8N-API-KEY'] = API_KEY;
  }
  const response = await fetch(`${N8N_URL}${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { raw: text }; }
  if (!response.ok) {
    const message = data?.message || data?.error || response.statusText;
    const error = new Error(`${method} ${path} -> ${response.status} ${Array.isArray(message) ? JSON.stringify(message) : message}`);
    error.status = response.status;
    error.data = data;
    throw error;
  }
  const setCookie = response.headers.get('set-cookie');
  if (setCookie) cookie = setCookie.split(';')[0];
  return data;
}

/** n8n's public API validates the settings object; send only the keys it knows. */
function publicSettings(settings = {}) {
  const allowed = ['executionOrder', 'saveManualExecutions', 'saveDataSuccessExecution',
    'saveDataErrorExecution', 'timezone', 'callerPolicy', 'errorWorkflow'];
  return Object.fromEntries(Object.entries(settings).filter(([k]) => allowed.includes(k)));
}

/** Only the node keys every n8n version accepts, for the retry after a 400. */
function minimalNodes(nodes) {
  return nodes.map((n) => ({
    parameters: n.parameters || {},
    name: n.name,
    type: n.type,
    typeVersion: n.typeVersion,
    position: n.position,
  }));
}

function summarise(nodes) {
  const counts = new Map();
  for (const node of nodes) {
    const notes = node.notes || '';
    if (!notes.includes('credential:')) continue;
    // The note reads "credential: Postgres (drowning-ledger). <why>", so stop at
    // the end of the first sentence.
    const name = notes.split('credential:')[1].split('. ')[0].replace(/\.$/, '').trim();
    counts.set(name, (counts.get(name) || 0) + 1);
  }
  return [...counts.entries()].sort((a, b) => b[1] - a[1]);
}

// ---------------------------------------------------------------------- main
async function main() {
  if (!existsSync(WORKFLOW_FILE)) fail(`workflow not found: ${WORKFLOW_FILE}`);
  const workflow = JSON.parse(readFileSync(WORKFLOW_FILE, 'utf8'));
  const nodes = workflow.nodes.filter((n) => n.type !== 'n8n-nodes-base.stickyNote');

  log(`\nn8n:      ${N8N_URL}`);
  log(`workflow: ${workflow.name} (${nodes.length} nodes, ${workflow.nodes.length - nodes.length} notes)`);

  try {
    await api('/healthz');
  } catch (error) {
    fail(`cannot reach n8n at ${N8N_URL} (${error.message})`,
      'is it running?  docker compose up -d   or   npx n8n start');
  }

  let useInternal = false;
  if (!API_KEY) {
    if (!EMAIL || !PASSWORD) {
      fail('no N8N_API_KEY and no N8N_EMAIL / N8N_PASSWORD in .env',
        'create an API key in n8n: Settings -> n8n API -> Create an API key, then set N8N_API_KEY');
    }
    useInternal = true;
    log('auth:     owner login (no API key set; this uses the internal API and may break on a newer n8n)');
    try {
      await api('/rest/login', { method: 'POST', useInternal: true,
        body: { emailOrLdapLoginId: EMAIL, password: PASSWORD } });
    } catch (error) {
      fail(`login failed: ${error.message}`, 'check N8N_EMAIL / N8N_PASSWORD, or set an API key instead');
    }
  } else {
    log('auth:     API key');
  }

  // --- find an existing workflow with this name, so a re-run updates it -------
  let existing = null;
  try {
    if (useInternal) {
      const list = await api('/rest/workflows', { useInternal: true });
      existing = (list.data || []).find((w) => w.name === workflow.name) || null;
    } else {
      const list = await api('/api/v1/workflows?limit=250');
      existing = (list.data || []).find((w) => w.name === workflow.name) || null;
    }
  } catch (error) {
    if (error.status === 401 || error.status === 403) {
      fail(`n8n rejected the API key (HTTP ${error.status})`,
        'create a new key in Settings -> n8n API and update N8N_API_KEY, or clear N8N_API_KEY and set N8N_EMAIL / N8N_PASSWORD');
    }
    throw error;
  }

  const payload = {
    name: workflow.name,
    nodes: workflow.nodes,
    connections: workflow.connections,
    settings: publicSettings(workflow.settings),
  };

  if (DRY_RUN) {
    log(`\ndry run: would ${existing ? `update workflow ${existing.id}` : 'create the workflow'}`);
    log(`dry run: would activate it`);
    return;
  }

  // --- create or update ------------------------------------------------------
  async function write(body, attemptLabel) {
    if (existing) {
      if (useInternal) {
        await api(`/rest/workflows/${existing.id}`, { method: 'PATCH', useInternal: true,
          body: { ...body, versionId: existing.versionId } });
      } else {
        await api(`/api/v1/workflows/${existing.id}`, { method: 'PUT', body });
      }
      return existing.id;
    }
    const created = useInternal
      ? await api('/rest/workflows', { method: 'POST', useInternal: true, body: { ...body, active: false } })
      : await api('/api/v1/workflows', { method: 'POST', body });
    return (created.data || created).id;
  }

  let id;
  try {
    id = await write(payload, 'full');
    log(`\n${existing ? 'updated:' : 'created:'}  workflow ${id}`);
  } catch (error) {
    if (error.status === 400) {
      // One retry with only the node keys every version accepts.
      try {
        id = await write({ ...payload, nodes: minimalNodes(payload.nodes) }, 'minimal');
        log(`\n${existing ? 'updated:' : 'created:'}  workflow ${id} (after stripping node extras the API did not accept)`);
      } catch (retryError) {
        console.error('\n  the API rejected the workflow body, twice:');
        console.error('  ' + JSON.stringify(retryError.data || retryError.message, null, 2).split('\n').join('\n  '));
        fail('import failed', 'import the JSON by hand instead: n8n -> Workflows -> Import from File');
      }
    } else if (error.status === 401 || error.status === 403) {
      fail(`n8n rejected the API key (HTTP ${error.status})`,
        'create a new key in Settings -> n8n API and update N8N_API_KEY');
    } else {
      fail(error.message);
    }
  }

  // --- activate, so the webhook and the Telegram trigger are live -------------
  try {
    if (useInternal) {
      await api(`/rest/workflows/${id}/activate`, { method: 'POST', useInternal: true, body: {} });
    } else {
      await api(`/api/v1/workflows/${id}/activate`, { method: 'POST', body: {} });
    }
    log('active:   yes');
  } catch (error) {
    console.error(`\n  ! could not activate automatically: ${error.message}`);
    console.error('    activate it in the UI; until then the webhook does not answer.');
  }

  // --- what was created, and what still needs a credential -------------------
  const webhookNode = workflow.nodes.find((n) => n.name === 'Webhook: incident in');
  const ackNode = workflow.nodes.find((n) => n.name === 'Telegram: ACK callback');
  const path = webhookNode?.parameters?.path || 'drowning/incident';
  log('\nendpoints');
  log(`  incident webhook   ${N8N_URL}/webhook/${path}`);
  if (ackNode?.type === 'n8n-nodes-base.webhook') {
    log(`  ack webhook        ${N8N_URL}/webhook/${ackNode.parameters.path}`);
    log('                     local only: deploy/telegram-poll.mjs posts each button tap here');
  } else if (ackNode?.type === 'n8n-nodes-base.telegramTrigger') {
    log(`  telegram trigger   ${N8N_URL}/webhook/${ackNode.webhookId}`);
    log('                     n8n registers this with Telegram; it needs a public URL');
  }
  log(`  editor             ${N8N_URL}/workflow/${id}`);

  log('\ncredentials still to attach (open each node, pick or create the credential)');
  for (const [name, count] of summarise(workflow.nodes)) {
    log(`  - ${name}  (${count} node${count === 1 ? '' : 's'})`);
  }
  log('\nnext: fill .env, attach the credentials, then');
  log('  node smoke-test.mjs\n');
}

main().catch((error) => fail(error.message));
