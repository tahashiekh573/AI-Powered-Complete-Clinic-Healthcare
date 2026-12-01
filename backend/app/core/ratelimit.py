"""Simple in-process sliding-window rate limiter.

Adequate for a single API instance. For horizontally scaled deployments, back this
with Redis (same interface) so limits are shared across workers.
"""
import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request, status

from app.core.deps import client_ip


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()
        self.enabled = True

    def hit(self, key: str, limit: int, window_seconds: int) -> bool:
        if not self.enabled:
            return True
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and q[0] <= now - window_seconds:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()


def rate_limit(name: str, limit: int, window_seconds: int):
    def dep(request: Request) -> None:
        key = f"{name}:{client_ip(request)}"
        if not limiter.hit(key, limit, window_seconds):
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                f"Too many requests. Please wait a moment and try again (limit {limit} per {window_seconds}s).",
            )

    return dep
