"""CBSA Canada-bound waits, NIFC WFIGS incidents, USBR RISE reservoirs."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from gaia.app import _read_cap_for
from gaia.capabilities import GatewayRuntime, build_spec
from gaia.clock import SimClock
from gaia.devices.base import DeviceOffline
from gaia.devices.live_nifc import NifcWfigsIncidents
from gaia.devices.live_travel import CBSA_CROSSINGS, CbsaBorderWait
from gaia.devices.live_usbr import USBR_MESH, UsbrRiseReservoir
from gaia.devices import live_travel
from gaia.plausibility import PHYSICS


@pytest.fixture(autouse=True)
def _no_shared_snapshots():
    live_travel._SNAPSHOTS.clear()
    yield
    live_travel._SNAPSHOTS.clear()


def _device(cls, device_id, tmp_path, **kw):
    return cls(device_id, SimClock(), site="test", key_dir=str(tmp_path), **kw)


def _cbsa_csv(*, office="Peace Bridge", updated=None, travellers="4 minutes", commercial="15 minutes"):
    stamp = updated or datetime.now(UTC).astimezone(timezone(timedelta(hours=-5))).strftime("%Y-%m-%d %H:%M EST")
    header = (
        "Customs Office;; Location;; Last updated;; Commercial Flow - Canada bound;; "
        "Commercial Flow - U.S. bound;; Travellers Flow - Canada bound;; Travellers Flow - U.S. bound;;"
    )
    row = (
        f"{office};; Fort Erie, ON/Buffalo, NY;; {stamp};; {commercial};; --;; {travellers};; --;;"
    )
    return header + "\n" + row + "\n"


def test_cbsa_reads_canada_bound_only(tmp_path):
    values = _device(CbsaBorderWait, "cbsa-wait-peace-bridge", tmp_path, crossing="peace-bridge").map(
        _cbsa_csv(),
    )
    assert values["passenger_delay_min"] == 4
    assert values["commercial_delay_min"] == 15
    assert "pedestrian_delay_min" not in values
    assert len(CBSA_CROSSINGS) == 16


def test_cbsa_no_delay_is_zero_and_missing_types_omitted(tmp_path):
    values = _device(CbsaBorderWait, "cbsa-wait-ambassador", tmp_path, crossing="ambassador").map(
        _cbsa_csv(office="Ambassador Bridge", travellers="No Delay", commercial="Not Applicable"),
    )
    assert values["passenger_delay_min"] == 0
    assert "commercial_delay_min" not in values


def test_cbsa_stale_or_empty_offline(tmp_path):
    device = _device(CbsaBorderWait, "cbsa-wait-douglas", tmp_path, crossing="douglas")
    old = (datetime.now(UTC) - timedelta(hours=3)).astimezone(timezone(timedelta(hours=-8))).strftime(
        "%Y-%m-%d %H:%M PST",
    )
    with pytest.raises(DeviceOffline, match="not current"):
        device.map(_cbsa_csv(office="Douglas", updated=old))
    with pytest.raises(DeviceOffline):
        device.map("")


def test_usbr_map_converts_feet_and_acre_feet(tmp_path):
    device = _device(
        UsbrRiseReservoir, "usbr-mead-01", tmp_path,
        elev_item_id="6123", storage_item_id="6124",
        latitude=36.0, longitude=-114.7, place="Lake Mead",
    )
    now = datetime.now(UTC).isoformat()
    elev = {"data": [{"attributes": {
        "itemId": 6123, "dateTime": now, "result": 1060.0, "modelRunId": None,
        "resultAttributes": {"resultType": "observed"},
    }}]}
    storage = {"data": [{"attributes": {
        "itemId": 6124, "dateTime": now, "result": 1_000.0, "modelRunId": None,
        "resultAttributes": {"resultType": "observed"},
    }}]}
    values = device.map((elev, storage))
    assert values["pool_elev_m"] == pytest.approx(1060.0 * 0.3048)
    assert values["storage_m3"] == pytest.approx(1_000.0 * 1233.48183754752)
    assert len(USBR_MESH) >= 5


def test_usbr_empty_offline(tmp_path):
    device = _device(
        UsbrRiseReservoir, "usbr-powell-01", tmp_path,
        elev_item_id="508", storage_item_id="509",
        latitude=37.0, longitude=-111.5, place="Lake Powell",
    )
    with pytest.raises(DeviceOffline, match="no elevation or storage"):
        device.map(({"data": []}, {"data": []}))


def test_nifc_normalize_converts_acres_and_keeps_containment(tmp_path):
    device = _device(NifcWfigsIncidents, "nifc-wfigs-01", tmp_path)
    published = datetime.now(UTC)
    ignition_ms = int((published - timedelta(hours=12)).timestamp() * 1000)
    features = [{
        "type": "Feature",
        "properties": {
            "OBJECTID": 1,
            "UniqueFireIdentifier": "2026-OR-000001",
            "IncidentName": "Test Fire",
            "IncidentSize": 100.0,  # acres
            "PercentContained": 40.0,
            "InitialLatitude": 44.0,
            "InitialLongitude": -117.0,
            "FireDiscoveryDateTime": ignition_ms,
            "FireOutDateTime": None,
            "POOState": "OR",
            "IncidentTypeCategory": "WF",
            "ModifiedOnDateTime_dt": ignition_ms,
        },
        "geometry": {"type": "Point", "coordinates": [-117.0, 44.0]},
    }]
    rows = device._normalize(features, published)
    assert len(rows) == 1
    assert rows[0]["area_ha"] == pytest.approx(40.469, abs=0.001)
    assert rows[0]["percent_contained"] == 40.0
    assert rows[0]["claim_class"] == "nifc_current_incident"


def test_cbsa_reads_the_label_offset_and_closed_lane_is_omitted(tmp_path):
    device = _device(CbsaBorderWait, "cbsa-wait-emerson", tmp_path, crossing="emerson")
    stamp = datetime.now(UTC).astimezone(timezone(timedelta(hours=-6))).strftime("%Y-%m-%d %H:%M CST")
    csv = _cbsa_csv(office="Emerson", updated=stamp, travellers="--", commercial="25 minutes")
    values = device.map(csv)
    assert values["commercial_delay_min"] == 25
    assert "passenger_delay_min" not in values
    # A BOM at the start of the file must not hide the header.
    assert device.map("\ufeff" + csv)["commercial_delay_min"] == 25


def test_usbr_result_url_is_date_bounded_and_item_ids_are_validated(tmp_path):
    url = UsbrRiseReservoir._result_url("6123")
    assert url.startswith("https://data.usbr.gov/rise/api/result?itemId=6123&")
    assert "dateTime%5Bafter%5D=" in url
    with pytest.raises(ValueError):
        _device(
            UsbrRiseReservoir, "usbr-x", tmp_path, elev_item_id="1;2", storage_item_id="3",
            latitude=0.0, longitude=0.0, place="x",
        )


def test_usbr_stale_or_model_rows_are_ignored(tmp_path):
    device = _device(
        UsbrRiseReservoir, "usbr-mead-01", tmp_path, elev_item_id="6123", storage_item_id="6124",
        latitude=36.0, longitude=-114.7, place="Lake Mead",
    )
    old = (datetime.now(UTC) - timedelta(days=9)).isoformat()
    now = datetime.now(UTC).isoformat()
    stale = {"data": [{"attributes": {"itemId": 6123, "dateTime": old, "result": 1060.0, "modelRunId": None}}]}
    forecast = {"data": [{"attributes": {"itemId": 6123, "dateTime": now, "result": 1060.0, "modelRunId": 7}}]}
    with pytest.raises(DeviceOffline):
        device.map((stale, {"data": []}))
    with pytest.raises(DeviceOffline):
        device.map((forecast, {"data": []}))


def test_nifc_incident_filters_and_uses_current_page(tmp_path):
    device = _device(NifcWfigsIncidents, "nifc-wfigs-01", tmp_path)
    published = datetime.now(UTC)
    ms = int((published - timedelta(hours=2)).timestamp() * 1000)
    base = {
        "UniqueFireIdentifier": "2026-ID-000002", "IncidentName": "Out Fire", "IncidentSize": None,
        "PercentContained": None, "InitialLatitude": 45.0, "InitialLongitude": -116.0,
        "FireDiscoveryDateTime": ms, "POOState": "ID", "IncidentTypeCategory": "WF", "ModifiedOnDateTime_dt": ms,
    }
    out = dict(base, FireOutDateTime=ms)
    rows = device._normalize(
        [{"type": "Feature", "properties": base, "geometry": None},
         {"type": "Feature", "properties": out, "geometry": None}],
        published,
    )
    assert [row["event_id"] for row in rows] == ["2026-ID-000002"]
    assert rows[0]["area_ha"] is None and rows[0]["percent_contained"] is None


def test_new_sources_register_and_route_only_through_their_capability(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_ENABLE_LIVE", "1")
    runtime = GatewayRuntime(key_dir=str(tmp_path))
    monkeypatch.setattr(runtime, "read", lambda device_id: {"device_id": device_id})
    specs = {cap.capability_id: cap for cap in build_spec(runtime).capabilities}
    routes = {
        "gaia.border.wait.read@v1": [f"cbsa-wait-{slug}" for slug in CBSA_CROSSINGS],
        "gaia.reservoir.read@v1": [row[0] for row in USBR_MESH],
        "gaia.fire.incident.read@v1": ["nifc-wfigs-01"],
    }
    for cap_id, device_ids in routes.items():
        for device_id in device_ids:
            device = runtime.fleet.get(device_id)
            assert _read_cap_for(device) == cap_id
            assert device.fields.keys() <= PHYSICS.keys()
            assert specs[cap_id].handler({"device_id": device_id}) == {"device_id": device_id}
            with pytest.raises(ValueError, match="must be read through"):
                specs["gaia.weather.read@v1"].handler({"device_id": device_id})
    assert len(CBSA_CROSSINGS) == 16 and len(USBR_MESH) == 10


def test_nifc_continuation_requires_same_content_publication_and_bbox(tmp_path, monkeypatch):
    device = _device(NifcWfigsIncidents, "nifc-wfigs-01", tmp_path)
    published = datetime.now(UTC)
    rows = [{"type": "Feature", "properties": {
        "OBJECTID": i, "UniqueFireIdentifier": f"2026-ID-{i}", "IncidentTypeCategory": "WF",
        "FireDiscoveryDateTime": int((published - timedelta(days=1)).timestamp() * 1000),
        "IncidentSize": 100, "InitialLatitude": 45, "InitialLongitude": -116,
    }} for i in (1, 2)]
    monkeypatch.setattr(device, "_layer_publication", lambda: published)
    monkeypatch.setattr(device, "_features", lambda: rows)
    bbox = (-120, 40, -110, 50)
    first = device.read_bbox(*bbox, limit=1)["reading"]
    opts = {k: first[k] for k in ("snapshot_unix", "snapshot_id")}
    offset = first["next_offset"]
    assert offset == 1
    device._snapshot_until = 0
    second = device.read_bbox(*bbox, offset=offset, **opts)["reading"]
    assert second["hotspots"][0]["event_id"] == "2026-ID-2"
    with pytest.raises(ValueError, match="snapshot"):
        device.read_bbox(-121, *bbox[1:], offset=offset, **opts)
    with pytest.raises(ValueError, match="snapshot_id"):
        device.read_bbox(*bbox, offset=offset, snapshot_unix=first["snapshot_unix"])
    # Publication time, count and IDs stay the same while a reported value changes.
    rows[1]["properties"]["IncidentSize"] = 200
    device._snapshot_until = 0
    with pytest.raises(ValueError, match="snapshot changed"):
        device.read_bbox(*bbox, offset=offset, **opts)
    updated = device.read_bbox(*bbox, limit=1)["reading"]
    assert updated["snapshot_unix"] == first["snapshot_unix"]
    assert updated["snapshot_id"] != first["snapshot_id"]


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "1e308"])
def test_usbr_refuses_nonfinite_storage_after_unit_conversion(tmp_path, bad):
    device = _device(UsbrRiseReservoir, "usbr-mead-01", tmp_path, elev_item_id="6123",
                     storage_item_id="6124", latitude=36, longitude=-115, place="Lake Mead")
    payload = {"data": [{"attributes": {
        "itemId": "6124", "result": bad, "dateTime": datetime.now(UTC).isoformat(),
    }}]}
    with pytest.raises(DeviceOffline):
        device.map(({}, payload))


def test_nifc_walks_short_arcgis_pages_and_accepts_exact_record_limit(tmp_path, monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    from gaia.devices import live_nifc

    device = _device(NifcWfigsIncidents, "nifc-wfigs-01", tmp_path)
    offsets = []
    monkeypatch.setattr(live_nifc, "_NIFC_PAGE", 2)
    monkeypatch.setattr(live_nifc, "_NIFC_MAX_RECORDS", 3)

    def arcgis(url):
        offset = int(parse_qs(urlsplit(url).query)["resultOffset"][0])
        offsets.append(offset)
        page = {0: [1], 1: [2, 3], 3: []}[offset]
        return {"type": "FeatureCollection", "features": [{"properties": {"OBJECTID": i}} for i in page],
                "properties": {"exceededTransferLimit": offset == 0}}, {}

    monkeypatch.setattr(device, "_json", arcgis)
    assert [f["properties"]["OBJECTID"] for f in device._features()] == [1, 2, 3]
    assert offsets == [0, 1, 3]
