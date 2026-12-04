"""
pace.py -- how fast a run is going, and when it will finish, from the
progress reports it already makes.

A run reported a phase, a count and, for some phases, a percentage. Twenty-
four hours into a 500 GB walk the examiner could not tell whether it was
nearly done or a tenth of the way (v2026.12.348). This turns the same
reports into a rate and an estimate.

The rate is measured over the last few minutes rather than since the start,
so a phase that sped up or slowed down -- a stretch of large videos, then a
folder of small databases -- is estimated from how it is going now. An
estimate is not given until a phase has run long enough to have one: an
early guess, wrong by hours, is worse than none.
"""

from __future__ import annotations

import collections
import threading
import time
from typing import Optional

WINDOW = 180.0       # seconds of reports the rate is measured over
SETTLE = 20.0        # seconds a phase must have run before an estimate
STALE = 60.0         # seconds without a report before the estimate is withdrawn


class Pace:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._samples: collections.deque = collections.deque(maxlen=4096)
        self._phase = None
        self._total = 0
        self._began = 0.0
        # Fed by the run's thread, read by the server's: a report and a
        # read of it can come at the same moment.
        self._lock = threading.Lock()

    def feed(self, done, total, phase) -> None:
        """Note a progress report. A new phase, a new total, or a count that
        went backwards (a resume, a second volume) starts the measuring over."""
        now = self._clock()
        try:
            done, total = int(done or 0), int(total or 0)
        except (TypeError, ValueError):
            return
        with self._lock:
            self._feed(now, done, total, phase)

    def _feed(self, now, done, total, phase) -> None:
        last = self._samples[-1][1] if self._samples else None
        if phase != self._phase or total != self._total or (
                last is not None and done < last):
            self._samples.clear()
            self._phase, self._total, self._began = phase, total, now
        self._samples.append((now, done))
        while len(self._samples) > 2 and now - self._samples[0][0] > WINDOW:
            self._samples.popleft()

    def rate(self) -> Optional[float]:
        """Units (bytes, for the phases that report bytes) a second, or None.

        Measured up to now, not up to the last report: a phase that has
        gone quiet -- one large database searched for an hour, with no
        report until it is done -- slows as it should, rather than showing
        the speed it had before it went quiet.
        """
        with self._lock:
            return self._rate(self._clock())

    def _rate(self, now) -> Optional[float]:
        if len(self._samples) < 2:
            return None
        (t0, d0), (_, d1) = self._samples[0], self._samples[-1]
        if now - t0 < 1.0:
            return None
        return max(0.0, (d1 - d0) / (now - t0))

    def eta(self) -> Optional[float]:
        """Seconds left in this phase, or None when it cannot honestly be said."""
        with self._lock:
            return self._eta(self._clock())

    def _eta(self, now) -> Optional[float]:
        if not self._total or not self._samples:
            return None
        if now - self._began < SETTLE:
            return None
        if now - self._samples[-1][0] > STALE:
            return None         # gone quiet: an estimate now would be a guess
        rate = self._rate(now)
        if not rate:
            return None
        left = max(0, self._total - self._samples[-1][1])
        return left / rate

    def snapshot(self) -> dict:
        """What the page shows: {"phase", "rate": bytes/s or None, "eta": s or None}."""
        with self._lock:
            now = self._clock()
            rate, eta = self._rate(now), self._eta(now)
            return {"phase": self._phase, "total": self._total,
                    "rate": round(rate) if rate is not None else None,
                    "eta": round(eta) if eta is not None else None}
