"""Typed drag payloads shared by room cards and player panes."""

from __future__ import annotations

import json

from PySide6.QtCore import QMimeData

ROOM_MIME = "application/x-dd-monitor-room"
PLAYER_MIME = "application/x-dd-monitor-player"


def set_room_payload(mime: QMimeData, room_id: str) -> None:
    payload = {"room_id": str(room_id)}
    mime.setData(ROOM_MIME, json.dumps(payload).encode("utf-8"))


def set_player_payload(mime: QMimeData, source_id: int, room_id: str) -> None:
    payload = {"source_id": int(source_id), "room_id": str(room_id)}
    mime.setData(PLAYER_MIME, json.dumps(payload).encode("utf-8"))


def decode_payload(mime: QMimeData, mime_type: str) -> dict | None:
    if not mime.hasFormat(mime_type):
        return None
    try:
        payload = json.loads(bytes(mime.data(mime_type)).decode("utf-8"))
    except (TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None
