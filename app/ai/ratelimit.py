"""Per-user rate limiting for AI endpoints (CLAUDE.md: rate-limit AI endpoints per user).

In-process sliding window: fine for a single server process. Move to a shared store
(e.g. Redis) before running several workers.
"""

import time
import uuid
from collections import defaultdict, deque
from threading import Lock


class RateLimiter:
    def __init__(self, limit: int, window_seconds: float) -> None:
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[uuid.UUID, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def allow(self, user_id: uuid.UUID) -> bool:
        """Record an attempt; False if the user is over the limit."""
        now = time.monotonic()
        with self._lock:
            hits = self._hits[user_id]
            while hits and now - hits[0] > self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
