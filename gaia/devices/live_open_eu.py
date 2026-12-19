"""Six commercially cleared European feeds approved 2026-12-19.

* TfL Unified Line Status (OGL) — live line status, not weather.
* ARSO Slovenia in-situ weather (Source: ARSO) — station observations.
* DHMZ Croatia in-situ weather (Open Licence HR) — current observations, not a forecast.
* Elia Belgian measured grid load ods002 (CC BY 4.0) — measured MW, never CO₂.
* Italy MIMIT pump prices (IODL 2.0) — official daily extract.
* DWD Germany pollen danger index s31fg.json (CC BY 4.0) — forecast index 0–3, not grains.

Empty, stale or failed fetches raise DeviceOffline so the Hub must not debit.
"""

from __future__ import annotations

import csv
import io
import math
import re
import statistics
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from gaia.clock import SimClock
from gaia.devices.base import DeviceOffline
from gaia.devices.live import LiveDevice, _env, _num
from gaia.devices.live_travel import shared_snapshot
from gaia.source_policy import require_approved_source

_BERLIN = ZoneInfo("Europe/Berlin")
_ZAGREB = ZoneInfo("Europe/Zagreb")
_ROME = ZoneInfo("Europe/Rome")

# ── TfL line status ───────────────────────────────────────────────────────────

# Representative station on each line. Pins are line-status assets, like FAA
# airports: one named service, not a vehicle position and not a weather station.
TFL_LINES: dict[str, tuple[float, float, str]] = {
    "bakerloo": (51.5152, -0.1419, "Oxford Circus"),
    "central": (51.5154, -0.0910, "Bank"),
    "circle": (51.5074, -0.1278, "Embankment"),
    "district": (51.4945, -0.1829, "Earl's Court"),
    "dlr": (51.5054, -0.0235, "Canary Wharf"),
    "elizabeth": (51.5170, -0.0810, "Liverpool Street"),
    "hammersmith-city": (51.4936, -0.2250, "Hammersmith"),
    "jubilee": (51.5010, -0.1254, "Westminster"),
    "liberty": (51.5810, 0.1830, "Romford"),
    "lioness": (51.5282, -0.1337, "Euston"),
    "metropolitan": (51.5225, -0.1631, "Baker Street"),
    "mildmay": (51.5416, -0.0034, "Stratford"),
    "northern": (51.5110, -0.0900, "Monument"),
    "piccadilly": (51.5100, -0.1340, "Piccadilly Circus"),
    "suffragette": (51.5396, 0.0810, "Barking"),
    "tram": (51.4214, -0.2064, "Wimbledon"),
    "victoria": (51.4965, -0.1447, "Victoria"),
    "waterloo-city": (51.5033, -0.1147, "Waterloo"),
    "weaver": (51.6310, 0.3300, "Shenfield"),
    "windrush": (51.5463, -0.1036, "Highbury & Islington"),
}
_TFL_MODES = "tube,dlr,overground,elizabeth-line,tram"
_TFL_URL = f"https://api.tfl.gov.uk/Line/Mode/{_TFL_MODES}/Status"
# fromDate is when the current status began, not a freshness clock. A delay that
# started this morning is still the live TfL status this afternoon.
_TFL_MAX_AGE = timedelta(hours=36)


def tfl_status_url() -> str:
    key = _env("GAIA_TFL_APP_KEY")
    if not key:
        return _TFL_URL
    return f"{_TFL_URL}?app_key={quote(key, safe='')}"


