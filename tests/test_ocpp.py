"""OCPP 1.6J: GAIA as the central system of the owner's EV charger, against a simulated charge point."""

from __future__ import annotations

import asyncio
import base64
import json
import threading
import time

import pytest
import yaml
from fastapi.testclient import TestClient

from gaia.actuation import ActuationController, ActuatorSpec, build_ocpp_central, load_specs
from gaia.app import build_app
from gaia.capabilities import GatewayRuntime
from gaia.clock import SimClock
from gaia.devices.base import DeviceOffline
from gaia.devices.ocpp_charger import OcppCharger
from gaia.fleet import Fleet
from gaia.ocpp import ChargePoint, OcppCentral, parse_meter_values
from gaia.payer_identity import Caller

PASSWORD = "a-long-random-charger-password"
# SHA-256 of PASSWORD, written out: the operator's file holds this digest, and a test that hashes
# a password literal is what CodeQL reads as password hashing (py/weak-sensitive-data-hashing).
SHA = "1486a97480a56d57d49839c59c3ecbd2bd11a7299fbb6453d8b1eca1640abe07"
OWNER = "0x0000000000000000000000000000000000000001"


# ── meter values ──────────────────────────────────────────────────────────────


def test_meter_values_prefer_the_total_and_sum_phases_otherwise():
    total = [{"timestamp": "t", "sampledValue": [
        {"value": "7.4", "measurand": "Power.Active.Import", "unit": "kW"},
        {"value": "2400", "measurand": "Power.Active.Import", "unit": "W", "phase": "L1"},
        {"value": "12.5", "measurand": "Energy.Active.Import.Register", "unit": "kWh"}]}]
    assert parse_meter_values(total) == {"power_w": 7400.0, "energy_wh": 12500.0}
    phases = [{"sampledValue": [{"value": v, "measurand": "Power.Active.Import", "unit": "W", "phase": p}
                                for v, p in (("2300", "L1"), ("2310", "L2"), ("2290", "L3"))]
               + [{"value": "1000"}]}]   # no measurand: the energy register, Wh
    assert parse_meter_values(phases) == {"power_w": 6900.0, "energy_wh": 1000.0}
    assert parse_meter_values([{"sampledValue": [{"value": "x", "measurand": "Power.Active.Import"}]}]) == {}


# ── a simulated charge point on its own event loop ────────────────────────────


