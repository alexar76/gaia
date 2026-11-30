"""NIFC WFIGS current wildfire incident locations (United States, U.S. Government public domain).

A cluster device in the manner of the BC Wildfire relay: one signed reading carries every current
incident as a row, with a count in the headline. It reports incidents *as published by the interagency
dispatch system*. It is not a satellite detection (FIRMS ``gaia.fire.read@v1``), not a perimeter
(``gaia.fire.perimeters.read@v1``) and not a smoke or air-quality reading.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from threading import Lock
from time import monotonic
from typing import Any
from urllib.parse import urlencode

from gaia.devices._live_base import _num
from gaia.devices.base import DeviceOffline
from gaia.devices.live_transport_events import _geometry
from gaia.devices.live_wave_infra import (
    _MAX_PAGE, _TIMING_FIELDS, _BBox, _PublicInventory, _feature_collection, _inside, _snapshot_valid,
    _strict_bbox, _text, _timestamp_ms,
)

_ACRE_TO_HA = 0.40468564224
_NIFC_LAYER = (
    "https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/"
    "WFIGS_Incident_Locations_Current/FeatureServer/0"
)
# United States including Alaska, Hawaii and the territories (the Aleutians west of 180° are not covered).
_US_BOUNDS: _BBox = (-180.0, 17.0, -64.0, 72.0)
_NIFC_SNAPSHOT_AGE = timedelta(hours=3)
_NIFC_PAGE = 500
_NIFC_MAX_RECORDS = 5_000
_NIFC_FIELDS = (
    "OBJECTID,IncidentName,PercentContained,IncidentSize,InitialLatitude,InitialLongitude,"
    "FireDiscoveryDateTime,IncidentTypeCategory,UniqueFireIdentifier,POOState,ModifiedOnDateTime_dt,FireOutDateTime"
)
# Wildfires only: IncidentTypeCategory "RX" is a prescribed burn, which is not an emergency.
_NIFC_WHERE = "IncidentTypeCategory = 'WF' AND FireOutDateTime IS NULL"


class NifcWfigsIncidents(_PublicInventory):
    """Current U.S. wildfire incidents from the National Interagency Fire Center's WFIGS layer."""

    model = "GAIA-WILDFIRE-INCIDENTS (NIFC WFIGS)"
    policy_id = "nifc_wfigs"
    url = _NIFC_LAYER
    attribution = "National Interagency Fire Center · WFIGS Incident Locations (Current) · U.S. Government public domain"
    source = (
        f"{url} (NIFC WFIGS current incident locations; U.S. Government public domain. Wildfire incidents "
        "(prescribed burns left out) that the interagency dispatch system lists as current: a published "
        "incident, not a satellite hotspot and not a perimeter. Size is converted from acres to hectares; "
        "percent contained is the incident's own report and is absent when none is published. A contained "
        "incident stays listed until the agency marks it out.)"
    )
    fields = {
        "latitude": "deg", "longitude": "deg", "area_ha": "ha", "percent_contained": "percent",
        "ignition_unix": "s", "observation_unix": "s", "wildfire_incident_count": "count", **_TIMING_FIELDS,
    }
    meta_keys = ("event_id", "title", "state", "ignition_at", "updated_at", "claim_class")
    age = _NIFC_SNAPSHOT_AGE
    timeout = 20.0

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._snapshot_lock = Lock()
        self._cached_snapshot: tuple[datetime, list[dict[str, Any]], str] | None = None
        self._snapshot_until = 0.0

    def _layer_publication(self) -> datetime:
        payload, _ = self._json(self.url + "?f=json", max_bytes=1_000_000)
        edits = payload.get("editingInfo") if isinstance(payload, dict) else None
        published = _timestamp_ms(edits.get("dataLastEditDate")) if isinstance(edits, dict) else None
        if published is None or not _snapshot_valid(published, self.age):
            raise DeviceOffline(f"{self.device_id}: missing or stale NIFC source publication")
        return published

    def _features(self) -> list[dict[str, Any]]:
        params = {
            "where": _NIFC_WHERE, "outFields": _NIFC_FIELDS, "f": "geojson", "outSR": "4326",
            "orderByFields": "OBJECTID ASC",
        }
        rows: list[dict[str, Any]] = []
        object_ids: set[int] = set()
        while True:
            # ArcGIS can truncate a page before the requested record count.
            # After an exactly full inventory, one extra row distinguishes overflow.
            page_size = min(_NIFC_PAGE, _NIFC_MAX_RECORDS + 1 - len(rows))
            params["resultRecordCount"] = str(page_size)
            params["resultOffset"] = str(len(rows))
            payload, _ = self._json(f"{self.url}/query?" + urlencode(params))
            features = _feature_collection(payload)
            if len(rows) + len(features) > _NIFC_MAX_RECORDS:
                raise DeviceOffline(f"{self.device_id}: NIFC query exceeds {_NIFC_MAX_RECORDS} current incidents")
            for feature in features:
                props = feature.get("properties")
                oid = props.get("OBJECTID") if isinstance(props, dict) else None
                if type(oid) is not int or oid in object_ids:
                    raise ValueError("invalid or duplicate ArcGIS object ID")
                object_ids.add(oid)
            rows.extend(features)
            props = payload.get("properties")
            exceeded = payload.get("exceededTransferLimit") or (
                isinstance(props, dict) and props.get("exceededTransferLimit")
            )
            if not exceeded and len(features) < page_size:
                return rows
            if not features:
                raise ValueError("empty ArcGIS page before transfer completed")

    def _normalize(self, features: list[dict[str, Any]], published: datetime) -> list[dict[str, Any]]:
        rows: dict[str, dict[str, Any]] = {}
        for item in features:
            props = item["properties"]
            fire_id = _text(props.get("UniqueFireIdentifier"), 40)
            ignition = _timestamp_ms(props.get("FireDiscoveryDateTime"))
            if (fire_id is None or props.get("IncidentTypeCategory") != "WF" or props.get("FireOutDateTime") is not None
                    or ignition is None or ignition > published + timedelta(minutes=5) or ignition.year < 2000):
                continue
            raw = item.get("geometry")
            anchor = _geometry(raw) if isinstance(raw, dict) and raw.get("type") == "Point" else None
            if anchor is None:
                lat, lon = _num(props.get("InitialLatitude")), _num(props.get("InitialLongitude"))
                anchor = {"latitude": lat, "longitude": lon} if lat is not None and lon is not None else None
            if anchor is None or not _inside(anchor["longitude"], anchor["latitude"], _US_BOUNDS):
                continue
            acres, contained = _num(props.get("IncidentSize")), _num(props.get("PercentContained"))
            updated = _timestamp_ms(props.get("ModifiedOnDateTime_dt"))
            row = {
                "latitude": anchor["latitude"], "longitude": anchor["longitude"],
                "event_id": fire_id, "title": _text(props.get("IncidentName")) or fire_id,
                "state": _text(props.get("POOState"), 8),
                "area_ha": round(acres * _ACRE_TO_HA, 3) if acres is not None and 0 <= acres <= 10_000_000 else None,
                "percent_contained": contained if contained is not None and 0 <= contained <= 100 else None,
                "ignition_at": ignition.isoformat(), "ignition_unix": ignition.timestamp(),
                "updated_at": updated.isoformat() if updated else None,
                "observation_unix": updated.timestamp() if updated else None,
                "claim_class": "nifc_current_incident",
            }
            previous = rows.get(fire_id)
            if previous is None or (previous["observation_unix"] or 0) <= (row["observation_unix"] or 0):
                rows[fire_id] = row
        return sorted(rows.values(), key=lambda row: row["event_id"])

    def _snapshot(self) -> tuple[datetime, list[dict[str, Any]], str]:
        with self._snapshot_lock:
            if self._cached_snapshot and monotonic() < self._snapshot_until:
                return self._cached_snapshot
            for _ in range(2):
                before = self._layer_publication()
                features = self._features()
                if before == self._layer_publication():
                    rows = self._normalize(features, before)
                    content = json.dumps(rows, ensure_ascii=False, allow_nan=False,
                                         sort_keys=True, separators=(",", ":")).encode()
                    self._cached_snapshot = before, rows, hashlib.sha256(content).hexdigest()
                    self._snapshot_until = monotonic() + 45.0
                    return self._cached_snapshot
        raise DeviceOffline(f"{self.device_id}: NIFC layer changed while paging")

    def read(self) -> dict[str, Any]:
        return self.read_bbox(*_US_BOUNDS)

    def read_bbox(
        self, west: float, south: float, east: float, north: float, *,
        offset: int = 0, limit: int = _MAX_PAGE, snapshot_unix: float | None = None, snapshot_id: str | None = None,
    ) -> dict[str, Any]:
        bbox = _strict_bbox(west, south, east, north)
        try:
            published, rows, digest = self._snapshot()
        except (ValueError, RecursionError) as exc:
            raise DeviceOffline(f"{self.device_id}: invalid NIFC wildfire snapshot") from exc
        # WFIGS can change rows without advancing dataLastEditDate. Bind the
        # continuation to the actual inventory, publication and original bounds.
        bounds = [float(v) if v else 0.0 for v in bbox]
        identity = json.dumps([digest, published.isoformat(), bounds], separators=(",", ":"))
        page_id = hashlib.sha256(identity.encode()).hexdigest()
        if (offset or snapshot_id is not None) and snapshot_id != page_id:
            raise ValueError("snapshot_id missing or snapshot changed; restart pagination")
        scoped = [row for row in rows if _inside(row["longitude"], row["latitude"], bbox)]
        return self._page(scoped, published, bbox, offset=offset, limit=limit,
                          snapshot_unix=snapshot_unix, snapshot_id=page_id, count_key="wildfire_incident_count")


__all__ = ["NifcWfigsIncidents"]
