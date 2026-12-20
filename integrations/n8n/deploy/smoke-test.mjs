#!/usr/bin/env node
/**
 * Fire one synthetic incident through the whole chain and tell you what you
 * should see on your phone.
 *
 *   node smoke-test.mjs              # critical, swimmer 3, with a real frame
 *   node smoke-test.mjs --no-image   # text-only alert (the no-frame path)
 *   node smoke-test.mjs --warning    # a warning instead of a critical alarm
 *
 * It posts the same body the pipeline posts. The frame is site/assets/frame_01.jpg,
 * so the photo you get is an actual frame from this project's test clip.
 *
 * Run it twice to see deduplication: the second run returns duplicate: true and
 * sends no second alert, because the event key is identical.
 */
import { readFileSync, existsSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { randomBytes } from 'node:crypto';

const HERE = dirname(fileURLToPath(import.meta.url));
const ENV_FILE = join(HERE, '.env');
const FRAME = join(HERE, '..', '..', '..', 'site', 'assets', 'frame_01.jpg');
const TINY_JPEG = '/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q==';

const args = process.argv.slice(2);
const WITH_IMAGE = !args.includes('--no-image');
const WARNING = args.includes('--warning');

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
const URL = env.N8N_WEBHOOK_URL || 'http://localhost:5678/webhook/drowning/incident';
const WINDOW = Number(env.ESCALATION_WINDOW_SEC || 15);

let image = null;
if (WITH_IMAGE) {
  image = existsSync(FRAME)
    ? { mime: 'image/jpeg', b64: readFileSync(FRAME).toString('base64'), width: 1280, height: 720,
        crop: [480, 250, 610, 390], source: 'site/assets/frame_01.jpg' }
    : { mime: 'image/jpeg', b64: TINY_JPEG, width: 1, height: 1, crop: null, source: 'embedded 1x1 jpeg' };
}

const now = Date.now();
const stamp = new Date(now).toISOString();
// A fresh run id per invocation, so re-running creates a new incident; run it
// twice with --same-id to see the duplicate path instead.
const runId = args.includes('--same-id') ? 'smoke' : `smoke-${randomBytes(3).toString('hex')}`;
const incidentId = `dd-${runId}-003-01`;
const eventType = WARNING ? 'SUBMERSION_WARNING' : 'CRITICAL_DROWNING_ALARM';

const payload = {
  schema_version: 1,
  kind: 'incident',
  delivery_id: randomBytes(8).toString('hex'),
  event_key: `${incidentId}:${eventType}:1`,
  incident_id: incidentId,
  run_id: runId,
  occurred_at: stamp,
  occurred_at_epoch: now / 1000,
  event_type: eventType,
  state: WARNING ? 'SUBMERGED_WARNING' : 'SUBMERGED_CRITICAL',
  severity: WARNING ? 'warning' : 'critical',
  details: `${eventType}: smoke test, swimmer #3 underwater 10.20s`,
  swimmer: {
    canonical_id: 3, raw_ids: [12, 19], box: [512.0, 288.0, 576.0, 352.0],
    confidence: 0.42, drown_ema: 0.71, risk_score: 0.93, submerged_sec: 10.2,
  },
  location: {
    pool: env.N8N_POOL_NAME || 'main',
    zone: 'main: lane 3 of 6, deep end',
    normalized_xy: [0.425, 0.444], pixel_xy: [544.0, 320.0],
    frame_size: [1280, 720], water_roi_polygon: null,
  },
  source: {
    source_id: env.N8N_INCIDENT_SOURCE_ID || 'pool_cam_01',
    video: 'smoke-test', fps: 30, frame_idx: 372, stream_sec: 12.4,
  },
  media: { frame: image, clip: { path: null, available: false } },
  ack: { mode: 'inline_callback', ttl_sec: 3600, link: null },
};

console.log(`\nposting to ${URL}`);
console.log(`  incident: ${incidentId}`);
console.log(`  event:    ${eventType}`);
console.log(`  image:    ${image ? image.source : 'none (text-only path)'}\n`);

let response;
try {
  response = await fetch(URL, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-Idempotency-Key': payload.event_key,
    },
    body: JSON.stringify(payload),
  });
} catch (error) {
  console.error(`  x could not reach the webhook: ${error.message}`);
  console.error('    is n8n running and the workflow active?  node import-workflow.mjs');
  process.exit(1);
}

const text = await response.text();
let body = text;
try { body = JSON.stringify(JSON.parse(text)); } catch { /* keep the raw text */ }

if (!response.ok) {
  console.error(`  x HTTP ${response.status}: ${body}`);
  if (response.status === 404) {
    console.error('    the webhook path is not registered: is the workflow active?');
  }
  process.exit(1);
}

console.log(`  HTTP ${response.status}  ${body}\n`);

if (body.includes('"duplicate":true')) {
  console.log('This was a duplicate delivery: the incident already existed, so nothing new was sent.');
  console.log('That is the deduplication working. Run without --same-id for a fresh incident.\n');
  process.exit(0);
}

console.log('What you should see now, in this order:\n');
if (WITH_IMAGE) {
  console.log(`  1. within ~2 s   a Telegram photo in the lifeguard chat, captioned`);
  console.log(`                   "${WARNING ? 'WARNING' : 'CRITICAL'} - swimmer #3", the pool location,`);
  console.log(`                   and a button: "I'm responding"`);
} else {
  console.log(`  1. within ~2 s   a Telegram message in the lifeguard chat (no photo, because`);
  console.log(`                   this payload has no frame) with the same button`);
}
console.log(`  2. same moment    a new row in the Google Sheet, status OPEN, incident`);
console.log(`                   ${incidentId}`);
console.log(`  3. when you tap   the button turns into "Acknowledged - N.Ns", a summary`);
console.log(`                   appears on the row, status becomes CLOSED_ACKED, and the`);
console.log(`                   closing report arrives by email`);
console.log(`  4. if you wait    ${WINDOW} s without tapping, the supervisor chat gets an`);
console.log(`                   "ESCALATION - no acknowledgement" message and an email,`);
console.log(`                   and the row shows ESCALATED. A tap after that still`);
console.log(`                   closes it, as CLOSED_LATE_ACK, with the real response time.`);
console.log(`\nIf step 1 never arrives: check that the Telegram credential is attached to`);
console.log(`"Telegram: send alert" and that LIFEGUARD_CHAT_ID is the chat you are looking`);
console.log(`at. If the photo arrives without a button, the inline keyboard is the thing`);
console.log(`to look at (see README.md, "What to check first after import").\n`);
