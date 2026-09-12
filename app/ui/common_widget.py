# -*- coding: utf-8 -*-
"""一些公用的组件"""

import threading

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QImage, QPixmap
from qfluentwidgets_pro import Slider as FluentSlider

from app.core import http_utils


class Slider(FluentSlider):
    """Fluent slider retaining the user-edit signal used by playback settings."""

    sliderValue = Signal(int)

    def __init__(self, value=100):
        super().__init__(Qt.Horizontal)
        self.setRange(0, 100)
        self.setMinimumWidth(140)
        self.setValue(value)
        self.clicked.connect(self.sliderValue)
        self.sliderMoved.connect(self.sliderValue)

    def keyPressEvent(self, event):
        previous = self.value()
        super().keyPressEvent(event)
        if self.value() != previous:
            self.sliderValue.emit(self.value())

    def wheelEvent(self, event):
        # Let the containing settings page scroll without editing the value.
        event.ignore()


# 图片下载并发信号量：卡片多时（32+ 卡片 × 头像/关键帧）若全部同时
# 下载会打满 B 站 CDN 连接与内存，限制同时最多 8 个下载，其余排队
_IMG_DOWNLOAD_SEMAPHORE = threading.Semaphore(8)


class DownloadImage(QThread):
    """下载图片（线程安全：QImage 在线程内构造，主线程转 QPixmap）

    用法：
        downloader = DownloadImage(60, 60)
        downloader.setUrl(url)
        downloader.img.connect(callback)      # 缩放后的图片
        downloader.img_origin.connect(callback)  # 原图（可选）
        downloader.start()
    """

    img = Signal(QPixmap)
    img_origin = Signal(QPixmap)
    _imgReady = Signal(QImage, int, int, bool)  # image, w, h, hasOrigin

    def __init__(self, scaleW=60, scaleH=60, keyFrame=False):
        super(DownloadImage, self).__init__()
        self.W = scaleW
        self.H = scaleH
        self.keyFrame = keyFrame
        self.url = ""
        self._imgReady.connect(self._onImageReady)

    def setUrl(self, url):
        self.url = str(url or "").strip()

    def run(self):
        if not self.url:
            return
        with _IMG_DOWNLOAD_SEMAPHORE:
            self._download()

    def _download(self):
        try:
            if self.W == 60:
                r = http_utils.get(self.url + "@100w_100h.jpg", headers=http_utils.DEFAULT_HEADERS)
            else:
                r = http_utils.get(self.url, headers=http_utils.DEFAULT_HEADERS)
            # QImage 是线程安全的，QPixmap 不是
            qimage = QImage.fromData(r.content)
            if not qimage.isNull():
                self._imgReady.emit(qimage, self.W, self.H, self.keyFrame)
        except Exception as e:
            import logging

            logging.error(str(e))

    def _onImageReady(self, qimage, w, h, hasOrigin):
        """主线程回调：拒绝空图后再转换、缩放，避免 Qt 空 Pixmap 警告。"""
        if qimage.isNull():
            return
        pixmap = QPixmap.fromImage(qimage)
        if pixmap.isNull():
            return
        if w > 0 and h > 0:
            scaled = pixmap.scaled(w, h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            if scaled.isNull():
                return
            self.img.emit(scaled)
        else:
            self.img.emit(pixmap)
        if hasOrigin:
            self.img_origin.emit(pixmap)
