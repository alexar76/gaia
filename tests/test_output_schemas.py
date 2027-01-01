"""What GAIA sells says which members every answer carries, and the answers carry them.

A hub signs a listing's output schema into its 402 and a buyer checks the answer against it. A schema without
``required`` is matched by any object, so a check of it says nothing (JobCheck passed {"note": "something else"}).
"""

from __future__ import annotations

import jsonschema
import pytest

from gaia import capabilities as caps
from gaia.actuation_capabilities import ACTUATE_OUT, CONSUMPTION_OUT, LIST_OUT
from gaia.imagery_capabilities import IMAGERY_OUT
from gaia.place_resolve import PLACE_RESOLVE_OUT
from gaia.power_capabilities import PRICE_READ_OUT, WINDOW_OUT


@pytest.fixture(scope="module")
def spec():
    runtime = caps.GatewayRuntime()
    runtime.warm_up(readings_per_device=3)
    return runtime, caps.build_spec(runtime, "http://gaia.test")


def _schemas(spec):
    sold = {c.capability_id: c.output_schema for c in spec[1].capabilities}
    # Listed only when their device or controller is configured, so a bare fleet does not show them.
    return {**sold, "consumption": CONSUMPTION_OUT, "actuate": ACTUATE_OUT, "actuator.list": LIST_OUT,
            "imagery": IMAGERY_OUT, "place.resolve": PLACE_RESOLVE_OUT, "price.read": PRICE_READ_OUT, "window": WINDOW_OUT}


def test_every_output_schema_names_its_required_members(spec):
    for name, schema in _schemas(spec).items():
        jsonschema.Draft202012Validator.check_schema(schema)
        assert schema.get("required"), f"{name}: no required member, so any object matches"
        assert set(schema["required"]) <= set(schema["properties"]), f"{name}: a required member is not described"
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate({"note": "something else"}, schema)


def test_simulated_answers_match_what_is_promised(spec):
    runtime, built = spec
    asked = {
        "gaia.window@v1": {"device_id": "ws-01", "n": 2},
        "gaia.verify@v1": runtime.read("ws-01"),
        "gaia.fleet.status@v1": {},
        "gaia.weather.read@v1": {"device_id": "ws-01"},
        "gaia.air.read@v1": {"device_id": "aq-01"},
    }
    sold = {c.capability_id: c for c in built.capabilities}
    assert set(asked) <= set(sold)
    for name, data in asked.items():
        jsonschema.validate(sold[name].handler(data), sold[name].output_schema)


def test_a_reading_never_comes_without_its_attestation(spec):
    runtime, _ = spec
    for device in runtime.fleet.devices():
        answer = runtime.read(device.device_id)
        assert isinstance(answer["reading"], dict) and isinstance(answer["attestation"], dict), device.device_id
