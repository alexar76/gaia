"""USDM refreshes are shared and cannot hold a gateway worker for 50 timeouts."""
from __future__ import annotations

import threading
import time

import pytest

from gaia.clock import SimClock
from gaia.devices.base import DeviceOffline
from gaia.devices.live_p5 import UsDroughtMonitor, _US_STATE_CENTROIDS


@pytest.fixture
def usdm(tmp_path):
    return UsDroughtMonitor("usdm-01", SimClock(realtime=True), key_dir=str(tmp_path))


def test_unavailable_usdm_stops_early_and_cools_down(usdm, monkeypatch):
    attempted = []

    def fail(url):
        attempted.append(url)
        raise DeviceOffline("timeout")

    monkeypatch.setattr(usdm, "_fetch", fail)
    for _ in range(2):
        with pytest.raises(DeviceOffline):
            usdm.read()
    assert len(attempted) == 3


def test_cold_start_advises_pollers_only_during_first_load(usdm, monkeypatch):
    entered, finish = threading.Event(), threading.Event()
    calls = []

    def fetch(url):
        calls.append(url)
        entered.set()
        assert finish.wait(2)
        return [{"mapDate": "2026-12-08", "d2": 25}]

    monkeypatch.setattr(usdm, "_fetch", fetch)
    assert usdm.read_pause() is None
    try:
        usdm.prime_catalog()
        assert entered.wait(1)
        usdm.prime_catalog()
        assert usdm.read_pause()["reason"] == "catalog_warming"
    finally:
        finish.set()
    assert usdm.read()["reading"]["states_reporting"] == len(_US_STATE_CENTROIDS)
    assert len(calls) == len(_US_STATE_CENTROIDS) and usdm.read_pause() is None


def test_slow_catalog_keeps_one_worker_and_reuses_weekly_map(usdm, monkeypatch):
    entered, finish = threading.Event(), threading.Event()
    calls = []

    def fetch(url):
        calls.append(url)
        entered.set()
        assert finish.wait(2)
        return [{"mapDate": "2026-12-01", "d2": 18}, {"mapDate": "2026-12-08", "d2": 25}]

    monkeypatch.setattr(usdm, "_fetch", fetch)
    usdm._refresh.timeout_s = 0.025
    try:
        for _ in range(2):
            with pytest.raises(DeviceOffline):
                usdm.read()
            assert entered.is_set() and len(calls) == 1
    finally:
        finish.set()
    deadline = time.monotonic() + 2
    while True:
        try:
            first = usdm.read()["reading"]
            break
        except DeviceOffline:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.005)
    second = usdm.read()["reading"]
    assert second["seq"] > first["seq"]
    assert first["hotspots"] == second["hotspots"]
    assert all(row["map_date"] == "2026-12-08" for row in first["hotspots"])
    assert len(calls) == first["states_reporting"] == len(_US_STATE_CENTROIDS)
    assert not first["cache_stale"]
    assert second["cache_age_s"] >= first["cache_age_s"] >= 0


def test_broken_refresh_preserves_map_age_and_expires(usdm, monkeypatch):
    monkeypatch.setattr(usdm, "_fetch", lambda url: [{"mapDate": "2026-12-08", "d3": 3}])
    original = usdm.read()["reading"]
    usdm._cached_at -= 3700
    monkeypatch.setattr(usdm, "_fetch", lambda url: [])
    old = usdm.read()["reading"]
    assert old["cache_stale"] and old["cache_age_s"] >= 3700
    assert old["hotspots"] == original["hotspots"]
    usdm._cached_at -= 86400
    with pytest.raises(DeviceOffline):
        usdm.read()
