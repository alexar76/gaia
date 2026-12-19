"""TfL line status, ARSO/DHMZ weather, Elia load, MIMIT fuel, DWD pollen danger."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from gaia.app import _read_cap_for
from gaia.capabilities import GatewayRuntime, build_spec
from gaia.clock import SimClock
from gaia.devices import live_open_eu, live_travel
from gaia.devices.base import DeviceOffline
from gaia.devices.live_open_eu import (
    ARSO_WEATHER_MESH,
    DHMZ_WEATHER_MESH,
    DWD_POLLEN_REGIONS,
    MIMIT_FUEL_CITIES,
    TFL_LINES,
    ArsoWeather,
    DhmzWeather,
    DwdPollenDanger,
    EliaGridLoad,
    MimitFuelPrices,
    TflLineStatus,
    register_open_eu_relays,
)
from gaia.fleet import Fleet
from gaia.plausibility import PHYSICS
from gaia.source_policy import require_approved_source


@pytest.fixture(autouse=True)
def _clear_snapshots():
    live_travel._SNAPSHOTS.clear()
    yield
    live_travel._SNAPSHOTS.clear()


def _device(cls, device_id, tmp_path, **kw):
    return cls(device_id, SimClock(realtime=True), site="test", key_dir=str(tmp_path), **kw)


def test_source_policies_and_hosts():
    from gaia.devices._policy import ALLOWED_HOSTS

    expected = {
        "tfl_line_status": ("api.tfl.gov.uk", "Open Government"),
        "arso_weather": ("meteo.arso.gov.si", "ARSO"),
        "dhmz_weather": ("vrijeme.hr", "Open Licence"),
        "elia_grid_load": ("opendata.elia.be", "CC BY"),
        "mimit_fuel_prices": ("www.mimit.gov.it", "IODL"),
        "dwd_pollen_danger": ("opendata.dwd.de", "CC BY"),
    }
    for policy_id, (host, licence) in expected.items():
        policy = require_approved_source(policy_id)
        assert host in policy.hosts and host in ALLOWED_HOSTS
        assert licence in policy.licence or licence in policy.attribution


def test_tfl_maps_worst_current_severity(tmp_path):
    now = datetime.now(UTC)
    payload = [{
        "id": "bakerloo",
        "lineStatuses": [{
            "statusSeverity": 6,
            "statusSeverityDescription": "Severe Delays",
            "validityPeriods": [{"fromDate": (now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"), "isNow": True}],
        }, {
            "statusSeverity": 9,
            "validityPeriods": [{"fromDate": (now - timedelta(minutes=8)).strftime("%Y-%m-%dT%H:%M:%SZ"), "isNow": True}],
        }],
    }]
    values = _device(TflLineStatus, "tfl-status-bakerloo", tmp_path, line_id="bakerloo").map(payload)
    assert values["line_status_severity"] == 6
    assert values["line_disrupted"] == 1
    long_running = [{
        "id": "central",
        "lineStatuses": [{
            "statusSeverity": 9,
            "validityPeriods": [{
                "fromDate": (now - timedelta(hours=7)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "toDate": (now + timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "isNow": True,
            }],
        }],
    }]
    delayed = _device(TflLineStatus, "tfl-status-central", tmp_path, line_id="central").map(long_running)
    assert delayed["line_status_severity"] == 9
    with pytest.raises(DeviceOffline, match="missing"):
        _device(TflLineStatus, "tfl-status-central", tmp_path, line_id="central").map(payload)
    with pytest.raises(ValueError):
        _device(TflLineStatus, "tfl-status-x", tmp_path, line_id="circle-line")


def test_arso_and_dhmz_require_fresh_station_obs(tmp_path):
    issued = datetime.now(UTC).strftime("%d.%m.%Y %H:%M UTC")
    xml = (
        '<?xml version="1.0"?><data id="MeteoSI_WebMet_observation_xml">'
        "<metData><domain_meteosiId>LJUBL-ANA_BEZIGRAD_</domain_meteosiId>"
        f"<tsValid_issued_UTC>{issued}</tsValid_issued_UTC>"
        "<t>11</t><rh>76</rh><msl>1005</msl><ff_val>1.3</ff_val></metData></data>"
    )
    values = _device(
        ArsoWeather, "si-wx-ljubljana-01", tmp_path, station_id="LJUBL-ANA_BEZIGRAD_",
        latitude=46.0658, longitude=14.5172, place="Ljubljana",
    ).map(xml)
    assert values["temperature_c"] == 11
    assert values["wind_mps"] == 1.3

    stale = (datetime.now(UTC) - timedelta(hours=5)).strftime("%d.%m.%Y %H:%M UTC")
    with pytest.raises(DeviceOffline, match="stale"):
        _device(
            ArsoWeather, "si-wx-ljubljana-01", tmp_path, station_id="LJUBL-ANA_BEZIGRAD_",
            latitude=46.0658, longitude=14.5172, place="Ljubljana",
        ).map(xml.replace(issued, stale))

    local = datetime.now(ZoneInfo("Europe/Zagreb"))
    dhmz = (
        '<?xml version="1.0"?><Hrvatska><DatumTermin>'
        f"<Datum>{local.strftime('%d.%m.%Y')}</Datum><Termin>{local.hour}</Termin>"
        "</DatumTermin><Grad><GradIme>Zagreb-Maksimir</GradIme>"
        "<Podatci><Temp>13.7</Temp><Vlaga>70</Vlaga><Tlak>1012</Tlak>"
        "<VjetarBrzina>2.2</VjetarBrzina></Podatci></Grad></Hrvatska>"
    )
    values = _device(
        DhmzWeather, "hr-wx-zagreb-01", tmp_path, station_name="Zagreb-Maksimir",
        latitude=45.822, longitude=16.034, place="Zagreb-Maksimir",
    ).map(dhmz)
    assert values["temperature_c"] == 13.7
    with pytest.raises(DeviceOffline, match="missing"):
        _device(
            DhmzWeather, "hr-wx-split-01", tmp_path, station_name="Split-Marjan",
            latitude=43.508, longitude=16.426, place="Split-Marjan",
        ).map(dhmz)
    with pytest.raises(DeviceOffline, match="doctype"):
        _device(
            DhmzWeather, "hr-wx-zagreb-01", tmp_path, station_name="Zagreb-Maksimir",
            latitude=45.822, longitude=16.034, place="Zagreb-Maksimir",
        ).map('<!doctype foo [<!entity x "y">]><Hrvatska></Hrvatska>')


def test_elia_sells_measured_mw_only(tmp_path):
    stamp = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
    payload = {"results": [
        {"datetime": stamp, "measured": 10314.15, "mostrecentforecast": 10275.46},
        {"datetime": (datetime.now(UTC) + timedelta(hours=6)).isoformat(), "measured": None,
         "mostrecentforecast": 8465.08},
    ]}
    values = _device(EliaGridLoad, "elia-load-01", tmp_path).map(payload)
    assert values["demand_mw"] == 10314.15
    lagged = (datetime.now(UTC) - timedelta(minutes=50)).isoformat()
    assert _device(EliaGridLoad, "elia-load-01", tmp_path).map(
        {"results": [{"datetime": lagged, "measured": 9900.0}]}
    )["demand_mw"] == 9900.0
    with pytest.raises(DeviceOffline, match="stale"):
        _device(EliaGridLoad, "elia-load-01", tmp_path).map(
            {"results": [{"datetime": (datetime.now(UTC) - timedelta(minutes=100)).isoformat(),
                          "measured": 9900.0}]}
        )
    with pytest.raises(DeviceOffline, match="no measured"):
        _device(EliaGridLoad, "elia-load-01", tmp_path).map(
            {"results": [{"datetime": stamp, "measured": None, "mostrecentforecast": 1}]}
        )


def test_mimit_median_and_stale_extract(tmp_path):
    now = datetime.now(UTC)
    extract = now.replace(hour=8, minute=0, second=0, microsecond=0)
    payload = {
        "extract": extract,
        "stations": {"1": (41.9028, 12.4964), "2": (41.9030, 12.4966), "3": (45.4642, 9.1900)},
        "prices": {
            "1": [("Gasolio", 2.10, now - timedelta(days=1)), ("Benzina", 1.88, now - timedelta(days=1))],
            "2": [("Gasolio", 2.20, now - timedelta(days=1)), ("Benzina", 1.90, now - timedelta(days=1))],
            "3": [("Gasolio", 1.50, now - timedelta(days=1))],
        },
    }
    values = _device(MimitFuelPrices, "it-fuel-roma", tmp_path, city="roma").map(payload)
    assert values["diesel_eur_l"] == 2.15
    assert values["diesel_min_eur_l"] == 2.10
    assert values["petrol_benzina_eur_l"] == 1.89
    assert values["fuel_station_count"] == 2
    stale = dict(payload, extract=now - timedelta(days=4))
    with pytest.raises(DeviceOffline, match="stale"):
        _device(MimitFuelPrices, "it-fuel-roma", tmp_path, city="roma").map(stale)
    with pytest.raises(ValueError):
        _device(MimitFuelPrices, "it-fuel-x", tmp_path, city="paris")
    assert _device(MimitFuelPrices, "it-fuel-roma", tmp_path, city="roma").read_budget_s >= 30


def test_dwd_danger_index_is_not_grains(tmp_path):
    berlin = ZoneInfo("Europe/Berlin")
    now = datetime.now(berlin)
    payload = {
        "last_update": now.strftime("%Y-%m-%d %H:%M") + " Uhr",
        "next_update": (now + timedelta(days=1)).strftime("%Y-%m-%d %H:%M") + " Uhr",
        "content": [{
            "region_id": 50, "partregion_id": -1,
            "Pollen": {
                "Birke": {"today": "0-1"}, "Graeser": {"today": "2"},
                "Erle": {"today": "0"}, "Hasel": {"today": "0"},
                "Esche": {"today": "0"}, "Beifuss": {"today": "0"},
                "Ambrosia": {"today": "0"}, "Roggen": {"today": "0"},
            },
        }],
    }
    values = _device(DwdPollenDanger, "dwd-pollen-50", tmp_path, region_key="50").map(payload)
    assert values["pollen_danger_birch"] == 1
    assert values["pollen_danger_grass"] == 2
    assert values["pollen_danger_index"] == 2
    assert "birch_pollen_grains_m3" not in values
    with pytest.raises(DeviceOffline, match="missing"):
        _device(DwdPollenDanger, "dwd-pollen-11", tmp_path, region_key="11").map(payload)


def test_register_and_capability_routing(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_ENABLE_LIVE", "1")
    fleet = Fleet()
    n = register_open_eu_relays(fleet, SimClock(realtime=True), key_dir=str(tmp_path))
    expected = (
        len(TFL_LINES) + len(ARSO_WEATHER_MESH) + len(DHMZ_WEATHER_MESH)
        + 1 + len(MIMIT_FUEL_CITIES) + len(DWD_POLLEN_REGIONS)
    )
    assert n == expected == 84
    runtime = GatewayRuntime(key_dir=str(tmp_path))
    monkeypatch.setattr(runtime, "read", lambda device_id: {"device_id": device_id})
    specs = {cap.capability_id: cap for cap in build_spec(runtime).capabilities}
    routes = {
        "gaia.line.status.read@v1": [f"tfl-status-{line}" for line in TFL_LINES],
        "gaia.grid.load.read@v1": ["elia-load-01"],
        "gaia.pollen.danger.read@v1": [f"dwd-pollen-{key}" for key in DWD_POLLEN_REGIONS],
        "gaia.fuel.price.read@v1": [f"it-fuel-{city}" for city in MIMIT_FUEL_CITIES],
        "gaia.weather.read@v1": [row[0] for row in ARSO_WEATHER_MESH] + [row[0] for row in DHMZ_WEATHER_MESH],
    }
    for cap_id, device_ids in routes.items():
        capability = specs[cap_id]
        for device_id in device_ids:
            device = runtime.fleet.get(device_id)
            assert _read_cap_for(device) == cap_id
            assert device.fields.keys() <= PHYSICS.keys()
            assert capability.handler({"device_id": device_id}) == {"device_id": device_id}
    for cap_id in ("gaia.line.status.read@v1", "gaia.grid.load.read@v1", "gaia.pollen.danger.read@v1"):
        with pytest.raises(ValueError, match="unsupported device"):
            specs[cap_id].handler({"device_id": "ws-01"})
    with pytest.raises(ValueError, match="must be read through"):
        specs["gaia.grid.read@v1"].handler({"device_id": "elia-load-01"})
    with pytest.raises(ValueError, match="must be read through"):
        specs["gaia.pollen.read@v1"].handler({"device_id": "dwd-pollen-50"})
    with pytest.raises(ValueError, match="must be read through"):
        specs["gaia.rail.read@v1"].handler({"device_id": "tfl-status-bakerloo"})