class TflLineStatus(LiveDevice):
    """Current TfL line status for one named London rail line."""

    model = "GAIA-LINE-STATUS (TfL)"
    policy_id = "tfl_line_status"
    timeout = 20.0
    fields = {
        "line_status_severity": "level",
        "line_disrupted": "bool",
        "source_published_unix": "s",
        "latitude": "deg",
        "longitude": "deg",
    }

    def __init__(self, device_id: str, clock: SimClock, *, line_id: str, **kw: Any) -> None:
        if line_id not in TFL_LINES:
            raise ValueError("unsupported TfL line")
        self.line_id = line_id
        self.latitude, self.longitude, self.place = TFL_LINES[line_id]
        self.url = tfl_status_url()
        require_approved_source(self.policy_id).require_endpoint(_TFL_URL)
        self.source = (
            f"{_TFL_URL} (Transport for London Unified API Line Status; Open Government Licence. "
            f"Live status of the {line_id} line. Status ≠ weather; not a train position.)"
        )
        super().__init__(device_id, clock, **kw)

    def sample(self) -> dict[str, float]:
        payload = shared_snapshot("tfl-line-status", lambda: self._fetch(self.url))
        return {k: v for k, v in self.map(payload).items() if v is not None}

    def map(self, payload: Any) -> dict[str, float]:
        if not isinstance(payload, list):
            raise DeviceOffline(f"{self.device_id}: invalid TfL line-status response")
        row = next((item for item in payload if isinstance(item, dict) and item.get("id") == self.line_id), None)
        if row is None:
            raise DeviceOffline(f"{self.device_id}: TfL line missing from snapshot")
        statuses = row.get("lineStatuses")
        if not isinstance(statuses, list) or not statuses:
            raise DeviceOffline(f"{self.device_id}: TfL line has no current status")
        severities: list[int] = []
        published: datetime | None = None
        now = datetime.now(UTC)
        for status in statuses:
            if not isinstance(status, dict):
                continue
            periods = status.get("validityPeriods") or []
            current_periods = [
                period for period in periods
                if isinstance(period, dict) and (
                    period.get("isNow") or _tfl_period_covers(period, now)
                )
            ]
            # Good Service often has no validity window. A planned closure can
            # cover "now" even when TfL leaves isNow false.
            if periods and not current_periods:
                continue
            raw = status.get("statusSeverity")
            if type(raw) is int and 0 <= raw <= 20:
                severities.append(raw)
            for period in current_periods:
                stamp = _iso(period.get("fromDate"))
                if stamp is not None and (published is None or stamp > published):
                    published = stamp
        if not severities:
            raise DeviceOffline(f"{self.device_id}: TfL status severity missing")
        if published is None:
            published = now
        if published - now > timedelta(minutes=5) or now - published > _TFL_MAX_AGE:
            raise DeviceOffline(f"{self.device_id}: TfL status is not current")
        # Lower TfL severity is worse; 10 is Good Service.
        worst = min(severities)
        return {
            "line_status_severity": float(worst),
            "line_disrupted": 0.0 if worst == 10 else 1.0,
            "source_published_unix": published.timestamp(),
            "latitude": self.latitude,
            "longitude": self.longitude,
        }


# ── ARSO Slovenia weather ─────────────────────────────────────────────────────

ARSO_WEATHER_MESH: tuple[tuple[str, str, float, float, str], ...] = (
    ("si-wx-ljubljana-01", "LJUBL-ANA_BEZIGRAD_", 46.0658, 14.5172, "Ljubljana Bežigrad"),
    ("si-wx-maribor-01", "MARIBOR_SLIVNICA_", 46.4800, 15.6869, "Maribor Edvard Rusjan Airport"),
    ("si-wx-celje-01", "CELJE_", 46.2447, 15.2525, "Celje"),
    ("si-wx-novagorica-01", "NOVA-GOR_", 45.8958, 13.6289, "Nova Gorica"),
    ("si-wx-novomesto-01", "NOVO-MES_", 45.8019, 15.1822, "Novo Mesto"),
    ("si-wx-murskasobota-01", "MURSK-SOB_", 46.6525, 16.1961, "Murska Sobota"),
    ("si-wx-portoroz-01", "PORTOROZ_SECOVLJE_", 45.4756, 13.6206, "Portorož Airport"),
    ("si-wx-ratece-01", "RATECE_", 46.4975, 13.7175, "Rateče"),
    ("si-wx-postojna-01", "POSTOJNA_", 45.7664, 14.1975, "Postojna"),
    ("si-wx-kocevje-01", "KOCEVJE_", 45.6453, 14.8542, "Kočevje"),
    ("si-wx-crnomelj-01", "CRNOMELJ_", 45.5603, 15.1508, "Črnomelj"),
    ("si-wx-slovenjgradec-01", "SLOVE-GRA_", 46.4900, 15.1161, "Slovenj Gradec"),
)
_ARSO_WX_URL = "https://meteo.arso.gov.si/uploads/probase/www/observ/surface/text/en/observation_si_latest.xml"
_WX_MAX_AGE = timedelta(hours=3)


