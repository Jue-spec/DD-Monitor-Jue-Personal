"""Bilibili discovery workers. Emit data; never construct widgets."""

import json
import logging
from PySide6.QtCore import QThread, Signal
from bilibili_api import live_area, user, sync
from app.core.bili_credential import build_credential, normalize_credential_data
from app.core import http_utils

header = http_utils.DEFAULT_HEADERS


def _chunked(items, size):
    for index in range(0, len(items), size):
        yield items[index : index + size]


class GetHotLiver(QThread):
    """获取热门直播列表"""

    roomInfoSummary = Signal(list)
    areaLoaded = Signal(int, list)

    def __init__(self):
        super(GetHotLiver, self).__init__()
        self.credential = {}
        self._prefer_bili_api = True
        self._bili_api_disabled_logged = False

    def setCredential(self, credential):
        self.credential = normalize_credential_data(credential)

    def _fetch_area_page(self, area, page):
        fallback_requests = [
            (
                "https://api.live.bilibili.com/room/v3/area/getRoomList",
                {
                    "platform": "web",
                    "parent_area_id": area,
                    "area_id": 0,
                    "page": page,
                    "sort_type": "online",
                },
            ),
            (
                "https://api.live.bilibili.com/room/v1/Area/getListByAreaID",
                {
                    "areaId": area,
                    "page": page,
                    "sort": "online",
                },
            ),
        ]
        if self._prefer_bili_api:
            try:
                return sync(
                    live_area.get_list_by_area(
                        area,
                        page=page,
                        order="online",
                        credential=build_credential(self.credential),
                    )
                )
            except Exception as e:
                message = str(e)
                if "-352" in message or "fetch_live_area_data" in message:
                    self._prefer_bili_api = False
                    if not self._bili_api_disabled_logged:
                        logging.warning("热门列表切换到 HTTP fallback（bilibili-api 触发 -352 或分区数据缺失）")
                        self._bili_api_disabled_logged = True
                else:
                    logging.warning(f"热门列表 area={area} page={page} bilibili-api 查询失败: {e}")

        for api_url, params in fallback_requests:
            try:
                response = http_utils.get(api_url, params=params, headers=header)
                payload = response.json()
                if payload.get("code") != 0:
                    logging.warning(f"热门列表 area={area} page={page} fallback 失败: {api_url} code={payload.get('code')} message={payload.get('message')}")
                    continue

                data = payload.get("data")
                if isinstance(data, dict):
                    return data
                if isinstance(data, list):
                    return {"list": data}
            except Exception as fallback_error:
                logging.warning(f"热门列表 area={area} page={page} fallback 异常: {api_url}, err={fallback_error}")
                continue

        return {"list": []}

    def run(self):
        roomInfoSummary = []
        try:
            try:
                sync(live_area.fetch_live_area_data())
            except Exception:
                logging.exception("热门分区数据预加载失败，继续使用旧缓存")
            for page_index, area in enumerate([9, 2, 3, 6, 1]):
                if self.isInterruptionRequested():
                    return
                pageSummary = []
                for page in range(1, 6):
                    if self.isInterruptionRequested():
                        return
                    data = self._fetch_area_page(area, page)
                    room_list = (data or {}).get("list", [])
                    if not room_list:
                        break
                    for info in room_list:
                        pageSummary.append(
                            [
                                info.get("uname", ""),
                                info.get("title", ""),
                                str(info.get("roomid", "")),
                            ]
                        )
                    if self.isInterruptionRequested():
                        return
                    self.areaLoaded.emit(page_index, list(pageSummary))
                    self.msleep(100)
                roomInfoSummary.append(pageSummary)
        except Exception:
            logging.exception("热门列表加载失败")
        if not self.isInterruptionRequested():
            self.roomInfoSummary.emit(roomInfoSummary)


