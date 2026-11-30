"""Serve canned upstream GETs to both streaming and ordinary HTTP clients."""

from contextlib import contextmanager

import httpx


def stub_get(monkeypatch, get):
    @contextmanager
    def stream(method, url, **kwargs):
        assert method == "GET"
        response = get(url, **kwargs)
        try:
            yield response
        finally:
            response.close()

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(httpx, "stream", stream)