class ArsoWeather(LiveDevice):
    """ARSO automatic-station observation — Source: ARSO. Not a river gauge."""

    model = "GAIA-WEATHER (ARSO)"
    policy_id = "arso_weather"
    timeout = 20.0
    fields = {
        "temperature_c": "cel",
        "humidity_pct": "percent",
        "pressure_hpa": "hPa",
        "wind_mps": "m/s",
        "latitude": "deg",
        "longitude": "deg",
        "observation_unix": "s",
    }

    def __init__(
        self, device_id: str, clock: SimClock, *, station_id: str,
        latitude: float, longitude: float, place: str, **kw: Any,
    ) -> None:
        self.station_id = station_id
        self.latitude = float(latitude)
        self.longitude = float(longitude)
        self.place = place
        self.url = _ARSO_WX_URL
        require_approved_source(self.policy_id).require_endpoint(self.url)
        self.source = (
            f"{_ARSO_WX_URL} (Source: ARSO — Slovenian Environment Agency surface observations. "
            f"In-situ station {place}; weather, not the ARSO river gauges.)"
        )
        super().__init__(device_id, clock, **kw)

    def sample(self) -> dict[str, float]:
        root = shared_snapshot("arso-weather", lambda: _xml(self, self.url, max_bytes=250_000))
        return {k: v for k, v in self.map(root).items() if v is not None}

    def map(self, payload: Any) -> dict[str, float | None]:
        root = payload if isinstance(payload, ET.Element) else _parse_xml(self.device_id, payload)
        if root.tag != "data" or root.get("id") != "MeteoSI_WebMet_observation_xml":
            raise DeviceOffline(f"{self.device_id}: unexpected ARSO weather product")
        rows = [node for node in root.findall("metData") if (node.findtext("domain_meteosiId") or "") == self.station_id]
        if len(rows) != 1:
            raise DeviceOffline(f"{self.device_id}: ARSO station missing")
        row = rows[0]
        stamp = _arso_utc(row.findtext("tsValid_issued_UTC") or row.findtext("valid_UTC"))
        if stamp is None or not timedelta(0) <= datetime.now(UTC) - stamp <= _WX_MAX_AGE:
            raise DeviceOffline(f"{self.device_id}: ARSO observation stale")
        temperature = _num(row.findtext("t_degreesC") or row.findtext("t"))
        humidity = _num(row.findtext("rh"))
        pressure = _num(row.findtext("msl") or row.findtext("p"))
        wind = _num(row.findtext("ff_val"))
        if temperature is None and wind is None:
            raise DeviceOffline(f"{self.device_id}: ARSO no T/wind")
        return {
            "temperature_c": temperature,
            "humidity_pct": humidity,
            "pressure_hpa": pressure,
            "wind_mps": wind,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "observation_unix": stamp.timestamp(),
        }


# ── DHMZ Croatia weather ──────────────────────────────────────────────────────

DHMZ_WEATHER_MESH: tuple[tuple[str, str, float, float, str], ...] = (
    ("hr-wx-zagreb-01", "Zagreb-Maksimir", 45.822, 16.034, "Zagreb-Maksimir"),
    ("hr-wx-split-01", "Split-Marjan", 43.508, 16.426, "Split-Marjan"),
    ("hr-wx-rijeka-01", "Rijeka", 45.337, 14.443, "Rijeka"),
    ("hr-wx-osijek-01", "RC Osijek-Čepin", 45.503, 18.561, "Osijek-Čepin"),
    ("hr-wx-zadar-01", "Zadar", 44.130, 15.206, "Zadar"),
    ("hr-wx-dubrovnik-01", "Dubrovnik", 42.645, 18.085, "Dubrovnik"),
    ("hr-wx-pula-01", "Pula-aerodrom", 44.896, 13.932, "Pula Airport"),
    ("hr-wx-varazdin-01", "Varaždin", 46.283, 16.364, "Varaždin"),
    ("hr-wx-sisak-01", "Sisak", 45.499, 16.367, "Sisak"),
    ("hr-wx-karlovac-01", "Karlovac", 45.494, 15.565, "Karlovac"),
    ("hr-wx-sibenik-01", "Šibenik", 43.728, 15.906, "Šibenik"),
    ("hr-wx-otocac-01", "Otočac", 44.868, 15.227, "Otočac"),
)
_DHMZ_URL = "https://vrijeme.hr/hrvatska_n.xml"


