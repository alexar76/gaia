"""Home Assistant as an actuator: a switch, the power sensor of its load, the owner's pulse script."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import yaml

from gaia.actuation import ActuationController, ActuatorSpec, load_specs
from gaia.clock import SimClock
from gaia.devices.base import DeviceOffline
from gaia.devices.homeassistant import HomeAssistantClient, HomeAssistantPlug
from gaia.fleet import Fleet
from gaia.payer_identity import Caller

T0 = 1_780_000_000.0
OWNER = "0x0000000000000000000000000000000000000001"


class FakeHA:
    """Home Assistant's REST API for one boiler: switch.boiler, sensor.boiler_power, script.gaia_pulse_boiler."""

    def __init__(self, *, unit="W", power_on=2010.0, stale_s=0.0, power_state=None):
        self.calls: list[tuple[str, dict]] = []
        self.on = False
        self.unit, self.power_on, self.stale_s, self.power_state = unit, power_on, stale_s, power_state
        self.auth: list[str] = []

    def _stamp(self, age=0.0):
        return (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat()

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.auth.append(request.headers.get("authorization", ""))
        path = request.url.path
        if request.method == "POST" and path.startswith("/api/services/"):
            body = json.loads(request.content or b"{}")
            self.calls.append((path, body))
            if path == "/api/services/script/turn_on":
                self.on = True  # the pulse script's first step
            elif path == "/api/services/switch/turn_off":
                self.on = False
            return httpx.Response(200, json=[])
        if path == "/api/states/switch.boiler":
            return httpx.Response(200, json={"entity_id": "switch.boiler", "state": "on" if self.on else "off",
                                             "last_updated": self._stamp()})
        if path == "/api/states/sensor.boiler_power":
            value = self.power_state or (str(self.power_on if self.on else 0.4))
            if self.unit == "kW" and self.power_state is None:
                value = str(float(value) / 1000)
            return httpx.Response(200, json={"entity_id": "sensor.boiler_power", "state": value,
                                             "attributes": {"unit_of_measurement": self.unit},
                                             "last_reported": self._stamp(self.stale_s)})
        if path == "/api/states/sensor.boiler_energy":
            return httpx.Response(200, json={"state": "123.456", "attributes": {"unit_of_measurement": "kWh"},
                                             "last_updated": self._stamp()})
        return httpx.Response(404, json={"message": "Entity not found."})


def _plug(tmp_path, fake, **kw):
    client = HomeAssistantClient("http://ha.local:8123", "secret-token",
                                 transport=httpx.MockTransport(fake.handler))
    return HomeAssistantPlug("boiler-ha", SimClock(start_epoch=T0), client=client, switch="switch.boiler",
                             power="sensor.boiler_power", pulse_script="script.gaia_pulse_boiler",
                             key_dir=str(tmp_path), **kw)


def test_on_runs_the_owners_pulse_script_with_the_paid_seconds(tmp_path):
    fake = FakeHA()
    plug = _plug(tmp_path, fake)
    plug.set_relay(True, 599.2)
    assert fake.calls[-1] == ("/api/services/script/turn_on",
                              {"entity_id": "script.gaia_pulse_boiler", "variables": {"seconds": 600}})
    assert fake.auth[-1] == "Bearer secret-token"
    plug.set_relay(False)
    assert [c[0] for c in fake.calls[-2:]] == ["/api/services/script/turn_off", "/api/services/switch/turn_off"]
    assert fake.calls[-1][1] == {"entity_id": "switch.boiler"}
    with pytest.raises(ValueError, match="positive duration"):
        plug.set_relay(True, None)


def test_the_power_sensor_is_the_evidence(tmp_path):
    fake = FakeHA(unit="kW")
    plug = _plug(tmp_path, fake, energy="sensor.boiler_energy")
    plug.set_relay(True, 60)
    values = plug.sample()
    assert values == {"power_w": pytest.approx(2010.0), "energy_wh": pytest.approx(123456.0), "relay_on": 1.0}


@pytest.mark.parametrize("kw, match", [
    ({"unit": "A"}, "not a power unit"),
    ({"stale_s": 900}, "has not reported"),
    ({"power_state": "unavailable"}, "is unavailable"),
    ({"power_state": "n/a"}, "not a number"),
])
def test_no_trustworthy_power_reading_is_no_report(tmp_path, kw, match):
    plug = _plug(tmp_path, FakeHA(**kw))
    with pytest.raises(DeviceOffline, match=match):
        plug.sample()


def test_an_unreachable_home_assistant_is_offline(tmp_path):
    def down(_request):
        raise httpx.ConnectError("refused")
    client = HomeAssistantClient("http://ha.local:8123", "t", transport=httpx.MockTransport(down))
    plug = HomeAssistantPlug("x", SimClock(), client=client, switch="switch.a", power="sensor.a_power",
                             pulse_script="script.gaia_pulse_a", key_dir=str(tmp_path))
    with pytest.raises(DeviceOffline, match="did not answer"):
        plug.sample()


def test_gaia_calls_only_its_three_services():
    client = HomeAssistantClient("http://ha.local:8123", "t", transport=httpx.MockTransport(FakeHA().handler))
    with pytest.raises(ValueError, match="does not call"):
        client.call("lock", "unlock", {"entity_id": "lock.front_door"})


@pytest.mark.parametrize("url, token, match", [
    ("ftp://ha", "t", "http"), ("http://ha.local:8123/api", "t", "base URL"), ("http://ha.local", "", "TOKEN"),
])
def test_the_client_needs_a_base_url_and_a_token(url, token, match):
    with pytest.raises(ValueError, match=match):
        HomeAssistantClient(url, token)


def test_end_to_end_through_the_controller(tmp_path):
    fake = FakeHA()
    plug = _plug(tmp_path, fake)
    fleet = Fleet()
    fleet.add(plug)
    spec = ActuatorSpec(actuator_id="boiler-ha", label="boiler", kind="homeassistant", expect_on_w=800,
                        off_max_w=5, min_on_s=10, max_on_s=900, cooldown_s=0, effect_timeout_s=2,
                        ha_switch="switch.boiler", ha_power="sensor.boiler_power",
                        ha_pulse_script="script.gaia_pulse_boiler", access="owner", owner=OWNER)
    owner = Caller(OWNER, vouched_by="owner-signature", rail="eip712")
    out = ActuationController(fleet, plug.clock, [spec]).actuate("boiler-ha", "on", 120, caller=owner)
    assert out["effect"]["verified"] and out["after"]["reading"]["values"]["power_w"] == 2010.0
    assert out["simulated"] is False
    assert "ha_switch" not in spec.public() and "ha_power" not in spec.public()


def _load(tmp_path, **raw):
    path = tmp_path / "actuators.yaml"
    path.write_text(yaml.safe_dump({"actuators": [{"id": "b", "kind": "homeassistant", "expect_on_w": 500,
                                                    "owner": OWNER, **raw}]}))
    return load_specs(path)


def test_the_operator_file_names_the_entities(tmp_path):
    spec = _load(tmp_path, switch="switch.boiler", power_sensor="sensor.boiler_power",
                 energy_sensor="sensor.boiler_energy", pulse_script="script.gaia_pulse_boiler")[0]
    assert (spec.ha_switch, spec.ha_power, spec.ha_energy, spec.ha_pulse_script) == (
        "switch.boiler", "sensor.boiler_power", "sensor.boiler_energy", "script.gaia_pulse_boiler")


@pytest.mark.parametrize("raw, match", [
    ({"switch": "switch.boiler", "power_sensor": "sensor.p"}, "needs pulse_script"),
    ({"switch": "lock.front_door", "power_sensor": "sensor.p", "pulse_script": "script.s"}, "switch.<object_id>"),
    ({"switch": "switch.b", "power_sensor": "switch.p", "pulse_script": "script.s"}, "sensor.<object_id>"),
    ({"switch": "switch.b", "power_sensor": "sensor.p", "pulse_script": "script.s", "topic": "x"}, "names entities"),
    ({"switch": "switch.b", "power_sensor": "sensor.p", "pulse_script": "script.s", "access": "public"},
     "real plug answers only its owner"),
])
def test_bad_home_assistant_entries_are_refused(tmp_path, raw, match):
    with pytest.raises(ValueError, match=match):
        _load(tmp_path, **raw)


def test_entities_on_another_kind_are_refused(tmp_path):
    path = tmp_path / "actuators.yaml"
    path.write_text(yaml.safe_dump({"actuators": [{"id": "t", "kind": "tasmota-mqtt", "topic": "t",
                                                    "switch": "switch.x", "expect_on_w": 500, "owner": OWNER}]}))
    with pytest.raises(ValueError, match="are for kind: homeassistant"):
        load_specs(path)
