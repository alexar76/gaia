# GAIA production handoff on the oracle host

Use the release kit's switch phase for an existing production backend. Running
`docker compose up --build` directly replaces its only listener before the fleet
and signing keys are loaded. The public TLS server must keep accepting calls
while a replacement validates the same device identities.

The kit imports [gaia_handoff.py](../../scripts/ops/gaia_handoff.py) from the
tested main commit. The two-hop transfer keeps the normal loopback address,
Compose service and nginx site unchanged after the rollout. This procedure is
for the Linux Docker host with a local volume, a single simulated plug,
unchanged fleet, manifest and database schema, and nginx serving the public
API. Direct consumers of the container address or local operator port do not
follow the public route. Check for these before use.

## Prepare

1. Compare the live files with main, build an immutable image, verify the wheel,
   signing identities, schema, devices and capabilities, and rehearse concurrent
   reads and gated writes with two instances using temporary keys and storage. Check disk and
   memory for the backup and both live processes. Capture a consistent database
   snapshot and verify an unlabelled, stopped rollback copy. Check nginx with
   `nginx -t` and save the exact active site bytes and digest.
2. Stage two containers from the same tested image without starting either.
   Both use the current environment and one local data volume at `/data`.
   The permanent replacement uses the existing Compose settings, next image
   and config hashes and `127.0.0.1:9320`. The bridge uses only
   `127.0.0.1:19320`, its own network aliases, no Compose labels and restart
   policy `no`. Confirm that all files and settings match the plan. Validate
   the current container ID, exclusive volume use and public TLS route again.
3. In the verified switch phase, call the following function with full Docker
   IDs, resolved paths and the saved bytes. The release driver keeps its own
   durable record of both transfers.

```python
from gaia_handoff import promote

transfers = promote(
    incumbent_id, bridge_id, primary_id, volume_directory, site_path,
    original_site_bytes, devices=1155, legacy=False, event=record_transfer,
)
```

The migration from an image predating the directory lock uses `legacy=True`
once. That places a lock holder inside the original PID namespace. A new
release already holds its own lock. Never force a lock release. Do not launch
independent Compose operations while a transfer is in progress.

Once the kit is assembled and its build and backup checks have passed, run
the switch on the oracle host. Use the actual root-owned release directory
(mode 0700) in place of RELEASE. The launcher checks for the plan, tested
image, verified backup and switch scripts. A started kit is single-use.

```sh
sudo ./scripts/deploy_gaia.sh --handoff /root/gaia-handoff-RELEASE
```

The bootstrap path detects the active Compose backend. Only use `--cold`
when downtime has explicitly been scheduled.

## What the switch does

While the old process holds the directory lock, the next GAIA process
validates the fleet, registers simulated devices and starts its normal HTTP
server. Both instances must have the same schema and identity. The standby
declines to start with a physical actuator or an external database.

The standby serves health, discovery, the manifest, WoT and sensor invokes.
The normal signature, pricing and validation paths still apply. The call log
uses its bounded in-memory queue until its writer can open SQLite. A crash
during this interval can lose buffered log rows. The controller handlers and
other routes such as owner, ops and ingestion wait for the exclusive lock.
Short timeouts on those operations can still expire. No POST is retried.

The helper checks the full fleet and a temporary X-Gaia-Standby response
header on the new port. It changes only the GAIA upstream, checks nginx,
reloads and requires that same process marker through a new local TLS
connection before sending TERM. Uvicorn drains current requests. The new
owner opens state, restores lease timers and nonces, starts the writer and
sampler, then drops the marker. Only then can the second transfer begin.
This procedure covers planned releases on a healthy host.

If a hop fails, the helper restores that hop's prior site and stops its target
before restarting the prior owner if needed. If the second hop fails, the
bridge is the serving instance. Keep it running and check the active route
before any intervention. On interruption inspect the active port, volume
owner, nginx site and recorded IDs before resuming. Never start the legacy
image while another instance owns the volume.

## Verify

Start the probe from the root-owned kit on the nginx host just before the
switch. Capture stdout outside the kit. It checks the public TLS hostname
through loopback with a one-second deadline and validates the data from a
free Berlin lookup. It finishes ten seconds after switched.json appears
or reaches its time limit. Separately sample both public hosts off-server.

```sh
ssh attested 'cd /root/gaia-handoff-RELEASE && python3 -IB -' \
  < scripts/ops/probe_gaia_handoff.py > handoff-samples.jsonl
```

Restore the normal container name, pin the tested image in the release
overlay, check the Compose hash and confirm a single running volume user.
Verify the key files, database integrity, signatures and ATLAS fleet progress.
Compare actual invoke status codes in the nginx access log throughout both
transfers, including the switch itself. Check public health and response time
independently. Keep both prior images and rollback data. Removing the specific
stopped original requires owner approval and a second check of its detached
copy. The bridge stays stopped and outside Compose.

Run the regression tests from the repository root with the GAIA environment.

```sh
gaia/.venv/bin/python -m pytest -q scripts/ops/test_gaia_handoff.py
(cd gaia && .venv/bin/python -m pytest -q tests/test_handoff.py)
```
