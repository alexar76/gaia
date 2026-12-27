"""One writer, with the next process serving reads during drain."""

import socket
import sqlite3

import pytest
from gaia.capabilities import GatewayRuntime


def test_gate_before_controller_and_store(tmp_path, monkeypatch):
    from gaia import actuation

    class Blocked(Exception):
        pass

    def stop(fleet):
        assert len(fleet.devices()) >= 4
        raise Blocked

    monkeypatch.setenv("GAIA_ENABLE_LIVE", "0")
    monkeypatch.setattr(actuation, "build_controller", lambda *a, **kw: pytest.fail("early controller"))
    with pytest.raises(Blocked):
        GatewayRuntime(key_dir=str(tmp_path / "keys"), before_state=stop)
    assert not (tmp_path / "oracle.sqlite").exists()


def test_no_physical_controller_in_standby(monkeypatch):
    from types import SimpleNamespace

    from gaia import actuation

    monkeypatch.setenv("GAIA_ACTUATION_ENABLED", "1")
    monkeypatch.setattr(actuation, "load_specs", lambda: [SimpleNamespace(kind="mqtt")])
    with pytest.raises(RuntimeError, match="exclusive"):
        actuation.build_controller(None, None, key_dir="", standby=True)


def test_real_standby_reads_while_writes_wait(tmp_path):
    """Hold the volume through real responses and release a queued command once."""
    import fcntl
    import json
    import os
    import subprocess
    import sys
    import time
    from http.client import HTTPConnection
    from pathlib import Path

    import oracle_core

    import gaia

    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    env = dict(PATH=os.environ["PATH"], HOME=str(tmp_path), GAIA_PORT=str(port),
               GAIA_KEY_DIR=str(tmp_path / "devices"), ORACLE_DATA_DIR=str(tmp_path),
               GAIA_SIGNING_KEY_PATH=str(tmp_path / "gateway.key"),
               GAIA_ENABLE_LIVE="0", GAIA_ACTUATION_ENABLED="1", GAIA_CONSUMPTION_SAMPLER="0", ORACLE_CALLS="1")
    env["PYTHONPATH"] = os.pathsep.join(str(Path(m.__file__).resolve().parents[1])
                                        for m in (gaia, oracle_core))
    fd = os.open(tmp_path, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    log = tmp_path / "start.log"
    conn = HTTPConnection("127.0.0.1", port, timeout=12)
    try:
        with log.open("wb") as stream:
            proc = subprocess.Popen([sys.executable, "-B", "-m", "gaia.main"], env=env,
                                    stdout=stream, stderr=stream, cwd=tmp_path)
        try:
            end = time.monotonic() + 30
            # Both lines: the standby line is printed during startup, before the socket is bound, and on
            # a busy machine the first request arrived in between and was refused (25 December 2026).
            while not all(line in log.read_text() for line in ("GAIA standby listening", "Uvicorn running")):
                assert proc.poll() is None and time.monotonic() < end, log.read_text()
                time.sleep(0.05)
            def invoke(client, cap):
                client.request("POST", "/ai-market/v2/invoke", json.dumps({"capability_id": cap}),
                               {"Content-Type": "application/json"})

            invoke(conn, "gaia.actuator.list@v1")
            with pytest.raises(TimeoutError):
                conn.sock.settimeout(0.15)
                conn.sock.recv(1, socket.MSG_PEEK)
            conn.sock.settimeout(5)
            fast = HTTPConnection("127.0.0.1", port, timeout=1)
            for path in ("/health", "/api/health", "/ai-market/v2/manifest"):
                fast.request("GET", path)
                response = fast.getresponse()
                assert response.status == 200 and response.getheader("X-Gaia-Standby")
                assert json.load(response)
            invoke(fast, "gaia.weather.read@v1")
            response = fast.getresponse()
            assert response.status == 200 and json.load(response)["ok"]
            assert not (tmp_path / "oracle.sqlite").exists()
            assert "GAIA volume acquired" not in log.read_text()
            fcntl.flock(fd, fcntl.LOCK_UN)
            response = conn.getresponse()
            assert response.status == 200 and json.load(response)["ok"]
            fast.request("GET", "/health")
            response = fast.getresponse()
            assert response.status == 200 and not response.getheader("X-Gaia-Standby")
            fast.close()
            assert log.read_text().count("GAIA volume acquired") == 1
            with sqlite3.connect(tmp_path / "oracle.sqlite") as db:
                for _ in range(50):
                    if db.execute("SELECT COUNT(*) FROM oracle_calls").fetchone()[0] == 2:
                        break
                    time.sleep(0.05)
                assert db.execute("SELECT COUNT(*) FROM oracle_calls").fetchone()[0] == 2
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        conn.close()
        os.close(fd)
