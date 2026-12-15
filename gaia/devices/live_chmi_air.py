"""ČHMÚ Czech air quality (opendata.chmi.cz) — gaia.air.read@v1.

Hourly operational PM2.5 at fixed stations. Distinct from ``cz-wx-*`` weather pins.
CC BY 4.0; cite ČHMÚ. Empty / error / stale → DeviceOffline (no Hub debit).
"""

from __future__ import annotations

import csv
import io
import logging
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from gaia.clock import SimClock
from gaia.devices._catalog_refresh import CatalogRefresh
from gaia.devices.base import DeviceOffline
from gaia.devices.live import LiveDevice, _env, _num
from gaia.source_policy import require_approved_source

log = logging.getLogger("gaia.devices.live_chmi_air")

_SAFE_REG = re.compile(r"^[0-9]{2,10}$")
_CSV_URL = "https://opendata.chmi.cz/air_quality/now/data/airquality_1h_avg_CZ.csv"
_MAX_AGE = timedelta(hours=6)
_CACHE_TTL_S = 120.0
# idValueType 8 = operational data; 6 = error code (skip); 148 = AQI index (not PM2.5).
_OPERATIONAL = "8"

# device_id, IdRegistration (PM2_5), lat, lon, place — urban stations probed 2026-12-05.
CHMI_AIR_MESH: tuple[tuple[str, str, float, float, str], ...] = (
    ("cz-aq-prague-libus-01", "40288", 50.0073, 14.4459, "Praha 4-Libuš"),
    ("cz-aq-prague-stodulky-01", "867319", 50.0461, 14.3314, "Praha 5-Stodůlky"),
    ("cz-aq-prague-holesovice-01", "1668670", 50.1088, 14.4437, "Praha 7-Holešovice"),
    ("cz-aq-brno-detska-01", "1316708", 49.2027, 16.6163, "Brno-Dětská nemocnice"),
    ("cz-aq-brno-turany-01", "40798", 49.1490, 16.6962, "Brno-Tuřany"),
    ("cz-aq-ostrava-poruba-01", "1845613", 49.8253, 18.1593, "Ostrava-Poruba ČHMÚ"),
    ("cz-aq-budejovice-01", "40743", 48.9844, 14.4657, "České Budějovice"),
    ("cz-aq-plzen-01", "1337515", 49.7686, 13.4234, "Plzeň-Doubravka"),
    ("cz-aq-hradec-01", "41179", 50.1954, 15.8464, "Hradec Králové-Brněnská"),
    ("cz-aq-pardubice-01", "41101", 50.0240, 15.7635, "Pardubice Dukla"),
    ("cz-aq-liberec-01", "1367196", 50.7551, 15.0700, "Liberec-Rochlice"),
    ("cz-aq-zlin-01", "41229", 49.2329, 17.6672, "Zlín"),
    ("cz-aq-kladno-01", "41050", 50.1439, 14.1018, "Kladno-střed města"),
    ("cz-aq-most-01", "40369", 50.5104, 13.6453, "Most"),
    ("cz-aq-karvina-01", "1366434", 49.8638, 18.5515, "Karviná"),
)

def _parse_stamp(raw: str) -> datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(UTC)


class _AirCatalog:
    """One bounded refresh per mesh, including missing and expired observations."""

    def __init__(self, device: LiveDevice) -> None:
        self.device = device
        self.active = False
        self.until = 0.0
        self.rows: dict[str, tuple[datetime, float]] = {}
        self.refresh = CatalogRefresh(self._load)

    def _load(self) -> None:
        if time.monotonic() < self.until:
            return
        text = self.device._fetch_text(_CSV_URL, max_chars=2_000_000)
        reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), skipinitialspace=True)
        fields = {k.strip() for k in reader.fieldnames or []}
        if not {"idRegistration", "startTime", "idValueType", "value"} <= fields:
            raise DeviceOffline("ČHMÚ invalid air CSV header")
        rows: dict[str, tuple[datetime, float]] = {}
        now = datetime.now(UTC)
        for row in reader:
            norm = {k.strip(): (v or "").strip() for k, v in row.items() if k is not None}
            rid = norm.get("idRegistration", "")
            if norm.get("idValueType") != _OPERATIONAL or not _SAFE_REG.fullmatch(rid):
                continue
            stamp = _parse_stamp(norm.get("startTime", ""))
            value = _num(norm.get("value"))
            if stamp is None or stamp > now or value is None or not 0 <= value <= 1000:
                continue
            if rid not in rows or stamp > rows[rid][0]:
                rows[rid] = (stamp, value)
        self.rows = rows
        self.until = time.monotonic() + _CACHE_TTL_S

    def prime(self) -> None:
        self.active = True
        if time.monotonic() >= self.until:
            self.refresh.prefetch()

    def reason(self, registration: str) -> str | None:
        point = self.rows.get(registration)
        if point is None:
            return "no_pm25"
        if datetime.now(UTC) - point[0] > _MAX_AGE:
            return "stale_pm25"
        return None