class GetFollows(QThread):
    """获取关注列表
    需要 cookie (SESSDATA) 才能正常工作
    """

    roomInfoSummary = Signal(list)
    roomInfoChunk = Signal(list)

    def __init__(self):
        super(GetFollows, self).__init__()
        self.uid = None
        self.sessionData = ""
        self.credential = {}

    def setUID(self, uid):
        self.uid = uid

    def setSessionData(self, sessionData):
        self.sessionData = sessionData if sessionData else ""

    def setCredential(self, credential):
        self.credential = normalize_credential_data(credential, sessdata=self.sessionData)

    @staticmethod
    def _extract_follow_ids(follow_list):
        followsIDs = set()
        for info in follow_list:
            if isinstance(info, int):
                followsIDs.add(info)
            elif isinstance(info, dict):
                mid = info.get("mid") or info.get("uid") or info.get("mid_str")
                if mid:
                    try:
                        followsIDs.add(int(mid))
                    except (TypeError, ValueError):
                        continue
        return followsIDs

    @staticmethod
    def _build_room_rows(followsIDs, room_map):
        room_rows = []
        for followID in followsIDs:
            info = room_map.get(str(followID))
            if not info:
                continue
            room_rows.append(
                [
                    info.get("uname", ""),
                    info.get("title", ""),
                    str(info.get("room_id", "")),
                    info.get("live_status", 0),
                ]
            )
        return room_rows

    def run(self):
        if not self.uid:
            self.roomInfoSummary.emit([])
            return
        followsIDs = set()
        roomIDList = []
        network_error = None
        req_headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Referer": "https://space.bilibili.com/",
        }
        cookies = {}
        if self.sessionData:
            cookies["SESSDATA"] = self.sessionData
        try:
            follow_list = sync(user.User(int(self.uid), credential=build_credential(self.credential, sessdata=self.sessionData)).get_all_followings())
            followsIDs = self._extract_follow_ids(follow_list)
        except Exception as e:
            network_error = e
            logging.exception("通过 bilibili-api-python 获取关注列表失败，回退至 HTTP API")
            try:
                for p in range(1, 11):
                    if self.isInterruptionRequested():
                        return
                    url = f"https://api.bilibili.com/x/relation/followings?vmid={self.uid}&pn={p}&ps=50&order=desc"
                    r = http_utils.get(url, headers=req_headers, cookies=cookies)
                    resp_data = r.json()
                    if resp_data.get("code") != 0:
                        logging.warning(f"关注列表获取失败: {resp_data.get('message', '未知错误')}")
                        break
                    followList = (resp_data.get("data") or {}).get("list") or []
                    if not followList:
                        break
                    followsIDs.update(self._extract_follow_ids(followList))
                    self.msleep(200)
            except Exception as e2:
                network_error = e2
                logging.exception("关注列表添加失败")

        followsIDs = list(followsIDs)
        if not followsIDs:
            if network_error is not None:
                # 请求确实失败（网络/接口错误）才算异常
                logging.error(f"获取关注列表失败（网络错误: {network_error}）— 请检查网络或代理设置")
            else:
                # 请求成功但关注数为 0（新号/取消全部关注），属正常情况
                logging.info("关注列表为空（当前账号未关注任何主播）")
            self.roomInfoSummary.emit([])
            return

        for chunk in _chunked(followsIDs, 100):
            if self.isInterruptionRequested():
                return
            try:
                response = http_utils.post(
                    "https://api.live.bilibili.com/room/v1/Room/get_status_info_by_uids",
                    data=json.dumps({"uids": chunk}),
                    headers=header,
                    cookies=cookies,
                )
                response.encoding = "utf8"
                payload = json.loads(response.text)
                if payload.get("code") != 0:
                    logging.warning(f"直播状态查询失败: {payload.get('message', '未知错误')}")
                    continue
                room_chunk = self._build_room_rows(chunk, payload.get("data", {}))
                if room_chunk:
                    roomIDList.extend(room_chunk)
                    self.roomInfoChunk.emit(room_chunk)
            except Exception:
                logging.exception("直播间状态查询失败")
            self.msleep(100)
        if not self.isInterruptionRequested():
            self.roomInfoSummary.emit(roomIDList)


class DownloadVTBList(QThread):
    """更新 VTB 信息"""

    vtbList = Signal(list)

    def __init__(self, parent=None):
        super(DownloadVTBList, self).__init__(parent)

    def run(self):
        vtbList = []
        try:
            headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/87.0.4280.141 Safari/537.36"}
            r = http_utils.get(r"https://raw.githubusercontent.com/BaoZiFly-233/DD_Monitor/master/resources/vtb.csv", headers=headers)
            # raw URL 返回纯 CSV 文本（每行: 主播名,房号,所属），
            # 旧解析按 blob 页面 HTML 行号标记 split(">")，对 raw 内容永不命中 -> 名单恒空
            for line in r.text.split("\n"):
                if self.isInterruptionRequested():
                    return
                line = line.strip()
                if not line:
                    continue
                parts = line.split(",")
                if len(parts) >= 3 and parts[1].isdigit():
                    vtbList.append("%s,%s,%s\n" % (parts[0], parts[1], parts[2]))
        except Exception:
            logging.exception("vtbs 列表获取失败")
        # 无论成功失败都发射信号：空列表让 UI 走"更新失败"并恢复按钮，
        # 避免信号永不发射导致"更新中..."按钮永久卡死且 clicked 断开
        if not self.isInterruptionRequested():
            self.vtbList.emit(vtbList)
