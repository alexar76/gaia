"""Shared machinery for live relay devices.

Split out of ``live.py``, which had grown to hold the base class, twelve device
classes and the fleet factory in one file. Nothing here knows about a specific
upstream: this is the contract every relay implements plus the unit vocabulary and
the two coercion helpers.

WHAT THE KEY ATTESTS is documented on :class:`LiveDevice` and is the reason this
module exists separately — a relay's signature is a chain-of-custody claim over
"this is the payload host X served me at ts", never "this gateway measured it".

Access policy (SSRF allowlist, Open-Meteo origin and licence gate) lives in
``_policy.py``; keeping it out of here is what lets a device be read without also
reading the licence rules.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import zlib
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from datetime import datetime, timezone
from typing import Any

import httpx

from gaia.clock import SimClock
from gaia.devices.base import DeviceOffline, VirtualDevice
from gaia.devices._policy import _assert_url_allowed

log = logging.getLogger("gaia.live")

_FIELD_UNITS: dict[str, str] = {
    "temperature_c": "cel",
    "humidity_pct": "percent",
    "pressure_hpa": "hPa",
    "wind_mps": "m/s",
    "pm2_5_ugm3": "ug/m3",
    "pm10_ugm3": "ug/m3",
    "co2_ppm": "ppm",
    "voc_index": "index",
    "carbon_intensity_gco2_kwh": "gCO2/kWh",
    "magnitude": "Mw",
    "depth_km": "km",
    "latitude": "deg",
    "longitude": "deg",
    "water_level_m": "m",
    "discharge_m3s": "m3/s",
    "gage_height_m": "m",
    "wave_height_m": "m",
    "wave_period_s": "s",
    "wave_direction_deg": "deg",
    "sst_c": "cel",
    # Free-to-commercialize open relays + own edge feeders
    "brightness_k": "K",
    "confidence": "pct",
    "percent_contained": "pct",
    "cpm": "cpm",
    "severity_score": "score",
    "radius_km": "km",
    "altitude_m": "m",
    "speed_mps": "m/s",
    "sog_knots": "kn",
    "cog_deg": "deg",
    "intensity_kn": "kn",
    # P0 event / in-situ extras (EONET, SWPC, GLM, CAP, Argo, USGS geomag)
    "kp_index": "Kp",
    "aurora_pct": "pct",
    "energy_j": "J",
    "energy_fj": "fJ",
    "field_nt": "nT",
    "salinity_psu": "PSU",
    "pressure_dbar": "dbar",
    "demand_mw": "MW",
    "air_quality_index": "DAQI",
    "water_temperature_c": "cel",
    "ph": "pH",
    "dissolved_oxygen_mg_l": "mg/L",
    "specific_conductance_us_cm": "uS/cm",
    "groundwater_depth_m": "m",
    "groundwater_reference_depth_m": "m",
    "groundwater_level_ngf_m": "m",
    "water_column_height_m": "m",
    "measurement_type": "code",
    "precipitation_mm_h": "mm/h",
    "radar_latency_s": "s",
    "reflectivity_calibration_db": "dB",
    "transmitter_power_w": "W",
    "aerosol_optical_depth": "AOD",
    "dust_ugm3": "ug/m3",
    "alder_pollen_grains_m3": "grains/m3",
    "birch_pollen_grains_m3": "grains/m3",
    "grass_pollen_grains_m3": "grains/m3",
    "dose_equivalent_nsv_h": "nSv/h",
    "gamma_count_total_cpm": "cpm",
    "soil_water_index_pct": "percent",
    "solar_irradiation_kwh_m2_day": "kWh/m2/day",
    "clear_sky_irradiation_kwh_m2_day": "kWh/m2/day",
    "solar_observation_yyyymmdd": "date",
    "snow_depth_cm": "cm",
    "snow_water_equivalent_cm": "cm",
    "snow_observation_yyyymmdd": "date",
    "sea_ice_concentration_pct": "percent",
    "sea_ice_observation_yyyymmdd": "date",
    "land_surface_temperature_c": "cel",
    "land_surface_temperature_uncertainty_k": "K",
    # P5 extras
    "dewpoint_c": "cel",
    "speed_kmh": "km/h",
    "drought_pct": "pct",
    "solar_wind_kms": "km/s",
    "bt_nt": "nT",
    "xray_flux": "W/m2",
    "relay_on": "bool",
    # Sentinel-2 L2A at a point
    "ndvi": "index",
    "ndwi": "index",
    "nbr": "index",
    "ndmi": "index",
    "reflectance_green": "reflectance",
    "reflectance_red": "reflectance",
    "reflectance_nir": "reflectance",
    "reflectance_swir16": "reflectance",
    "reflectance_swir22": "reflectance",
    "scene_class": "SCL",
    "scene_cloud_pct": "percent",
    "observation_unix": "s",
    "observation_age_days": "d",
    # Day-ahead electricity prices (SMARD)
    "price_eur_mwh": "EUR/MWh",
    "price_min_24h_eur_mwh": "EUR/MWh",
    "price_mean_24h_eur_mwh": "EUR/MWh",
    "price_max_24h_eur_mwh": "EUR/MWh",
    "negative_intervals_24h": "count",
    "interval_start_unix": "s",
    "horizon_end_unix": "s",
    "resolution_min": "min",
    # Travel conditions and avalanche bulletins
    **{f"{stem}{suffix}_eur_l": "EUR/L" for stem in ("diesel", "petrol_e10", "petrol_sp98", "petrol_benzina") for suffix in ("", "_min")},
    "line_status_severity": "level", "line_disrupted": "bool",
    "pollen_danger_index": "index",
    **{f"pollen_danger_{stem}": "index" for stem in ("birch", "grass", "alder", "hazel", "ash", "mugwort", "ragweed", "rye")},
    "fuel_station_count": "count",
    "delay_program_active": "bool", "ground_stop": "bool", "port_open": "bool",
    **{name: "min" for name in ("ground_delay_avg_min", "ground_delay_max_min", "arrival_delay_max_min",
                                "departure_delay_max_min", "passenger_delay_min", "commercial_delay_min",
                                "pedestrian_delay_min")},
    **{name: "count" for name in ("passenger_lanes_open", "commercial_lanes_open", "pedestrian_lanes_open")},
    "avalanche_danger_level": "level", "avalanche_danger_level_tomorrow": "level",
}

_UA = "GAIA-oracle/0.1 (+https://iot.modelmarket.dev; contact@modelmarket.dev)"
_STA_DEFAULT_BASE = "https://airquality-frost.k8s.ilt-dmz.iosb.fraunhofer.de/v1.1"

_SAFE_STATION = re.compile(r"^[A-Za-z0-9]{3,12}$")
_SAFE_BOX = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
_SAFE_DS = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_SAFE_NOAA = re.compile(r"^[0-9]{5,8}$")
_SAFE_OPENAQ = re.compile(r"^[0-9]{1,12}$")
_SAFE_USGS_SITE = re.compile(r"^[0-9]{8,15}$")
_SAFE_NDBC = re.compile(r"^[0-9]{4,6}[a-z]?$", re.I)

_FT3S_TO_M3S = 0.028316846592
_FT_TO_M = 0.3048


def _num(value: Any) -> float | None:
    """Coerce an upstream scalar to float, or None if absent/non-numeric."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    if isinstance(value, (int, float)):
        return float(value)
    # numpy scalars from NetCDF / HDF5 (np.float32 is not a Python float)
    item = getattr(value, "item", None)
    if callable(item):
        try:
            value = item()
        except (ValueError, TypeError):
            return None
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError:
                return None
        return None
    return None


