# Changelog

Notable changes to `aimarket-gaia-gateway`. Earlier releases: the git history.

## 0.6.1 — 2026-12-21

- Every capability publishes `representative_queries` in the v2 manifest (oracle_core 0.6.5,
  `gaia/representative_queries.json`): two to five requests a buyer might make, written by GAIA. Hubs rank search by
  them; Agentic Resource Discovery registries index by them. Requires aimarket-oracle-core 0.6.5.

## 0.6.0 — 2026-12-06

### Added
- **EV chargers over OCPP 1.6J** (`kind: ocpp16`; `gaia/ocpp.py`, `gaia/devices/ocpp_charger.py`, `/ocpp/<charge point id>`
  WebSocket): GAIA is the charger's central system. Basic auth against the password's SHA-256 in the operator's file;
  starts only for GAIA's tag and the owner's `local_tags`; meter reports configured after boot (power and energy
  every 10 s) and read on demand with TriggerMessage. `on` is RemoteStartTransaction with a TxProfile that drops to
  0 A at the paid end (the charger's own hard stop; `device_timer: false` without Smart Charging); `off` is
  RemoteStopTransaction. A session that started before a GAIA restart is learned again from the meter reports.
  Plausibility profile `ocpp_evse`: up to 43.5 kW, and the energy register checked against that, not a socket's 3680 W.
  End-to-end tested against a simulated charge point (`artifacts/gaia-ocpp-2026-12-06/e2e_simulator.py`); no
  physical charger yet.

### Fixed
- Real actuators on a GAIA without live relays stamped frozen simulation time: the clock is real-time whenever the
  actuators file lists a real device.

## 0.5.0 — 2026-12-06

### Added
- Device control beyond one Tasmota plug (`gaia/devices/plug.py`, `gaia/devices/homeassistant.py`, `docs/ACTUATION.md`
  in five languages):
  - **Tasmota multi-relay devices:** `channel: 1-8` sends `Power<n>` / `PulseTime<n>` and reads that channel's own
    meter; a whole-device number for channel 2+ is refused as no report (with the `SetOption129 1` hint for totals).
  - **Shelly Gen2+ PM** (`kind: shelly-mqtt`): RPC over MQTT, `Switch.Set` with `toggle_after` as the device's own
    off timer, `Switch.GetStatus` as the meter; models without metering are refused; `channel` is the switch id.
  - **Home Assistant** (`kind: homeassistant`): a `switch.*`, the `sensor.*` that meters exactly its load (W/kW,
    fresh within five minutes), optionally an energy sensor, and the owner's pulse script as the hard stop. GAIA calls
    only `script.turn_on`, `script.turn_off` and `switch.turn_off`. Needs `GAIA_HA_URL` and `GAIA_HA_TOKEN`.
- **An owner's agent** (`scripts/owner_agent.py`, `config/owner-agent.example.yaml`): signed owner commands when a rule
  says so — the cheapest window of day-ahead prices (`gaia.power.window@v1` through a hub) or high PM2.5 (the free
  weather door); dry run by default.

### Not added, on purpose
- Setpoints (thermostats, air conditioners, heat pumps): the effect takes minutes, longer than a verdict's window.
- A rain rule for the owner's agent: GAIA has no precipitation reading yet.

## 0.4.0 — 2026-11-22

### Added
- Six public sources as fixed points (`gaia/devices/live_travel.py`, `live_alpine.py`, 2026-11-22):
  - **Travel conditions:** France pump prices near twelve city centres (`gaia.fuel.price.read@v1`), FAA ground stops
    and delay programs at thirty US airports (`gaia.airport.status.read@v1`), CBP waits at fourteen land crossings
    (`gaia.border.wait.read@v1`).
  - **Mountains:** regional avalanche danger from NVE Varsom and the WSL SLF bulletin (`gaia.avalanche.read@v1`);
    SLF IMIS snow depth joins `gaia.snow.read@v1`.
  - **Grid:** Energinet CO₂ intensity for the two Danish price areas joins `gaia.grid.read@v1`.

## 0.3.0 — 2026-11-08

### Added
- Twenty-four live public sources (`gaia/devices/live_*.py`, 2026-11-03 and 2026-11-04):
  - **Rivers and groundwater:** Slovenian ARSO and Czech CHMI river levels; NOAA river forecasts and Environment
    Agency coastal water levels; USGS and Hub'Eau groundwater wells; USGS flood-impact thresholds checked against fresh
    gage data.
  - **Sea and coast:** NOAA AOML drifting buoys; FMI Baltic waves; GeoNet coastal water height; Kartverket observed sea
    level; SMHI coastal oceanography; NOAA bridge air gap; open wave-buoy, pollen and volcano stations.
  - **Air, snow and space weather:** USDA SNOTEL snow depth and water equivalent; Germany's BfS gamma dose; ECCC
    wildfire-smoke PM2.5; NOAA SWPC D-RAP HF absorption.
  - **Roads, rail and grid:** Entur live train positions; NDW road notices and closures; Fintraffic road notices and NOAA
    G-AIRMET forecasts; Toronto road restrictions and bike-share stations; UK Power Networks fault reports; DOT-NL
    charge points; British Columbia wildfire observations.
  - **Hazards:** NOAA storm reports, ash advisories and Geoscience Australia hotspots.
- Four new capabilities, and wider tide, river and rail products. All 8,100 signed D-RAP cells stay available next to
  a light map overview.

### Fixed
- **The wheel carries the city and extra-sensor catalogs.** `gaia.devices.om_mesh`, `sc_mesh` and `extra_sensors`
  read `config/*.yaml` from the repository layout only. In a pip install that path points beside `site-packages`,
  so the two mesh modules failed on import and the extra sensors were silently empty. This was the case in 0.2.2
  and earlier. The wheel now holds the three catalogs in `gaia/_config/`, taken from `gaia/config/` at build time
  (hatch `force-include`), and the modules read that copy when the repository's is absent.
