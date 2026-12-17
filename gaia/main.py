"""GAIA entrypoint — the AIMarket v2 surface comes from oracle-core."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import signal
import threading
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

# Allocation tracing starts BEFORE the app is built, or the baseline already contains the fleet,
# the station directories and every warm cache — and a diff against that baseline would show the
# steady state as growth. Off unless GAIA_MEMTRACE=1. See gaia/memtrace.py for why this exists.
from gaia import memtrace as _memtrace

_memtrace.start()

from gaia.app import build_app  # noqa: E402 - must come after tracing starts


class Handoff:
    """The directory descriptor owns the exclusive lock until process exit."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        self.ready = asyncio.Event()
        self.marker = secrets.token_hex(12).encode()

    def acquire(self) -> bool:
        import fcntl

        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False

    def before_state(self, fleet):
        if self.acquire():
            print("GAIA volume acquired", flush=True)
            return None
        return self.ready


class PendingCallStore:
    """Keep CallLog's normal bounded, timestamped queue and hashed clients.

    Only its dedicated writer thread can block here. Ops routes wait on the
    async activation event. No SQLite connection or DDL before ownership.
    """

    dialect = "sqlite"

    def __init__(self):
        self.opened = threading.Event()
        self.schema = []

    def script(self, sql):
        self.schema.append(sql)

    def activate(self, directory):
        from oracle_core.storage import open_store

        self.store = open_store(data_dir=directory)
        for sql in self.schema:
            self.store.script(sql)
        self.opened.set()

    def execute(self, *args):
        self.opened.wait()
        return self.store.execute(*args)

    def executemany(self, *args):
        self.opened.wait()
        return self.store.executemany(*args)

    def query(self, *args):
        return self.store.query(*args)


class StandbyGate:
    """Only stateless routes pass. Invoke gates the validated handlers separately."""

    reads = frozenset({"/health", "/api/health", "/.well-known/ai-market.json",
                       "/ai-market/v2/manifest", "/wot"})

    def __init__(self, app, handoff):
        self.app = app
        self.handoff = handoff

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan" or self.handoff.ready.is_set():
            return await self.app(scope, receive, send)
        path = scope["path"]
        method = scope.get("method")
        read = method == "GET" and (path in self.reads or path.startswith("/wot/"))
        if not read and not (method == "POST" and path == "/ai-market/v2/invoke"):
            await self.handoff.ready.wait()

        async def marked(message):
            if message["type"] == "http.response.start":
                message.setdefault("headers", []).append((b"x-gaia-standby", self.handoff.marker))
            await send(message)

        await self.app(scope, receive, marked if read else send)


def _build_serving_app(handoff: Handoff):
    from oracle_core import calls

    from gaia.capabilities import GatewayRuntime

    runtime = GatewayRuntime(
        key_dir=os.environ.get("GAIA_KEY_DIR", "data/devices"),
        tick_s=float(os.environ.get("GAIA_TICK_S", "60")),
        before_state=handoff.before_state,
    )
    if runtime.activation is None:
        return build_app(runtime=runtime)
    if os.environ.get("ORACLE_DATABASE_URL"):
        raise RuntimeError("standby requires local SQLite")
    store = None
    call_log = False
    if os.environ.get("ORACLE_CALLS", "").strip().lower() in ("1", "true", "yes", "on"):
        store = PendingCallStore()
        salt = handoff.directory / "calls.salt"
        call_log = calls.CallLog(
            store, "gaia.gateway", salt=salt.read_bytes() if salt.is_file() else None,
            retention_days=int(os.environ.get("ORACLE_CALLS_RETENTION_DAYS", "90") or 90),
        )
    server = build_app(runtime=runtime, call_log=call_log)
    server.add_middleware(StandbyGate, handoff=handoff)

    async def activate():
        while not handoff.acquire():
            await asyncio.sleep(0.02)
        await asyncio.to_thread(runtime.open_state)
        if store is not None:
            await asyncio.to_thread(store.activate, handoff.directory)
        _start_consumption_sampler(runtime)
        handoff.ready.set()
        print("GAIA volume acquired", flush=True)

    async def activate_or_stop():
        try:
            await activate()
        except Exception:
            # Do not keep responding healthy after failed state initialization.
            logging.exception("GAIA could not activate the volume")
            os.kill(os.getpid(), signal.SIGTERM)

    original = server.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app):
        async with original(app) as state:
            task = asyncio.create_task(activate_or_stop())
            print(f"GAIA standby listening devices={len(runtime.fleet.devices())}", flush=True)
            try:
                yield state
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                if store is not None and store.opened.is_set():
                    call_log.close()

    server.router.lifespan_context = lifespan
    return server


def _start_consumption_sampler(runtime) -> None:
    """Only the volume owner samples plugs."""
    if os.environ.get("GAIA_CONSUMPTION_SAMPLER", "1").strip().lower() in ("0", "false", "no", "off"):
        return
    store = getattr(runtime, "consumption", None)
    controller = getattr(runtime, "actuation", None)
    if store is None or controller is None or not controller.specs:
        return
    from gaia.consumption import recorder_from_env

    recorder_from_env(store, controller.fleet.read, list(controller.specs)).start()


if __name__ == "__main__" and os.environ.get("ORACLE_DATA_DIR") and os.name == "posix":
    directory = Path(os.environ["ORACLE_DATA_DIR"])
    directory.mkdir(parents=True, exist_ok=True)
    app = _build_serving_app(Handoff(directory))
else:
    app = build_app()

if app.state.runtime.activation is None:
    _start_consumption_sampler(app.state.runtime)


def _prime_sources(runtime, *, grace_s=25.0):
    """Let fixed snapshots warm while nginx still uses the incumbent.

    A normal cold boot starts serving immediately. Standby uses one shared
    grace period, regardless of how many providers are slow or unavailable.
    """
    from gaia.devices.live import USGSRiverGauge
    from gaia.devices.live_p0 import ArgoFloat
    from gaia.devices.live_p4 import NoaaNohrscSnow

    devices = list(runtime.fleet.devices())
    NoaaNohrscSnow.share_snapshot([d for d in devices if isinstance(d, NoaaNohrscSnow)])
    USGSRiverGauge.share_snapshot([d for d in devices if isinstance(d, USGSRiverGauge)])
    refreshes = []
    for device in devices:
        if prime := getattr(device, "prime_catalog", None):
            # Argo also persists a disk cache. Only the volume owner may do so.
            refresh = prime(activation=runtime.activation) if isinstance(device, ArgoFloat) else prime()
            if refresh is not None:
                refreshes.append(refresh)
    if runtime.activation is not None:
        end = time.monotonic() + grace_s
        while any(refresh.running for refresh in refreshes) and time.monotonic() < end:
            time.sleep(0.05)


_prime_sources(app.state.runtime)


def main() -> None:
    import uvicorn

    # Importing gaia.main again here would construct a second runtime and sampler.
    uvicorn.run(app, host="0.0.0.0",
                port=int(os.environ.get("GAIA_PORT", "9320")), reload=False,
                timeout_graceful_shutdown=65)


if __name__ == "__main__":
    main()