def _lat_lon(lat_s: str, lon_s: str, *, default_lat: float, default_lon: float) -> tuple[float, float]:
    try:
        lat = float(lat_s) if lat_s else default_lat
        lon = float(lon_s) if lon_s else default_lon
    except ValueError as exc:
        raise ValueError("latitude/longitude must be numeric") from exc
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        raise ValueError("latitude/longitude out of range")
    return lat, lon


# Bound the complete network wait, including DNS, redirects rejected by the
# policy, and a peer trickling bytes. Never put signing or device mutation
# on the detachable thread. An expired request still occupies its slot
# until the transport actually closes.
_deadline: ContextVar[float | None] = ContextVar("gaia_fetch_deadline", default=None)
_io_slots = threading.BoundedSemaphore(32)
_batch_slots = threading.BoundedSemaphore(4)


@contextmanager
def source_budget(seconds: float = 6.0):
    previous = _deadline.get()
    end = time.monotonic() + seconds
    token = _deadline.set(min(previous, end) if previous is not None else end)
    try:
        yield
    finally:
        _deadline.reset(token)


def bounded_fetch(fetch, *args):
    """Wait only for the remaining budget. Only pass isolated, read-only I/O."""
    end = _deadline.get()
    if end is None:
        return fetch(*args)
    if time.monotonic() >= end:
        raise DeviceOffline("upstream read deadline exceeded")
    if not _io_slots.acquire(blocking=False):
        raise DeviceOffline("upstream fetch capacity reached")
    future = Future()
    context = copy_context()

    def worker():
        try:
            future.set_result(context.run(fetch, *args))
        except BaseException as exc:
            future.set_exception(exc)
        finally:
            _io_slots.release()

    try:
        threading.Thread(target=worker, daemon=True, name="gaia-source-http").start()
    except RuntimeError:
        _io_slots.release()
        raise DeviceOffline("upstream worker unavailable") from None
    try:
        return future.result(timeout=max(0.0, end - time.monotonic()))
    except TimeoutError:
        raise DeviceOffline("upstream read deadline exceeded") from None


