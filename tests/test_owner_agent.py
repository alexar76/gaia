"""scripts/owner_agent.py: its decisions, its dry run, and an owner command GAIA accepts."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import httpx
import pytest

from gaia.owner_auth import NonceBook, verify

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("owner_agent", ROOT / "scripts" / "owner_agent.py")
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

WINDOW = {"best": {"start_unix": 1000, "end_unix": 1000 + 7200, "start_iso": "S", "end_iso": "E",
                   "mean_eur_mwh": 61.2}, "run_now": {"mean_eur_mwh": 140.5}}


@pytest.mark.parametrize("now, max_on, seconds, why", [
    (900, 3600, 0, "starts at S"),
    (1000, 3600, 3600, "inside the cheapest window"),
    (7000, 3600, 1200, "inside"),
    (8170, 3600, 0, "less than a minute"),
    (8200, 3600, 0, "has passed"),
])
def test_the_window_rule_runs_only_inside_the_cheapest_window(now, max_on, seconds, why):
    got, reason = agent.decide_window(WINDOW, now=now, max_on_s=max_on)
    assert got == seconds and why in reason


def test_the_window_rule_needs_a_window():
    assert agent.decide_window({}, now=0, max_on_s=60)[0] == 0


@pytest.mark.parametrize("pm, seconds", [(31.0, 1800), (25.0, 1800), (12.4, 0)])
def test_the_air_rule_follows_pm25(pm, seconds):
    reading = {"reading": {"values": {"pm2_5_ugm3": pm}}}
    assert agent.decide_air(reading, on_above=25, minutes=30)[0] == seconds


def _door(pm):
    payload = {"capability_id": "gaia.air.read@v1", "result": {"reading": {"values": {"pm2_5_ugm3": pm}}}}
    return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text",
                                                                          "text": json.dumps(payload)}]}})


def test_a_dry_run_sends_nothing(tmp_path):
    sent = []

    def handler(request):
        sent.append(str(request.url))
        return httpx.Response(200, text="event: message\ndata: " + _door(40.0))

    http = httpx.Client(transport=httpx.MockTransport(handler))
    log = agent.run({"rules": [{"type": "air_quality", "actuator": "purifier-01", "city": "Berlin"}]},
                    apply=False, state_path=tmp_path / "s.json", http=http)
    assert log == ["purifier-01: would switch on for 1800 s — PM2.5 40.0 µg/m³ >= 25.0 (dry run)"]
    assert sent == [agent.WEATHER_DOOR]


def test_an_applied_command_is_one_gaia_accepts_and_is_not_resent(tmp_path, monkeypatch):
    from eth_account import Account

    acct = Account.create()
    key_file = tmp_path / "owner.key"
    key_file.write_text(acct.key.hex())
    monkeypatch.setenv("GAIA_OWNER_KEY_FILE", str(key_file))
    commands = []

    def handler(request):
        if str(request.url) == agent.WEATHER_DOOR:
            return httpx.Response(200, text=_door(55.0))
        body = json.loads(request.content)
        commands.append(body)
        return httpx.Response(200, json={"success": True, "output": {
            "effect": {"verified": True, "observed": 41.0},
            "actuation": {"record": {"command_id": "act_1"}}}})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    cfg = {"gaia": "https://gaia.example", "rules": [{"type": "air_quality", "actuator": "purifier-01",
                                                      "city": "Berlin", "minutes": 20}]}
    state = tmp_path / "s.json"
    log = agent.run(cfg, apply=True, state_path=state, http=http)
    assert log[0].startswith("purifier-01: on for 1200 s, verified (41.0 W)")
    body = commands[0]
    assert body["capability_id"] == "gaia.owner.command@v1"
    caller, message = verify(body["input"], gaia_url="https://gaia.example", action="on",
                             nonces=NonceBook(None))
    assert caller.id == acct.address.lower() and message["durationS"] == 1200
    # The next run inside those 20 minutes leaves it alone.
    log = agent.run(cfg, apply=True, state_path=state, http=http)
    assert log[0].startswith("purifier-01: running until") and len(commands) == 1


def test_the_window_rule_needs_a_hub_key(tmp_path, monkeypatch):
    monkeypatch.delenv("AIMARKET_API_KEY", raising=False)
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(SystemExit, match="AIMARKET_API_KEY"):
        agent.run({"rules": [{"type": "cheapest_window", "actuator": "b", "hours": 2}]},
                  apply=False, state_path=tmp_path / "s.json", http=http)


def test_the_example_config_is_valid_yaml_with_known_rules():
    import yaml
    cfg = yaml.safe_load((ROOT / "config" / "owner-agent.example.yaml").read_text())
    assert {r["type"] for r in cfg["rules"]} == {"cheapest_window", "air_quality"}
