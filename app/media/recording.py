"""Streaming recorder worker."""

import logging
import threading
from PySide6.QtCore import QThread, QTimer, Signal
from app.core import http_utils

header = http_utils.DEFAULT_HEADERS


class RecordThread(QThread):
    """获取直播推流并录制

    使用 bilibili_api.live.LiveRoom 获取流地址后下载到本地文件。
    """

    downloadTimer = Signal(str)
    downloadError = Signal(str)

    def __init__(self, roomID):
        super(RecordThread, self).__init__()
        self._lock = threading.Lock()
        self.roomID = roomID
        self.recordToken = False
        self.downloadToken = False
        self.downloadTime = 0  # s
        self.checkTimer = QTimer(self)
        self.checkTimer.timeout.connect(self.checkDownlods)
        self.reconnectCount = 0
        self.credential = None
        self.sessionData = ""
        self._stop_event = threading.Event()

    def setCredential(self, credential, sessionData=""):
        self.credential = credential
        self.sessionData = sessionData

    def start(self, *args, **kwargs):
        """Start a fresh recording generation after a previous stop."""
        if self.isRunning():
            return
        self._stop_event.clear()
        with self._lock:
            self.recordToken = False
        return super().start(*args, **kwargs)

    def checkDownlods(self):
        emit_time = None
        emit_error = False
        with self._lock:
            if self.downloadToken:
                self.downloadToken = False
                if not self.downloadTime % 60:  # 每分钟刷新一次
                    emit_time = "%dmin" % (self.downloadTime / 60)
                self.downloadTime += 3
            else:
                self.reconnectCount += 1
                if self.reconnectCount > 60:  # 60 x 3s = 180s重试 超时了就退出
                    emit_error = True
        if emit_time is not None:
            self.downloadTimer.emit(emit_time)
        if emit_error:
            self.downloadError.emit(self.roomID)

    def setSavePath(self, savePath):
        self.savePath = savePath

    def stopRecording(self):
        """安全停止录制（线程安全）"""
        with self._lock:
            self.recordToken = False
            self._stop_event.set()

    def run(self):
        self.reconnectCount = 0
        if self._stop_event.is_set():
            return
        try:
            from bilibili_api import live, sync
            from app.core.bili_credential import build_credential, normalize_credential_data

            cred_data = normalize_credential_data(self.credential, sessdata=self.sessionData)
            room = live.LiveRoom(int(self.roomID), credential=build_credential(cred_data, sessdata=self.sessionData))
            play_info = sync(room.get_room_play_url(screen_resolution=live.ScreenResolution.ORIGINAL))
            durl = play_info.get("durl", [])
            if not durl:
                raise RuntimeError("未获取到录制流地址")
            url = durl[0]["url"]
            if self._stop_event.is_set():
                return
            download = http_utils.get(url, stream=True, headers=header)
            if self._stop_event.is_set():
                download.close()
                return
            with self._lock:
                if self._stop_event.is_set():
                    download.close()
                    return
                self.recordToken = True
            self.downloadTime = 0
            try:
                self.cacheVideo = open(self.savePath, "wb")
            except OSError:
                # 保存路径不可写/目录不存在：录制静默失败会误导用户（状态显示"录制中"）
                logging.exception("录制失败：无法写入保存路径 %s", self.savePath)
                download.close()
                with self._lock:
                    self.recordToken = False
                self.downloadError.emit(self.roomID)
                return
            try:
                for chunk in download.iter_content(chunk_size=1024 * 1024):  # 1MB 分块，减少磁盘 IO 次数
                    with self._lock:
                        if not self.recordToken:
                            break
                    if chunk:
                        with self._lock:
                            self.downloadToken = True
                        self.cacheVideo.write(chunk)
            finally:
                self.cacheVideo.close()
                download.close()
                with self._lock:
                    was_stopped = self._stop_event.is_set()
                    self.recordToken = False
                if not was_stopped:
                    self.downloadError.emit(self.roomID)
        except Exception:
            logging.exception("下载视频到缓存失败")
            with self._lock:
                self.recordToken = False
            if not self._stop_event.is_set():
                self.downloadError.emit(self.roomID)
        finally:
            http_utils.close_session()