class FakeChargePoint:
    """Answers GAIA's calls like a 7.4 kW single-phase wallbox with a car that wants charge."""

    def __init__(self, central: OcppCentral, cp_id="CP1", *, car_w=7400.0, trigger=True, power=True,
                 accept_start=True):
        self.central, self.cp_id = central, cp_id
        self.car_w, self.trigger, self.power, self.accept_start = car_w, trigger, power, accept_start
        self.calls: list[tuple[str, dict]] = []
        self.tx = None
        self.limit_until = None
        self.energy = 100_000.0
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.session = asyncio.run_coroutine_threadsafe(central.attach(cp_id, self.receive), self.loop).result(5)

    def stop(self):
        self.central.detach(self.session)
        self.loop.call_soon_threadsafe(self.loop.stop)

    def run(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(5)

    def power_now(self):
        if self.tx is None:
            return 0.0
        if self.limit_until is not None and time.time() >= self.limit_until:
            return 0.0  # the charging profile's 0 A period
        return self.car_w

    async def charger_call(self, action, payload):
        reply = await self.central.on_message(self.session, json.dumps([2, f"cp-{time.time_ns()}", action, payload]))
        return json.loads(reply)[2]

    async def send_meter(self):
        values = [{"value": str(self.energy), "measurand": "Energy.Active.Import.Register", "unit": "Wh"}]
        if self.power:
            values.append({"value": str(self.power_now()), "measurand": "Power.Active.Import", "unit": "W"})
        await self.charger_call("MeterValues", {"connectorId": 1, "meterValue": [
            {"timestamp": "2026-12-06T12:00:00Z", "sampledValue": values}]})

    async def receive(self, text):
        kind, uid, action, payload = json.loads(text)
        self.calls.append((action, payload))
        later = None
        if action == "RemoteStartTransaction":
            result = {"status": "Accepted" if self.accept_start else "Rejected"}
            if self.accept_start:
                profile = payload.get("chargingProfile")
                if profile:
                    end = profile["chargingSchedule"]["chargingSchedulePeriod"][1]["startPeriod"]
                    self.limit_until = time.time() + end

                async def later():
                    answer = await self.charger_call("StartTransaction", {
                        "connectorId": payload["connectorId"], "idTag": payload["idTag"],
                        "meterStart": int(self.energy), "timestamp": "2026-12-06T12:00:00Z"})
                    if answer["idTagInfo"]["status"] == "Accepted":
                        self.tx = answer["transactionId"]
                    await self.send_meter()
        elif action == "RemoteStopTransaction":
            result = {"status": "Accepted" if payload["transactionId"] == self.tx else "Rejected"}

            async def later():
                tx, self.tx = self.tx, None
                await self.charger_call("StopTransaction", {"transactionId": tx, "meterStop": int(self.energy),
                                                            "timestamp": "2026-12-06T12:05:00Z"})
                await self.send_meter()
        elif action == "TriggerMessage":
            result = {"status": "Accepted" if self.trigger else "NotImplemented"}
            if self.trigger:
                async def later():
                    await self.send_meter()
        else:
            result = {"status": "Accepted"}
        await self.central.on_message(self.session, json.dumps([3, uid, result]))
        if later is not None:
            asyncio.get_running_loop().create_task(later())


@pytest.fixture
def central():
    return OcppCentral({"CP1": ChargePoint("CP1", SHA, {"GAIA", "OWNER-CARD-1"})})


def _charger(tmp_path, central, **kw):
    return OcppCharger("wallbox-1", SimClock(start_epoch=1_780_000_000.0), central=central, cp_id="CP1",
                       key_dir=str(tmp_path), **kw)


def _spec(**kw):
    base = dict(actuator_id="wallbox-1", label="wallbox", kind="ocpp16", expect_on_w=3000, off_max_w=50,
                min_on_s=60, max_on_s=14_400, cooldown_s=0, effect_timeout_s=10, topic="CP1", channel=1,
                ocpp_password_sha256=SHA, ocpp_id_tag="GAIA", ocpp_max_current_a=32.0, access="owner", owner=OWNER)
    base.update(kw)
    return ActuatorSpec(**base)


def test_charging_starts_with_the_chargers_own_hard_stop_and_is_verified(tmp_path, central):
    cp = FakeChargePoint(central)
    try:
        charger = _charger(tmp_path, central, max_current_a=32.0)
        fleet = Fleet()
        fleet.add(charger)
        ctl = ActuationController(fleet, charger.clock, [_spec()])
        ctl.POLL_S = 0.05
        owner = Caller(OWNER, vouched_by="owner-signature")
        out = ctl.actuate("wallbox-1", "on", 3600, caller=owner)
        assert out["effect"]["verified"] and out["after"]["reading"]["values"]["power_w"] == 7400.0
        start = next(p for a, p in cp.calls if a == "RemoteStartTransaction")
        assert start["idTag"] == "GAIA" and start["connectorId"] == 1
        periods = start["chargingProfile"]["chargingSchedule"]["chargingSchedulePeriod"]
        assert periods == [{"startPeriod": 0, "limit": 32.0}, {"startPeriod": 3600, "limit": 0.0}]
        assert start["chargingProfile"]["chargingProfilePurpose"] == "TxProfile"
        assert charger.relay_is_on
        out = ctl.actuate("wallbox-1", "off", caller=owner)
        assert out["effect"]["verified"] and not charger.relay_is_on
        assert any(a == "RemoteStopTransaction" for a, _ in cp.calls) and cp.tx is None
    finally:
        cp.stop()


def test_without_device_timer_no_profile_is_sent(tmp_path, central):
    cp = FakeChargePoint(central)
    try:
        _charger(tmp_path, central, device_timer=False).set_relay(True, 600)
        start = next(p for a, p in cp.calls if a == "RemoteStartTransaction")
        assert "chargingProfile" not in start
    finally:
        cp.stop()


def test_a_refused_start_raises(tmp_path, central):
    cp = FakeChargePoint(central, accept_start=False)
    try:
        with pytest.raises(RuntimeError, match="refused RemoteStartTransaction"):
            _charger(tmp_path, central).set_relay(True, 600)
    finally:
        cp.stop()


def test_a_full_car_is_no_effect_and_costs_nothing(tmp_path, central):
    cp = FakeChargePoint(central, car_w=0.0)
    try:
        charger = _charger(tmp_path, central)
        fleet = Fleet()
        fleet.add(charger)
        ctl = ActuationController(fleet, charger.clock, [_spec(effect_timeout_s=1)])
        ctl.POLL_S = 0.05
        with pytest.raises(ValueError, match="effect not observed.*nothing charged"):
            ctl.actuate("wallbox-1", "on", 600, caller=Caller(OWNER, vouched_by="owner-signature"))
        assert any(a == "RemoteStopTransaction" for a, _ in cp.calls)  # switched back off
    finally:
        cp.stop()


def test_a_charger_without_power_reports_cannot_prove_an_effect(tmp_path, central):
    cp = FakeChargePoint(central, power=False)
    try:
        charger = _charger(tmp_path, central)
        charger.TRIGGER_WAIT_S = 0.2
        with pytest.raises(DeviceOffline, match="Power.Active.Import"):
            charger.sample()
    finally:
        cp.stop()


def test_a_periodic_report_serves_when_trigger_is_not_supported(tmp_path, central):
    cp = FakeChargePoint(central, trigger=False)
    try:
        charger = _charger(tmp_path, central)
        cp.run(cp.send_meter())
        assert charger.sample()["power_w"] == 0.0
    finally:
        cp.stop()


def test_a_disconnected_charger_is_offline(tmp_path, central):
    charger = _charger(tmp_path, central)
    with pytest.raises(DeviceOffline, match="not connected"):
        charger.sample()
    with pytest.raises(DeviceOffline, match="not connected"):
        charger.set_relay(True, 60)
    assert charger.relay_is_on is False


def test_only_gaias_tag_and_the_owners_cards_may_charge(central):
    cp = FakeChargePoint(central)
    try:
        assert cp.run(cp.charger_call("Authorize", {"idTag": "OWNER-CARD-1"}))["idTagInfo"]["status"] == "Accepted"
        assert cp.run(cp.charger_call("Authorize", {"idTag": "STRANGER"}))["idTagInfo"]["status"] == "Invalid"
        answer = cp.run(cp.charger_call("StartTransaction", {"connectorId": 1, "idTag": "STRANGER",
                                                             "meterStart": 0, "timestamp": "t"}))
        assert answer["idTagInfo"]["status"] == "Invalid"
        assert cp.session.connector(1).transaction_id is None
        answer = cp.run(cp.charger_call("StartTransaction", {"connectorId": 1, "idTag": "OWNER-CARD-1",
                                                             "meterStart": 0, "timestamp": "t"}))
        assert answer["idTagInfo"]["status"] == "Accepted"
        assert cp.session.connector(1).transaction_id == answer["transactionId"]
    finally:
        cp.stop()


def test_boot_is_accepted_and_meter_reports_are_configured(central):
    cp = FakeChargePoint(central)
    try:
        boot = cp.run(cp.charger_call("BootNotification", {"chargePointVendor": "V", "chargePointModel": "M"}))
        assert boot["status"] == "Accepted" and boot["interval"] == 60
        deadline = time.time() + 3
        while time.time() < deadline and sum(a == "ChangeConfiguration" for a, _ in cp.calls) < 2:
            time.sleep(0.05)
        keys = {p["key"]: p["value"] for a, p in cp.calls if a == "ChangeConfiguration"}
        assert keys == {"MeterValuesSampledData": "Power.Active.Import,Energy.Active.Import.Register",
                        "MeterValueSampleInterval": "10"}
        assert cp.run(cp.charger_call("DataTransfer", {"vendorId": "x"}))["status"] == "UnknownVendorId"
    finally:
        cp.stop()


def test_unknown_calls_and_garbage_are_answered_not_crashed(central):
    cp = FakeChargePoint(central)
    try:
        reply = cp.run(central.on_message(cp.session, json.dumps([2, "u1", "ReserveNow", {}])))
        assert json.loads(reply)[:3] == [4, "u1", "NotImplemented"]
        assert cp.run(central.on_message(cp.session, "not json")) is None
        reply = cp.run(central.on_message(cp.session, json.dumps([2, "u2", "StartTransaction", {"idTag": "GAIA"}])))
        assert json.loads(reply)[2] == "PropertyConstraintViolation"
    finally:
        cp.stop()


def _basic(user, password):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


@pytest.mark.parametrize("cp_id, auth, ok", [
    ("CP1", _basic("CP1", PASSWORD), True),
    ("CP1", _basic("CP1", "wrong"), False),
    ("CP1", _basic("CP2", PASSWORD), False),
    ("CP2", _basic("CP2", PASSWORD), False),
    ("CP1", None, False),
    ("CP1", "Bearer x", False),
    ("CP1", "Basic !!!", False),
])
def test_basic_auth_names_the_charge_point_and_its_password(central, cp_id, auth, ok):
    assert central.authenticate(cp_id, auth) is ok


# ── the WebSocket endpoint ────────────────────────────────────────────────────


def test_the_websocket_accepts_only_a_known_charger_with_its_password(tmp_path, central):
    runtime = GatewayRuntime(key_dir=str(tmp_path / "keys"), autotick=False)
    client = TestClient(build_app(runtime, public_url="http://gaia.test"))

    class Ctl:
        ocpp_central = central
    runtime.actuation = Ctl()
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ocpp/CP1", subprotocols=["ocpp1.6"]):
            pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ocpp/CP1", headers={"Authorization": _basic("CP1", PASSWORD)},
                                      subprotocols=["ocpp2.0.1"]):
            pass
    with client.websocket_connect("/ocpp/CP1", headers={"Authorization": _basic("CP1", PASSWORD)},
                                  subprotocols=["ocpp1.6"]) as ws:
        assert ws.accepted_subprotocol == "ocpp1.6"
        ws.send_text(json.dumps([2, "b1", "BootNotification", {"chargePointVendor": "V", "chargePointModel": "M"}]))
        assert json.loads(ws.receive_text())[:2] == [3, "b1"]
        call = json.loads(ws.receive_text())  # GAIA asks for power in the meter reports
        assert call[0] == 2 and call[2] == "ChangeConfiguration"
        assert "CP1" in central.sessions
    assert "CP1" not in central.sessions


