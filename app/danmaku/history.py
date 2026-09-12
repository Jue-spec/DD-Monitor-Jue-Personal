"""直播间最近弹幕历史拉取与标准化。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import blake2s

import aiohttp

from app.danmaku.events import DanmakuEvent

_HISTORY_URL = "https://api.live.bilibili.com/xlive/web-room/v1/dM/gethistory"


def _timestamp_ms(value) -> int:
    text = str(value or "").strip()
    if not text:
        return 0
    try:
        return int(datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone(timedelta(hours=8))).timestamp() * 1000)
    except ValueError:
        try:
            return int(float(text) * (1000 if float(text) < 100_000_000_000 else 1))
        except (TypeError, ValueError, OverflowError):
            return 0


def _color(value) -> str:
    try:
        return f"#{int(0xFFFFFF if value is None else value) & 0xFFFFFF:06X}"
    except (TypeError, ValueError, OverflowError):
        return "#FFFFFF"


def _history_event(item, room_id: str, connection_id: int) -> DanmakuEvent:
    medal = item.get("medal") or []
    if not isinstance(medal, (list, tuple)):
        medal = []
    medal_level = medal[0] if len(medal) > 0 else 0
    medal_name = medal[1] if len(medal) > 1 else ""
    mode = item.get("mode", item.get("dm_type", 1))
    try:
        position = {4: "bottom", 5: "top"}.get(int(mode or 1), "scroll")
    except (TypeError, ValueError):
        position = "scroll"
    text = str(item.get("text") or "").strip()
    uname = str(item.get("nickname") or "")
    user_id = str(item.get("uid") or "")
    timestamp_ms = _timestamp_ms(item.get("timeline"))
    stable_key = "\x1f".join((str(room_id), str(timestamp_ms), user_id, uname, text))
    return DanmakuEvent(
        event_id="history-" + blake2s(stable_key.encode("utf-8", "replace"), digest_size=12).hexdigest(),
        connection_id=connection_id,
        room_id=room_id,
        kind="danmaku",
        text=text,
        uname=uname,
        user_id=user_id,
        color=_color(item.get("color")),
        position=position,
        timestamp_ms=timestamp_ms,
        medal_name=medal_name,
        medal_level=medal_level,
        guard_level=item.get("guard_level", 0),
        source="history",
    )


async def fetch_recent_events(room_id, connection_id: int, limit=20, timeout=5.0, *, session=None) -> list[DanmakuEvent]:
    room = str(room_id or "").strip()
    limit = max(0, int(limit))
    if not room or room == "0" or limit == 0:
        return []
    client_timeout = aiohttp.ClientTimeout(total=max(0.5, float(timeout)))
    own_session = session is None
    if own_session:
        session = aiohttp.ClientSession()
    try:
        async with session.get(_HISTORY_URL, params={"roomid": room}, timeout=client_timeout) as response:
            response.raise_for_status()
            payload = await response.json(content_type=None)
    finally:
        if own_session:
            await session.close()
    if not isinstance(payload, dict):
        raise ValueError("历史弹幕接口返回格式无效")
    if int(payload.get("code", -1)) != 0:
        raise RuntimeError(str(payload.get("message") or "历史弹幕接口返回错误"))
    data = payload.get("data") or {}
    rows = list(data.get("admin") or []) + list(data.get("room") or [])
    events = [_history_event(item, room, connection_id) for item in rows if isinstance(item, dict)]
    events = [event for event in events if event.text]
    events.sort(key=lambda event: event.timestamp_ms)
    return events[-limit:]
