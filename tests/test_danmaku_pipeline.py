"""Regression coverage for bounded work, cancellation and async recording."""

import asyncio
import threading
import time
from dataclasses import replace

import pytest

from app.danmaku.events import DanmakuEvent
from app.danmaku.history import _history_event, fetch_recent_events
from app.danmaku.renderer import DanmakuImageCache, DanmakuStyle
from app.danmaku.replay import DanmakuEventRecorder, load_events


def _drain(qapp, cache):
    deadline = time.monotonic() + 5
    while cache.inflight_count and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.001)
    assert cache.inflight_count == 0


def test_cancelled_render_cannot_complete_new_request_with_same_key(qapp, monkeypatch):
    jobs = []

    class Pool:
        def start(self, job):
            jobs.append(job)

    monkeypatch.setattr("app.danmaku.renderer._sprite_pool", lambda: Pool())
    cache = DanmakuImageCache()
    style = DanmakuStyle()
    old, new = [], []
    cache.get_or_request("same", "#FFFFFF", style, old.append)
    cache.cancel_pending()
    cache.get_or_request("same", "#FFFFFF", style, new.append)
    jobs[0].run()
    assert old == new == []
    assert cache.pending_count == 1
    jobs[1].run()
    assert not old and len(new) == 1
    assert cache.pending_count == cache.inflight_count == 0


def test_cancel_does_not_reset_physical_job_budget(qapp, monkeypatch):
    jobs = []

    class Pool:
        def start(self, job):
            jobs.append(job)

    monkeypatch.setattr("app.danmaku.renderer._sprite_pool", lambda: Pool())
    cache = DanmakuImageCache(max_pending=2)
    for index in range(10):
        cache.get_or_request(str(index), "#FFFFFF", DanmakuStyle(), lambda sprite: None)
        cache.cancel_pending()
    assert len(jobs) == 2
    assert cache.dropped_requests == 8
    for job in jobs:
        job.run()
    assert cache.inflight_count == 0


def test_rasterization_failure_releases_capacity(qapp, monkeypatch):
    def fail(*args):
        raise ValueError("synthetic raster failure")

    monkeypatch.setattr(DanmakuImageCache, "_render_sprite", staticmethod(fail))
    cache = DanmakuImageCache(max_pending=1)
    cache.get_or_request("failure", "#FFFFFF", DanmakuStyle(), lambda sprite: pytest.fail("invalid callback"))
    _drain(qapp, cache)
    assert cache.pending_count == cache.cache_size == 0


def test_sprite_cache_budget_counts_image_bytes(qapp):
    style = DanmakuStyle()
    sprite = DanmakuImageCache().get_or_create("wide message", "#FFFFFF", style)
    cache = DanmakuImageCache(max_bytes=sprite.image.sizeInBytes() - 1)
    actual = cache.get_or_create("wide message", "#FFFFFF", style)
    assert not actual.image.isNull()
    assert cache.cache_size == cache.cache_bytes == 0


def test_sprite_key_excludes_paint_only_style_and_preserves_delimiters():
    style = DanmakuStyle()
    assert DanmakuImageCache._build_key("a", "b|c", style) != DanmakuImageCache._build_key("a|b", "c", style)
    assert DanmakuImageCache._build_key("a", "b", style) == DanmakuImageCache._build_key(
        "a", "b", replace(style, opacity=0.1, display_ratio=0.2)
    )


def test_recording_admission_is_bounded_and_never_waits_for_disk(tmp_path, monkeypatch):
    from app.danmaku import replay

    entered, release = threading.Event(), threading.Event()
    original = replay._serialize
    calls = []

    def blocked(event):
        calls.append(threading.get_ident())
        entered.set()
        assert release.wait(5)
        return original(event)

    monkeypatch.setattr(replay, "_serialize", blocked)
    recorder = DanmakuEventRecorder(tmp_path / "events.jsonl", max_pending=1)
    events = [DanmakuEvent(event_id=str(index), text="synthetic") for index in range(3)]
    try:
        assert recorder.append(events[0])
        assert entered.wait(2)
        assert recorder.append(events[1])
        assert not recorder.append(events[2])
        assert recorder.dropped_count == recorder.pending_count == 1
        assert calls[0] != threading.get_ident()
    finally:
        release.set()
        recorder.close()
    assert load_events(recorder.path) == events[:2]
    assert not recorder.append(events[2])


def test_disabled_recorder_has_no_files_or_thread(tmp_path):
    recorder = DanmakuEventRecorder(tmp_path / "missing" / "events.jsonl", enabled=False)
    assert not recorder.append(DanmakuEvent())
    recorder.close()
    assert not recorder.path.parent.exists()
    assert recorder._thread is None


def test_recorder_close_timeout_can_be_retried(tmp_path, monkeypatch):
    from app.danmaku import replay

    entered, release = threading.Event(), threading.Event()
    original = replay._serialize

    def blocked(event):
        entered.set()
        assert release.wait(5)
        return original(event)

    monkeypatch.setattr(replay, "_serialize", blocked)
    recorder = DanmakuEventRecorder(tmp_path / "events.jsonl", max_pending=1)
    event = DanmakuEvent(text="synthetic")
    recorder.append(event)
    assert entered.wait(2)
    recorder.append(event)
    try:
        with pytest.raises(TimeoutError):
            recorder.close(timeout=0.001)
        assert not recorder._closed
        assert not recorder.append(event)
    finally:
        release.set()
        recorder.close()
    assert not recorder._thread.is_alive()
    assert recorder.load() == [event, event]


def test_recorder_flush_and_write_failure_are_observable(tmp_path):
    event = DanmakuEvent(text="synthetic")
    recorder = DanmakuEventRecorder(tmp_path / "events.jsonl")
    recorder.append(event)
    recorder.flush()
    assert load_events(recorder.path) == [event]
    recorder.close()
    broken = DanmakuEventRecorder(tmp_path)  # A directory cannot be opened as a file.
    broken.append(event)
    with pytest.raises(OSError, match="弹幕记录写入失败"):
        broken.close()
    assert broken.error is not None


def test_history_zero_limit_black_color_and_server_timezone():
    assert asyncio.run(fetch_recent_events("100", 1, limit=0)) == []
    event = _history_event({"text": "test", "color": 0, "mode": "bad", "medal": {}, "timeline": "2023-11-15 06:13:20"}, "100", 1)
    assert event.color == "#000000"
    assert event.position == "scroll"
    assert event.timestamp_ms == 1_700_000_000_000


def test_stop_cancels_history_and_closes_client_and_session(qapp, monkeypatch):
    from app.media import remote

    closed = []

    class Session:
        class CookieJar:
            def update_cookies(self, cookies):
                pass

        cookie_jar = CookieJar()

        async def close(self):
            closed.append("session")

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        def set_handler(self, handler):
            pass

        def set_reconnect_policy(self, policy):
            pass

        def start(self):
            pass

        async def stop_and_close(self):
            closed.append("client")

    async def scenario():
        started = asyncio.Event()

        async def history(*args, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                closed.append("history")

        monkeypatch.setattr(remote, "fetch_recent_events", history)
        receiver = remote.remoteThread("100")
        receiver._loop = asyncio.get_running_loop()
        task = asyncio.create_task(receiver._connect("100", "", 1))
        await started.wait()
        receiver.stop()
        await asyncio.wait_for(task, 1)

    monkeypatch.setattr(remote.aiohttp, "ClientSession", Session)
    monkeypatch.setattr(remote, "_ObservableBLiveClient", Client)
    asyncio.run(scenario())
    assert closed == ["history", "client", "session"]