def test_without_chargers_the_path_refuses_everyone(tmp_path):
    runtime = GatewayRuntime(key_dir=str(tmp_path / "keys"), autotick=False)
    client = TestClient(build_app(runtime, public_url="http://gaia.test"))
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ocpp/CP1", headers={"Authorization": _basic("CP1", PASSWORD)},
                                      subprotocols=["ocpp1.6"]):
            pass


# ── the operator's file ───────────────────────────────────────────────────────


def _load(tmp_path, *entries):
    path = tmp_path / "actuators.yaml"
    path.write_text(yaml.safe_dump({"actuators": [
        {"kind": "ocpp16", "expect_on_w": 3000, "owner": OWNER, "topic": "CP1", "password_sha256": SHA, **e}
        for e in entries]}))
    return load_specs(path)


def test_a_charger_entry_and_its_central(tmp_path):
    specs = _load(tmp_path, {"id": "wb-1", "local_tags": ["OWNER-CARD-1"], "max_current_a": 32},
                  {"id": "wb-2", "channel": 2, "id_tag": "GAIA2"})
    assert specs[0].channel is None and specs[1].channel == 2
    assert "ocpp_password_sha256" not in specs[0].public() and "topic" not in specs[0].public()
    central = build_ocpp_central(specs)
    assert central.charge_points["CP1"].id_tags == {"GAIA", "OWNER-CARD-1", "GAIA2"}


