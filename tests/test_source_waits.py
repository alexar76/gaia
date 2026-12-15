"""Network waits end before signing. Warmups publish only validated observations."""
import threading
import time

import pytest

from gaia.attestation import verify_reading
from gaia.clock import SimClock
from gaia.devices import _live_base as transport
from gaia.devices._catalog_refresh import WarmSnapshot
from gaia.devices.base import DeviceOffline
from gaia.devices.live import USGSRiverGauge
from gaia.devices.live_open import SafecastRadiation
from gaia.devices.live_p5 import UsDroughtMonitor
from gaia.fleet import Fleet


def test_late_http_cannot_sign_or_free_its_slot_early(tmp_path, monkeypatch):
    device = USGSRiverGauge("usgs-river-01", SimClock(), key_dir=tmp_path)
    fleet = Fleet()
    fleet.add(device)
    entered, finish = threading.Event(), threading.Event()
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(transport, "_io_slots", slots)

    def download(*_):
        entered.set()
        assert finish.wait(3)
        return b'{}', "utf-8"

    monkeypatch.setattr(device, "_download", download)
    try:
        start = time.monotonic()
        with transport.source_budget(0.1), pytest.raises(DeviceOffline, match="deadline"):
            fleet.read(device.device_id)
        assert entered.is_set() and time.monotonic() - start < 1
        with transport.source_budget(1), pytest.raises(DeviceOffline, match="capacity"):
            fleet.read(device.device_id)
    finally:
        finish.set()
    assert slots.acquire(timeout=1)
    slots.release()
    assert device._seq == 0 and not fleet.history(device.device_id)


def test_batches_share_deadline_preserve_order_and_limit_concurrency():
    gate = threading.Barrier(3)

    def fetch(i):
        if i < 3:
            gate.wait(timeout=2)
        return i, transport._deadline.get()

    with transport.source_budget(4):
        end = transport._deadline.get()
        with transport.source_budget(10):
            assert transport.independent_pages(fetch, range(8)) == [(i, end) for i in range(8)]
    assert transport._deadline.get() is None


def test_expired_budget_does_not_start_another_get():
    with transport.source_budget(0), pytest.raises(DeviceOffline, match="deadline"):
        transport.bounded_fetch(lambda: pytest.fail("unexpected fetch"))


def test_fixed_snapshot_refresh_never_extends_hard_expiry():
    entered, finish = threading.Event(), threading.Event()
    calls = []

    def load():
        calls.append(1)
        if len(calls) == 1:
            return "validated"
        entered.set()
        assert finish.wait(2)
        raise DeviceOffline("no data")

    cache = WarmSnapshot(load, refresh_s=10, expire_s=20)
    cache.refresh.timeout_s = 0.1
    assert cache.get() == "validated"
    cache.current = (time.monotonic() - 11, "validated")
    try:
        assert cache.get() == "validated"
        assert entered.wait(1)
        cache.prime()
        cache.current = (time.monotonic() - 21, "validated")
        with pytest.raises(DeviceOffline, match="in progress"):
            cache.get()
        assert len(calls) == 2
    finally:
        finish.set()


def test_archive_warmup_preserves_original_time_and_never_signs(tmp_path, monkeypatch):
    clock = SimClock()
    dev = SafecastRadiation("safecast-adelaide", clock, key_dir=tmp_path, max_age_days=0,
                            latitude=-34, longitude=138)
    calls = []

    def fetch(url):
        calls.append(url)
        return [{"value": 21, "unit": "cpm", "latitude": -34, "longitude": 138,
                 "captured_at": "2014-03-29T08:57:39Z"}]

    monkeypatch.setattr(dev, "_fetch", fetch)
    dev.prime_catalog()
    dev._archive.get()
    assert dev._seq == 0
    fetched = clock.iso()
    clock.advance(60)
    for seq in (1, 2):
        result = dev.read()
        row = result["reading"]
        assert row["seq"] == seq and row["ts"] == fetched
        assert row["hotspots"][0]["captured_at"].startswith("2014-")
        assert verify_reading(row, result["attestation"], dev.signer.public_key_b64)
    assert len(calls) == 1


def test_river_warmup_does_not_restamp_an_old_fetch(tmp_path, monkeypatch):
    clock = SimClock()
    dev = USGSRiverGauge("usgs-river-01", clock, key_dir=tmp_path)
    monkeypatch.setattr(dev, "sample", lambda: {"gage_height_m": 2.0})
    dev.prime_catalog()
    dev._river.get()
    fetched = clock.iso()
    clock.advance(100)
    assert dev._seq == 0
    result = dev.read()
    assert result["reading"]["ts"] == fetched
    assert verify_reading(result["reading"], result["attestation"])