class DhmzWeather(LiveDevice):
    """DHMZ current observations — Open Licence HR. Not a forecast."""

    model = "GAIA-WEATHER (DHMZ)"
    policy_id = "dhmz_weather"
    timeout = 20.0
    fields = {
        "temperature_c": "cel",
        "humidity_pct": "percent",
        "pressure_hpa": "hPa",
        "wind_mps": "m/s",
        "latitude": "deg",
        "longitude": "deg",
        "observation_unix": "s",
    }

    def __init__(
        self, device_id: str, clock: SimClock, *, station_name: str,
        latitude: float, longitude: float, place: str, **kw: Any,
    ) -> None:
        self.station_name = station_name
        self.latitude = float(latitude)
        self.longitude = float(longitude)
        self.place = place
        self.url = _DHMZ_URL
        require_approved_source(self.policy_id).require_endpoint(self.url)
        self.source = (
            f"{_DHMZ_URL} (Croatian Meteorological and Hydrological Service DHMZ; Open Licence Croatia. "
            f"Current station observation at {place}; not a forecast.)"
        )
        super().__init__(device_id, clock, **kw)

    def sample(self) -> dict[str, float]:
        root = shared_snapshot("dhmz-weather", lambda: _xml(self, self.url, max_bytes=250_000))
        return {k: v for k, v in self.map(root).items() if v is not None}

    def map(self, payload: Any) -> dict[str, float | None]:
        root = payload if isinstance(payload, ET.Element) else _parse_xml(self.device_id, payload)
        if root.tag != "Hrvatska":
            raise DeviceOffline(f"{self.device_id}: unexpected DHMZ product")
        stamp = _dhmz_stamp(root.find("DatumTermin"))
        if stamp is None or not timedelta(hours=-1) <= datetime.now(UTC) - stamp <= _WX_MAX_AGE:
            raise DeviceOffline(f"{self.device_id}: DHMZ observation stale")
        match = None
        for grad in root.findall("Grad"):
            if (grad.findtext("GradIme") or "").strip() == self.station_name:
                match = grad
                break
        if match is None:
            raise DeviceOffline(f"{self.device_id}: DHMZ station missing")
        podatci = match.find("Podatci")
        if podatci is None:
            raise DeviceOffline(f"{self.device_id}: DHMZ station has no observation")
        temperature = _num((podatci.findtext("Temp") or "").strip())
        humidity = _num((podatci.findtext("Vlaga") or "").strip())
        pressure = _num((podatci.findtext("Tlak") or "").strip())
        wind = _num((podatci.findtext("VjetarBrzina") or "").strip())
        if temperature is None and wind is None:
            raise DeviceOffline(f"{self.device_id}: DHMZ no T/wind")
        return {
            "temperature_c": temperature,
            "humidity_pct": humidity,
            "pressure_hpa": pressure,
            "wind_mps": wind,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "observation_unix": stamp.timestamp(),
        }


# ── Elia measured grid load ───────────────────────────────────────────────────

_ELIA_URL = (
    "https://opendata.elia.be/api/explore/v2.1/catalog/datasets/ods002/records"
    "?limit=5&where=measured%20is%20not%20null&order_by=datetime%20desc"
)
# ods002 is a 15-minute series; measured rows typically appear ~35–50 min later.
_ELIA_MAX_AGE = timedelta(minutes=90)
ELIA_LOAD_PIN = ("elia-load-01", 50.8503, 4.3517, "Belgium")


class EliaGridLoad(LiveDevice):
    """Elia ods002 measured Belgian total load in MW. Never CO₂."""

    model = "GAIA-GRID-LOAD (Elia)"
    policy_id = "elia_grid_load"
    timeout = 20.0
    url = _ELIA_URL
    fields = {
        "demand_mw": "MW",
        "latitude": "deg",
        "longitude": "deg",
        "observation_unix": "s",
    }
    source = (
        f"{_ELIA_URL} (Elia Belgian measured total load, ods002; CC BY 4.0. "
        "Measured MW demand. Not CO₂ intensity; ods191 CO₂ NRT is empty and is not sold.)"
    )

    def __init__(self, device_id: str, clock: SimClock, **kw: Any) -> None:
        require_approved_source(self.policy_id).require_endpoint(_ELIA_URL)
        self.latitude, self.longitude = ELIA_LOAD_PIN[1], ELIA_LOAD_PIN[2]
        super().__init__(device_id, clock, **kw)

    def map(self, payload: Any) -> dict[str, float]:
        rows = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(rows, list) or not rows:
            raise DeviceOffline(f"{self.device_id}: Elia measured load empty")
        newest: tuple[datetime, float] | None = None
        now = datetime.now(UTC)
        for row in rows:
            if not isinstance(row, dict):
                continue
            stamp = _iso(row.get("datetime"))
            value = _num(row.get("measured"))
            if stamp is None or value is None or not 0 < value <= 50_000:
                continue
            if stamp > now + timedelta(minutes=5):
                continue
            if newest is None or stamp > newest[0]:
                newest = (stamp, value)
        if newest is None:
            raise DeviceOffline(f"{self.device_id}: Elia no measured MW")
        if now - newest[0] > _ELIA_MAX_AGE:
            raise DeviceOffline(f"{self.device_id}: Elia measured load stale")
        return {
            "demand_mw": newest[1],
            "latitude": self.latitude,
            "longitude": self.longitude,
            "observation_unix": newest[0].timestamp(),
        }


# ── MIMIT Italy pump prices ───────────────────────────────────────────────────

