"""engines.available: one wait on a silent host, the /v1/models fallback otherwise."""
import io
import json
import urllib.error

import pytest

from geshtu import config, engines

ENG = config.Engine(name="llm", endpoint="http://h:1/v3/chat/completions", model="m")


def test_silent_host_is_asked_once(monkeypatch):
    vus = []

    def urlopen(url, timeout):
        vus.append(url)
        raise urllib.error.URLError(TimeoutError("timed out"))
    monkeypatch.setattr(engines.urllib.request, "urlopen", urlopen)
    with pytest.raises(RuntimeError, match="unreachable"):
        engines.available(ENG)
    assert vus == ["http://h:1/v1/config"]


def test_non_ovms_server_falls_back_to_models(monkeypatch):
    def urlopen(url, timeout):
        if url.endswith("/v1/config"):
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return io.BytesIO(json.dumps({"data": [{"id": "general"}]}).encode())
    monkeypatch.setattr(engines.urllib.request, "urlopen", urlopen)
    assert engines.available(ENG) == [{"name": "general", "state": "listed"}]


def test_ovms_states(monkeypatch):
    rep = {"whisper": {"model_version_status": [{"state": "AVAILABLE"}]}}
    monkeypatch.setattr(engines.urllib.request, "urlopen",
                        lambda url, timeout: io.BytesIO(json.dumps(rep).encode()))
    assert engines.available(ENG) == [{"name": "whisper", "state": "AVAILABLE"}]
