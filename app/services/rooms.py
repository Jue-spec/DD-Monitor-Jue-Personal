"""Refresh room metadata independently of the card view."""

import json
import logging
import threading
from PySide6.QtCore import QThread, Signal
from app.core import http_utils

header = http_utils.DEFAULT_HEADERS


class CollectLiverInfo(QThread):
    """批量获取直播间信息
    + 直播状态 'live_status'
    + 标题 'title'
    + 封面 'cover'
    + 关键帧 'keyframe'
    + 头像 'face'

    使用 B站 room/v2/Room/get_by_ids + get_status_info_by_uids 批量 API。
    bilibili-api-python 暂不提供批量接口，手动 HTTP 调用是当前最优方案。
    """

    liverInfo = Signal(list)

    def __init__(self, roomIDList):
        super(CollectLiverInfo, self).__init__()
        self.roomIDList = roomIDList
        self._running = False
        self._refresh_requested = False
        self._wake_event = threading.Event()
        self._state_lock = threading.Lock()
        self._stop_requested = threading.Event()

    def setRoomIDList(self, roomIDList):
        with self._state_lock:
            self.roomIDList = list(roomIDList or [])
            self._refresh_requested = True
        self._wake_event.set()

    def requestRefresh(self):
        self._stop_requested.clear()
        with self._state_lock:
            self._refresh_requested = True
        self._wake_event.set()
        if not self.isRunning():
            self.start()

    def stop(self):
        """优雅停止轮询"""
        self._stop_requested.set()
        with self._state_lock:
            self._running = False
        self._wake_event.set()

    def run(self):
        logging.debug("Collecting Liver Info...")
        if self._stop_requested.is_set():
            return
        with self._state_lock:
            self._running = True
        while self._running:
            try:
                self._wake_event.clear()
                with self._state_lock:
                    self._refresh_requested = False
                    room_ids = list(self.roomIDList or [])
                if self._stop_requested.is_set():
                    break
                # 房间列表为空时跳过网络请求，只等待（避免每 60s 空请求浪费流量）
                if not room_ids:
                    if self._running and not self._refresh_requested:
                        self._wake_event.wait(timeout=60.0)
                    continue
                liverInfo = []
                data = json.dumps({"ids": room_ids})  # 根据直播间房号批量获取直播间信息
                r = http_utils.post(r"https://api.live.bilibili.com/room/v2/Room/get_by_ids", data=data, headers=header)
                r.encoding = "utf8"
                payload = json.loads(r.text)
                room_uid_data = payload.get("data", {}) if isinstance(payload, dict) else {}
                uidList = []
                for roomID in room_uid_data:
                    uid = room_uid_data[roomID].get("uid")
                    if uid:
                        uidList.append(uid)

                status_data = {}
                if uidList:
                    data = json.dumps({"uids": uidList})
                    r = http_utils.post(r"https://api.live.bilibili.com/room/v1/Room/get_status_info_by_uids", data=data, headers=header)
                    r.encoding = "utf8"
                    payload = json.loads(r.text)
                    status_data = payload.get("data", {}) if isinstance(payload, dict) else {}

                if status_data:
                    # 构建 room_id → info 字典，O(n) 查找替代 O(n*m) 嵌套循环
                    room_info_map = {info["room_id"]: (uid, info) for uid, info in status_data.items()}
                    for roomID in room_ids:
                        matched = room_info_map.get(roomID)
                        if matched:
                            uid, info = matched
                            keyframe = info.get("keyframe") or info.get("cover") or ""
                            liverInfo.append(
                                [
                                    uid,
                                    str(roomID),
                                    info.get("uname", ""),
                                    info.get("face", ""),
                                    info.get("live_status", 0),
                                    keyframe,
                                    info.get("title", ""),
                                    info.get("cover", ""),
                                ]
                            )
                        else:
                            detail = self._fetch_room_detail(roomID)
                            if detail:
                                liverInfo.append(detail)
                else:
                    # 批量接口失败时逐个兜底，避免卡片长期停在“检测中”
                    for roomID in room_ids:
                        detail = self._fetch_room_detail(roomID)
                        if detail:
                            liverInfo.append(detail)
                if liverInfo:
                    self.liverInfo.emit(liverInfo)
                # 冷却等待：支持 requestRefresh()/stop() 事件唤醒
                if self._running and not self._refresh_requested and not self._stop_requested.is_set():
                    self._wake_event.wait(timeout=60.0)
            except Exception as e:
                logging.error(str(e))
                if self._running:
                    self._wake_event.wait(timeout=3.0)

    @staticmethod
    def _fetch_room_uname(room_id):
        room_id = str(room_id)
        try:
            response = http_utils.get(
                "https://api.live.bilibili.com/xlive/web-room/v1/index/getInfoByRoom",
                params={"room_id": room_id},
                headers=header,
            )
            payload = response.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(data, dict):
                return ((data.get("anchor_info") or {}).get("base_info") or {}).get("uname", "")
        except Exception:
            pass

        try:
            response = http_utils.get(
                "https://api.live.bilibili.com/room/v1/Room/room_init",
                params={"id": room_id},
                headers=header,
            )
            payload = response.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(data, dict):
                uid = data.get("uid")
                if uid:
                    return f"UID:{uid}"
        except Exception:
            pass
        return ""

    @staticmethod
    def _fetch_room_detail(room_id):
        room_id = str(room_id)
        try:
            response = http_utils.get(
                "https://api.live.bilibili.com/xlive/web-room/v1/index/getInfoByRoom",
                params={"room_id": room_id},
                headers=header,
            )
            payload = response.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(data, dict):
                room_info = data.get("room_info") or {}
                anchor_info = (data.get("anchor_info") or {}).get("base_info") or {}
                resolved_room_id = room_info.get("room_id") or room_id
                uid = room_info.get("uid") or anchor_info.get("uid")
                uname = anchor_info.get("uname") or room_info.get("uname") or ""
                face = anchor_info.get("face") or ""
                live_status = room_info.get("live_status", 0)
                keyframe = room_info.get("keyframe") or room_info.get("cover") or ""
                title = room_info.get("title", "")
                return [
                    uid if uid else None,
                    str(resolved_room_id),
                    uname,
                    face,
                    live_status,
                    keyframe,
                    title,
                    room_info.get("cover", ""),
                ]
        except Exception:
            pass

        try:
            response = http_utils.get(
                "https://api.live.bilibili.com/room/v1/Room/room_init",
                params={"id": room_id},
                headers=header,
            )
            payload = response.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(data, dict):
                resolved_room_id = data.get("room_id") or room_id
                uid = data.get("uid")
                if uid:
                    try:
                        status_resp = http_utils.post(
                            "https://api.live.bilibili.com/room/v1/Room/get_status_info_by_uids",
                            data=json.dumps({"uids": [uid]}),
                            headers=header,
                        )
                        status_payload = status_resp.json()
                        status_data = status_payload.get("data") if isinstance(status_payload, dict) else None
                        if isinstance(status_data, dict):
                            status_info = status_data.get(str(uid)) or status_data.get(uid)
                            if isinstance(status_info, dict):
                                keyframe = status_info.get("keyframe") or status_info.get("cover") or ""
                                return [
                                    uid,
                                    str(status_info.get("room_id") or resolved_room_id),
                                    status_info.get("uname", f"UID:{uid}"),
                                    status_info.get("face", ""),
                                    status_info.get("live_status", 0),
                                    keyframe,
                                    status_info.get("title", ""),
                                    status_info.get("cover", ""),
                                ]
                    except Exception:
                        pass
                    return [uid, str(resolved_room_id), f"UID:{uid}", "", 0, "", "", ""]
        except Exception:
            pass

        uname = CollectLiverInfo._fetch_room_uname(room_id)
        if uname:
            return [1, room_id, uname, "", 0, "", "", ""]
        return None
