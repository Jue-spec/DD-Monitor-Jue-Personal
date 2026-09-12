"""Room input parsing shared by views and drag payloads."""

import re

_ROOM_SEPARATOR_RE = re.compile(r"[\s,，;；]+")


def parse_room_ids(text):
    """解析、去重房号并保留输入顺序。"""
    room_ids = []
    seen = set()
    for token in _ROOM_SEPARATOR_RE.split(str(text or "").strip()):
        if token.isascii() and token.isdecimal() and token not in seen:
            room_ids.append(token)
            seen.add(token)
    return room_ids


def merge_room_id(text, room_id):
    """向输入文本追加完整房号，避免使用子串判断造成误判。"""
    room_ids = parse_room_ids(text)
    room_id = str(room_id or "").strip()
    if room_id.isascii() and room_id.isdecimal() and room_id not in room_ids:
        room_ids.append(room_id)
    return " ".join(room_ids)
