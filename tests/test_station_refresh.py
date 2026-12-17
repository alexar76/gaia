"""Station reads must stay bounded without inventing observations."""

import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from gaia.attestation import verify_reading
from gaia.clock import SimClock
from gaia.devices.base import DeviceOffline
from gaia.devices.live import SensorThingsDatastream
from gaia.devices.live_p1 import DefraAurn
from gaia.devices.live_p4 import NoaaNohrscSnow
from gaia.devices.live_p9 import HUBEAU_MESH, HubEauRiver


@pytest.mark.parametrize("kind", ["sta", "aurn"])
def test_failed_station_has_one_worker_and_bounded_wait(tmp_path, monkeypatch, kind):
    clock = SimClock(realtime=True)
    device = (DefraAurn("aurn-01", clock, site_code="MY1", key_dir=tmp_path)
              if kind == "aurn" else SensorThingsDatastream(
                  "sta-01", clock, datastreams={"42": "pm2_5_ugm3"}, key_dir=tmp_path))
    gate = threading.Event()
    calls = []

    def offline(url):
        calls.append(url)
        gate.wait(5)
        raise DeviceOffline("offline")

    monkeypatch.setattr(device, "_fetch", offline)
    worker = device.prime_catalog()
    try:
        start = time.monotonic()
        with pytest.raises(DeviceOffline, match="in progress"):
            device.read()
        assert time.monotonic() - start < 1.5
        assert device.prime_catalog() is worker
    finally:
        gate.set()
    for _ in range(100):
        if not worker.running:
            break
        time.sleep(0.01)
    assert device.read_pause()["until"] > time.time()
    with pytest.raises(DeviceOffline):
        device.read()
    assert len(calls) == 1 and device._seq == 0


def test_hubeau_parallel_partial_and_recheck_age(tmp_path, monkeypatch):
    _, code, lat, lon = HUBEAU_MESH[0][:4]
    device = HubEauRiver("hubeau-01", SimClock(realtime=True), station=code,
                         latitude=lat, longitude=lon, key_dir=tmp_path)
    barrier = threading.Barrier(2)
    row = {"resultat_obs": 430, "date_obs": datetime.now(timezone.utc).isoformat()}

    def fetch(url):
        barrier.wait(2)
        if url == device._q_url:
            raise DeviceOffline("unavailable")
        return {"data": [row]}

    monkeypatch.setattr(device, "_fetch", fetch)
    device.prime_catalog().run()
    assert device._seq == 0
    a = device.read()
    b = device.read()
    assert a["reading"]["ts"] == b["reading"]["ts"]
    assert a["reading"]["values"]["gage_height_m"] == 0.43
    assert "discharge_m3s" not in a["reading"]["values"]
    assert verify_reading(b["reading"], b["attestation"])
    row["date_obs"] = "2001-01-01T00:00:00Z"
    with pytest.raises(DeviceOffline):
        device.read()
    assert device._seq == 2


def test_shared_snow_respects_coordinates_and_expiry(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    clock = SimClock(realtime=True)
    devices = [NoaaNohrscSnow("snow-" + str(i), clock, latitude=40., longitude=-115. + i,
                                key_dir=tmp_path) for i in range(2)]
    a, b = devices
    calls = []
    grid = ({"snow_depth_cm": {(0, 0): 45, (0, 1): 50},
             "snow_water_equivalent_cm": {(0, 0): 20, (0, 1): 25}},
            {"rows": 1, "cols": 2, "x0": -115., "y0": 40., "dx": 1., "dy": 1.})

    def load():
        calls.append(1)
        return grid, now.strftime("%Y%m%d"), now.isoformat()

    monkeypatch.setattr(a, "_download_grid", load)
    NoaaNohrscSnow.share_snapshot(devices)
    a.prime_catalog().run()
    assert a.read()["reading"]["values"]["snow_depth_cm"] == 4.5
    assert b.read()["reading"]["values"]["snow_depth_cm"] == 5.
    assert calls == [1]
    stale = (now - timedelta(days=3)).strftime("%Y%m%d")
    a._snow.current = time.monotonic(), (grid, stale, now.isoformat())
    with pytest.raises(DeviceOffline, match="freshness"):
        b.read()