MIMIT_FUEL_CITIES = {
    "roma": (41.9028, 12.4964, "Roma"),
    "milano": (45.4642, 9.1900, "Milano"),
    "napoli": (40.8518, 14.2681, "Napoli"),
    "torino": (45.0703, 7.6869, "Torino"),
    "palermo": (38.1157, 13.3615, "Palermo"),
    "genova": (44.4056, 8.9463, "Genova"),
    "bologna": (44.4949, 11.3426, "Bologna"),
    "firenze": (43.7696, 11.2558, "Firenze"),
    "bari": (41.1171, 16.8719, "Bari"),
    "venezia": (45.4408, 12.3155, "Venezia"),
    "verona": (45.4384, 10.9916, "Verona"),
    "catania": (37.5079, 15.0830, "Catania"),
}
_MIMIT_PREZZI = "https://www.mimit.gov.it/images/exportCSV/prezzo_alle_8.csv"
_MIMIT_ANA = "https://www.mimit.gov.it/images/exportCSV/anagrafica_impianti_attivi.csv"
_MIMIT_RADIUS_KM = 5
_MIMIT_MAX_AGE = timedelta(days=7)
_MIMIT_EXTRACT_MAX_AGE = timedelta(days=2)
_MIMIT_FUELS = {"Gasolio": "diesel", "Benzina": "petrol_benzina"}
_EXTRACT = re.compile(r"Estrazione del (\d{4}-\d{2}-\d{2})")


class MimitFuelPrices(LiveDevice):
    """Median and lowest Benzina/Gasolio among stations within 5 km of a city centre."""

    model = "GAIA-FUEL (Italy, MIMIT)"
    policy_id = "mimit_fuel_prices"
    timeout = 45.0
    # Two ~4 MB CSV extracts; attested measured ~8 s each, past the default 6 s read budget.
    read_budget_s = 45.0
    fields = {
        "diesel_eur_l": "EUR/L", "diesel_min_eur_l": "EUR/L",
        "petrol_benzina_eur_l": "EUR/L", "petrol_benzina_min_eur_l": "EUR/L",
        "fuel_station_count": "count", "observation_unix": "s",
        "latitude": "deg", "longitude": "deg",
    }

    def __init__(self, device_id: str, clock: SimClock, *, city: str, **kw: Any) -> None:
        if city not in MIMIT_FUEL_CITIES:
            raise ValueError("unsupported Italian fuel-price city")
        self.city = city
        self.latitude, self.longitude, self.place = MIMIT_FUEL_CITIES[city]
        self.url = _MIMIT_PREZZI
        require_approved_source(self.policy_id).require_endpoint(_MIMIT_PREZZI)
        require_approved_source(self.policy_id).require_endpoint(_MIMIT_ANA)
        self.source = (
            f"{_MIMIT_PREZZI} + {_MIMIT_ANA} (MIMIT Osservatorio prezzi carburanti; IODL 2.0. "
            f"Official daily extract. Stations within {_MIMIT_RADIUS_KM} km of {self.place} centre; "
            "prices older than 7 days are left out. Median and lowest Gasolio and Benzina, EUR per litre.)"
        )
        super().__init__(device_id, clock, **kw)

    def sample(self) -> dict[str, float]:
        snapshot = shared_snapshot("mimit-fuel", lambda: _mimit_snapshot(self))
        return {k: v for k, v in self.map(snapshot).items() if v is not None}

    def map(self, payload: Any) -> dict[str, float]:
        if not isinstance(payload, dict) or "stations" not in payload or "prices" not in payload:
            raise DeviceOffline(f"{self.device_id}: invalid MIMIT snapshot")
        extract = payload.get("extract")
        if not isinstance(extract, datetime):
            raise DeviceOffline(f"{self.device_id}: MIMIT extract date missing")
        now = datetime.now(UTC)
        if now - extract > _MIMIT_EXTRACT_MAX_AGE + timedelta(hours=12):
            raise DeviceOffline(f"{self.device_id}: MIMIT daily extract is stale")
        prices: dict[str, list[float]] = {stem: [] for stem in _MIMIT_FUELS.values()}
        stations: set[str] = set()
        newest: datetime | None = None
        for station_id, (lat, lon) in payload["stations"].items():
            if _haversine_km(self.latitude, self.longitude, lat, lon) > _MIMIT_RADIUS_KM:
                continue
            for fuel, price, updated in payload["prices"].get(station_id, ()):
                stem = _MIMIT_FUELS.get(fuel)
                if stem is None or not 0.3 <= price <= 5.0:
                    continue
                if not timedelta(0) <= now - updated <= _MIMIT_MAX_AGE:
                    continue
                prices[stem].append(price)
                stations.add(station_id)
                newest = updated if newest is None or updated > newest else newest
        if not stations or newest is None:
            raise DeviceOffline(f"{self.device_id}: no station price updated in the last 7 days")
        values: dict[str, float] = {
            "fuel_station_count": float(len(stations)),
            "observation_unix": newest.timestamp(),
            "latitude": self.latitude,
            "longitude": self.longitude,
        }
        for stem, series in prices.items():
            if series:
                values[f"{stem}_eur_l"] = round(statistics.median(series), 3)
                values[f"{stem}_min_eur_l"] = min(series)
        return values


