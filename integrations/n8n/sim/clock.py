"""A clock the simulation can move, so timing rules are testable.

The real workflow's timing comes from Postgres ``now()`` and from n8n's Wait
node. The simulation replaces both with one object that only moves when a stub
consumes time (a network call) or the test advances it explicitly. Nothing in
``sim/`` reads ``time.time()`` directly, which is what makes "the escalation
fires at 8.000 s and not at 7.999 s" an assertion rather than a hope.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Optional

#: 2026-12-20T12:00:00Z, an arbitrary fixed instant so runs are reproducible.
DEFAULT_EPOCH = 1797768000.0


class Clock:
    """Read-only clock interface used by every simulated component."""

    def now(self) -> float:
        raise NotImplementedError

    def advance(self, seconds: float) -> float:
        raise NotImplementedError

    def iso(self, moment: Optional[float] = None) -> str:
        stamp = self.now() if moment is None else moment
        return datetime.fromtimestamp(stamp, timezone.utc).astimezone().isoformat(timespec="milliseconds")

    def hhmmss(self, moment: Optional[float] = None) -> str:
        stamp = self.now() if moment is None else moment
        return datetime.fromtimestamp(stamp, timezone.utc).astimezone().strftime("%H:%M:%S")


class ManualClock(Clock):
    """A clock that moves only when told to."""

    def __init__(self, start: float = DEFAULT_EPOCH) -> None:
        self._now = float(start)

    def now(self) -> float:
        return self._now

    def advance(self, seconds: float) -> float:
        if seconds < 0:
            raise ValueError("a manual clock does not run backwards")
        self._now += float(seconds)
        return self._now

    def set(self, moment: float) -> float:
        self._now = float(moment)
        return self._now


class RealClock(Clock):
    """Wall clock, for running the same workflow against real services."""

    def now(self) -> float:
        return time.time()

    def advance(self, seconds: float) -> float:
        raise NotImplementedError("a real clock cannot be advanced")
