"""A per-process sliding-window limiter for the FCA register.

What it is: it makes THIS process wait before issuing a request once it has already made `max_attempts` attempts in
the last `window` seconds. Every attempt is counted BEFORE the request is sent, so failed, timed-out and
rejected requests count too.

What it is NOT:
  - It does not protect against several processes, several machines, or other clients sharing the same account or
    key. Each process has its own count. Running two copies at once can exceed the provider's limit.
  - It does not know the provider's real limit. The ceiling below comes from the user's reading of the FCA Register
    Extract Service Subscribers' Handbook (April 2026, sections 1.14-1.18: 50 requests per 10 seconds). TO VERIFY.
  - It does not read, honour or assume a Retry-After header.
Live use is unverified."""

from __future__ import annotations
import time
from collections import deque

# Handbook figure as reported by the user (TO VERIFY): 50 requests per 10 seconds. We stay below it on purpose.
HANDBOOK_LIMIT = 50
WINDOW_SECONDS = 10.0
DEFAULT_MAX_ATTEMPTS = 40          # conservative default; may only be lowered, never raised, by configuration
_EPSILON = 0.001                   # extra wait so a retry never lands exactly on the window edge


class SlidingWindowLimiter:
    def __init__(self, max_attempts: int = DEFAULT_MAX_ATTEMPTS, window: float = WINDOW_SECONDS,
                 clock=time.monotonic, sleeper=None):
        if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or not 1 <= max_attempts <= DEFAULT_MAX_ATTEMPTS:
            raise ValueError(f"max_attempts must be a whole number from 1 to {DEFAULT_MAX_ATTEMPTS}")
        if window <= 0:
            raise ValueError("window must be positive")
        self.max_attempts, self.window = max_attempts, float(window)
        self._clock = clock
        self._sleeper = sleeper or (lambda s: time.sleep(s))   # looked up at call time so tests can replace time.sleep
        self._stamps: deque = deque()
        self.attempts = 0              # every attempt this process has been allowed to make

    def acquire(self) -> None:
        """Blocks until one more attempt is allowed, then records it. Call BEFORE sending the request."""
        while True:
            now = self._clock()
            # an attempt stops counting only once it is strictly older than the window (edge is conservative)
            while self._stamps and now - self._stamps[0] > self.window:
                self._stamps.popleft()
            if len(self._stamps) < self.max_attempts:
                self._stamps.append(now)
                self.attempts += 1
                return
            self._sleeper(max(self._stamps[0] + self.window - now, 0.0) + _EPSILON)


def max_attempts_from(raw: str) -> int:
    """Configured value may only LOWER the cap. Blank, invalid, or above the default means the default."""
    try:
        n = int(str(raw).strip())
    except ValueError:
        return DEFAULT_MAX_ATTEMPTS
    return n if 1 <= n <= DEFAULT_MAX_ATTEMPTS else DEFAULT_MAX_ATTEMPTS