def _mimit_snapshot(device: LiveDevice) -> dict[str, Any]:
    prezzi = device._fetch_text(_MIMIT_PREZZI, max_chars=8_000_000)
    ana = device._fetch_text(_MIMIT_ANA, max_chars=8_000_000)
    extract = _mimit_extract_date(prezzi) or _mimit_extract_date(ana)
    stations: dict[str, tuple[float, float]] = {}
    for row in _mimit_rows(ana):
        station_id = (row.get("idImpianto") or "").strip()
        lat, lon = _coord(row.get("Latitudine")), _coord(row.get("Longitudine"))
        if (
            station_id and lat is not None and lon is not None
            and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0
        ):
            stations[station_id] = (lat, lon)
    prices: dict[str, list[tuple[str, float, datetime]]] = {}
    for row in _mimit_rows(prezzi):
        station_id = (row.get("idImpianto") or "").strip()
        fuel = (row.get("descCarburante") or "").strip()
        price = _num(str(row.get("prezzo") or "").replace(",", "."))
        updated = _mimit_dt(row.get("dtComu"))
        if not station_id or fuel not in _MIMIT_FUELS or price is None or updated is None:
            continue
        prices.setdefault(station_id, []).append((fuel, price, updated))
    if not stations or not prices or extract is None:
        raise DeviceOffline(f"{device.device_id}: MIMIT extract empty")
    return {"extract": extract, "stations": stations, "prices": prices}


# ── DWD pollen danger index ───────────────────────────────────────────────────

# Official s31fg.json part-regions. Forecast danger index, not station grains.
# partregion_id -1 uses the parent region_id as the pin key suffix.
DWD_POLLEN_REGIONS: dict[str, tuple[float, float, str, int, int]] = {
    "11": (54.70, 8.70, "Inseln und Marschen", 10, 11),
    "12": (54.00, 9.70, "Geest, Schleswig-Holstein und Hamburg", 10, 12),
    "20": (53.80, 12.40, "Mecklenburg-Vorpommern", 20, -1),
    "31": (53.10, 8.20, "Westl. Niedersachsen/Bremen", 30, 31),
    "32": (52.60, 10.00, "Östl. Niedersachsen", 30, 32),
    "41": (51.40, 6.80, "Rhein.-Westfäl. Tiefland", 40, 41),
    "42": (52.00, 8.70, "Ostwestfalen", 40, 42),
    "43": (51.20, 8.00, "Mittelgebirge NRW", 40, 43),
    "50": (52.50, 13.40, "Brandenburg und Berlin", 50, -1),
    "61": (52.00, 11.60, "Tiefland Sachsen-Anhalt", 60, 61),
    "62": (51.80, 10.60, "Harz", 60, 62),
    "71": (51.00, 11.00, "Tiefland Thüringen", 70, 71),
    "72": (50.60, 10.80, "Mittelgebirge Thüringen", 70, 72),
    "81": (51.30, 13.00, "Tiefland Sachsen", 80, 81),
    "82": (50.60, 13.00, "Mittelgebirge Sachsen", 80, 82),
    "91": (51.30, 9.50, "Nordhessen und hess. Mittelgebirge", 90, 91),
    "92": (50.10, 8.70, "Rhein-Main", 90, 92),
    "101": (49.50, 8.30, "Rhein, Pfalz, Nahe und Mosel", 100, 101),
    "102": (50.00, 7.30, "Mittelgebirgsbereich Rheinland-Pfalz", 100, 102),
    "103": (49.30, 6.90, "Saarland", 100, 103),
    "111": (48.80, 8.20, "Oberrhein und unteres Neckartal", 110, 111),
    "112": (49.00, 9.80, "Hohenlohe/mittlerer Neckar/Oberschwaben", 110, 112),
    "113": (48.00, 8.30, "Mittelgebirge Baden-Württemberg", 110, 113),
    "121": (47.80, 11.00, "Allgäu/Oberbayern/Bay. Wald", 120, 121),
    "122": (48.80, 12.00, "Donauniederungen", 120, 122),
    "123": (49.30, 11.50, "Bayern nördlich der Donau", 120, 123),
    "124": (49.80, 10.00, "Mainfranken", 120, 124),
}
_DWD_POLLEN_URL = "https://opendata.dwd.de/climate_environment/health/alerts/s31fg.json"
_DWD_TAXA = {
    "Birke": "birch", "Graeser": "grass", "Erle": "alder", "Hasel": "hazel",
    "Esche": "ash", "Beifuss": "mugwort", "Ambrosia": "ragweed", "Roggen": "rye",
}
_INDEX = re.compile(r"^(?:([0-3])(?:-([0-3]))?)$")