@pytest.mark.parametrize("entries, match", [
    ([{"id": "a", "password_sha256": "secret"}], "SHA-256"),
    ([{"id": "a", "topic": "CP 1"}], "charge point id"),
    ([{"id": "a", "channel": 11}], "connector id, 1-10"),
    ([{"id": "a", "max_current_a": 80}], "6-63 A"),
    ([{"id": "a", "id_tag": "x" * 21}], "1-20"),
    ([{"id": "a", "local_tags": ["GAIA"]}], "apart from it"),
    ([{"id": "a"}, {"id": "b"}], "same charger connector"),
    ([{"id": "a"}, {"id": "b", "channel": 2, "password_sha256": "0" * 64}], "different passwords"),
    ([{"id": "a", "access": "public"}], "real plug answers only its owner"),
])
def test_bad_charger_entries_are_refused(tmp_path, entries, match):
    with pytest.raises(ValueError, match=match):
        _load(tmp_path, *entries)


def test_charger_keys_on_another_kind_are_refused(tmp_path):
    path = tmp_path / "actuators.yaml"
    path.write_text(yaml.safe_dump({"actuators": [{"id": "t", "kind": "tasmota-mqtt", "topic": "t",
                                                    "password_sha256": SHA, "expect_on_w": 500, "owner": OWNER}]}))
    with pytest.raises(ValueError, match="are for kind: ocpp16"):
        load_specs(path)


