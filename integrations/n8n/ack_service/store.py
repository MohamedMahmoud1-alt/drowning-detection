"""Single-use bookkeeping for signed ACK links.

A signature proves a token is genuine. It does not stop the same genuine token
being replayed, and a drowning ACK that can be replayed is worse than useless:
it would let a stale link close a later incident, or let a double tap overwrite
the response time that is the whole point of the record.

Two uniqueness rules do the work, and both are database constraints rather than
application logic, because application logic loses races:

``PRIMARY KEY (jti)``
    one issued token is consumed once, whoever presents it;

``UNIQUE (incident_id)``
    an incident is acknowledged once, even if two different tokens were issued
    for it (a re-sent alert, a second lifeguard).

SQLite here because the service is one small process next to one pool; the same
two constraints work unchanged on Postgres if it ever needs to run on more than
one instance.
"""
from __future__ import annotations

import sqlite3
import threading
from typing import Optional

CLAIM_CONSUMED = "CONSUMED"
CLAIM_ALREADY_USED = "ALREADY_USED"
CLAIM_INCIDENT_ALREADY_ACKED = "INCIDENT_ALREADY_ACKED"

SCHEMA = """
CREATE TABLE IF NOT EXISTS acks (
    jti         TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL UNIQUE,
    acked_at    REAL NOT NULL,
    source      TEXT NOT NULL DEFAULT 'link'
);
CREATE INDEX IF NOT EXISTS acks_incident ON acks (incident_id);
"""


class TokenStore:
    """Records which tokens have been spent. Safe across threads and processes."""

    def __init__(self, path: str = ":memory:") -> None:
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.executescript(SCHEMA)

    def claim(self, jti: str, incident_id: str, acked_at: float, source: str = "link") -> str:
        """Try to spend a token. Returns one of the three ``CLAIM_*`` constants."""
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO acks (jti, incident_id, acked_at, source) VALUES (?, ?, ?, ?)",
                    (jti, incident_id, acked_at, source),
                )
                return CLAIM_CONSUMED
            except sqlite3.IntegrityError:
                row = self._conn.execute(
                    "SELECT jti FROM acks WHERE jti = ? OR incident_id = ?", (jti, incident_id)
                ).fetchone()
                if row is not None and row[0] == jti:
                    return CLAIM_ALREADY_USED
                return CLAIM_INCIDENT_ALREADY_ACKED

    def release(self, jti: str) -> None:
        """Give a claim back, for when the forward to the workflow failed.

        Releasing is safe because nothing downstream was recorded: the workflow
        either accepted the ACK (in which case the release would be wrong) or
        refused it. The server only releases on a transport error.
        """
        with self._lock:
            self._conn.execute("DELETE FROM acks WHERE jti = ?", (jti,))

    def first_ack(self, incident_id: str) -> Optional[float]:
        with self._lock:
            row = self._conn.execute(
                "SELECT acked_at FROM acks WHERE incident_id = ?", (incident_id,)
            ).fetchone()
            return float(row[0]) if row else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()
