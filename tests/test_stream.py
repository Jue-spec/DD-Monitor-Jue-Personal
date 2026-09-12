"""直播流请求 worker 的结构化 candidates 契约测试。"""

import asyncio
from types import SimpleNamespace
import pytest
from bilibili_api.exceptions import ResponseCodeException
from app.media.stream import FetchRoomInfo, GetStreamURL, StreamFailure, StreamResult, _request_play_info, fetch_stream_candidates
from app.media.stream_selection import StreamCandidate, RoomUnavailable


def _info():
    codec = {
        "codec_name": "AVC",
        "current_qn": 250,
        "accept_qn": [80, 250],
        "base_url": "/live.flv",
        "url_info": [{"host": "https://media.example.com", "extra": "?token=fixture"}],
    }
    return {"live_status": 1, "playurl_info": {"playurl": {"stream": [{"protocol_name": "HTTP-FLV", "format": [{"format_name": "FLV", "codec": [codec]}]}]}}}


def test_request_play_info_uses_update_params_and_wbi(monkeypatch):
    calls = {}

    class FakeApi:
        def __init__(self, **kwargs):
            calls["init"] = kwargs

        def update_params(self, **params):
            calls["params"] = params
            return self

        @property
        def result(self):
            async def result():
                return _info()

            return result()

    monkeypatch.setattr("app.media.stream.Api", FakeApi)
    asyncio.run(_request_play_info("123", 250, {"sessdata": "fixture"}, only_audio=True))
    assert calls["init"]["wbi"] is True
    assert calls["params"]["room_id"] == 123 and calls["params"]["only_audio"] == 1
    assert calls["params"]["qn"] == 250 and calls["params"]["protocol"] == "0,1"


def test_audio_success_is_preferred_without_fallback(monkeypatch):
    calls = []

    async def request(room, quality, credential, *, only_audio):
        calls.append(only_audio)
        return _info()

    monkeypatch.setattr("app.media.stream._request_play_info", request)
    result = asyncio.run(fetch_stream_candidates("123", -1, {}))
    assert calls == [True] and all(isinstance(item, StreamCandidate) and item.audio_only for item in result)


@pytest.mark.parametrize("code", [-400, -404, -403])
def test_audio_fallback_is_limited_to_unsupported_mode(monkeypatch, code):
    calls = []

    async def request(room, quality, credential, *, only_audio):
        calls.append(only_audio)
        if only_audio:
            raise ResponseCodeException(code, "fixture", {})
        return _info()

    monkeypatch.setattr("app.media.stream._request_play_info", request)
    if code == -403:
        with pytest.raises(ResponseCodeException):
            asyncio.run(fetch_stream_candidates("123", -1, {}))
        assert calls == [True]
    else:
        result = asyncio.run(fetch_stream_candidates("123", -1, {}))
        assert calls == [True, False] and all(not item.audio_only for item in result)


@pytest.mark.parametrize("status", [0, 2])
def test_offline_audio_does_not_fall_back(monkeypatch, status):
    calls = []

    async def request(*args, **kwargs):
        calls.append(kwargs)
        return {"live_status": status}

    monkeypatch.setattr("app.media.stream._request_play_info", request)
    with pytest.raises(RoomUnavailable):
        asyncio.run(fetch_stream_candidates("123", -1, {}))
    assert len(calls) == 1


def test_audio_empty_falls_back_but_network_error_does_not(monkeypatch):
    calls = []

    async def request(room, quality, credential, *, only_audio):
        calls.append(only_audio)
        return _info() if not only_audio else {"live_status": 1, "playurl_info": {"playurl": {"stream": []}}}

    monkeypatch.setattr("app.media.stream._request_play_info", request)
    assert asyncio.run(fetch_stream_candidates("123", -1, {})) and calls == [True, False]

    async def fail(*args, **kwargs):
        raise OSError("network")

    monkeypatch.setattr("app.media.stream._request_play_info", fail)
    with pytest.raises(OSError):
        asyncio.run(fetch_stream_candidates("123", -1, {}))


def test_worker_generation_and_failure_redaction(qapp, monkeypatch, caplog):
    worker = GetStreamURL()
    worker.setConfig("123", 250, "sess-fixture", {"sessdata": "credential-fixture"})
    candidate = StreamCandidate("https://media.example.com/live.flv?token=fixture", "http", "flv", "avc", 250)
    monkeypatch.setattr(worker, "_fetch_candidates", lambda *args: (candidate,))
    results = []
    worker.streamUrl.connect(results.append)
    worker.run()
    assert results == [StreamResult(1, "123", 250, (candidate,))]

    def change(*args):
        worker.setConfig("456", 80, "")
        return (candidate,)

    monkeypatch.setattr(worker, "_fetch_candidates", change)
    worker.setConfig("123", 250, "")
    results.clear()
    worker.run()
    assert results == []
    worker.setConfig("123", 250, "")
    monkeypatch.setattr(worker, "_fetch_candidates", lambda *args: (_ for _ in ()).throw(ValueError("https://media.example.com/?secret=never-log")))
    errors = []
    worker.downloadError.connect(errors.append)
    worker.run()
    assert errors == [StreamFailure(4, "123", 250)] and "never-log" not in caplog.text


def test_room_info_short_id_and_cancel(qapp, monkeypatch):
    worker = FetchRoomInfo()
    worker.setConfig("46")
    response = SimpleNamespace(
        raise_for_status=lambda: None,
        json=lambda: {"code": 0, "data": {"by_room_ids": {"987654321": {"room_id": 987654321, "short_id": 46, "live_status": 1}}}},
    )
    monkeypatch.setattr("app.media.stream.http_utils.get", lambda *a, **k: response)
    results = []
    worker.roomInfo.connect(results.append)
    worker.run()
    assert results[0]["live_status"] == 1 and results[0]["roomID"] == "46"
    worker.setConfig("100")

    def cancel(*args, **kwargs):
        worker.invalidate()
        raise OSError("cancelled")

    monkeypatch.setattr("app.media.stream.http_utils.get", cancel)
    results.clear()
    worker.run()
    assert results == []