def independent_pages(fetch, items, *, slots=None):
    """Small, ordered batches of independent public GETs with one deadline.

    Keep pagination within each query serial. Joining the coordinators here
    guarantees no device query state survives the caller's query gate.
    """
    if len(items) == 1:
        return [fetch(items[0])]
    slots = _batch_slots if slots is None else slots
    if not slots.acquire(blocking=False):
        raise DeviceOffline("upstream batch capacity reached")
    try:
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="gaia-pages") as pool:
            jobs = [pool.submit(copy_context().run, fetch, item) for item in items]
            return [job.result() for job in jobs]
    finally:
        slots.release()


def observation_epoch(value: Any) -> float | None:
    """Unix seconds of a time as upstreams write it, or None when it is not one: an ISO 8601
    instant, an interval "start/end" (its end), or "YYYY-MM-DD HH:MM" in UTC (NOAA CO-OPS)."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().split("/")[-1].replace(" ", "T")
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.timestamp()


class LiveDevice(VirtualDevice):
    """A VirtualDevice backed by a real HTTP API instead of a simulator."""

    model = "GAIA-LIVE"
    url: str = ""
    headers: dict[str, str] = {}
    source: str = ""
    timeout: float = 12.0

    # Some older relays return national inventories. Small station feeds override this.
    max_json_bytes = 64 * 1024 * 1024
    accepted_statuses = (200,)

    #: A station that stopped reporting is still answered by its upstream with the last record,
    #: days or months old, and the reading is signed with the time of the fetch. Past this age
    #: of the newest observation the relay is offline, not selling an old value as a current one.
    max_observation_age_s: float = 6 * 3600.0

    def _fresh(self, observed: Any) -> bool:
        """False when the upstream dated this observation and that date is past the limit.
        An undated observation gives nothing to judge by and passes, as before."""
        when = observation_epoch(observed)
        return when is None or time.time() - when <= self.max_observation_age_s

    def _require_fresh(self, observed: Any) -> None:
        if not self._fresh(observed):
            raise DeviceOffline(
                f"{self.device_id}: the newest upstream observation is older than "
                f"{self.max_observation_age_s / 3600:g} h"
            )

    def _read_body(self, url: str, max_bytes: int) -> tuple[bytes, str]:
        headers = {"User-Agent": _UA, "Accept-Encoding": "identity", **(self.headers or {})}
        return bounded_fetch(self._download, _assert_url_allowed(url), headers, max_bytes)

    def _download(self, url: str, headers: dict[str, str], max_bytes: int) -> tuple[bytes, str]:
        body = bytearray()
        end = _deadline.get()
        remaining = self.timeout if end is None else min(self.timeout, end - time.monotonic())
        if remaining <= 0:
            raise DeviceOffline("upstream read deadline exceeded")
        timeout = httpx.Timeout(remaining, connect=min(2.0, remaining)) if end else self.timeout
        try:
            with httpx.stream("GET", url, headers=headers,
                              timeout=timeout, follow_redirects=False) as response:
                if response.status_code not in self.accepted_statuses:
                    raise DeviceOffline(f"{self.device_id}: upstream HTTP {response.status_code}")
                encoding = response.headers.get("content-encoding", "identity").strip().lower()
                if encoding not in ("", "identity", "gzip"):
                    raise DeviceOffline(f"{self.device_id}: unsupported upstream content encoding")
                # Some providers require gzip. Limit its decoded output before allocating it.
                inflater = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == "gzip" else None
                chunks = response.iter_raw(64 * 1024) if inflater else response.iter_bytes(64 * 1024)
                wire_bytes = 0
                for chunk in chunks:
                    if end is not None and time.monotonic() >= end:
                        raise DeviceOffline("upstream read deadline exceeded")
                    remaining = max_bytes - len(body)
                    if inflater:
                        wire_bytes += len(chunk)
                        if wire_bytes > max_bytes + 64 * 1024:
                            raise DeviceOffline(f"{self.device_id}: upstream body too large")
                        chunk = inflater.decompress(chunk, remaining + 1)
                        if inflater.unused_data:
                            raise DeviceOffline(f"{self.device_id}: trailing upstream gzip data")
                    if len(chunk) > remaining:
                        raise DeviceOffline(f"{self.device_id}: upstream body too large")
                    body.extend(chunk)
                if inflater and not inflater.eof:
                    raise DeviceOffline(f"{self.device_id}: invalid upstream gzip stream")
                return bytes(body), response.encoding or "utf-8"
        except (httpx.HTTPError, zlib.error) as exc:
            raise DeviceOffline(f"{self.device_id}: upstream unreachable ({type(exc).__name__})") from exc

    def _fetch(self, url: str) -> Any:
        data, _ = self._read_body(url, self.max_json_bytes)
        try:
            return json.loads(data)
        except (ValueError, RecursionError) as exc:
            raise DeviceOffline(f"{self.device_id}: invalid upstream JSON") from exc

    def _fetch_text(self, url: str, *, max_chars: int = 2_000_000) -> str:
        data, encoding = self._read_body(url, 4 * max_chars)
        text = data.decode(encoding, errors="replace")
        if len(text) > max_chars:
            raise DeviceOffline(f"{self.device_id}: upstream body too large")
        return text

    def _fetch_bytes(self, url: str, *, max_bytes: int = 8 * 1024 * 1024) -> bytes:
        data, _ = self._read_body(url, max_bytes)
        return data

    def map(self, payload: Any) -> dict[str, float | None]:  # pragma: no cover - abstract
        raise NotImplementedError

    # Every relay, whatever its sample(), is refused by VirtualDevice.read when it brings
    # no observation: every om-aq-* relay once signed {} against a self-hosted Open-Meteo
    # that synced no air-quality model, and a dozen overrides copied the same filter.
    requires_values = True

    def sample(self) -> dict[str, float]:
        payload = self._fetch(self.url)
        return {k: v for k, v in self.map(payload).items() if v is not None}


__all__ = [
    "LiveDevice", "_FIELD_UNITS", "_num", "_lat_lon",
    # Identifier guards: every relay sanitises its path/query ids with these, so
    # they belong with the base rather than beside any one device.
    "_SAFE_STATION", "_SAFE_BOX", "_SAFE_DS", "_SAFE_NOAA", "_SAFE_OPENAQ",
    "_SAFE_USGS_SITE", "_SAFE_NDBC", "_UA", "_STA_DEFAULT_BASE",
    "_FT3S_TO_M3S", "_FT_TO_M",
]
