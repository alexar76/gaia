"""Coalesce slow catalog loads and bound the time a relay spends waiting."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from typing import Generic, TypeVar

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


_T = TypeVar("_T")


class WarmSnapshot(Generic[_T]):
    """One fixed public query, with a soft refresh age and hard expiry.

    The loader publishes a complete value in one assignment. Never sign,
    advance the device sequence or write history in that worker. Reads may
    keep the previous value while refreshing, only up to the hard expiry.
    """

    def __init__(self, load: Callable[[], _T], *, refresh_s: float, expire_s: float):
        if not 0 < refresh_s < expire_s:
            raise ValueError("invalid snapshot lifetime")
        self.load = load
        self.refresh_s = refresh_s
        self.expire_s = expire_s
        self.current: tuple[float, _T] | None = None
        self.refresh = CatalogRefresh(self._update, timeout_s=3.0)

    def _update(self) -> None:
        previous = self.current
        if previous is None or time.monotonic() - previous[0] >= self.refresh_s:
            value = self.load()
            self.current = (time.monotonic(), value)

    def prime(self) -> None:
        previous = self.current
        if previous is None or time.monotonic() - previous[0] >= self.refresh_s:
            self.refresh.prefetch()

    def get(self) -> _T:
        previous = self.current
        if previous is None or time.monotonic() - previous[0] >= self.expire_s:
            self.refresh.run()
            previous = self.current
            if previous is None or time.monotonic() - previous[0] >= self.expire_s:
                raise DeviceOffline("upstream snapshot expired")
        else:
            self.prime()
        return previous[1]
