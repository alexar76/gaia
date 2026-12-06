"""An owner's agent: switch your own devices when GAIA's readings say it is worth it.

    python3 scripts/owner_agent.py config/owner-agent.example.yaml            # dry run: says what it would do
    python3 scripts/owner_agent.py my-agent.yaml --apply                      # signs and sends owner commands

Run it every few minutes (cron, a systemd timer). Each run reads, decides, and sends at most one command per rule.
Two rules:

* ``cheapest_window`` — run a load (a boiler, an EV charger behind a metering relay) in the cheapest
  ``hours`` of the published day-ahead prices: asks ``gaia.power.window@v1`` ($0.002, through a hub with a
  credit account key in ``AIMARKET_API_KEY``) and switches on when the window has begun, for what is left of it.
* ``air_quality`` — run an air purifier or ventilation while PM2.5 is high: reads the free ``air_quality_now``
  tool of modelmarket.dev's weather door (GAIA's ``gaia.air.read@v1`` underneath) and switches on for ``minutes``.

Not here: "skip watering when rain is due". GAIA has no precipitation reading yet, and guessing from humidity
would water or not water for the wrong reason.

Commands are ``gaia.owner.command@v1``: free, signed with the owner's (or a delegate's) wallet key, read from the
file named by ``GAIA_OWNER_KEY_FILE``. GAIA checks the signature, the actuator's limits and its lease; this script
only decides when to ask. A state file remembers the last "on" so a rule does not resend while its run is going.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import yaml

HUB = "https://modelmarket.dev"
WEATHER_DOOR = "https://modelmarket.dev/tools/mcp/weather"
UA = "gaia-owner-agent/1"


# ── decisions (pure: tested without a network) ────────────────────────────────


def decide_window(answer: dict[str, Any], *, now: float, max_on_s: int) -> tuple[int, str]:
    """(seconds to run, why). 0 = not now. ``answer`` is gaia.power.window@v1's output."""
    best = answer.get("best") or {}
    start, end = best.get("start_unix"), best.get("end_unix")
    if start is None or end is None:
        return 0, "no window in the published prices"
    if now < start:
        return 0, f"cheapest window starts at {best.get('start_iso', start)}"
    if now >= end:
        return 0, "the cheapest window has passed"
    seconds = int(min(end - now, max_on_s))
    return (seconds, f"inside the cheapest window until {best.get('end_iso', end)} "
                     f"({best.get('mean_eur_mwh')} EUR/MWh vs {(answer.get('run_now') or {}).get('mean_eur_mwh')} now)") \
        if seconds >= 60 else (0, "less than a minute of the window left")


def decide_air(reading: dict[str, Any], *, on_above: float, minutes: int) -> tuple[int, str]:
    pm = ((reading.get("reading") or {}).get("values") or {}).get("pm2_5_ugm3")
    if pm is None:
        return 0, "no PM2.5 in the reading"
    if float(pm) >= on_above:
        return minutes * 60, f"PM2.5 {pm} µg/m³ >= {on_above}"
    return 0, f"PM2.5 {pm} µg/m³ < {on_above}"


def still_running(state: dict[str, Any], actuator: str, now: float) -> bool:
    return float((state.get(actuator) or {}).get("until", 0)) > now


# ── readings ──────────────────────────────────────────────────────────────────


def power_window(http: httpx.Client, rule: dict[str, Any]) -> dict[str, Any]:
    key = os.environ.get("AIMARKET_API_KEY", "")
    if not key:
        raise SystemExit("cheapest_window needs AIMARKET_API_KEY (a hub credit account; $0.002 a call)")
    body = {"product_id": "gaia.gateway", "capability_id": "gaia.power.window@v1",
            "source_hub": "https://iot.modelmarket.dev",
            "input": {"zone": rule.get("zone", "DE-LU"), "duration_hours": float(rule["hours"]),
                      "load_kw": float(rule.get("load_kw", 1.0))}}
    r = http.post(f"{HUB}/ai-market/v2/invoke", json=body, headers={"X-API-Key": key})
    data = r.json()
    if not data.get("success", data.get("ok")):
        raise RuntimeError(f"power window refused: {data.get('error')}: {str(data.get('detail'))[:200]}")
    out = data.get("output") or data.get("result") or {}
    return out.get("result", out)


