"""A slow archive page must not consume the gateway's entire request timeout."""

import threading
import time

import pytest

from gaia.attestation import verify_reading
from gaia.clock import SimClock
from gaia.devices.base import DeviceOffline
from gaia.devices.live_open import SafecastRadiation


@pytest.mark.parametrize("blocked_page", [1, 2])
def test_slow_page_has_one_read_deadline(tmp_path, monkeypatch, blocked_page):
    dev = SafecastRadiation("safecast-adelaide", SimClock(), key_dir=tmp_path, max_age_days=0,
                            latitude=-34, longitude=138)
    dev._read_budget_s = 0.1
    release = threading.Event()
    returned = threading.Event()
    calls = []

    def fetch(url):
        calls.append(url)
        if len(calls) == blocked_page:
            release.wait(1.5)
            returned.set()
        return [{"unit": "cpm", "value": len(calls), "latitude": -34, "longitude": 138,
                 "captured_at": "2014-03-29T08:57:39Z"}] * 150

    monkeypatch.setattr(dev, "_fetch", fetch)
    monkeypatch.setenv("GAIA_SAFECAST_MAX_PAGES", "40")
    try:
        start = time.monotonic()
        if blocked_page == 1:
            with pytest.raises(DeviceOffline):
                dev.read()
        else:
            reply = dev.read()
            reading = reply["reading"]
            assert reading["values"]["cpm"] == 1
            assert verify_reading(reading, reply["attestation"], dev.signer.public_key_b64)
        assert time.monotonic() - start < 0.8
        assert len(calls) == blocked_page
        with pytest.raises(DeviceOffline):
            dev.read()
        assert len(calls) == blocked_page
    finally:
        release.set()
    assert returned.wait(1)
    assert dev._page_lock.acquire(timeout=1)
    dev._page_lock.release()
    assert len(calls) == blocked_page
    assert dev._seq == blocked_page - 1
    monkeypatch.setattr(dev, "_fetch", lambda url: [])
    with pytest.raises(DeviceOffline):
        dev.read()
