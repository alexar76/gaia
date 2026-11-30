"""USBR RISE west-reservoir pool elevation and storage — U.S. Government public domain.

Reuses ``gaia.reservoir.read@v1`` (same fields as USACE CWMS). The RISE series are Reclamation's *daily*
provisional values, not hourly, and a reservoir is not a river gauge.

Probing notes (data.usbr.gov, 2026-11-29): the ``filter[...]`` query parameters of ``/location`` and
``/catalog-item`` return unfiltered lists, so catalog items were found by walking
location → catalogRecords → catalogItems. ``/result?itemId=N`` without a date bound scans the item's whole
history (decades) and times out; ``dateTime[after]=YYYY-MM-DD`` bounds it and answers in about a second.
The API wants ``Accept: application/vnd.api+json``.
"""

from __future__ import annotations

import logging
import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from gaia.clock import SimClock
from gaia.devices._live_base import _FT_TO_M
from gaia.devices.base import DeviceOffline
from gaia.devices.live import LiveDevice, _env, _num
from gaia.source_policy import require_approved_source

log = logging.getLogger("gaia.devices.live_usbr")

_SAFE_ITEM = re.compile(r"^[0-9]{2,8}$")
_ACFT_TO_M3 = 1233.4818375475
_RISE_RESULT = "https://data.usbr.gov/rise/api/result"
# Daily values for day D reach RISE the next morning; three days still describes the pool "now".
_MAX_AGE = timedelta(days=3)
_WINDOW = timedelta(days=8)
_ACCEPT = {"Accept": "application/vnd.api+json"}

# device_id, place, lat, lon, elevation catalog item, storage catalog item.
# Positions are the RISE location points. Lake Oroville (DWR) has only a monthly storage item: left out.
USBR_MESH: tuple[tuple[str, str, float, float, str, str], ...] = (
    ("usbr-mead-01", "Lake Mead, AZ/NV", 36.0163, -114.7374, "6123", "6124"),
    ("usbr-powell-01", "Lake Powell, UT/AZ", 37.05778, -111.30332, "508", "509"),
    ("usbr-shasta-01", "Shasta Lake, CA", 40.718, -122.42, "10863", "10864"),
    ("usbr-folsom-01", "Folsom Lake, CA", 38.683, -121.183, "10775", "10774"),
    ("usbr-flaming-gorge-01", "Flaming Gorge Reservoir, UT/WY", 40.97789, -109.57304, "341", "337"),
    ("usbr-navajo-01", "Navajo Reservoir, NM/CO", 36.85932, -107.53047, "612", "613"),
    ("usbr-elephant-butte-01", "Elephant Butte Reservoir, NM", 33.22488, -107.17589, "332", "329"),
    ("usbr-blue-mesa-01", "Blue Mesa Reservoir, CO", 38.46421, -107.22457, "78", "76"),
    ("usbr-trinity-01", "Trinity Lake, CA", 40.801, -122.762, "10853", "10854"),
    ("usbr-new-melones-01", "New Melones Lake, CA", 37.9481, -120.525, "10842", "10843"),
)