def air_quality(http: httpx.Client, rule: dict[str, Any]) -> dict[str, Any]:
    args = {k: rule[k] for k in ("city", "latitude", "longitude") if k in rule}
    r = http.post(WEATHER_DOOR, headers={"accept": "application/json, text/event-stream"},
                  json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "air_quality_now", "arguments": args}})
    text = r.text[r.text.find("{"):]
    content = json.loads(text)["result"]["content"][0]["text"]
    return json.loads(content).get("result") or {}


# ── the owner command ─────────────────────────────────────────────────────────


def owner_command(http: httpx.Client, gaia: str, actuator: str, seconds: int) -> dict[str, Any]:
    from eth_account import Account

    from gaia.owner_auth import typed_data

    key = Path(os.environ["GAIA_OWNER_KEY_FILE"]).read_text().strip()
    now, nonce = int(time.time()), "0x" + secrets.token_hex(32)
    doc = typed_data(gaia=gaia, actuator=actuator, action="on", duration_s=seconds, issued_at=now, nonce=nonce)
    signed = Account.sign_typed_data(key, full_message={**doc, "message": {
        **doc["message"], "nonce": bytes.fromhex(nonce[2:])}})
    auth = {"signer": Account.from_key(key).address, "issued_at": now, "nonce": nonce,
            "signature": "0x" + signed.signature.hex().removeprefix("0x")}
    r = http.post(f"{gaia}/ai-market/v2/invoke", json={
        "capability_id": "gaia.owner.command@v1",
        "input": {"actuator_id": actuator, "command": "on", "duration_s": seconds, "auth": auth}})
    return r.json()


# ── one run ───────────────────────────────────────────────────────────────────


def run(config: dict[str, Any], *, apply: bool, state_path: Path, http: httpx.Client) -> list[str]:
    gaia = str(config.get("gaia", "https://iot.modelmarket.dev")).rstrip("/")
    state = json.loads(state_path.read_text()) if state_path.is_file() else {}
    now, log = time.time(), []
    for rule in config.get("rules") or []:
        actuator, kind = rule["actuator"], rule["type"]
        if still_running(state, actuator, now):
            log.append(f"{actuator}: running until {time.strftime('%H:%M:%SZ', time.gmtime(state[actuator]['until']))}")
            continue
        if kind == "cheapest_window":
            seconds, why = decide_window(power_window(http, rule), now=now,
                                         max_on_s=int(rule.get("max_on_s", 3600)))
        elif kind == "air_quality":
            seconds, why = decide_air(air_quality(http, rule), on_above=float(rule.get("pm25_on_above", 25)),
                                      minutes=int(rule.get("minutes", 30)))
        else:
            raise SystemExit(f"unknown rule type {kind!r} (cheapest_window, air_quality)")
        if not seconds:
            log.append(f"{actuator}: stay off — {why}")
            continue
        if not apply:
            log.append(f"{actuator}: would switch on for {seconds} s — {why} (dry run)")
            continue
        answer = owner_command(http, gaia, actuator, seconds)
        output = answer.get("output") or answer.get("result") or {}
        effect = output.get("effect") or {}
        if effect.get("verified"):
            state[actuator] = {"until": now + seconds, "command_id": (output.get("actuation") or {})
                               .get("record", {}).get("command_id")}
            log.append(f"{actuator}: on for {seconds} s, verified ({effect.get('observed')} W) — {why}")
        else:
            log.append(f"{actuator}: refused — {answer.get('error') or answer.get('detail') or answer}")
    state_path.write_text(json.dumps(state, indent=1))
    return log


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("config", type=Path)
    ap.add_argument("--apply", action="store_true", help="send the owner commands (default: dry run)")
    ap.add_argument("--state", type=Path, default=Path(".owner-agent-state.json"))
    args = ap.parse_args(argv)
    config = yaml.safe_load(args.config.read_text()) or {}
    with httpx.Client(timeout=30, headers={"User-Agent": UA}) as http:
        for line in run(config, apply=args.apply, state_path=args.state, http=http):
            print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
