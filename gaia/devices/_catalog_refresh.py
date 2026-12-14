"""Coalesce slow catalog loads and bound the time a relay spends waiting."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import Future

from gaia.devices.base import DeviceOffline


class CatalogRefresh:
    """Run one synchronous loader per catalog, sharing its deadline among readers.

    The loader owns validation and publication of the complete cache. It may
    finish after readers have timed out, so it must be independent of any
    caller-specific state, query locks and signing.
    """

    def __init__(self, loader: Callable[[], None], *, timeout_s: float = 8.0,
                 cooldown_s: float = 60.0) -> None:
        self._loader = loader
        self.timeout_s = timeout_s
        self.cooldown_s = cooldown_s
        self._lock = threading.Lock()
        self._inflight: Future[str | None] | None = None
        self._wait_until = 0.0
        self._retry_at = 0.0

    def _begin(self) -> tuple[Future[str | None], float]:
        with self._lock:
            now = time.monotonic()
            if now < self._retry_at:
                raise DeviceOffline("catalog refresh cooling down after failure")
            attempt = self._inflight
            if attempt is None:
                attempt = self._inflight = Future()
                self._wait_until = now + self.timeout_s
                worker = threading.Thread(target=self._load, args=(attempt,),
                                          name="gaia-catalog-refresh", daemon=True)
                try:
                    worker.start()
                except RuntimeError:
                    self._inflight = None
                    self._retry_at = now + self.cooldown_s
                    raise DeviceOffline("catalog worker unavailable") from None
            return attempt, self._wait_until

    def prefetch(self) -> None:
        """Start or join a refresh without holding up startup or the fleet response."""
        try:
            self._begin()
        except DeviceOffline:
            # A normal read still observes the cooldown and the failure.
            pass

    @property
    def running(self) -> bool:
        with self._lock:
            return self._inflight is not None

    def run(self) -> None:
        """Wait for a complete refresh or raise DeviceOffline for the relay's fallback."""
        attempt, deadline = self._begin()
        try:
            error = attempt.result(timeout=max(0.0, deadline - time.monotonic()))
        except TimeoutError:
            raise DeviceOffline("catalog refresh still in progress") from None
        if error is not None:
            raise DeviceOffline(error)

    def _load(self, attempt: Future[str | None]) -> None:
        error = None
        try:
            self._loader()
        except DeviceOffline as exc:
            error = str(exc)
        except Exception as exc:
            # Never include an unexpected upstream response or URL in a public error.
            error = f"catalog refresh failed ({type(exc).__name__})"
        with self._lock:
            if error is not None:
                self._retry_at = time.monotonic() + self.cooldown_s
            self._inflight = None
            attempt.set_result(error)
