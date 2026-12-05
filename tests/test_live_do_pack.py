"""Unit tests for SYKE / Autobahn / Trafikverket / ČHMÚ air Recipe B pack (2026-12-05)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from gaia.clock import SimClock
from gaia.devices.base import DeviceOffline
from gaia.devices.live_autobahn import AutobahnRoadWarnings, register_autobahn_relays
from gaia.devices.live_chmi_air import CHMI_AIR_MESH, ChmiAir, register_chmi_air_relays
from gaia.devices.live_syke import SYKE_MESH, SykeRiverGauge, register_syke_relays
from gaia.devices.live_trafikverket import TrafikverketRoadWeather, register_trafikverket_relays
from gaia.fleet import Fleet
from gaia.source_policy import require_approved_source


def test_source_policies_approved():
    syke = require_approved_source("syke_hydrology")
    assert syke.licence.startswith("CC BY")
    assert "Syke" in syke.attribution
    ab = require_approved_source("autobahn_de")
    assert "GeoNutzV" in ab.licence
    tv = require_approved_source("trafikverket_road")
    assert tv.licence.startswith("CC0")
    assert tv.requires_operator_account
    chmi = require_approved_source("chmi_air")
    assert "ČHMÚ" in chmi.attribution or "CHMU" in chmi.attribution.upper() or "ČHMÚ" in chmi.name


def test_syke_map_takes_newest_discharge(tmp_path):
    dev = SykeRiverGauge(
        "syke-vantaa-01", SimClock(realtime=True), paikka_id="1097",
        latitude=60.24, longitude=24.99, place="test", key_dir=str(tmp_path),
    )
    now = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    payload = {"value": [
        {"Paikka_Id": 1097, "Aika": (now - timedelta(days=1)).strftime("%Y-%m-%dT00:00:00"),
         "Arvo": "10.5", "Lippu_id": 108},
        {"Paikka_Id": 1097, "Aika": now.strftime("%Y-%m-%dT00:00:00"),
         "Arvo": "12.0", "Lippu_id": None},
    ]}
    out = dev.map(payload)
    assert out["discharge_m3s"] == 12.0
    assert out["latitude"] == pytest.approx(60.24)


def test_syke_bad_lippu_and_stale_offline(tmp_path):
    dev = SykeRiverGauge(
        "syke-vantaa-01", SimClock(realtime=True), paikka_id="1097",
        latitude=60.24, longitude=24.99, place="test", key_dir=str(tmp_path),
    )
    old = (datetime.now(UTC) - timedelta(days=10)).strftime("%Y-%m-%dT00:00:00")
    with pytest.raises(DeviceOffline):
        dev.map({"value": [{"Paikka_Id": 1097, "Aika": old, "Arvo": "1.0", "Lippu_id": None}]})
    now = datetime.now(UTC).strftime("%Y-%m-%dT00:00:00")
    with pytest.raises(DeviceOffline):
        dev.map({"value": [{"Paikka_Id": 1097, "Aika": now, "Arvo": "1.0", "Lippu_id": 4}]})


def test_autobahn_read_signs_warnings(tmp_path, monkeypatch):
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    sample = {
        "warning": [{
            "identifier": "test-warn-1",
            "future": False,
            "title": "A1 | Test",
            "startTimestamp": now,
            "abnormalTrafficType": "QUEUING_TRAFFIC",
            "description": ["queue"],
            "coordinate": {"lat": 53.0, "long": 8.8},
            "geometry": {"type": "Point", "coordinates": [8.8, 53.0]},
        }],
    }

    def fake_fetch(self, url):
        if url.rstrip("/").endswith("autobahn"):
            return {"roads": ["A1"]}
        if "/A1/services/warning" in url:
            return sample
        return {"warning": []}

    monkeypatch.setattr(AutobahnRoadWarnings, "_fetch", fake_fetch)
    import gaia.devices.live_autobahn as mod
    monkeypatch.setattr(mod, "_ROADS", ("A1",))
    dev = AutobahnRoadWarnings("autobahn-road-warnings-01", SimClock(realtime=True), key_dir=str(tmp_path))
    out = dev.read()
    hotspots = out["reading"]["hotspots"]
    assert any(h.get("event_id") == "test-warn-1" for h in hotspots)


def test_trafikverket_collect_hotspots(tmp_path):
    now = datetime.now(UTC).astimezone().isoformat(timespec="seconds")
    payload = {
        "RESPONSE": {"RESULT": [{"WeatherMeasurepoint": [{
            "Id": "222", "Name": "Stocksund",
            "Geometry": {"WGS84": "POINT (18.04221 59.38437)"},
            "Observation": {
                "Sample": now,
                "Air": {"Temperature": {"Value": 5.6}},
                "Wind": [{"Speed": {"Value": 2.3}}],
            },
        }]}]},
    }
    dev = TrafikverketRoadWeather(
        "trafikverket-road-01", SimClock(realtime=True), api_key="test-key", key_dir=str(tmp_path),
    )
    rows = dev.collect_hotspots(payload)
    assert rows[0]["temperature_c"] == 5.6
    assert rows[0]["wind_mps"] == 2.3
    assert rows[0]["latitude"] == pytest.approx(59.38437)


def test_trafikverket_skipped_without_key(tmp_path, monkeypatch):
    monkeypatch.delenv("GAIA_TRAFIKVERKET_API_KEY", raising=False)
    fleet = Fleet()
    assert register_trafikverket_relays(fleet, SimClock(realtime=True), key_dir=str(tmp_path)) == 0


def test_chmi_air_map(tmp_path):
    stamp = datetime.now(UTC)
    dev = ChmiAir(
        "cz-aq-prague-libus-01", SimClock(realtime=True), registration_id="40288",
        latitude=50.0, longitude=14.4, place="Praha", key_dir=str(tmp_path),
    )
    out = dev.map({"40288": (stamp, 27.7)})
    assert out["pm2_5_ugm3"] == 27.7


def test_register_open_relays(tmp_path, monkeypatch):
    monkeypatch.delenv("GAIA_TRAFIKVERKET_API_KEY", raising=False)
    fleet = Fleet()
    clock = SimClock(realtime=True)
    n = register_syke_relays(fleet, clock, key_dir=str(tmp_path))
    n += register_autobahn_relays(fleet, clock, key_dir=str(tmp_path))
    n += register_chmi_air_relays(fleet, clock, key_dir=str(tmp_path))
    assert n == len(SYKE_MESH) + 1 + len(CHMI_AIR_MESH)
    assert fleet.get("syke-vantaa-01")
    assert fleet.get("autobahn-road-warnings-01")
    assert fleet.get("cz-aq-prague-libus-01")
