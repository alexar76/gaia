"""GIOŚ Poland + UBA Germany PM2.5 relay tests — fixtures only, no live HTTP."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from gaia.clock import SimClock
from gaia.devices import live_gios_uba
from gaia.devices.base import DeviceOffline
from gaia.devices.live_gios_uba import (
    GIOS_MESH,
    UBA_MESH,
    GiosAir,
    UbaAir,
    register_gios_uba_relays,
)
from gaia.source_policy import require_approved_source

WARSAW = ZoneInfo("Europe/Warsaw")
CET = timezone(timedelta(hours=1))
FMT = "%Y-%m-%d %H:%M:%S"


def _gios(tmp_path, idx: int = 0) -> GiosAir:
    device_id, station, sensor, lat, lon, place = GIOS_MESH[idx]
    return GiosAir(
        device_id, SimClock(realtime=True), station_id=station, sensor_id=sensor,
        latitude=lat, longitude=lon, place=place, key_dir=str(tmp_path),
    )


def _uba(tmp_path, idx: int = 0) -> UbaAir:
    device_id, code, lat, lon, place = UBA_MESH[idx]
    return UbaAir(
        device_id, SimClock(realtime=True), station_code=code,
        latitude=lat, longitude=lon, place=place, key_dir=str(tmp_path),
    )


def _gios_payload(rows: list[tuple[datetime, float | None]]) -> dict:
    return {
        "@context": {"meta": "https://schema.org/meta"},
        "Lista danych pomiarowych": [
            {"Kod stanowiska": "MzWarAlNiepo-PM2.5-1g", "Data": ts.strftime(FMT), "Wartość": val}
            for ts, val in rows
        ],
        "totalPages": 4,
    }


def _uba_payload(rows: list[tuple[datetime, list[list]]]) -> dict:
    hours = {}
    for end, comps in rows:
        start = end - timedelta(hours=1)
        hours[start.strftime(FMT)] = [end.strftime(FMT), 2, 1, *comps]
    return {"request": {"station": "121"}, "data": {"121": hours}}


def test_policies_cite_licences():
    gios = require_approved_source("gios_pl_air")
    assert gios.licence == "CC BY 4.0"
    assert "Źródło danych: GIOŚ - EKOINFONET" in gios.attribution
    assert "commercial" in gios.commercial_basis.lower()
    uba = require_approved_source("uba_de_air")
    assert uba.licence == "dl-de/by-2.0"
    assert "Umweltbundesamt mit Daten der Messnetze der Länder und des Bundes" in uba.attribution
    assert "commercial" in uba.commercial_basis.lower()


def test_mesh_sizes_and_ids_unique():
    assert len(GIOS_MESH) == 18
    assert len(UBA_MESH) == 20
    ids = [m[0] for m in GIOS_MESH] + [m[0] for m in UBA_MESH]
    assert len(ids) == len(set(ids))
    assert all(i.startswith("pl-aq-") for i in ids[:18])
    assert all(i.startswith("de-aq-") for i in ids[18:])


def test_gios_map_takes_newest_non_null_in_local_time(tmp_path):
    dev = _gios(tmp_path)
    now = datetime.now(WARSAW).replace(minute=0, second=0, microsecond=0)
    payload = _gios_payload([
        (now, None),                          # newest hour not yet validated
        (now - timedelta(hours=1), 10.4),     # newest real value
        (now - timedelta(hours=2), 9.3),
    ])
    mapped = dev.map(payload)
    assert mapped["pm2_5_ugm3"] == 10.4
    assert mapped["latitude"] == GIOS_MESH[0][3]
    assert mapped["longitude"] == GIOS_MESH[0][4]
    # Naive Warsaw wall time is converted, not read as UTC.
    expected = (now - timedelta(hours=1)).timestamp()
    assert mapped["observation_unix"] == expected
    assert "Źródło danych: GIOŚ - EKOINFONET" in dev.source
    assert "api/rest" not in dev.url and "/v1/rest/data/getData/3585" in dev.url


def test_gios_stale_offline(tmp_path):
    dev = _gios(tmp_path)
    old = datetime.now(WARSAW) - timedelta(hours=8)
    with pytest.raises(DeviceOffline):
        dev.map(_gios_payload([(old, 12.0)]))


def test_gios_empty_or_null_offline(tmp_path):
    dev = _gios(tmp_path)
    now = datetime.now(WARSAW)
    for payload in (
        {},
        {"Lista danych pomiarowych": []},
        _gios_payload([(now, None)]),
        # Manual-method sensors answer with an error object, not a list.
        {"error_code": "API-ERR-100003", "error_result": "Przepraszamy, nie można zwrócić danych."},
    ):
        with pytest.raises(DeviceOffline):
            dev.map(payload)


def test_gios_invalid_ids_rejected(tmp_path):
    for station, sensor in (("530", "3585/../x"), ("5", "3585"), ("530", "abc"), ("530", "123456789")):
        with pytest.raises(ValueError):
            GiosAir(
                "pl-aq-bad-01", SimClock(realtime=True), station_id=station, sensor_id=sensor,
                latitude=52.0, longitude=21.0, place="x", key_dir=str(tmp_path),
            )


def test_uba_map_happy_path_uses_component_9_and_cet_time(tmp_path):
    dev = _uba(tmp_path)
    end = datetime.now(CET).replace(minute=0, second=0, microsecond=0)
    payload = _uba_payload([
        (end - timedelta(hours=1), [[9, 14, 1, "1.5"], [1, 20, 1, "1.1"]]),
        (end, [[1, 22, 1, "1.2"], [9, 16, 2, "2"], [5, 23, 1, "1.6"]]),
    ])
    mapped = dev.map(payload)
    assert mapped["pm2_5_ugm3"] == 16.0
    assert mapped["latitude"] == UBA_MESH[0][2]
    assert mapped["observation_unix"] == end.timestamp()
    # Only PM2.5; the UBA LQI must not leak into the UK-DAQI-shaped field.
    assert "air_quality_index" not in mapped
    assert "air_quality_index" not in dev.fields
    assert "dl-de/by-2.0" in dev.source
    assert "Umweltbundesamt mit Daten der Messnetze der Länder und des Bundes" in dev.source
    assert dev.url.startswith("https://luftdaten.umweltbundesamt.de/api-proxy/airquality/json?")
    assert "station=DEBE010" in dev.url


def test_uba_skips_hours_without_pm25_and_takes_older_one(tmp_path):
    dev = _uba(tmp_path)
    end = datetime.now(CET).replace(minute=0, second=0, microsecond=0)
    payload = _uba_payload([
        (end - timedelta(hours=1), [[9, 11, 1, "1.5"]]),
        (end, [[9, None, 1, "0"], [1, 30, 1, "1"]]),  # PM2.5 null in the newest hour
    ])
    assert dev.map(payload)["pm2_5_ugm3"] == 11.0


def test_uba_stale_offline(tmp_path):
    dev = _uba(tmp_path)
    old = datetime.now(CET) - timedelta(hours=9)
    with pytest.raises(DeviceOffline):
        dev.map(_uba_payload([(old, [[9, 12, 1, "1.4"]])]))


def test_uba_missing_pm25_offline(tmp_path):
    dev = _uba(tmp_path)
    end = datetime.now(CET).replace(minute=0, second=0, microsecond=0)
    for payload in (
        _uba_payload([(end, [[1, 20, 1, "1.1"], [5, 23, 1, "1.6"]])]),  # no component 9
        {"data": {}},
        {},
    ):
        with pytest.raises(DeviceOffline):
            dev.map(payload)


def test_uba_invalid_station_code_rejected(tmp_path):
    for code in ("", "DEBE10", "DEBE010; rm", "../etc", "XXBE010", "DEBE0100"):
        with pytest.raises(ValueError):
            UbaAir(
                "de-aq-bad-01", SimClock(realtime=True), station_code=code,
                latitude=52.0, longitude=13.0, place="x", key_dir=str(tmp_path),
            )


def test_uba_url_uses_cet_calendar_across_midnight():
    # 23:30 UTC on 2026-11-29 is already 00:30 on the 30th in Berlin.
    late_utc = datetime(2026, 11, 29, 23, 30, tzinfo=ZoneInfo("UTC"))
    url = live_gios_uba._uba_url("DEBE010", now=late_utc)
    assert "date_from=2026-11-29" in url and "date_to=2026-11-30" in url


def test_register_meshes_and_env_gates(tmp_path, monkeypatch):
    class Fleet:
        def __init__(self):
            self._devices = {}

        def add(self, device):
            self._devices[device.device_id] = device

        @property
        def ids(self):
            return set(self._devices)

    monkeypatch.setenv("GAIA_GIOS_ENABLED", "1")
    monkeypatch.setenv("GAIA_UBA_ENABLED", "1")
    fleet = Fleet()
    n = register_gios_uba_relays(fleet, SimClock(realtime=True), key_dir=str(tmp_path))
    assert n == len(GIOS_MESH) + len(UBA_MESH) == 38
    assert "pl-aq-warsaw-01" in fleet.ids and "de-aq-berlin-01" in fleet.ids

    monkeypatch.setenv("GAIA_GIOS_ENABLED", "0")
    fleet = Fleet()
    assert register_gios_uba_relays(fleet, SimClock(realtime=True), key_dir=str(tmp_path)) == len(UBA_MESH)
    assert not any(i.startswith("pl-aq-") for i in fleet.ids)

    monkeypatch.setenv("GAIA_UBA_ENABLED", "0")
    fleet = Fleet()
    assert register_gios_uba_relays(fleet, SimClock(realtime=True), key_dir=str(tmp_path)) == 0


def test_sample_goes_through_allowlisted_fetch(tmp_path, monkeypatch):
    dev = _gios(tmp_path)
    now = datetime.now(WARSAW).replace(minute=0, second=0, microsecond=0)
    calls: list[str] = []

    def fake_fetch(self, url):
        calls.append(url)
        return _gios_payload([(now, 7.5)])

    monkeypatch.setattr(GiosAir, "_fetch", fake_fetch)
    assert dev.sample()["pm2_5_ugm3"] == 7.5
    assert dev.sample()["pm2_5_ugm3"] == 7.5
    assert len(calls) == 1  # second call served from the 120 s per-device cache

def test_uba_summer_measurement_and_query_use_fixed_cet(tmp_path, monkeypatch):
    now = datetime(2026, 7, 1, 22, 30, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(live_gios_uba, "datetime", Clock)
    station = _uba(tmp_path)
    # In Berlin it is already July 2. The API clock still reads July 1, 23:30.
    assert "date_to=2026-07-01" in station.url
    payload = _uba_payload([(datetime(2026, 7, 1, 23), [[9, 12, 1, "1"]])])
    assert station.map(payload)["observation_unix"] == datetime(2026, 7, 1, 22, tzinfo=UTC).timestamp()


def test_uba_cache_rolls_over_with_query_date(tmp_path, monkeypatch):
    station = _uba(tmp_path)
    dev_url = station.url + "&fixture="
    urls = iter(["day1", "day2", "day2"])
    monkeypatch.setattr(live_gios_uba, "_uba_url", lambda code: dev_url + next(urls))
    calls = []

    def fetch(url):
        calls.append(url)
        value = len(calls)
        return _uba_payload([(datetime.now(CET), [[9, value, 1, "1"]])])

    monkeypatch.setattr(station, "_fetch", fetch)
    assert [station.sample()["pm2_5_ugm3"] for _ in range(3)] == [1, 2, 2]
    assert calls == [dev_url + "day1", dev_url + "day2"]