def test_usdm_retries_failed_prime_on_fleet_poll(tmp_path, monkeypatch):
    dev = UsDroughtMonitor("usdm-01", SimClock(), key_dir=tmp_path)
    calls = []
    primed = threading.Event()

    def load():
        calls.append(1)
        if len(calls) == 1:
            raise DeviceOffline("cold")
        primed.set()
        return [{"_fips": "01", "mapDate": "2026-12-10", "d2": 1}]

    monkeypatch.setattr(dev, "_fetch_states", load)
    dev.prime_catalog()
    until = time.monotonic() + 2
    while dev._refresh.running and time.monotonic() < until:
        time.sleep(0.01)
    dev.read_pause()
    assert len(calls) == 1
    dev._refresh._retry_at = 0
    dev.read_pause()
    assert primed.wait(1)
    assert dev._seq == 0 and len(calls) == 2


def test_standby_warms_all_sources_under_one_budget():
    from types import SimpleNamespace

    from gaia.main import _prime_sources

    called = []

    def prime():
        called.append(True)
        return SimpleNamespace(running=True)

    device = SimpleNamespace(prime_catalog=prime)
    fleet = SimpleNamespace(devices=lambda: [device] * 20)
    rt = SimpleNamespace(fleet=fleet, activation=object())
    start = time.monotonic()
    _prime_sources(rt, grace_s=0.1)
    assert 0.09 <= time.monotonic() - start < 0.8 and len(called) == 20
    rt.activation = None
    start = time.monotonic()
    _prime_sources(rt, grace_s=1)
    assert time.monotonic() - start < 0.5 and len(called) == 40


def test_nwis_shared_response_only_signs_the_requested_site(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from gaia.main import _prime_sources

    clock = SimClock()
    gauges = [USGSRiverGauge(f"river-{i}", clock, usgs_site=f"0000000{i}", key_dir=tmp_path)
              for i in range(1, 5)]
    calls = []

    def row(site, value):
        return {"sourceInfo": {"siteCode": [{"value": site, "agencyCode": "USGS"}]},
                "variable": {"variableCode": [{"value": "00065"}], "noDataValue": -99999},
                "values": [{"value": [{"value": value}]}]}

    def fetch(url):
        calls.append(url)
        return {"value": {"timeSeries": [
            row("00000002", 20), row("00000001", 10), row("00000003", -99999),
            row("00000004", "NaN"), row("00000005", 99), {"sourceInfo": {}},
        ]}}

    monkeypatch.setattr(gauges[0], "_fetch", fetch)
    _prime_sources(SimpleNamespace(fleet=SimpleNamespace(devices=lambda: gauges), activation=None))
    gauges[0]._river.get()
    assert len(calls) == 1 and "sites=00000001,00000002,00000003,00000004&" in calls[0]
    assert all(g._seq == 0 for g in gauges)
    fetched = clock.iso()
    clock.advance(10)
    for i, g in enumerate(gauges[:2], 1):
        result = g.read()
        assert result["reading"]["values"] == {"gage_height_m": 3.048 * i}
        assert result["reading"]["ts"] == fetched
        assert verify_reading(result["reading"], result["attestation"], g.signer.public_key_b64)
    for g in gauges[2:]:
        with pytest.raises(DeviceOffline, match="no values"):
            g.read()
        assert g._seq == 0


def test_argo_slow_parse_does_not_block_or_sign_or_write_on_standby(tmp_path, monkeypatch):
    from gaia.devices.live_p0 import ArgoFloat

    path = tmp_path / "argo.json"
    monkeypatch.setenv("GAIA_ARGO_CACHE_PATH", str(path))
    dev = ArgoFloat("argo-01", SimClock(), key_dir=tmp_path)
    activation, entered, finish = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def parse(data):
        calls.append(data)
        entered.set()
        assert finish.wait(3)
        return [{"wmo": "4902911", "latitude": 10, "longitude": -30}], {}

    monkeypatch.setattr(dev, "_fetch_bytes", lambda *a, **kw: b"index")
    monkeypatch.setattr(dev, "parse_gdac_index", parse)
    dev._refresh.timeout_s = 0.1
    refresh = dev.prime_catalog(activation=activation)
    try:
        assert entered.wait(1)
        start = time.monotonic()
        with pytest.raises(DeviceOffline, match="in progress"):
            dev._directory_snapshot()
        assert time.monotonic() - start < 0.6
        dev.read_pause()
        assert calls == [b"index"]
    finally:
        finish.set()

    def wait_done():
        until = time.monotonic() + 2
        while refresh.running and time.monotonic() < until:
            time.sleep(0.01)
        assert not refresh.running

    wait_done()
    assert dev._seq == 0 and not path.exists()
    result = dev.read()
    assert result["reading"]["active_float_count"] == 1
    assert verify_reading(result["reading"], result["attestation"], dev.signer.public_key_b64)
    assert not result["reading"]["directory_stale"]
    activation.set()
    entered.clear()
    finish.clear()
    dev._directory_cached_at -= dev._directory_ttl_s + 1
    try:
        assert dev.read()["reading"]["directory_stale"]
        assert entered.wait(1)
    finally:
        finish.set()
    wait_done()
    assert path.is_file() and len(calls) == 2 and dev._seq == 2
    assert not dev.read()["reading"]["directory_stale"]
