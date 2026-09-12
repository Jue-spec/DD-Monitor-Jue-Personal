from __future__ import annotations

from app.danmaku.events import DanmakuEvent
from app.danmaku.history import _history_event
from app.danmaku.replay import DanmakuEventRecorder, load_replay_events
from app.danmaku.renderer import DanmakuRenderer
from app.danmaku.runtime import (
    ConnectionPhase,
    DanmakuConnectionState,
    retry_delay,
)
from app.ui.drag_payload import ROOM_MIME, decode_payload, set_room_payload


def test_connection_state_labels_and_retry_bounds():
    assert DanmakuConnectionState("1", 2, ConnectionPhase.CONNECTED).label == "已连接"
    reconnecting = DanmakuConnectionState(
        "1",
        2,
        ConnectionPhase.RECONNECTING,
        attempt=3,
        retry_in=4.5,
    )
    assert reconnecting.label == "重连 3"
    assert retry_delay(1, random_value=0.0) == 1.0
    assert retry_delay(99, random_value=1.0) == 30.0


def test_history_event_id_is_stable_across_connections():
    item = {
        "text": "历史弹幕",
        "nickname": "用户",
        "uid": 42,
        "timeline": "2026-01-02 03:04:05",
        "color": 0x66CCFF,
        "mode": 5,
    }
    first = _history_event(item, "100", 1)
    second = _history_event(item, "100", 9)
    assert first.connection_id == 1
    assert second.connection_id == 9
    assert first.event_id == second.event_id
    assert first.source == "history"
    assert first.position == "top"


def test_replay_round_trip(tmp_path):
    path = tmp_path / "danmaku.jsonl"
    event = DanmakuEvent(
        connection_id=3,
        room_id="100",
        kind="gift",
        text="送出礼物",
        uname="用户",
        gift_name="小心心",
        quantity=2,
        timestamp_ms=1_700_000_000_000,
    )
    recorder = DanmakuEventRecorder(path, enabled=True, flush_every=1)
    recorder.append(event)
    recorder.close()
    loaded = load_replay_events(path)
    assert loaded == [event]


def test_drag_payload_contract():
    from PySide6.QtCore import QMimeData

    mime = QMimeData()
    set_room_payload(mime, "12345")
    assert mime.hasFormat(ROOM_MIME)
    assert decode_payload(mime, ROOM_MIME) == {"room_id": "12345"}


def test_renderer_metrics_expose_pressure_state():
    renderer = DanmakuRenderer()
    metrics = renderer.metrics()
    assert metrics.cache_hit_rate == 100
    assert metrics.pending_sprites == 0
    assert metrics.degraded is False
