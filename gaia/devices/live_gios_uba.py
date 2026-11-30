"""GIOŚ Poland and UBA Germany in-situ PM2.5 — commercially clear air relays.

* GIOŚ / EKOINFONET REST v1 — CC BY 4.0; cite «Źródło danych: GIOŚ - EKOINFONET».
* UBA Luftdaten API (api-proxy / v4 stack) — dl-de/by-2.0; cite Umweltbundesamt mit
  Daten der Messnetze der Länder und des Bundes.

Both expose ``pm2_5_ugm3`` on ``gaia.air.read@v1``. Empty or stale → DeviceOffline
(the Hub does not debit an offline relay). Station pins were probed live on 2026-11-29;
each one answered a current hourly PM2.5 value.

Time zones: GIOŚ ``Data`` is Europe/Warsaw wall time without an offset; UBA times are
in fixed CET (UTC+01:00) year-round. Both are converted to UTC for the age check.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from typing import Any
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

from gaia.clock import SimClock
from gaia.devices.base import DeviceOffline
from gaia.devices.live import LiveDevice, _env, _num
from gaia.source_policy import require_approved_source

log = logging.getLogger("gaia.devices.live_gios_uba")

_SAFE_GIOS = re.compile(r"^[0-9]{2,8}$")
_SAFE_UBA = re.compile(r"^DE[A-Z]{2}[0-9]{3}$")
_MAX_AGE = timedelta(hours=6)
_CACHE_TTL_S = 120.0
_WARSAW = ZoneInfo("Europe/Warsaw")
_UBA_CET = timezone(timedelta(hours=1), "MEZ")

_GIOS_BASE = "https://api.gios.gov.pl/pjp-api/v1/rest/"
_UBA_AIRQUALITY = "https://luftdaten.umweltbundesamt.de/api-proxy/airquality/json"
_UBA_PM25 = 9  # component id in the UBA airquality JSON (µg/m³)

class _CachedAirStation(LiveDevice):
    """Keep only the current response for this station, including across date changes."""

    max_json_bytes = 1_000_000

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._cache_lock = threading.Lock()
        self._cache_url = ""
        self._cache_until = 0.0
        self._payload: Any = None

    def _cached_fetch(self, url: str) -> Any:
        with self._cache_lock:
            if self._cache_url != url or time.monotonic() >= self._cache_until:
                self._payload = self._fetch(url)
                self._cache_url = url
                self._cache_until = time.monotonic() + _CACHE_TTL_S
            return self._payload


def _local_stamp(raw: Any, zone: tzinfo) -> datetime | None:
    """Parse a naive ``YYYY-MM-DD HH:MM[:SS]`` string as wall time in ``zone``."""
    text = str(raw or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=zone)
        except ValueError:
            continue
    return None


def _fresh(stamp: datetime) -> bool:
    age = datetime.now(UTC) - stamp.astimezone(UTC)
    return -timedelta(hours=1) <= age <= _MAX_AGE


def _list_payload(payload: Any, needle: str) -> list[Any]:
    # The GIOŚ JSON-LD body has Polish keys; match the list by its stable title.
    if not isinstance(payload, dict):
        return []
    for key, value in payload.items():
        if needle in key and isinstance(value, list):
            return value
    return []


# ── GIOŚ Poland ───────────────────────────────────────────────────────────────

# device_id, station_id, sensor_id (PM2.5 stanowisko), lat, lon, place.
# Automatic PM2.5 sensors only: manual-method sensors publish after weeks and answer
# API-ERR-100003 (for example station 706 / sensor 4553 in Gdańsk), so they are not pinned.
# Probed 2026-11-29: Sosnowiec, Gliwice and Olsztyn have no current automatic PM2.5 sensor.
GIOS_MESH: tuple[tuple[str, str, str, float, float, str], ...] = (
    ("pl-aq-warsaw-01", "530", "3585", 52.219298, 21.004724, "Warszawa, Al. Niepodległości"),
    ("pl-aq-krakow-01", "400", "2752", 50.057678, 19.926189, "Kraków, Aleja Krasińskiego"),
    ("pl-aq-wroclaw-01", "117", "670", 51.129378, 17.02925, "Wrocław, wyb. Conrada-Korzeniowskiego"),
    ("pl-aq-poznan-01", "944", "20176", 52.420319, 16.877289, "Poznań, ul. Dąbrowskiego"),
    ("pl-aq-gdansk-01", "729", "28227", 54.353196, 18.635267, "Gdańsk, ul. Powstańców Warszawskich"),
    ("pl-aq-lodz-01", "295", "2071", 51.75805, 19.529786, "Łódź, ul. Czernika"),
    ("pl-aq-katowice-01", "814", "5378", 50.264611, 18.975028, "Katowice, ul. Kossutha"),
    ("pl-aq-lublin-01", "266", "16472", 51.259431, 22.569133, "Lublin, ul. Obywatelska"),
    ("pl-aq-bialystok-01", "11174", "25909", 53.144122, 23.216322, "Białystok, ul. 42 Pułku Piechoty"),
    ("pl-aq-szczecin-01", "987", "6383", 53.432169, 14.5539, "Szczecin, ul. Piłsudskiego"),
    ("pl-aq-bydgoszcz-01", "156", "966", 53.121764, 17.987906, "Bydgoszcz, Pl. Poznański"),
    ("pl-aq-gdynia-01", "732", "27567", 54.560836, 18.493331, "Gdynia, ul. Porębskiego"),
    ("pl-aq-czestochowa-01", "798", "33261", 50.817217, 19.118997, "Częstochowa, Al. AK/Jana Pawła II"),
    ("pl-aq-radom-01", "515", "14377", 51.399084, 21.147474, "Radom, ul. Tochtermana"),
    ("pl-aq-torun-01", "208", "21163", 53.017628, 18.612808, "Toruń, ul. Przy Kaszowniku"),
    ("pl-aq-kielce-01", "11195", "19753", 50.878998, 20.633692, "Kielce, ul. Targowa"),
    ("pl-aq-rzeszow-01", "10125", "20277", 50.040675, 22.004656, "Rzeszów, Al. Piłsudskiego"),
    ("pl-aq-bielsko-01", "10158", "16551", 49.802075, 19.04861, "Bielsko-Biała, ul. Partyzantów"),
)


class GiosAir(_CachedAirStation):
    """GIOŚ EKOINFONET hourly PM2.5 at one Polish reference station — CC BY 4.0."""

    model = "GAIA-AIR (GIOŚ)"
    policy_id = "gios_pl_air"
    fields = {
        "pm2_5_ugm3": "ug/m3",
        "latitude": "deg",
        "longitude": "deg",
        "observation_unix": "s",
    }
    timeout = 20.0

    def __init__(
        self,
        device_id: str,
        clock: SimClock,
        *,
        station_id: str,
        sensor_id: str,
        latitude: float,
        longitude: float,
        place: str,
        **kw: Any,
    ) -> None:
        station_id, sensor_id = str(station_id or "").strip(), str(sensor_id or "").strip()
        if not _SAFE_GIOS.fullmatch(station_id) or not _SAFE_GIOS.fullmatch(sensor_id):
            raise ValueError(f"invalid GIOŚ ids: {station_id!r}/{sensor_id!r}")
        self.station_id = station_id
        self.sensor_id = sensor_id
        self.latitude = float(latitude)
        self.longitude = float(longitude)
        self.place = place
        self.url = f"{_GIOS_BASE}data/getData/{quote(sensor_id, safe='')}"
        require_approved_source(self.policy_id).require_endpoint(self.url)
        self.source = (
            f"{self.url} (GIOŚ / EKOINFONET REST v1; CC BY 4.0. "
            "Źródło danych: GIOŚ - EKOINFONET. Hourly PM2.5 at a Polish state-monitoring "
            f"station ({place}); station network, not a crowd sensor. Empty or stale → offline.)"
        )
        super().__init__(device_id, clock, **kw)

    def sample(self) -> dict[str, float]:
        return self.map(self._cached_fetch(self.url))

    def map(self, payload: Any) -> dict[str, float]:
        rows = _list_payload(payload, "Lista danych pomiarowych")
        if not rows:
            raise DeviceOffline(f"{self.device_id}: GIOŚ empty")
        best: tuple[datetime, float] | None = None
        for row in rows:
            if not isinstance(row, dict):
                continue
            value = _num(row.get("Wartość"))
            stamp = _local_stamp(row.get("Data"), _WARSAW)
            if value is None or stamp is None or not 0.0 <= value <= 1000.0:
                continue
            if not _fresh(stamp):
                continue
            if best is None or stamp > best[0]:
                best = (stamp, float(value))
        if best is None:
            raise DeviceOffline(f"{self.device_id}: GIOŚ no current PM2.5")
        stamp, value = best
        return {
            "pm2_5_ugm3": value,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "observation_unix": stamp.timestamp(),
        }


# ── UBA Germany ───────────────────────────────────────────────────────────────

# device_id, station code, lat, lon, place. One active urban/suburban background station
# per city (traffic sites only where no background site answered); each returned a current
# PM2.5 value on the airquality endpoint on 2026-11-29.
UBA_MESH: tuple[tuple[str, str, float, float, str], ...] = (
    ("de-aq-berlin-01", "DEBE010", 52.5430, 13.3493, "Berlin Wedding"),
    ("de-aq-hamburg-01", "DEHH008", 53.5641, 9.9679, "Hamburg Sternschanze"),
    ("de-aq-munich-01", "DEBY039", 48.1545, 11.5547, "München/Lothstraße"),
    ("de-aq-cologne-01", "DENW053", 51.0193, 6.8846, "Köln-Chorweiler"),
    ("de-aq-frankfurt-01", "DEHE008", 50.1253, 8.7463, "Frankfurt Ost"),
    ("de-aq-stuttgart-01", "DEBW013", 48.8088, 9.2297, "Stuttgart-Bad Cannstatt"),
    ("de-aq-dusseldorf-01", "DENW071", 51.2492, 6.7324, "Düsseldorf-Lörick"),
    ("de-aq-leipzig-01", "DESN059", 51.3179, 12.2974, "Leipzig-West"),
    ("de-aq-dresden-01", "DESN092", 51.0361, 13.7302, "Dresden-Winckelmannstr."),
    ("de-aq-hannover-01", "DENI054", 52.3629, 9.7061, "Hannover"),
    ("de-aq-nuremberg-01", "DEBY058", 49.4622, 11.0248, "Nürnberg/Muggenhof"),
    ("de-aq-bremen-01", "DEHB002", 53.0600, 8.9170, "Bremen-Ost"),
    ("de-aq-essen-01", "DENW024", 51.4965, 6.9810, "Essen-Vogelheim"),
    ("de-aq-dortmund-01", "DENW008", 51.5369, 7.4574, "Dortmund-Eving"),
    ("de-aq-bonn-01", "DENW062", 50.7536, 7.0826, "Bonn-Auerberg"),
    ("de-aq-mainz-01", "DERP009", 49.9950, 8.2740, "Mainz-Zitadelle"),
    ("de-aq-mannheim-01", "DEBW005", 49.5441, 8.4653, "Mannheim-Nord"),
    ("de-aq-karlsruhe-01", "DEBW081", 49.0286, 8.3556, "Karlsruhe-Nordwest"),
    ("de-aq-augsburg-01", "DEBY007", 48.3766, 10.8884, "Augsburg/Bourges-Platz"),
    ("de-aq-freiburg-01", "DEBW084", 48.0015, 7.8321, "Freiburg"),
)


def _uba_url(code: str, *, now: datetime | None = None) -> str:
    """Yesterday + today (fixed CET calendar) so the read still works just after midnight."""
    today = (now or datetime.now(_UBA_CET)).astimezone(_UBA_CET).date()
    return f"{_UBA_AIRQUALITY}?" + urlencode({
        "date_from": (today - timedelta(days=1)).isoformat(),
        "date_to": today.isoformat(),
        "time_from": 1,
        "time_to": 24,
        "station": code,
    })


class UbaAir(_CachedAirStation):
    """UBA / Länder network hourly PM2.5 via the Luftdaten api-proxy — dl-de/by-2.0.

    Only ``pm2_5_ugm3`` is exposed from the response. The UBA LQI (1–6) is a different
    scale from UK DAQI (1–10) and is deliberately not mapped to ``air_quality_index``.
    """

    model = "GAIA-AIR (UBA)"
    policy_id = "uba_de_air"
    fields = {
        "pm2_5_ugm3": "ug/m3",
        "latitude": "deg",
        "longitude": "deg",
        "observation_unix": "s",
    }
    timeout = 20.0

    def __init__(
        self,
        device_id: str,
        clock: SimClock,
        *,
        station_code: str,
        latitude: float,
        longitude: float,
        place: str,
        **kw: Any,
    ) -> None:
        code = (station_code or "").strip().upper()
        if not _SAFE_UBA.fullmatch(code):
            raise ValueError(f"invalid UBA station code: {station_code!r}")
        self.station_code = code
        self.latitude = float(latitude)
        self.longitude = float(longitude)
        self.place = place
        self.url = _uba_url(code)
        require_approved_source(self.policy_id).require_endpoint(self.url)
        self.source = (
            f"{_UBA_AIRQUALITY} (UBA Luftdaten API; dl-de/by-2.0. "
            "Umweltbundesamt mit Daten der Messnetze der Länder und des Bundes. "
            f"Hourly PM2.5 at {place}; times are fixed CET (UTC+01:00). The UBA LQI is not the UK DAQI "
            "and is not reported. Empty or stale → offline.)"
        )
        super().__init__(device_id, clock, **kw)

    def sample(self) -> dict[str, float]:
        url = _uba_url(self.station_code)
        require_approved_source(self.policy_id).require_endpoint(url)
        return self.map(self._cached_fetch(url))

    def map(self, payload: Any) -> dict[str, float]:
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or not data:
            raise DeviceOffline(f"{self.device_id}: UBA empty")
        best: tuple[datetime, float] | None = None
        for hours in data.values():
            if not isinstance(hours, dict):
                continue
            for row in hours.values():
                # ["end_time", lqi, completeness, [component_id, value, index, share], ...]
                if not isinstance(row, list) or len(row) < 4:
                    continue
                stamp = _local_stamp(row[0], _UBA_CET)
                if stamp is None or not _fresh(stamp):
                    continue
                for cell in row[3:]:
                    if not isinstance(cell, list) or len(cell) < 2 or cell[0] != _UBA_PM25:
                        continue
                    value = _num(cell[1])
                    if value is None or not 0.0 <= value <= 1000.0:
                        continue
                    if best is None or stamp > best[0]:
                        best = (stamp, float(value))
        if best is None:
            raise DeviceOffline(f"{self.device_id}: UBA no current PM2.5")
        stamp, value = best
        return {
            "pm2_5_ugm3": value,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "observation_unix": stamp.timestamp(),
        }


def register_gios_uba_relays(fleet: Any, clock: SimClock, *, key_dir: str) -> int:
    """Register GIOŚ + UBA air pins; return how many devices were added."""

    def enabled(name: str, default: str = "1") -> bool:
        return _env(name, default).lower() in ("1", "true", "yes", "on")

    n = 0
    if enabled("GAIA_GIOS_ENABLED", "1"):
        for device_id, station_id, sensor_id, lat, lon, place in GIOS_MESH:
            try:
                fleet.add(GiosAir(
                    device_id, clock,
                    station_id=station_id, sensor_id=sensor_id,
                    latitude=lat, longitude=lon, place=place,
                    site=f"live-air-{device_id}", key_dir=key_dir,
                ))
                n += 1
            except ValueError as exc:
                log.warning("GIOŚ %s skipped: %s", device_id, exc)

    if enabled("GAIA_UBA_ENABLED", "1"):
        for device_id, code, lat, lon, place in UBA_MESH:
            try:
                fleet.add(UbaAir(
                    device_id, clock,
                    station_code=code, latitude=lat, longitude=lon, place=place,
                    site=f"live-air-{device_id}", key_dir=key_dir,
                ))
                n += 1
            except ValueError as exc:
                log.warning("UBA %s skipped: %s", device_id, exc)
    return n


__all__ = [
    "GiosAir",
    "UbaAir",
    "GIOS_MESH",
    "UBA_MESH",
    "register_gios_uba_relays",
]
