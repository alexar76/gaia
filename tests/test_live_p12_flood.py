"""P12 Vigicrues flood WARNING tests — fixtures only."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from gaia.clock import SimClock
from gaia.fleet import Fleet
from gaia.devices.base import DeviceOffline
from gaia.devices.live_p12 import VicFlood as LegacyVicFlood
from gaia.devices.live_p12_flood import (
    P12_FLOOD_COUNT,
    VIGICRUES_MESH,
    VigicruesFlood,
    atlas_rows,
    register_p12_flood,
)
from gaia.source_policy import require_approved_source


@pytest.fixture(params=(VigicruesFlood, LegacyVicFlood))
def vic_device(request, tmp_path):
    return request.param(
        "vic-corse-01", SimClock(realtime=True),
        territory="26", latitude=41.93, longitude=8.74, key_dir=str(tmp_path),
    )


def _warning(**timestamps):
    return {
        **timestamps,
        "features": [{"properties": {"cdensup_1": "26", "NivInfViCr": 3}}],
    }


@pytest.mark.parametrize("hours", [-7, 2])
def test_vigicrues_fractional_timestamp_out_of_window(vic_device, hours):
    now = datetime.now(timezone.utc)
    stamp = (now + timedelta(hours=hours)).replace(microsecond=123000)
    with pytest.raises(DeviceOffline, match="Vigicrues observation stale"):
        vic_device.map(_warning(
            DtHrInfoVigiCru=stamp.isoformat(timespec="milliseconds"),
            DateHeureCreationFichier=now.isoformat(),
        ))


@pytest.mark.parametrize("timestamps", [
    {},
    {"DtHrInfoVigiCru": "invalid"},
    {"DtHrInfoVigiCru": float("nan")},
])
def test_vigicrues_warning_requires_valid_timestamp(vic_device, timestamps):
    with pytest.raises(DeviceOffline, match="Vigicrues"):
        vic_device.map(_warning(**timestamps))


def test_vigicrues_timestamp_formats(vic_device):
    now = datetime.now(timezone.utc)
    for timestamps in (
        {"DtHrInfoVigiCru": now.isoformat(timespec="milliseconds")},
        {"DtHrInfoVigiCru": int(now.timestamp() * 1000)},
        {"DateHeureCreationFichier": now.isoformat()},
    ):
        assert vic_device.map(_warning(**timestamps))["severity_score"] == 3.0


def test_vigicrues_policy_commercial():
    policy = require_approved_source("vigicrues_fr")
    assert policy.licence == "Etalab Licence Ouverte 2.0"
    assert "commercial" in policy.commercial_basis.lower()


@pytest.mark.parametrize("level", [None, 0, 1.5, 2.5, 5, "inf", "NaN", True])
def test_invalid_warning_level_is_neither_green_nor_a_warning(vic_device, level):
    payload = _warning(DtHrInfoVigiCru=datetime.now(timezone.utc).isoformat())
    payload["features"][0]["properties"]["NivInfViCr"] = level
    with pytest.raises(DeviceOffline, match="invalid warning level"):
        vic_device.map(payload)


def test_vic_status_uses_shared_bulletin_without_network(tmp_path, monkeypatch):
    import json
    import time
    from gaia.devices import live_p12_flood as vic

    fleet = Fleet()
    register_p12_flood(fleet, SimClock(realtime=True), key_dir=str(tmp_path))
    dev = fleet.get("vic-corse-01")
    now = time.time()
    payload = _warning(DtHrInfoVigiCru=now)
    payload["features"].append({"properties": {"cdensup_1": "2", "NivInfViCr": 1}})
    calls = []

    def fetch(*args, **kwargs):
        calls.append(True)
        return json.dumps(payload)

    monkeypatch.setattr(fleet.get("vic-meuse-01"), "_fetch_text", fetch)
    def pauses():
        return {r["device_id"]: r["read_pause"]["reason"]
                for r in fleet.status()["devices"] if "read_pause" in r}

    assert not pauses() and not calls
    assert dev.sample()["severity_score"] == 3
    state = pauses()
    assert "vic-corse-01" not in state
    assert state["vic-meuse-01"] == "no_warning"
    assert state["vic-guyane-01"] == "no_coverage"
    with pytest.raises(DeviceOffline, match="no warning"):
        fleet.get("vic-meuse-01").sample()
    assert len(calls) == 1
    monkeypatch.setattr(vic.time, "time", lambda: now + 130)
    assert not pauses() and len(calls) == 1
    payload["DtHrInfoVigiCru"] = now - 7 * 3600
    with pytest.raises(DeviceOffline, match="stale"):
        dev.sample()
    assert set(pauses().values()) == {"stale_bulletin"}


def test_vic_prefetch_is_shared_and_real_warning_overrides_green(tmp_path, monkeypatch):
    import json
    import threading
    import time

    fleet = Fleet()
    register_p12_flood(fleet, SimClock(realtime=True), key_dir=str(tmp_path))
    entered, finish = threading.Event(), threading.Event()
    calls = []

    def fetch(*args, **kwargs):
        calls.append(True)
        entered.set()
        assert finish.wait(2)
        data = _warning(DtHrInfoVigiCru=time.time())
        data["features"].append({"properties": {"cdensup_1": "26", "NivInfViCr": 1}})
        return json.dumps(data)

    monkeypatch.setattr(fleet.get("vic-meuse-01"), "_fetch_text", fetch)
    try:
        for dev in fleet.devices():
            dev.prime_catalog()
        assert entered.wait(1)
        assert all(row["read_pause"]["reason"] == "bulletin_refresh" for row in fleet.status()["devices"])
    finally:
        finish.set()
    dev = fleet.get("vic-corse-01")
    assert dev.sample()["severity_score"] == 3
    assert dev.read_pause() is None and len(calls) == 1


def test_vigicrues_green_offline(tmp_path):
    dev = VigicruesFlood(
        "vic-corse-01", SimClock(realtime=True),
        territory="26", latitude=41.93, longitude=8.74, key_dir=str(tmp_path),
    )
    try:
        dev.map({
            "DtHrInfoVigiCru": datetime.now(timezone.utc).isoformat(),
            "features": [{
                "properties": {"cdensup_1": "26", "NivInfViCr": 1},
                "geometry": {"type": "Point", "coordinates": [8.74, 41.93]},
            }],
        })
        assert False, "expected DeviceOffline"
    except DeviceOffline:
        pass


def test_vigicrues_empty_offline(tmp_path):
    dev = VigicruesFlood(
        "vic-meuse-01", SimClock(realtime=True),
        territory="2", latitude=49.12, longitude=6.18, key_dir=str(tmp_path),
    )
    try:
        dev.map({
            "DtHrInfoVigiCru": datetime.now(timezone.utc).isoformat(),
            "features": [],
        })
        assert False, "expected DeviceOffline"
    except DeviceOffline:
        pass


def test_vigicrues_warning_centroid(tmp_path):
    dev = VigicruesFlood(
        "vic-corse-01", SimClock(realtime=True),
        territory="26", latitude=41.93, longitude=8.74, key_dir=str(tmp_path),
    )
    mapped = dev.map({
        "DtHrInfoVigiCru": datetime.now(timezone.utc).isoformat(),
        "features": [{
            "properties": {"cdensup_1": "26", "NivInfViCr": 3},
            "geometry": {"type": "MultiLineString", "coordinates": [[[8.7, 41.9], [8.8, 42.0]]]},
        }],
    })
    assert mapped["severity_score"] == 3.0
    assert 41.8 < mapped["latitude"] < 42.1
    assert 8.6 < mapped["longitude"] < 8.9


def test_vigicrues_sanitize_device_id(tmp_path):
    try:
        VigicruesFlood(
            "not-a-vic-pin", SimClock(realtime=True),
            territory="26", latitude=41.93, longitude=8.74, key_dir=str(tmp_path),
        )
        assert False, "expected ValueError"
    except ValueError:
        pass


class _Fleet:
    def __init__(self):
        self._devices = {}

    def add(self, device):
        self._devices[device.device_id] = device


def test_register_p12_flood(tmp_path):
    fleet = _Fleet()
    n = register_p12_flood(fleet, SimClock(realtime=True), key_dir=str(tmp_path))
    assert n == P12_FLOOD_COUNT
    assert len(fleet._devices) == 19


def test_mesh_cap_and_atlas_rows():
    assert len(VIGICRUES_MESH) == 19
    assert P12_FLOOD_COUNT == 19
    rows = dict(atlas_rows())
    assert len(rows) == 19
    assert rows["vic-meuse-01"]["capability"] == "gaia.flood.read@v1"
    ids = [row[0] for row in VIGICRUES_MESH]
    assert len(ids) == len(set(ids))
