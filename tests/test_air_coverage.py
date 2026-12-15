"""Freshness and source-specific gaps must survive a successful HTTP response."""

import threading
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from gaia.clock import SimClock
from gaia.devices.base import DeviceOffline
from gaia.devices.live_chmi_air import ChmiAir, register_chmi_air_relays
from gaia.devices.live_open import SafecastRadiation
from gaia.fleet import Fleet


def cpm(**overrides):
    return dict({"value": 21, "unit": "cpm", "latitude": 37.42, "longitude": 141.03,
                 "captured_at": datetime.now(UTC).isoformat()}, **overrides)


def test_recent_coverage_and_time_validation(tmp_path, monkeypatch):
    dev = SafecastRadiation("safecast-01", SimClock(), key_dir=tmp_path)
    calls = []

    def fetch(url):
        query = parse_qs(urlsplit(url).query)
        start, end = [datetime.fromisoformat(query[k][0]) for k in ("captured_after", "captured_before")]
        calls.append((end - start).days)
        assert query["unit"] == ["cpm"]
        if len(calls) == 1:
            return []
        return [cpm(captured_at=(end - timedelta(days=19)).isoformat())]

    monkeypatch.setattr(dev, "_fetch", fetch)
    assert dev.read()["reading"]["values"]["cpm"] == 21
    assert calls == [7, 30]
    assert dev.read_pause() is None
    for row in [cpm(value="nan"), cpm(value=-1), cpm(latitude=48), cpm(longitude=361),
                cpm(captured_at="2080-01-01T12:00:00Z"), cpm(captured_at="2014-01-01T12:00:00Z"),
                cpm(captured_at="bad"), cpm(captured_at=None)]:
        with pytest.raises(DeviceOffline):
            dev.map([row])


def test_safecast_empty_probe_is_shared_and_expires(tmp_path, monkeypatch):
    dev = SafecastRadiation("safecast-01", SimClock(), key_dir=tmp_path)
    calls = []
    monkeypatch.setattr(dev, "_fetch", lambda url: calls.append(url) or [])
    for _ in range(2):
        with pytest.raises(DeviceOffline):
            dev.read()
    assert len(calls) == 2 and dev._seq == 0
    assert dev.read_pause()["reason"] == "no_cpm"
    monkeypatch.setattr(dev, "_fetch", lambda url: [cpm()])
    dev._first_page = None
    assert dev.sample()["cpm"] == 21
    assert dev.read_pause() is None


def test_bad_response_is_not_empty_coverage(tmp_path, monkeypatch):
    dev = SafecastRadiation("safecast-01", SimClock(), key_dir=tmp_path)
    monkeypatch.setattr(dev, "_fetch", lambda url: {"error": "invalid"})
    with pytest.raises(DeviceOffline):
        dev.read()
    assert dev.read_pause() is None and dev._seq == 0


HEADER = "\ufeffidRegistration, startTime, idValueType, value\r\n"


def test_air_mesh_one_fetch_stale_missing_then_recovered(tmp_path, monkeypatch):
    fleet = Fleet()
    calls = []
    now = datetime.now(UTC)
    stale = (now - timedelta(hours=7)).isoformat()
    text = HEADER + f"40288, {stale}, 8, 10.1\r\n867319, {now.isoformat()}, 6, -5009\r\n"
    monkeypatch.setattr(ChmiAir, "_fetch_text", lambda *a, **kw: calls.append(1) or text)
    monkeypatch.setenv("GAIA_CHMI_AIR_ENABLED", "1")
    assert register_chmi_air_relays(fleet, SimClock(), key_dir=str(tmp_path)) == 15
    devices = list(fleet.devices())
    for dev in devices:
        with pytest.raises(DeviceOffline):
            dev.sample()
    assert len(calls) == 1
    assert devices[0].read_pause()["reason"] == "stale_pm25"
    assert devices[1].read_pause()["reason"] == "no_pm25"
    text += f"40288, {now.isoformat()}, 8, 12.5\r\n"
    devices[0]._catalog.until = 0
    assert devices[0].sample()["pm2_5_ugm3"] == 12.5
    assert devices[0].read_pause() is None
    assert devices[1].read_pause()["reason"] == "no_pm25"
    assert len(calls) == 2


def test_air_refresh_nonblocking_status_and_bad_header(tmp_path, monkeypatch):
    dev = ChmiAir("cz-aq-test", SimClock(), key_dir=tmp_path, registration_id="40288",
                  latitude=50, longitude=14, place="test")
    release = threading.Event()
    monkeypatch.setattr(dev, "_fetch_text", lambda *a, **kw: (release.wait(2), "<html>")[1])
    try:
        dev.prime_catalog()
        start = time.monotonic()
        assert dev.read_pause()["reason"] == "air_refresh"
        assert time.monotonic() - start < 0.5
    finally:
        release.set()
    with pytest.raises(DeviceOffline):
        dev.sample()
    assert dev.read_pause() is None


def test_registry_only_does_not_start_network(tmp_path, monkeypatch):
    air = ChmiAir("cz-aq-test", SimClock(), key_dir=tmp_path, registration_id="40288",
                  latitude=50, longitude=14, place="test")
    radiation = SafecastRadiation("safecast-test", SimClock(), key_dir=tmp_path)
    for refresh in (air._catalog.refresh, radiation._probe):
        monkeypatch.setattr(refresh, "prefetch", lambda: pytest.fail("unexpected registry network"))
    assert air.read_pause() is None and radiation.read_pause() is None


def test_safecast_pages_use_the_same_window(tmp_path, monkeypatch):
    dev = SafecastRadiation("safecast-01", SimClock(), key_dir=tmp_path)
    queries = []

    def fetch(url):
        query = parse_qs(urlsplit(url).query)
        assert query.pop("page") == [str(len(queries) + 1)]
        queries.append(query)
        return [cpm()] * 150 if len(queries) == 1 else []

    monkeypatch.setattr(dev, "_fetch", fetch)
    assert dev.read()["reading"]["hotspot_count"] == 1
    assert len(queries) == 2 and queries[0] == queries[1]