class ChmiAir(LiveDevice):
    """ČHMÚ hourly operational PM2.5 at one Czech monitoring station — CC BY 4.0."""

    model = "GAIA-AIR (ČHMÚ)"
    policy_id = "chmi_air"
    fields = {
        "pm2_5_ugm3": "ug/m3",
        "latitude": "deg",
        "longitude": "deg",
        "observation_unix": "s",
    }
    timeout = 25.0

    def __init__(
        self,
        device_id: str,
        clock: SimClock,
        *,
        registration_id: str,
        latitude: float,
        longitude: float,
        place: str,
        catalog: _AirCatalog | None = None,
        **kw: Any,
    ) -> None:
        registration_id = str(registration_id or "").strip()
        if not _SAFE_REG.fullmatch(registration_id):
            raise ValueError(f"invalid ČHMÚ registration id: {registration_id!r}")
        self.registration_id = registration_id
        self.latitude = float(latitude)
        self.longitude = float(longitude)
        self.place = place
        self.url = _CSV_URL
        require_approved_source(self.policy_id).require_endpoint(self.url)
        self.source = (
            f"{_CSV_URL} (Czech Hydrometeorological Institute ČHMÚ air_quality/now; CC BY 4.0 — "
            f"cite ČHMÚ. Hourly operational PM2.5 at {place}; Czech in-situ AQ, not cz-wx-* weather. "
            "Empty or stale → offline.)"
        )
        super().__init__(device_id, clock, **kw)
        self._catalog = catalog or _AirCatalog(self)

    def prime_catalog(self) -> None:
        self._catalog.prime()

    def read_pause(self) -> dict[str, Any] | None:
        if not self._catalog.active:
            return None
        self._catalog.prime()
        remaining = self._catalog.until - time.monotonic()
        if remaining <= 0:
            if self._catalog.refresh.running and self._catalog.reason(self.registration_id):
                return {"reason": "air_refresh", "until": time.time() + 10}
            return None
        reason = self._catalog.reason(self.registration_id)
        if reason:
            return {"reason": reason, "until": time.time() + min(110, remaining)}
        return None

    def sample(self) -> dict[str, float]:
        self._catalog.active = True
        if time.monotonic() >= self._catalog.until:
            self._catalog.refresh.run()
        return self.map(self._catalog.rows)

    def map(self, payload: Any) -> dict[str, float]:
        if isinstance(payload, dict) and self.registration_id in payload:
            stamp, value = payload[self.registration_id]
            if isinstance(stamp, datetime) and stamp.tzinfo is not None:
                if not timedelta(0) <= datetime.now(UTC) - stamp <= _MAX_AGE:
                    raise DeviceOffline(f"{self.device_id}: ČHMÚ PM2.5 outside freshness window")
                return {
                    "pm2_5_ugm3": float(value),
                    "latitude": self.latitude,
                    "longitude": self.longitude,
                    "observation_unix": stamp.astimezone(UTC).timestamp(),
                }
        raise DeviceOffline(f"{self.device_id}: ČHMÚ no current PM2.5 for registration")


def register_chmi_air_relays(fleet: Any, clock: SimClock, *, key_dir: str) -> int:
    if _env("GAIA_CHMI_AIR_ENABLED", "1").lower() not in ("1", "true", "yes", "on"):
        return 0
    n = 0
    catalog = None
    for device_id, reg_id, lat, lon, place in CHMI_AIR_MESH:
        try:
            device = ChmiAir(
                device_id, clock, registration_id=reg_id, latitude=lat, longitude=lon,
                place=place, catalog=catalog, site=f"live-{device_id}", key_dir=key_dir,
            )
            catalog = device._catalog
            fleet.add(device)
            n += 1
        except ValueError as exc:
            log.warning("ČHMÚ air %s skipped: %s", device_id, exc)
    return n


__all__ = ["ChmiAir", "CHMI_AIR_MESH", "register_chmi_air_relays"]