def _rise_time(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(UTC)


class UsbrRiseReservoir(LiveDevice):
    """USBR RISE daily reservoir elevation (ft → m) and storage (acre-ft → m³)."""

    model = "GAIA-RESERVOIR (USBR RISE)"
    policy_id = "usbr_rise"
    fields = {
        "pool_elev_m": "m",
        "storage_m3": "m3",
        "latitude": "deg",
        "longitude": "deg",
        "observation_unix": "s",
    }
    timeout = 25.0
    max_json_bytes = 1_000_000
    headers = dict(_ACCEPT)

    def __init__(
        self,
        device_id: str,
        clock: SimClock,
        *,
        elev_item_id: str,
        storage_item_id: str,
        latitude: float,
        longitude: float,
        place: str,
        **kw: Any,
    ) -> None:
        if not _SAFE_ITEM.fullmatch(elev_item_id) or not _SAFE_ITEM.fullmatch(storage_item_id):
            raise ValueError(f"invalid USBR item ids: {elev_item_id!r}/{storage_item_id!r}")
        self.elev_item_id = elev_item_id
        self.storage_item_id = storage_item_id
        self.latitude = float(latitude)
        self.longitude = float(longitude)
        self.place = place
        self.url = self._result_url(elev_item_id)
        policy = require_approved_source(self.policy_id)
        policy.require_endpoint(self.url)
        policy.require_endpoint(self._result_url(storage_item_id))
        self.source = (
            f"{_RISE_RESULT}?itemId={{id}} (U.S. Bureau of Reclamation RISE, catalog items "
            f"{elev_item_id} elevation and {storage_item_id} storage; U.S. Government public domain. "
            f"Daily provisional values at {place}, newest within three days; elevation is on the vertical "
            "datum RISE lists for the location. Reservoir pool state, not a river stage gauge and not a "
            "flood warning.)"
        )
        super().__init__(device_id, clock, **kw)

    @staticmethod
    def _result_url(item_id: str) -> str:
        """Newest daily rows only: without the date bound RISE scans the item's whole history."""
        after = (datetime.now(UTC) - _WINDOW).date().isoformat()
        return f"{_RISE_RESULT}?itemId={item_id}&itemsPerPage=10&dateTime%5Bafter%5D={after}"

    @staticmethod
    def _latest(payload: Any, item_id: str, unit_factor: float) -> tuple[datetime, float] | None:
        """Newest observed daily row of one catalog item that is no older than three days."""
        rows = payload.get("data") if isinstance(payload, dict) else None
        best: tuple[datetime, float] | None = None
        now = datetime.now(UTC)
        for row in rows if isinstance(rows, list) else []:
            attrs = row.get("attributes") if isinstance(row, dict) else None
            if not isinstance(attrs, dict) or str(attrs.get("itemId")) != item_id or attrs.get("modelRunId") is not None:
                continue
            kind = attrs.get("resultAttributes")
            if isinstance(kind, dict) and kind.get("resultType", "observed") != "observed":
                continue
            stamp, value = _rise_time(attrs.get("dateTime")), _num(attrs.get("result"))
            if stamp is None or value is None or value < 0 or not math.isfinite(value * unit_factor):
                continue
            if not timedelta(days=-1) <= now - stamp <= _MAX_AGE:
                continue
            if best is None or stamp > best[0]:
                best = (stamp, value * unit_factor)
        return best

    def map(self, payload: Any) -> dict[str, float | None]:
        elev_payload, stor_payload = payload if isinstance(payload, tuple) and len(payload) == 2 else (payload, {})
        elev = self._latest(elev_payload, self.elev_item_id, _FT_TO_M)
        storage = self._latest(stor_payload, self.storage_item_id, _ACFT_TO_M3)
        if elev is None and storage is None:
            raise DeviceOffline(f"{self.device_id}: USBR RISE has no elevation or storage from the last 3 days")
        stamps = [point[0] for point in (elev, storage) if point]
        return {
            "pool_elev_m": elev[1] if elev else None,
            "storage_m3": storage[1] if storage else None,
            # The older of the two daily stamps: the reading is no fresher than its stalest part.
            "observation_unix": min(stamps).timestamp(),
            "latitude": self.latitude,
            "longitude": self.longitude,
        }

    def sample(self) -> dict[str, float]:
        elev: Any = {}
        storage: Any = {}
        try:
            elev = self._fetch(self._result_url(self.elev_item_id))
        except DeviceOffline:
            pass
        try:
            storage = self._fetch(self._result_url(self.storage_item_id))
        except DeviceOffline:
            pass
        return {k: v for k, v in self.map((elev, storage)).items() if v is not None}


def register_usbr_relays(fleet: Any, clock: SimClock, *, key_dir: str) -> int:
    if _env("GAIA_USBR_RISE_ENABLED", "1").lower() not in ("1", "true", "yes", "on"):
        return 0
    n = 0
    for device_id, place, lat, lon, elev_id, stor_id in USBR_MESH:
        fleet.add(UsbrRiseReservoir(
            device_id, clock, elev_item_id=elev_id, storage_item_id=stor_id,
            latitude=lat, longitude=lon, place=place, site=f"live-{device_id}", key_dir=key_dir,
        ))
        n += 1
    return n


__all__ = ["UsbrRiseReservoir", "USBR_MESH", "register_usbr_relays"]
