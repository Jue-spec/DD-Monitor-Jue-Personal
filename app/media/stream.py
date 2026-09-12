"""Bounded live API requests; typed selection lives in stream_selection."""

import asyncio
import logging
from dataclasses import dataclass

from bilibili_api import sync
from bilibili_api.exceptions import ResponseCodeException
from bilibili_api.utils.network import Api
from PySide6.QtCore import QThread, Signal

from app.core import http_utils
from app.core.bili_credential import build_credential, normalize_credential_data
from app.media.stream_selection import NoPlayableStream, RoomUnavailable, StreamHistory, parse_stream_candidates
from app.media.stream_selection import StreamResult as StreamResult


PLAY_INFO_URL = "https://api.live.bilibili.com/xlive/web-room/v2/index/getRoomPlayInfo"


async def _request_play_info(room_id, quality, credential, *, only_audio):
    params = {
        "room_id": int(room_id), "protocol": "0,1", "format": "0,1,2", "codec": "0,1,2",
        "qn": quality if quality > 0 else 10000,
        "platform": "web", "ptype": 8, "dolby": 5, "panorama": 1, "web_location": 444.8,
    }
    if only_audio:
        params["only_audio"] = 1
    # The SDK constructor treats params as API documentation and clears their
    # values. update_params is required for actual query values and WBI signing.
    return await Api(url=PLAY_INFO_URL, method="GET", wbi=True,
                     credential=credential).update_params(**params).result


async def fetch_stream_candidates(room_id, quality, credential):
    """Request server-side audio; fall back only if that mode is unsupported."""
    only_audio = quality < 0
    try:
        info = await _request_play_info(room_id, quality, credential, only_audio=only_audio)
        candidates = parse_stream_candidates(info, audio_only=only_audio)
    except (NoPlayableStream, ResponseCodeException) as error:
        if not only_audio or (isinstance(error, ResponseCodeException) and error.code not in (-400, -404)):
            raise
        info = await _request_play_info(room_id, quality, credential, only_audio=False)
        candidates = parse_stream_candidates(info)
    return tuple(StreamHistory().rank(candidates, quality))


@dataclass(frozen=True)
class StreamFailure:
    request_id: int
    room_id: str
    requested_quality: int
    offline: bool = False


class GetStreamURL(QThread):
    streamUrl = Signal(object)
    downloadError = Signal(object)

    def __init__(self, sessionData=""):
        super().__init__()
        self.roomID = "0"
        self.quality = 250
        self.sessionData = sessionData or ""
        self.credential = normalize_credential_data(sessdata=self.sessionData)
        self.recordToken = False
        self._request_id = 0

    def invalidate(self):
        self._request_id += 1
        self.recordToken = False

    def setConfig(self, roomID, quality, sessionData, credential=None):
        self.roomID = str(roomID)
        self.quality = quality
        self.sessionData = sessionData or ""
        self.credential = normalize_credential_data(credential, sessdata=self.sessionData)
        self.recordToken = True
        self._request_id += 1

    @staticmethod
    def _fetch_candidates(room_id, quality, session_data, credential):
        async def fetch():
            credentials = build_credential(credential, sessdata=session_data)
            return await asyncio.wait_for(fetch_stream_candidates(room_id, quality, credentials), timeout=12)
        return sync(fetch())

    def run(self):
        request_id, room_id, quality = self._request_id, str(self.roomID), self.quality
        credential, session_data = dict(self.credential), self.sessionData
        try:
            if not self.recordToken:
                return
            candidates = self._fetch_candidates(room_id, quality, session_data, credential)
            if not self.recordToken or request_id != self._request_id:
                return
            self.streamUrl.emit(StreamResult(request_id, room_id, quality, tuple(candidates)))
        except Exception as error:
            if not self.recordToken or request_id != self._request_id:
                return
            # Exceptions may contain signed URLs or credentials; keep them out of logs.
            logging.warning("房间 %s 取流失败: %s", room_id, type(error).__name__)
            self.downloadError.emit(StreamFailure(request_id, room_id, quality, isinstance(error, RoomUnavailable)))


class FetchRoomInfo(QThread):
    roomInfo = Signal(dict)

    def __init__(self):
        super().__init__()
        self.roomID = "0"
        self.sessionData = ""
        self._request_id = 0

    def invalidate(self):
        self._request_id += 1

    def setConfig(self, roomID, sessionData=""):
        self.roomID, self.sessionData = str(roomID), sessionData
        self._request_id += 1

    def run(self):
        room_id, session_data, request_id = str(self.roomID), self.sessionData, self._request_id
        result = {"roomID": room_id, "request_id": request_id}
        if room_id == "0":
            return
        try:
            response = http_utils.get(
                "https://api.live.bilibili.com/xlive/web-room/v1/index/getRoomBaseInfo",
                params={"req_biz": "web_room_componet", "room_ids": [room_id]},
                headers=http_utils.DEFAULT_HEADERS,
                cookies={"SESSDATA": session_data} if session_data else {},
                timeout=(4, 8),
            )
            response.raise_for_status()
            data = response.json()
            if data.get("code", 0) != 0:
                raise RuntimeError("房间信息接口暂时不可用")
            rooms = ((data.get("data") or {}).get("by_room_ids") or {})
            info = rooms.get(room_id)
            if not info:
                # The API indexes short-room requests by canonical room_id.
                # Match its explicit short_id; never accept an arbitrary first row.
                info = next((item for item in rooms.values() if isinstance(item, dict)
                             and room_id in (str(item.get("short_id", "")),
                                             str(item.get("room_id", "")))), None)
            if not info or "live_status" not in info:
                raise RuntimeError("房间信息响应不完整")
            result.update(live_status=info["live_status"], live_time=info.get("live_time", ""),
                          title=info.get("title", ""), uname=info.get("uname", f"房号: {room_id}"))
        except Exception as error:
            logging.warning("房间 %s 信息请求失败: %s", room_id, type(error).__name__)
            result["error"] = "network"
        if request_id == self._request_id:
            self.roomInfo.emit(result)