def test_a_charger_may_draw_more_than_a_socket():
    from gaia.plausibility import _SOURCE_FIELD_PHYSICS
    assert _SOURCE_FIELD_PHYSICS["ocpp_evse"]["power_w"].hi == 43_500.0
    assert OcppCharger.physics_profile == "ocpp_evse" and OcppCharger.max_power_w == 43_500.0


def test_real_devices_put_gaia_on_a_real_time_clock(tmp_path, monkeypatch):
    from gaia.actuation import real_actuators_listed

    path = tmp_path / "actuators.yaml"
    monkeypatch.setenv("GAIA_ACTUATORS_FILE", str(path))
    path.write_text(yaml.safe_dump({"actuators": [{"id": "d", "kind": "sim-plug", "load_w": 1500,
                                                    "expect_on_w": 1000}]}))
    monkeypatch.setenv("GAIA_ACTUATION_ENABLED", "1")
    assert real_actuators_listed() is False
    _load(tmp_path, {"id": "wb"})   # rewrites the same file with a charger
    assert real_actuators_listed() is True
    monkeypatch.setenv("GAIA_ACTUATION_ENABLED", "0")
    assert real_actuators_listed() is False


def test_a_session_started_before_a_restart_is_learned_from_the_meter_reports(central):
    cp = FakeChargePoint(central)
    try:
        cp.run(cp.charger_call("MeterValues", {"connectorId": 1, "transactionId": 4711, "meterValue": [
            {"timestamp": "t", "sampledValue": [{"value": "3600", "measurand": "Power.Active.Import", "unit": "W"}]}]}))
        assert cp.session.connector(1).transaction_id == 4711
    finally:
        cp.stop()