class DwdPollenDanger(LiveDevice):
    """DWD pollen-flight danger index 0–3 for one German part-region. Not grains."""

    model = "GAIA-POLLEN-DANGER (DWD)"
    policy_id = "dwd_pollen_danger"
    timeout = 20.0
    fields = {
        "pollen_danger_index": "index",
        **{f"pollen_danger_{stem}": "index" for stem in _DWD_TAXA.values()},
        "source_published_unix": "s",
        "source_expires_unix": "s",
        "latitude": "deg",
        "longitude": "deg",
    }

    def __init__(self, device_id: str, clock: SimClock, *, region_key: str, **kw: Any) -> None:
        if region_key not in DWD_POLLEN_REGIONS:
            raise ValueError("unsupported DWD pollen region")
        self.region_key = region_key
        self.latitude, self.longitude, self.place, self.region_id, self.partregion_id = DWD_POLLEN_REGIONS[region_key]
        self.url = _DWD_POLLEN_URL
        require_approved_source(self.policy_id).require_endpoint(self.url)
        self.source = (
            f"{_DWD_POLLEN_URL} (Deutscher Wetterdienst Pollenflug-Gefahrenindex; CC BY 4.0. "
            f"Forecast danger index 0–3 for {self.place}. Index ≠ station grain counts.)"
        )
        super().__init__(device_id, clock, **kw)

    def sample(self) -> dict[str, float]:
        payload = shared_snapshot("dwd-pollen", lambda: self._fetch(self.url))
        return {k: v for k, v in self.map(payload).items() if v is not None}

    def map(self, payload: Any) -> dict[str, float | None]:
        if not isinstance(payload, dict) or not isinstance(payload.get("content"), list):
            raise DeviceOffline(f"{self.device_id}: invalid DWD pollen bulletin")
        published = _dwd_stamp(payload.get("last_update"))
        expires = _dwd_stamp(payload.get("next_update"))
        now = datetime.now(UTC)
        if published is None or expires is None or expires <= published:
            raise DeviceOffline(f"{self.device_id}: DWD bulletin times missing")
        if now > expires + timedelta(hours=6) or published > now + timedelta(hours=2):
            raise DeviceOffline(f"{self.device_id}: DWD pollen bulletin is not current")
        row = None
        for item in payload["content"]:
            if not isinstance(item, dict):
                continue
            if int(item.get("region_id") or -999) == self.region_id and int(item.get("partregion_id") or -999) == self.partregion_id:
                row = item
                break
        if row is None:
            raise DeviceOffline(f"{self.device_id}: DWD pollen region missing")
        pollen = row.get("Pollen")
        if not isinstance(pollen, dict):
            raise DeviceOffline(f"{self.device_id}: DWD pollen taxa missing")
        values: dict[str, float | None] = {
            "source_published_unix": published.timestamp(),
            "source_expires_unix": expires.timestamp(),
            "latitude": self.latitude,
            "longitude": self.longitude,
        }
        peaks: list[float] = []
        for source_name, stem in _DWD_TAXA.items():
            block = pollen.get(source_name)
            today = block.get("today") if isinstance(block, dict) else None
            index = _pollen_index(today)
            if index is None:
                continue
            values[f"pollen_danger_{stem}"] = index
            peaks.append(index)
        if not peaks:
            raise DeviceOffline(f"{self.device_id}: DWD no current danger index")
        values["pollen_danger_index"] = max(peaks)
        return values


# ── Registration ──────────────────────────────────────────────────────────────

def register_open_eu_relays(fleet: Any, clock: SimClock, *, key_dir: str) -> int:
    n = 0
    if _enabled("GAIA_TFL_ENABLED"):
        for line_id in TFL_LINES:
            device_id = f"tfl-status-{line_id}"
            fleet.add(TflLineStatus(device_id, clock, line_id=line_id, site=f"live-{device_id}", key_dir=key_dir))
            n += 1
    if _enabled("GAIA_ARSO_WEATHER_ENABLED"):
        for device_id, station_id, lat, lon, place in ARSO_WEATHER_MESH:
            fleet.add(ArsoWeather(
                device_id, clock, station_id=station_id, latitude=lat, longitude=lon,
                place=place, site=f"live-{device_id}", key_dir=key_dir,
            ))
            n += 1
    if _enabled("GAIA_DHMZ_WEATHER_ENABLED"):
        for device_id, station_name, lat, lon, place in DHMZ_WEATHER_MESH:
            fleet.add(DhmzWeather(
                device_id, clock, station_name=station_name, latitude=lat, longitude=lon,
                place=place, site=f"live-{device_id}", key_dir=key_dir,
            ))
            n += 1
    if _enabled("GAIA_ELIA_LOAD_ENABLED"):
        fleet.add(EliaGridLoad(ELIA_LOAD_PIN[0], clock, site="live-elia-load", key_dir=key_dir))
        n += 1
    if _enabled("GAIA_MIMIT_FUEL_ENABLED"):
        for city in MIMIT_FUEL_CITIES:
            fleet.add(MimitFuelPrices(
                f"it-fuel-{city}", clock, city=city, site=f"live-it-fuel-{city}", key_dir=key_dir,
            ))
            n += 1
    if _enabled("GAIA_DWD_POLLEN_ENABLED"):
        for region_key in DWD_POLLEN_REGIONS:
            device_id = f"dwd-pollen-{region_key}"
            fleet.add(DwdPollenDanger(
                device_id, clock, region_key=region_key, site=f"live-{device_id}", key_dir=key_dir,
            ))
            n += 1
    return n


