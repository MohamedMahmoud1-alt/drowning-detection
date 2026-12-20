-- The incident ledger. Two tables, and the constraints on them are the design:
-- the primary key on event_key is what makes a duplicate webhook delivery
-- harmless, and dd_incidents is the only thing allowed to decide an incident's
-- state. Google Sheets is a projection of this, not the other way round.
--
-- Runs automatically on first start of the docker-compose stack. On any other
-- Postgres, run it once by hand:
--   psql "$DATABASE_URL" -f init-db.sql

CREATE TABLE IF NOT EXISTS dd_incident_events (
  event_key   TEXT PRIMARY KEY,               -- incident_id:event_type:revision
  incident_id TEXT NOT NULL,
  event_type  TEXT NOT NULL,
  occurred_at TIMESTAMPTZ NOT NULL,
  received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS dd_incident_events_incident
  ON dd_incident_events (incident_id);

CREATE TABLE IF NOT EXISTS dd_incidents (
  incident_id           TEXT PRIMARY KEY,
  run_id                TEXT NOT NULL,
  swimmer_id            INTEGER NOT NULL,
  event_type            TEXT NOT NULL,
  state                 TEXT,
  severity              TEXT NOT NULL,
  status                TEXT NOT NULL DEFAULT 'OPEN',
  created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
  first_event_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_event_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  escalation_window_sec NUMERIC NOT NULL DEFAULT 15,
  dispatched_at         TIMESTAMPTZ,
  escalate_due_at       TIMESTAMPTZ,
  alert_chat_id         TEXT,
  alert_message_id      TEXT,
  alert_sent_at         TIMESTAMPTZ,
  alert_error           TEXT,
  escalated_at          TIMESTAMPTZ,
  escalation_sent_at    TIMESTAMPTZ,
  acked_at              TIMESTAMPTZ,
  acked_by              TEXT,
  ack_source            TEXT,
  response_sec          NUMERIC,
  surfaced_at           TIMESTAMPTZ,
  closed_at             TIMESTAMPTZ,
  close_reason          TEXT,
  sheet_synced          BOOLEAN NOT NULL DEFAULT FALSE,
  sheet_row             INTEGER,
  payload_json          JSONB NOT NULL
);

-- The watchdog scans this on a schedule; keep it cheap.
CREATE INDEX IF NOT EXISTS dd_incidents_due
  ON dd_incidents (escalate_due_at) WHERE status = 'OPEN';

CREATE INDEX IF NOT EXISTS dd_incidents_open
  ON dd_incidents (status) WHERE status IN ('OPEN', 'ESCALATED');