def _enabled(name: str) -> bool:
    return _env(name, "1").lower() in ("1", "true", "yes", "on")


def _xml(device: LiveDevice, url: str, *, max_bytes: int) -> ET.Element:
    raw = device._fetch_bytes(url, max_bytes=max_bytes)
    return _parse_xml(device.device_id, raw)


def _parse_xml(device_id: str, raw: Any) -> ET.Element:
    if isinstance(raw, ET.Element):
        return raw
    if isinstance(raw, bytes):
        text = raw.decode("utf-8-sig")
    elif isinstance(raw, str):
        text = raw
    else:
        raise DeviceOffline(f"{device_id}: invalid XML")
    lowered = text.lower()
    if "<!doctype" in lowered or "<!entity" in lowered:
        raise DeviceOffline(f"{device_id}: unexpected XML doctype")
    try:
        return ET.fromstring(text)
    except ET.ParseError as exc:
        raise DeviceOffline(f"{device_id}: invalid XML") from exc


def _tfl_period_covers(period: dict[str, Any], now: datetime) -> bool:
    start, end = _iso(period.get("fromDate")), _iso(period.get("toDate"))
    if start is None:
        return False
    if start - now > timedelta(minutes=5):
        return False
    return end is None or now <= end + timedelta(minutes=5)


def _iso(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not 19 <= len(raw) <= 40:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _arso_utc(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    try:
        return datetime.strptime(text, "%d.%m.%Y %H:%M UTC").replace(tzinfo=UTC)
    except ValueError:
        return None


def _dhmz_stamp(node: ET.Element | None) -> datetime | None:
    if node is None:
        return None
    date, hour = (node.findtext("Datum") or "").strip(), (node.findtext("Termin") or "").strip()
    try:
        local = datetime.strptime(f"{date} {int(hour):02d}", "%d.%m.%Y %H").replace(tzinfo=_ZAGREB)
    except ValueError:
        return None
    return local.astimezone(UTC)


def _dwd_stamp(raw: Any) -> datetime | None:
    text = str(raw or "").replace(" Uhr", "").strip()
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=_BERLIN).astimezone(UTC)
    except ValueError:
        return None


def _pollen_index(raw: Any) -> float | None:
    text = str(raw or "").strip()
    match = _INDEX.fullmatch(text)
    if not match:
        return None
    low = int(match.group(1))
    high = int(match.group(2) or match.group(1))
    if high < low:
        return None
    return float(high)


def _mimit_extract_date(text: str) -> datetime | None:
    first = (text.splitlines() or [""])[0]
    match = _EXTRACT.search(first)
    if not match:
        return None
    try:
        local = datetime.strptime(match.group(1), "%Y-%m-%d").replace(tzinfo=_ROME)
    except ValueError:
        return None
    return local.astimezone(UTC)


def _mimit_rows(text: str) -> list[dict[str, str]]:
    lines = text.splitlines()
    if len(lines) < 2:
        return []
    return list(csv.DictReader(io.StringIO("\n".join(lines[1:])), delimiter="|"))


def _mimit_dt(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    try:
        return datetime.strptime(text, "%d/%m/%Y %H:%M:%S").replace(tzinfo=_ROME).astimezone(UTC)
    except ValueError:
        return None


def _coord(raw: Any) -> float | None:
    value = _num(str(raw or "").replace(",", "."))
    return value


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


__all__ = [
    "TFL_LINES", "ARSO_WEATHER_MESH", "DHMZ_WEATHER_MESH", "MIMIT_FUEL_CITIES",
    "DWD_POLLEN_REGIONS", "ELIA_LOAD_PIN",
    "TflLineStatus", "ArsoWeather", "DhmzWeather", "EliaGridLoad",
    "MimitFuelPrices", "DwdPollenDanger", "register_open_eu_relays",
]
