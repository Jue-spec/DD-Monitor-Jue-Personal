"""
DD监控室视频播放窗口 - MPV 内核版本
使用 python-mpv 库直接播放直播流 URL，无需本地 FLV 缓存下载
降低 CPU 和内存占用
"""

import sys
import time
from PySide6.QtWidgets import QApplication, QFrame, QGridLayout, QHBoxLayout, QSizePolicy, QWidget
from PySide6.QtGui import QDesktopServices, QDrag, QFont, QCursor, QColor, QLinearGradient, QPainter, QPen, QPolygonF
from PySide6.QtCore import QMimeData, QPoint, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from app.core.bili_credential import normalize_credential_data
from app.ui.title_bar import AppTitleBar, FramelessWindowBase, TITLE_BAR_HEIGHT, apply_fullscreen_style
from app.danmaku.events import DanmakuEvent
from app.danmaku.model import DanmakuEventModel
from app.media.remote import remoteThread
from app.media.stream import FetchRoomInfo, GetStreamURL, StreamResult
from app.media.stream_selection import StreamHistory, is_valid_stream_url, lower_quality
from app.media.playback_events import MpvEventTracker
from app.media.playback_health import PlaybackHealth, retry_delay_ms
from app.core.constants import DISPLAY_RATIOS
from app.danmaku.settings import DanmakuSettings
from app.ui.danmu import TextBrowser
from app.ui.drag_payload import (
    PLAYER_MIME,
    ROOM_MIME,
    decode_payload,
    set_player_payload,
)
from app.danmaku.renderer import DanmakuRenderer
from app.media.mpv_gl_widget import MpvGLWidget
from qfluentwidgets_pro import (
    BodyLabel, CaptionLabel, StrongBodyLabel, TransparentToolButton,
    FluentIcon, Icon, RoundMenu, Slider as FluentSlider,
)
from app.ui.uikit_bridge import current_color, theme_changed
from app.ui.motion import FadeVisibility
import logging
import warnings
from datetime import datetime
from app.core import http_utils
from app.media.mpv_runtime import load_mpv_module, MPV_EMBEDDED_SCRIPT_OPTIONS






header = http_utils.DEFAULT_HEADERS


class PushButton(TransparentToolButton):
    """Compact Fluent controls for the playback overlay."""

    def __init__(self, icon="", text=""):
        super(PushButton, self).__init__()
        self.setFixedSize(30, 30)
        self.setIconSize(QSize(16, 16))
        if icon:
            self.setIcon(icon)
        elif text:
            self.setText(text)


class VideoFrame(MpvGLWidget):
    """视频播放容器：MPV render API + QOpenGLWidget。"""

    def __init__(self, danmaku_renderer, parent=None):
        super(VideoFrame, self).__init__(danmaku_renderer=danmaku_renderer, parent=parent)
        self.setAcceptDrops(True)


class PlaybackPlaceholder(BodyLabel):
    """Static empty-state artwork in the UI layer, independent of the video FBO."""

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing)
            gradient = QLinearGradient(0, 0, self.width(), self.height())
            gradient.setColorAt(0, QColor(current_color("bg.elevated")))
            gradient.setColorAt(1, QColor(current_color("bg.muted")))
            painter.fillRect(self.rect(), gradient)
            if self.width() >= 140 and self.height() >= 115:
                center = QPointF(self.width() / 2, self.height() / 2 - 30)
                accent = QColor(current_color("primary"))
                accent.setAlpha(16)
                painter.setBrush(accent)
                accent.setAlpha(36)
                painter.setPen(QPen(accent, 1))
                painter.drawRoundedRect(QRectF(center.x() - 23, center.y() - 23, 46, 46), 13, 13)
                ink = QColor(current_color("text.tertiary"))
                painter.setPen(QPen(ink, 1.4))
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(QRectF(center.x() - 11, center.y() - 8, 22, 16), 3, 3)
                painter.setBrush(ink)
                painter.setPen(Qt.NoPen)
                painter.drawPolygon(QPolygonF([QPointF(center.x() - 2, center.y() - 4),
                                              QPointF(center.x() + 5, center.y()),
                                              QPointF(center.x() - 2, center.y() + 4)]))
        finally:
            painter.end()
        super().paintEvent(event)


class VideoWidget(FramelessWindowBase, QFrame):
    """
    视频播放窗口 - MPV 内核版本
    信号连接由 DD监控室.py 中的 _connectVideoWidget 完成
    """

    mutedChanged = Signal(list)
    volumeChanged = Signal(list)
    amplifyChanged = Signal(list)
    addMedia = Signal(list)
    deleteMedia = Signal(int)
    exchangeMedia = Signal(list)
    setDanmu = Signal()
    setTranslator = Signal(list)
    changeQuality = Signal(list)
    changeAudioChannel = Signal(list)
    popWindow = Signal(list)
    hideBarKey = Signal()
    fullScreenKey = Signal()
    muteExceptKey = Signal()
    closePopWindow = Signal(list)
    danmakuEvent = Signal(object)
    playbackEnded = Signal(object)

    def __init__(
        self,
        id,
        volume,
        cacheFolder,
        top=False,
        title="",
        resize=None,
        textSetting=None,
        maxCacheSize=2048000,
        saveCachePath="",
        startWithDanmu=True,
        hardwareDecode=True,
        sessionData="",
        credential=None,
        rollingSetting=None,
        danmakuBaseViewport=None,
    ):
        super(VideoWidget, self).__init__()
        if resize is None:
            resize = []
        if textSetting is None:
            textSetting = [True, 20, 2, 6, 0, "【 [ {", 10, 0, True]
        self.setAcceptDrops(True)
        self.installEventFilter(self)
        # 提前初始化：setWindowFlags/_initFrameless 会触发 moveEvent，
        # 此时 textBrowser 尚未创建，moveEvent 需能安全访问该属性
        self.textBrowser = None
        self.id = id
        self.title = ""
        self.uname = ""
        self.oldTitle = ""
        self.oldUname = ""
        self.hoverToken = False
        self.roomID = "0"
        self.liveStatus = 0
        self.liveStartTime = 0
        self.pauseToken = False
        self.quality = 250
        self.audioChannel = 0
        self.volume = volume
        self.volumeAmplify = 1.0
        self.muted = False
        self.hardwareDecode = hardwareDecode
        self.sessionData = sessionData if sessionData else ""
        self.credential = normalize_credential_data(credential, sessdata=self.sessionData)
        self.leftButtonPress = False
        self.rightButtonPress = False
        self.fullScreen = False
        self.userPause = False
        self.cacheName = ""
        self.maxCacheSize = maxCacheSize
        self.saveCachePath = saveCachePath
        self.startWithDanmu = startWithDanmu
        self.retryTimes = 0
        self._idleStreak = 0  # 连续 idle 计数，防网络波动误判
        self._mpv = None  # 延迟初始化
        self._stream_url = ""
        self._stream_candidates = []  # 候选流列表（setMedia 时填充）
        self._stream_candidate_index = -1
        self._streamHistory = StreamHistory()
        self._currentCandidate = None
        self._attemptedUrls = set()
        self._acceptedQualities = ()
        self._currentEntryId = None
        self._mpvEvents = MpvEventTracker()
        self._mpvCallbackRegistered = False
        self._ended = False
        self._recoveryAction = ""
        self._recoveryKind = "unknown"
        self._playbackHealth = PlaybackHealth()
        self._playbackSuspended = False
        self._shuttingDown = False
        self._needsStream = False
        self._streamQuality = self.quality
        self._loadedQuality = self.quality
        self._qualityPreference = self.quality
        self._streamFetchedAt = 0.0
        self._connectionMessage = ""

        # 容器设置
        self.setFrameShape(QFrame.Box)
        self.setObjectName("video")

        self.top = top
        self.name_str = f"悬浮窗{self.id}" if self.top else f"嵌入窗{self.id}"
        if top:
            self.setWindowFlags(Qt.Window)
        if top:
            # 悬浮窗统一无边框 + Fluent 标题栏（须在所有窗口标志设置后初始化）
            self._initFrameless()
            self.setTitleBar(AppTitleBar(self))
            self.titleBar.raise_()
            self.setContentsMargins(0, TITLE_BAR_HEIGHT, 0, 0)
        self.textSetting = DanmakuSettings.from_config_list(textSetting)
        self.horiPercent = DISPLAY_RATIOS[self.textSetting.horizontal_index]
        self.vertPercent = DISPLAY_RATIOS[self.textSetting.vertical_index]
        self.filters = self.textSetting.translate_filters.split(" ")
        default_rolling_setting = {
            "font_family": "Microsoft YaHei",
            "opacity": self.textSetting[1],
            "display_area": self.textSetting[3],
            "font_size": self.textSetting[6],
            "speed_percent": 85,
            "stroke_width": 30,
            "shadow_enabled": False,
            "shadow_strength": 35,
            "top_enabled": True,
            "bottom_enabled": True,
        }
        self.rollingSetting = rollingSetting if rollingSetting is not None else default_rolling_setting
        for key, value in default_rolling_setting.items():
            self.rollingSetting.setdefault(key, value)
        self.opacity = 100
        if top:
            self.setWindowFlag(Qt.WindowStaysOnTopHint)
        if title:
            if top:
                self.setWindowTitle("%s %s" % (title, id + 1 - 9))
            else:
                self.setWindowTitle("%s %s" % (title, id + 1))

        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        # ---- 弹幕机 ----
        # （textBrowser 已在 __init__ 开头初始化，供 moveEvent 等提前触发的事件安全访问）
        if not self.startWithDanmu:
            self.textSetting[0] = False
            self.textSetting[8] = False

        self.textPosDelta = QPoint(0, 0)
        self.deltaX = 0
        self.deltaY = 0
        self._danmakuBaseViewport = QSize(danmakuBaseViewport) if danmakuBaseViewport is not None else QSize()
        self._minOverlayFontSize = 18
        self._minBrowserFontSize = 10

        # ---- OpenGL 滚动弹幕渲染器 ----
        self.scrollingDanmaku = DanmakuRenderer()

        # ---- 播放器布局 ----
        self.videoFrame = VideoFrame(self.scrollingDanmaku)
        self.videoFrame.setPlaybackActive(False)
        self.videoFrame.rightClicked.connect(self.rightMouseClicked)
        self.videoFrame.leftClicked.connect(self.leftMouseClicked)
        self.videoFrame.doubleClicked.connect(self.doubleClick)
        layout.addWidget(self.videoFrame, 0, 0, 12, 12)

        self.emptyStateLabel = PlaybackPlaceholder(f"窗口 {self.id + 1}\n拖入直播间，开始观看")
        self.emptyStateLabel.setAlignment(Qt.AlignCenter)
        self.emptyStateLabel.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.emptyStateLabel.setFont(QFont("Microsoft YaHei", 10))
        layout.addWidget(self.emptyStateLabel, 0, 0, 12, 12)

        self.dropHintLabel = StrongBodyLabel(f"释放到窗口 {self.id + 1}")
        self.dropHintLabel.setAlignment(Qt.AlignCenter)
        self.dropHintLabel.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.dropHintLabel.setFont(QFont("Microsoft YaHei UI", 10, QFont.DemiBold))
        self.dropHintLabel.hide()
        layout.addWidget(self.dropHintLabel, 4, 3, 4, 6)

        # 直播间标题
        self.topLabel = StrongBodyLabel()
        self.topLabel.setFixedHeight(30)
        self.topLabel.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.topLabel.setObjectName("frame")
        layout.addWidget(self.topLabel, 0, 0, 1, 12)
        self.topLabel.hide()

        # 控制栏
        self.frame = QWidget()
        self.frame.setObjectName("frame")
        self.frame.setFixedHeight(50)
        self.frame.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        frameLayout = QHBoxLayout(self.frame)
        frameLayout.setContentsMargins(6, 0, 6, 0)
        frameLayout.setSpacing(4)
        layout.addWidget(self.frame, 11, 0, 1, 12)
        self.frame.hide()
        self._title_transition = FadeVisibility(self.topLabel)
        self._controls_transition = FadeVisibility(self.frame)
        self._controls_keep_until = 0.0
        self._controls_hide_timer = QTimer(self)
        self._controls_hide_timer.setSingleShot(True)
        self._controls_hide_timer.timeout.connect(self._hideControlsIfNeeded)

        self.titleLabel = CaptionLabel()
        self.titleLabel.setMaximumWidth(135)
        self.titleLabel.setStyleSheet("background-color:#00000000")
        self.setTitle()
        frameLayout.addWidget(self.titleLabel)
        self.timestampLabel = CaptionLabel()
        self.timestampLabel.setMaximumWidth(100)
        self.timestampLabel.setStyleSheet("background-color:#00000000")
        self.timestampLabel.setText("0:00:00")
        frameLayout.addWidget(self.timestampLabel)
        self.play = PushButton(Icon(FluentIcon.PAUSE))
        # clicked 信号带 checked 参数，用 lambda 显式忽略，避免误传 force
        self.play.clicked.connect(lambda: self.mediaPlay())
        frameLayout.addWidget(self.play)
        self.reload = PushButton(Icon(FluentIcon.SYNC))
        self.reload.clicked.connect(lambda: self.mediaReload())
        frameLayout.addWidget(self.reload)
        self.volumeButton = PushButton(Icon(FluentIcon.VOLUME))
        self.volumeButton.clicked.connect(lambda: self.mediaMute())
        frameLayout.addWidget(self.volumeButton)
        self.slider = FluentSlider(Qt.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setFixedWidth(112)
        self.slider.setValue(self.volume)
        self.slider.valueChanged.connect(self.setVolume)
        frameLayout.addWidget(self.slider)
        self.danmuButton = PushButton(Icon(FluentIcon.CHAT))
        self.danmuButton.clicked.connect(lambda: self.cycleDanmuDisplayMode())
        frameLayout.addWidget(self.danmuButton)
        self.danmuDensityLabel = CaptionLabel("")
        self.danmuDensityLabel.setFixedWidth(32)
        self.danmuDensityLabel.setAlignment(Qt.AlignCenter)
        self.danmuDensityLabel.setStyleSheet("color:#aaa;font-size:10px;background:transparent")
        frameLayout.addWidget(self.danmuDensityLabel)
        self.stop = PushButton(Icon(FluentIcon.CANCEL))
        self.stop.clicked.connect(lambda: self._mediaStop())
        frameLayout.addWidget(self.stop)
        for control_button in (self.play, self.reload, self.volumeButton, self.danmuButton, self.stop):
            control_button.pressed.connect(self._onControlInteracted)
            control_button.clicked.connect(self._onControlInteracted)
        self.play.setToolTip("播放 / 暂停")
        self.reload.setToolTip("重新连接直播")
        self.volumeButton.setToolTip("静音 / 恢复声音")
        self.stop.setToolTip("停止播放")
        self.slider.setToolTip("播放音量")

        # ---- IO 线程 ----
        self.getMediaURL = GetStreamURL(self.sessionData)
        self.getMediaURL.credential = self.credential
        self.getMediaURL.streamUrl.connect(self.setMedia)
        self.getMediaURL.downloadError.connect(self._onStreamFailure)
        self.getMediaURL.finished.connect(self._onStreamFetchFinished)
        # 线程运行中收到新房间请求时置位，线程结束由 finished 回调补发
        self._streamFetchPending = False

        self.fetchRoomInfo = FetchRoomInfo()
        self.fetchRoomInfo.roomInfo.connect(self._onRoomInfo)
        self.fetchRoomInfo.finished.connect(self._onRoomInfoFetchFinished)
        self._roomInfoPending = False

        self.danmakuModel = DanmakuEventModel(self, max_events=500)
        self._danmakuHistoryRoomId = str(self.roomID)
        self.danmu = remoteThread(self.roomID, self.sessionData)
        self._danmuConnectionState = None
        self.danmu.stateChanged.connect(self._onDanmuStateChanged)
        self.danmu.historyLoaded.connect(self._onDanmuHistoryLoaded)
        self._danmuPendingRestart = False
        self._danmuConnectionSerial = 0
        self._activeDanmuConnectionId = 0
        self.danmu.finished.connect(self._onDanmuFinished)

        # ---- 定时器 ----
        # moveTimer: 按需启动，位置稳定后自动停止（避免 32 窗口空转）
        self.moveTimer = QTimer(self)
        self.moveTimer.timeout.connect(self.initTextPos)
        self.moveTimer.setSingleShot(False)
        self.moveTimer.setInterval(50)

        self.checkPlaying = QTimer(self)
        self.checkPlaying.timeout.connect(self.checkPlayStatus)
        self._recoveryTimer = QTimer(self)
        self._recoveryTimer.setSingleShot(True)
        self._recoveryTimer.timeout.connect(self._retryPlayback)
        self.playbackEnded.connect(self._onPlaybackEnded, Qt.QueuedConnection)
        self._roomPollTimer = QTimer(self)
        self._roomPollTimer.setInterval(30000 + self.id * 73)
        self._roomPollTimer.timeout.connect(self._pollRoomInfo)

        if resize:
            self.resize(resize[0], resize[1])
        logging.info(f"{self.name_str} MPV 播放器构造完毕, 置顶?: {self.top}, 启用弹幕?: {self.startWithDanmu}")

        self.refreshTimeStampTimer = QTimer(self)
        self.refreshTimeStampTimer.timeout.connect(self.refreshTimeStamp)
        self.refreshTimeStampTimer.setInterval(1000)

        self._danmuDensityTimer = QTimer(self)
        self._danmuDensityTimer.timeout.connect(self._updateDanmuDensity)
        self._danmuDensityTimer.setInterval(1000)

        # resize 防抖：拖动窗口时 resizeEvent 高频触发，应用弹幕设置很重，
        # 合并为停止拖动后 100ms 一次性应用，避免拖动卡顿
        self._resize_debounce = QTimer(self)
        self._resize_debounce.setSingleShot(True)
        self._resize_debounce.setInterval(100)
        self._resize_debounce.timeout.connect(self._onResizeDebounced)

        # 控制条 / 标题栏背景色取自 UIKit 令牌，并随全局明暗主题刷新
        self._applyThemeColors()
        theme_changed().connect(self._applyThemeColors)

    def _applyThemeColors(self, dark=None):
        """按当前主题刷新控制条、标题栏与空状态颜色。"""
        bg = current_color("bg.elevated")
        self.setStyleSheet(f"#video{{border:1px solid {current_color('border')};}}")
        self.topLabel.setStyleSheet(f"background-color:{bg}")
        self.frame.setStyleSheet(f"background-color:{bg}")
        self.emptyStateLabel.setStyleSheet(
            f"background-color:transparent;color:{current_color('text.secondary')};padding-top:54px;"
        )
        self.dropHintLabel.setStyleSheet(
            f"color:{current_color('on.primary')};"
            f"background-color:{current_color('primary')};"
            "border-radius:6px;padding:8px 12px;"
        )

    def _updateEmptyState(self):
        if self.roomID in ("", "0"):
            self.emptyStateLabel.setText(f"窗口 {self.id + 1}\n拖入直播间，开始观看")
        elif self._connectionMessage:
            self.emptyStateLabel.setText(self._connectionMessage)
        self.emptyStateLabel.setVisible(not self._stream_url)

    def ensureTextBrowser(self):
        if self.textBrowser is not None:
            return self.textBrowser

        self.textBrowser = TextBrowser(self, event_model=self.danmakuModel)
        self.textBrowser.closeSignal.connect(self.closeDanmu)
        self.textBrowser.moveSignal.connect(self.moveTextBrowser)
        self.textBrowser.optionWidgetCreated.connect(self._wireTextBrowserOptions)
        self.textBrowser.sizeResetRequested.connect(self.applyDanmuSettings)

        self.applyDanmuSettings()
        if not self.textSetting[0]:
            self.textBrowser.hide()
        self.moveTextBrowser()
        return self.textBrowser

    def _wireTextBrowserOptions(self, option_widget):
        option_widget.opacitySlider.setValue(self.textSetting[1])
        option_widget.horizontalCombobox.setCurrentIndex(self.textSetting[2])
        option_widget.verticalCombobox.setCurrentIndex(self.textSetting[3])
        option_widget.translateCombobox.setCurrentIndex(self.textSetting[4])
        option_widget.translateFitler.setText(self.textSetting[5])
        option_widget.fontSizeCombox.setCurrentIndex(self.textSetting[6])
        option_widget.showEnterRoom.setCurrentIndex(self.textSetting[7])

        option_widget.opacitySlider.sliderValue.connect(self.setDanmuOpacity)
        option_widget.horizontalCombobox.currentIndexChanged.connect(self.setHorizontalPercent)
        option_widget.verticalCombobox.currentIndexChanged.connect(self.setVerticalPercent)
        option_widget.translateCombobox.currentIndexChanged.connect(self.setTranslateBrowser)
        option_widget.translateFitler.textChanged.connect(self.setTranslateFilter)
        option_widget.fontSizeCombox.currentIndexChanged.connect(self.setFontSize)
        option_widget.showEnterRoom.currentIndexChanged.connect(self.setMsgsBrowser)

    def applyDanmuSettings(self):
        browser_opacity = max(self.textSetting[1], 7)
        rolling_opacity = max(int(self.rollingSetting.get("opacity", browser_opacity)), 7)
        browser_font_size, overlay_font_size = self._resolveDanmakuFontSizes()
        rolling_enabled = self.isRollingDanmuEnabled()
        self.scrollingDanmaku.setEnabled(rolling_enabled)
        self.scrollingDanmaku.setOpacity(rolling_opacity / 100.0)
        self.scrollingDanmaku.setFontFamily(str(self.rollingSetting.get("font_family", "Microsoft YaHei")))
        self.scrollingDanmaku.setFontSize(overlay_font_size)
        self.scrollingDanmaku.setDisplayArea(self._rollingDisplayRatio())
        self.scrollingDanmaku.setDenseLevel(0)
        self.scrollingDanmaku.setSpeedFactor(self._rollingSpeedFactor())
        self.scrollingDanmaku.setStrokeWidth(self._rollingStrokeWidth())
        self.scrollingDanmaku.setShadowEnabled(bool(self.rollingSetting.get("shadow_enabled", False)))
        self.scrollingDanmaku.setShadowStrength(int(self.rollingSetting.get("shadow_strength", 35)))
        self.scrollingDanmaku.setTopEnabled(bool(self.rollingSetting.get("top_enabled", True)))
        self.scrollingDanmaku.setBottomEnabled(bool(self.rollingSetting.get("bottom_enabled", True)))
        # 弹幕帧率
        fps = int(self.rollingSetting.get("fps", 60))
        self.videoFrame.setDanmakuInterval(fps)
        self.videoFrame.update()
        self._updateDanmuButtonState()
        # 仅启用滚动弹幕时才跑密度定时器（_updateDanmuDensity 内部自停）
        if self.isRollingDanmuEnabled():
            self._danmuDensityTimer.start()

        if self.textBrowser is None:
            return

        self.textBrowser.setPanelOpacity(browser_opacity / 100.0)
        self.textBrowser.setFontSize(browser_font_size)
        self.textBrowser.setTranslationRules(self.filters)
        self.textBrowser.setDisplayFilters(self.textSetting[4], self.textSetting[7])
        if self._danmuConnectionState is not None:
            self.textBrowser.setConnectionState(self._danmuConnectionState)
        self.textBrowser.setRuntimeMetrics(self.scrollingDanmaku.metrics())
        self.textBrowser.setSuggestedSize(self.width() * self.horiPercent, self.height() * self.vertPercent)

    def _rollingSpeedFactor(self):
        return max(0.5, min(int(self.rollingSetting.get("speed_percent", 85)) / 100.0, 2.0))

    def _rollingStrokeWidth(self):
        return max(0.0, min(int(self.rollingSetting.get("stroke_width", 30)) / 10.0, 8.0))

    def _resolveDanmakuFontSizes(self):
        browser_base_size = int(self.textSetting[6]) + 5
        rolling_base_size = int(self.rollingSetting.get("font_size", self.textSetting[6])) + 5
        overlay_base_size = max(24, int(rolling_base_size * 2.2))
        scale = self._resolveDanmakuScale()
        # The chat window is a reading surface, independent of video tile size.
        # Video text scales more gently so medium tiles retain readable glyphs.
        browser_font_size = max(self._minBrowserFontSize, browser_base_size)
        overlay_font_size = max(self._minOverlayFontSize, int(round(overlay_base_size * scale ** 0.5)))
        overlay_font_size = min(overlay_font_size, overlay_base_size)
        return browser_font_size, overlay_font_size

    def _resolveDanmakuScale(self):
        current_width = max(self.videoFrame.width(), 0)
        current_height = max(self.videoFrame.height(), 0)
        if current_width <= 0 or current_height <= 0:
            return 1.0

        if self._danmakuBaseViewport.isEmpty():
            self._danmakuBaseViewport = QSize(current_width, current_height)
            return 1.0

        base_width = max(self._danmakuBaseViewport.width(), 1)
        base_height = max(self._danmakuBaseViewport.height(), 1)
        width_scale = current_width / base_width
        height_scale = current_height / base_height
        return min(width_scale, height_scale, 1.0)

    def setDanmakuBaseViewport(self, viewport_size):
        self._danmakuBaseViewport = QSize(viewport_size)
        self.applyDanmuSettings()

    def isBrowserDanmuEnabled(self):
        return bool(self.textSetting[0])

    def isRollingDanmuEnabled(self):
        return bool(self.textSetting[8])

    def _rollingDisplayRatio(self):
        index = int(self.rollingSetting.get("display_area", self.textSetting[3]))
        index = max(0, min(index, 9))
        return DISPLAY_RATIOS[index]

    def _currentDanmuDisplayMode(self):
        browser_enabled = self.isBrowserDanmuEnabled()
        rolling_enabled = self.isRollingDanmuEnabled()
        if browser_enabled and rolling_enabled:
            return 0
        if browser_enabled:
            return 1
        return 2

    def _updateDanmuButtonState(self):
        state_text = ["弹幕：全开", "弹幕：仅弹幕机", "弹幕：全关"][self._currentDanmuDisplayMode()]
        self.danmuButton.setToolTip(state_text)

    def _updateDanmuDensity(self):
        """更新弹幕密度指示"""
        if self.isRollingDanmuEnabled():
            count = self.scrollingDanmaku.activeCount()
            if count > 0:
                self.danmuDensityLabel.setText(str(count))
                if count > 30:
                    self.danmuDensityLabel.setStyleSheet("color:#e74c3c;font-size:10px;background:transparent")
                elif count > 15:
                    self.danmuDensityLabel.setStyleSheet("color:#f39c12;font-size:10px;background:transparent")
                else:
                    self.danmuDensityLabel.setStyleSheet("color:#aaa;font-size:10px;background:transparent")
            else:
                self.danmuDensityLabel.setText("")
        else:
            self.danmuDensityLabel.setText("")
            self._danmuDensityTimer.stop()
        if self.textBrowser is not None:
            self.textBrowser.setRuntimeMetrics(self.scrollingDanmaku.metrics())

    def _applyDanmuDisplayState(self, browser_enabled, rolling_enabled, restart_thread=False):
        self.textSetting[0] = bool(browser_enabled)
        self.textSetting[8] = bool(rolling_enabled)
        self.startWithDanmu = self.textSetting[0] or self.textSetting[8]

        if self.textSetting[0]:
            self.showTextBrowser()
        else:
            self.hideTextBrowser()

        if not self.textSetting[8]:
            self.scrollingDanmaku.reset()

        if not self.startWithDanmu:
            self.stopDanmu()
        elif restart_thread and self.roomID != "0":
            self._restartDanmu()

        self.applyDanmuSettings()
        self._onControlInteracted()
        self.setDanmu.emit()

    def cycleDanmuDisplayMode(self):
        next_mode = (self._currentDanmuDisplayMode() + 1) % 3
        if next_mode == 0:
            self._applyDanmuDisplayState(True, True, restart_thread=True)
        elif next_mode == 1:
            self._applyDanmuDisplayState(True, False, restart_thread=True)
        else:
            self._applyDanmuDisplayState(False, False)

    def setRollingDanmuOpacity(self, value, emit_signal=True):
        self.rollingSetting["opacity"] = max(7, int(value))
        self.applyDanmuSettings()
        if emit_signal:
            self.setDanmu.emit()

    def setRollingDanmuDisplayArea(self, index, emit_signal=True):
        self.rollingSetting["display_area"] = max(0, min(int(index), 9))
        self.applyDanmuSettings()
        if emit_signal:
            self.setDanmu.emit()

    def setRollingDanmuFontSize(self, index, emit_signal=True):
        self.rollingSetting["font_size"] = max(0, min(int(index), 20))
        self.applyDanmuSettings()
        if emit_signal:
            self.setDanmu.emit()

    def setRollingDanmuFontFamily(self, family, emit_signal=True):
        self.rollingSetting["font_family"] = str(family).strip() or "Microsoft YaHei"
        self.applyDanmuSettings()
        if emit_signal:
            self.setDanmu.emit()

    def setRollingDanmuSpeed(self, value, emit_signal=True):
        self.rollingSetting["speed_percent"] = max(50, min(int(value), 200))
        self.applyDanmuSettings()
        if emit_signal:
            self.setDanmu.emit()

    def setRollingDanmuStrokeWidth(self, value, emit_signal=True):
        self.rollingSetting["stroke_width"] = max(0, min(int(value), 60))
        self.applyDanmuSettings()
        if emit_signal:
            self.setDanmu.emit()

    def setRollingDanmuShadowEnabled(self, enabled, emit_signal=True):
        self.rollingSetting["shadow_enabled"] = bool(enabled)
        self.applyDanmuSettings()
        if emit_signal:
            self.setDanmu.emit()

    def setRollingDanmuShadowStrength(self, value, emit_signal=True):
        self.rollingSetting["shadow_strength"] = max(0, min(int(value), 100))
        self.applyDanmuSettings()
        if emit_signal:
            self.setDanmu.emit()

    def setRollingDanmuTopEnabled(self, enabled, emit_signal=True):
        self.rollingSetting["top_enabled"] = bool(enabled)
        self.applyDanmuSettings()
        if emit_signal:
            self.setDanmu.emit()

    def setRollingDanmuBottomEnabled(self, enabled, emit_signal=True):
        self.rollingSetting["bottom_enabled"] = bool(enabled)
        self.applyDanmuSettings()
        if emit_signal:
            self.setDanmu.emit()

    def showTextBrowser(self):
        if not self.isBrowserDanmuEnabled():
            return
        self.ensureTextBrowser().show()

    def hideTextBrowser(self):
        if self.textBrowser is not None:
            self.textBrowser.hide()

    def applyCredentialContext(self, sessionData=None, credential=None):
        """统一同步播放器、取流线程和弹幕线程的登录态。"""
        session_changed = False
        if sessionData is not None:
            sessionData = sessionData if sessionData else ""
            session_changed = sessionData != self.sessionData
            self.sessionData = sessionData
        base_credential = self.credential if credential is None else credential
        self.credential = normalize_credential_data(base_credential, sessdata=self.sessionData)
        self.getMediaURL.sessionData = self.sessionData
        self.getMediaURL.credential = self.credential
        # 登录态变化时重启连接；运行中 worker 的配置保持不可变。
        if session_changed and self.danmu.isRunning():
            self._restartDanmu()

    # ==== MPV 播放器管理 ====

    def _init_mpv(self):
        """延迟初始化 MPV 播放器 - 仅在需要播放时创建"""
        if self._mpv is not None:
            return
        mpv_module = load_mpv_module()
        if mpv_module is None:
            logging.error("无法初始化 MPV: python-mpv 未安装或 libmpv 未找到")
            return
        try:
            hwdec_mode = "auto-copy" if self.hardwareDecode else "no"
            self._mpv = mpv_module.MPV(
                vo="libmpv",
                input_cursor="no",
                input_default_bindings="no",
                osd_level=0,
                keep_open="yes",
                keep_open_pause=False,
                idle="yes",
                osc="no",
                ytdl=False,
                **MPV_EMBEDDED_SCRIPT_OPTIONS,
                # http-header-fields is comma-delimited; the browser UA itself
                # contains a comma. Dedicated options preserve it verbatim.
                user_agent=header["User-Agent"],
                referrer="https://live.bilibili.com/",
                hwdec=hwdec_mode,
                # Copy-back decoding does not require GPU/GL texture interop.
                # Let mpv fall back to software for unsupported codec/device pairs.
                gpu_hwdec_interop="no",
                volume=self.volume,
                audio_channels="stereo" if self.audioChannel == 5 else "auto-safe",
                cache="yes",
                demuxer_max_bytes="50MiB",
                demuxer_max_back_bytes="20MiB",
                network_timeout=10,
                loglevel="warn",
                # libmpv normally submits frames early then waits inside render().
                # Schedule them at presentation time so Qt's GUI never sleeps there.
                video_timing_offset=0,
            )
            logging.info(f"{self.name_str} MPV 实例已创建")
            self._mpv.observe_property("hwdec-current", self._onHardwareDecodeChanged)
            self._mpv.register_event_callback(self._onMpvEvent)
            self._mpvCallbackRegistered = True
            self.videoFrame.setPlayer(self._mpv)
            self.applyDanmuSettings()
        except Exception as e:
            logging.exception("%s MPV 初始化失败: %s", self.name_str, e)
            self._mpv = None

    def setHardwareDecode(self, enabled):
        """Apply the preference to an existing core as well as future players."""
        self.hardwareDecode = bool(enabled)
        if self._mpv is not None:
            self._mpv.hwdec = "auto-copy" if self.hardwareDecode else "no"

    def _onHardwareDecodeChanged(self, _property, mode):
        if mode is not None:
            logging.info("%s 解码状态: requested=%s active=%s", self.name_str,
                         "auto-copy" if self.hardwareDecode else "no", mode)

    def _onMpvEvent(self, event):
        """The mpv event thread only copies data; recovery runs on the GUI thread."""
        result = self._mpvEvents.feed(event)
        if result is not None and not self._shuttingDown:
            self.playbackEnded.emit(result)

    def _onPlaybackEnded(self, event):
        if (self._shuttingDown or event.entry_id != self._currentEntryId
                or self._currentCandidate is None or self._ended):
            return
        self._ended = True
        logging.info("%s 播放结束: reason=%s error=%s kind=%s", self.name_str,
                     event.reason, event.error_code, event.kind)
        if event.kind == "output":
            self._recoveryTimer.stop()
            self._recoveryAction = ""
            self.checkPlaying.stop()
            self._setConnectionMessage("音视频输出设备初始化失败，请检查设备后重新连接")
            return
        self._streamHistory.mark_failed(self._currentCandidate, event.kind)
        # Preserve a terminal failure received during a pause for explicit resume.
        self._needsStream = True
        self._scheduleRecovery(event.kind, use_candidates=True)

    def copyPlaybackSettingsFrom(self, source):
        """Transfer user settings without copying native handles or amplified volume."""
        self.quality = source.quality
        self.set_audio_channel(source.audioChannel)
        self.volumeAmplify = source.volumeAmplify
        self.textSetting = DanmakuSettings.from_config_list(source.textSetting.to_config_list())
        self.rollingSetting = dict(source.rollingSetting)
        self.setHardwareDecode(source.hardwareDecode)
        self.mediaMute(2 if source.muted else 1, emit=False)
        self.setVolume(source.volume)
        self.applyDanmuSettings()

    def get_volume(self):
        """获取当前音量"""
        if self._mpv:
            try:
                return int(self._mpv.volume or 0)
            except Exception as e:
                logging.debug("%s get_volume 失败: %s", self.name_str, e)
                return 0
        return 0

    def set_volume_direct(self, value):
        """直接设置音量（给 DD监控室.py 全局音量调用）"""
        if self._mpv:
            try:
                self._mpv.volume = int(value)
                return True
            except Exception as e:
                logging.debug("%s set_volume 失败: %s", self.name_str, e)
                return False
        return False

    def set_audio_channel(self, channel):
        """Keep the legacy numeric config while applying real mpv channel modes."""
        self.audioChannel = 5 if channel == 5 else 0
        if self._mpv is not None:
            self._mpv.audio_channels = "stereo" if self.audioChannel == 5 else "auto-safe"

    # ==== 播放状态检测 ====

    def _mayRecover(self):
        return (not self._shuttingDown and self.roomID not in ("", "0")
                and not self.userPause and not self._playbackSuspended)

    def _setConnectionMessage(self, text):
        self._connectionMessage = text
        self.reload.setToolTip(text or "重新连接直播")
        if not self._stream_url and self.roomID not in ("", "0"):
            self.emptyStateLabel.setText(text or "正在连接直播…")
            self.emptyStateLabel.show()
        self._updateTitleLabels()

    def checkPlayStatus(self):
        if not self._mayRecover() or not self._mpv or not self._stream_url or self._ended:
            return
        try:
            now = time.monotonic()
            previous_progress = self._playbackHealth.progress_at
            expect_video = (self.quality >= 0 and self.videoFrame.isVisible()
                            and self.videoFrame.frameProgressAvailable
                            and not self.videoFrame._render_suspended
                            and any(track.get("type") == "video" and track.get("selected")
                                    for track in (self._mpv.track_list or [])))
            state = self._playbackHealth.observe(
                now, self._mpv.time_pos,
                eof=bool(self._mpv.eof_reached), idle=bool(self._mpv.idle_active),
                video_frame=self.videoFrame.videoFrameSerial, expect_video=expect_video,
            )
            if self._playbackHealth.position is not None:
                self.emptyStateLabel.hide()
            if (self._playbackHealth.progress_at > previous_progress and self._recoveryTimer.isActive()
                    and self._loadedQuality == self._streamQuality
                    and (not expect_video or (self._playbackHealth.video_started
                                              and now - self._playbackHealth.video_progress_at <= 2.5))):
                self._recoveryTimer.stop()
                self._recoveryAction = ""
                self._needsStream = False
                self._setConnectionMessage("播放已恢复，正在观察线路")
            if state == "healthy":
                self._streamHistory.mark_good(self._currentCandidate)
                if self._loadedQuality == self._streamQuality:
                    self.retryTimes = 0
                    self._recoveryTimer.stop()
                    self._recoveryAction = ""
                    self._setConnectionMessage("播放稳定")
            elif state in ("stalled", "video_stalled") and not self._recoveryTimer.isActive():
                if self.getMediaURL.isRunning() or self.fetchRoomInfo.isRunning():
                    return
                kind = "media" if state == "video_stalled" else "unknown"
                self._streamHistory.mark_failed(self._currentCandidate, kind)
                self._scheduleRecovery(kind, use_candidates=True)
        except Exception as error:
            logging.warning("%s 播放状态读取失败: %s", self.name_str, type(error).__name__)
            self._scheduleRecovery()

    def _scheduleRecovery(self, kind="unknown", *, use_candidates=False):
        if not self._mayRecover() or self._recoveryTimer.isActive():
            return
        self.retryTimes += 1
        self._needsStream = True
        self._recoveryAction = "candidates" if use_candidates else "refresh"
        self._recoveryKind = kind
        delay = retry_delay_ms(self.retryTimes, self.id)
        self._setConnectionMessage(f"连接中断，{(delay + 999) // 1000} 秒后重试")
        self._recoveryTimer.start(delay)

    def _retryPlayback(self):
        if not self._mayRecover():
            return
        action, self._recoveryAction = self._recoveryAction, ""
        # Renew signed addresses after a minute. Access failures get fresh API
        # results immediately; a codec failure instead tries another stream type.
        if (action == "candidates" and self._recoveryKind != "access"
                and time.monotonic() - self._streamFetchedAt < 60
                and self._tryPlayNextStreamCandidate()):
            return
        actual = self._currentCandidate.quality if self._currentCandidate is not None else None
        current = min(self._streamQuality, actual) if actual is not None and self._streamQuality > 0 else self._streamQuality
        lower = self._nextLowerQuality(current)
        if self.retryTimes >= 4 and lower != current:
            self._streamQuality = lower
            self._setConnectionMessage("网络不稳定，正在尝试较低画质")
        self._needsStream = True
        self.setTitle()

    def _pollRoomInfo(self):
        if self._mayRecover() and not self._recoveryTimer.isActive():
            self.setTitle()

    def _onStreamFailure(self, failure):
        if (self._shuttingDown or failure.request_id != self.getMediaURL._request_id
                or failure.room_id != str(self.roomID) or failure.requested_quality != self._streamQuality):
            return
        self._needsStream = True
        if failure.offline:
            self._setRoomOffline()
        else:
            self._scheduleRecovery()

    def _nextLowerQuality(self, current):
        return lower_quality(current, self._acceptedQualities)

    def refreshTimeStamp(self):
        if self.liveStartTime:
            duration = time.time() - self.liveStartTime
            h, m = divmod(duration, 3600)
            m, s = divmod(m, 60)
            self.timestampLabel.setText("%01d:%02d:%02d" % (h, m, s))

    def _playStreamCandidate(self, index):
        if not self._mpv or not 0 <= index < len(self._stream_candidates):
            return False
        candidate = self._stream_candidates[index]
        if not is_valid_stream_url(candidate.url):
            return False
        self._stream_candidate_index = index
        self._currentEntryId = None
        self._attemptedUrls.add(candidate.url)
        try:
            # Apply intent before loadfile: a late audio result must not play a
            # brief burst before pause/track selection reaches the new file.
            self._mpv.pause = self.userPause or self._playbackSuspended
            self._mpv.vid = "no" if self.quality < 0 else "auto"
            loaded = self._mpv.command("loadfile", candidate.url, "replace")
            if isinstance(loaded, dict):
                self._currentEntryId = loaded.get("playlist_entry_id")
            self._currentCandidate = candidate
            self._applyVolume()
            self._stream_url = self.cacheName = candidate.url
            self._loadedQuality = self._streamQuality
            self._ended = False
            self._recoveryAction = ""
            self._playbackHealth.reset(time.monotonic(), self.videoFrame.videoFrameSerial)
            self.videoFrame.setPlaybackActive(True)
            self._needsStream = False
            self._recoveryTimer.stop()
            self.checkPlaying.start(1000)
            self.refreshTimeStampTimer.start()
            self.play.setIcon(Icon(FluentIcon.PLAY if self._mpv.pause else FluentIcon.PAUSE))
            self._setConnectionMessage("已暂停" if self._mpv.pause else "正在缓冲…")
            return True
        except Exception as error:
            self._streamHistory.mark_failed(candidate, "unknown")
            logging.warning("%s CDN %s 加载失败: %s", self.name_str,
                            candidate.host, type(error).__name__)
            return False

    def _tryPlayNextStreamCandidate(self, max_tries=1):
        candidates = self._streamHistory.rank(self._stream_candidates, self._streamQuality,
                                             exclude_urls=self._attemptedUrls)
        for candidate in candidates[:max_tries]:
            if self._playStreamCandidate(self._stream_candidates.index(candidate)):
                return True
        return False

    # ==== 弹幕机设置 ====

    def initTextPos(self):
        if self.textBrowser is None:
            self.moveTimer.stop()
            return
        videoPos = self.mapToGlobal(self.videoFrame.pos())
        # 保留用户拖动过的偏移：moveEvent 用 videoPos + textPosDelta 跟随主窗口，
        # 此处若直接 move(videoPos) 会把弹幕机吸回视频左上角，与 moveEvent 矛盾
        target = videoPos + self.textPosDelta
        if self.textBrowser.pos() != target:
            self.textBrowser.move(target)
        else:
            self.moveTimer.stop()

    def setDanmuOpacity(self, value):
        if value < 7:
            value = 7
        self.textSetting[1] = value
        self.applyDanmuSettings()
        self.setDanmu.emit()

    def setHorizontalPercent(self, index):
        self.textSetting[2] = index
        self.horiPercent = DISPLAY_RATIOS[index]
        self.applyDanmuSettings()
        self.setDanmu.emit()

    def setVerticalPercent(self, index):
        self.textSetting[3] = index
        self.vertPercent = DISPLAY_RATIOS[index]
        self.applyDanmuSettings()
        self.setDanmu.emit()

    def setTranslateBrowser(self, index):
        self.textSetting[4] = index
        self.applyDanmuSettings()
        self.setDanmu.emit()

    def setMsgsBrowser(self, index):
        self.textSetting[7] = index
        self.applyDanmuSettings()
        self.setDanmu.emit()

    def setTranslateFilter(self, filterWords):
        self.textSetting[5] = filterWords
        self.filters = filterWords.split(" ")
        if self.textBrowser is not None:
            self.textBrowser.setTranslationRules(self.filters)
        self.setDanmu.emit()

    def setFontSize(self, index):
        self.textSetting[6] = index
        self.applyDanmuSettings()
        self.setDanmu.emit()

    def nativeEvent(self, eventType, message):
        """嵌入式播放器不处理无边框顶层窗口的原生消息。"""
        if getattr(self, "top", False):
            # Windows 的 FramelessWindowBase 只有在 _initFrameless() 完成后
            # 才具备 windowEffect；其他平台没有这个 Windows 专属属性。
            can_use_frameless_handler = sys.platform != "win32" or hasattr(self, "windowEffect")
            handler = getattr(FramelessWindowBase, "nativeEvent", None)
            if can_use_frameless_handler and handler is not None:
                return handler(self, eventType, message)
        return QFrame.nativeEvent(self, eventType, message)

    def resizeEvent(self, QEvent):
        if self.top and hasattr(self, "titleBar"):
            super().resizeEvent(QEvent)
        else:
            QFrame.resizeEvent(self, QEvent)
        if not hasattr(self, "_resize_debounce"):
            return  # Qt can resize during construction, before controls exist.
        self._updateControlLayout()
        if self.textBrowser is not None:
            self.moveTextBrowser()
            if not self.moveTimer.isActive():
                self.moveTimer.start()
        if not self._resize_debounce.isActive():
            self._resize_debounce.start()

    def _updateControlLayout(self):
        width = self.width()
        self.titleLabel.setVisible(width >= 520)
        self.timestampLabel.setVisible(width >= 420)
        self.slider.setVisible(width >= 340)
        self.danmuDensityLabel.setVisible(width >= 380)
        self.reload.setVisible(width >= 230)
        self.stop.setVisible(width >= 190)
        # Core playback, mute and danmaku controls stay reachable in small tiles.
        self.play.show()
        self.volumeButton.show()
        self.danmuButton.show()

    def _onResizeDebounced(self):
        """resize 停止后应用弹幕设置（防抖）"""
        try:
            self.applyDanmuSettings()
            self.videoFrame.update()
        except Exception:
            pass

    def moveEvent(self, QMoveEvent):
        if self.textBrowser is None:
            return
        videoPos = self.mapToGlobal(self.videoFrame.pos())
        self.textBrowser.move(videoPos + self.textPosDelta)
        if not self.moveTimer.isActive():
            self.moveTimer.start()

    def moveTextBrowser(self, point=None):
        if self.textBrowser is None:
            return
        videoPos = self.mapToGlobal(self.videoFrame.pos())
        if point:
            danmuX, danmuY = point.x(), point.y()
        else:
            danmuX, danmuY = self.textBrowser.x(), self.textBrowser.y()
        videoX, videoY = videoPos.x(), videoPos.y()
        videoW, videoH = self.videoFrame.width(), self.videoFrame.height()
        danmuW, danmuH = self.textBrowser.width(), self.textBrowser.height()
        smaller = False
        if danmuW > videoW or danmuH > videoH + 5:
            danmuX, danmuY = videoX, videoY
            smaller = True
        if not smaller:
            if danmuX < videoX:
                danmuX = videoX
            elif danmuX > videoX + videoW - danmuW:
                danmuX = videoX + videoW - danmuW
            if danmuY < videoY:
                danmuY = videoY
            elif danmuY > videoY + videoH - danmuH:
                danmuY = videoY + videoH - danmuH
        self.textBrowser.move(danmuX, danmuY)
        self.textPosDelta = self.textBrowser.pos() - videoPos
        self.deltaX, self.deltaY = (
            self.textPosDelta.x() / max(self.width(), 1),
            self.textPosDelta.y() / max(self.height(), 1),
        )

    def _isCursorInsideSelf(self):
        return self.rect().contains(self.mapFromGlobal(QCursor.pos()))

    def _showControls(self, keep_ms=0):
        if keep_ms > 0:
            self._controls_keep_until = max(self._controls_keep_until, time.monotonic() + keep_ms / 1000.0)
        self._updateControlLayout()
        self._title_transition.setVisible(True)
        self._controls_transition.setVisible(True)

    def _hideControlsIfNeeded(self):
        if QApplication.mouseButtons() != Qt.NoButton:
            self._controls_hide_timer.start(120)
            return
        if self._isCursorInsideSelf():
            return
        if time.monotonic() < self._controls_keep_until:
            remaining_ms = max(120, int((self._controls_keep_until - time.monotonic()) * 1000))
            self._controls_hide_timer.start(remaining_ms)
            return
        self.hoverToken = False
        self._title_transition.setVisible(False)
        self._controls_transition.setVisible(False)

    def _onControlInteracted(self):
        self.hoverToken = True
        self._showControls(keep_ms=1800)
        if self._controls_hide_timer.isActive():
            self._controls_hide_timer.stop()

    def enterEvent(self, QEvent):
        self.hoverToken = True
        self._showControls()
        if self._controls_hide_timer.isActive():
            self._controls_hide_timer.stop()

    def leaveEvent(self, QEvent):
        if self._isCursorInsideSelf():
            return
        self.hoverToken = False
        self._controls_hide_timer.start(120)

    def doubleClick(self):
        if not self.top:
            self.popWindow.emit([self.id, self.roomID, self.quality, True, self.startWithDanmu])
            self.mediaStop()

    def leftMouseClicked(self):
        # 空窗口（无房间）不参与拖拽交换：拖空窗口到有内容的窗口会把
        # 对方房间清空（交换语义），通常是误操作
        if self.top or self.roomID in ("0", ""):
            return
        drag = QDrag(self)
        mime_data = QMimeData()
        set_player_payload(mime_data, self.id, self.roomID)
        drag.setMimeData(mime_data)
        drag.exec(Qt.MoveAction)

    def dragEnterEvent(self, event):
        room_payload = decode_payload(event.mimeData(), ROOM_MIME)
        player_payload = decode_payload(event.mimeData(), PLAYER_MIME)
        if room_payload is None and player_payload is None:
            event.ignore()
            return
        self.dropHintLabel.show()
        event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self.dropHintLabel.hide()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self.dropHintLabel.hide()
        room_payload = decode_payload(event.mimeData(), ROOM_MIME)
        if room_payload is not None:
            room_id = str(room_payload.get("room_id", ""))
            if room_id in ("", "0"):
                event.ignore()
                return
            self.stopDanmuMessage()
            self.roomID = room_id
            self.addMedia.emit([self.id, self.roomID])
            self.mediaReload()
            event.setDropAction(Qt.CopyAction)
            event.accept()
            return

        player_payload = decode_payload(event.mimeData(), PLAYER_MIME)
        if player_payload is None:
            event.ignore()
            return
        try:
            from_id = int(player_payload.get("source_id"))
        except (TypeError, ValueError):
            event.ignore()
            return
        from_room_id = str(player_payload.get("room_id", ""))
        if from_id != self.id and from_room_id not in ("", "0"):
            self.exchangeMedia.emit([from_id, from_room_id, self.id, self.roomID])
            event.setDropAction(Qt.MoveAction)
            event.accept()
            return
        event.ignore()

    def rightMouseClicked(self, event):
        # RoundMenu.exec 非阻塞，菜单项通过 triggered 信号处理
        menu = RoundMenu()
        openBrowser = menu.addAction("打开直播间")
        openBrowser.triggered.connect(
            lambda: QDesktopServices.openUrl(QUrl(r"https://live.bilibili.com/%s" % self.roomID))
            if self.roomID != "0"
            else None
        )
        chooseQuality = menu.addMenu("选择画质 ►")
        quality_items = self._acceptedQualities or (10000, 400, 250, 150, 80)
        for q in (*quality_items, -1):
            act = chooseQuality.addAction(self._qualityName(q))
            if self.quality == q:
                act.setIcon(Icon(FluentIcon.ACCEPT))
            act.triggered.connect(lambda checked=False, q=q: self._menuSetQuality(q))
        chooseAmplify = menu.addMenu("音量增大 ►")
        for amp_val in [0.5, 1.0, 1.5, 2.0, 3.0, 4.0]:
            action = chooseAmplify.addAction("x %.1f" % amp_val)
            if self.volumeAmplify == amp_val:
                action.setIcon(Icon(FluentIcon.ACCEPT))
            action.triggered.connect(lambda checked=False, a=amp_val: self._menuSetAmplify(a))

        cdn_menu = menu.addMenu("播放线路 / CDN")
        switchCdn = cdn_menu.addAction("自动尝试下一条线路")
        switchCdn.triggered.connect(self._menuSwitchCdn)
        refreshCdn = cdn_menu.addAction("重新获取可用线路")
        refreshCdn.triggered.connect(self._refreshStreamAddresses)
        if self._stream_candidates:
            cdn_menu.addSeparator()
        for index, candidate in enumerate(self._stream_candidates):
            kind = self._streamDescription(candidate)
            action = cdn_menu.addAction(f"{index + 1}. {candidate.host} · {kind}")
            if index == self._stream_candidate_index:
                action.setIcon(Icon(FluentIcon.ACCEPT))
            action.triggered.connect(lambda checked=False, i=index: self._menuSelectCdn(i))

        if not self.top:
            popWindow = menu.addAction("悬浮窗播放")
            popWindow.triggered.connect(self._menuPopWindow)
        else:
            opacityMenu = menu.addMenu("调节透明度 ►")
            for pct in [100, 80, 60, 40, 20]:
                act = opacityMenu.addAction(f"{pct}%")
                if self.opacity == pct:
                    act.setIcon(Icon(FluentIcon.ACCEPT))
                act.triggered.connect(lambda checked=False, p=pct: self._menuSetOpacity(p))
            fullScreen = menu.addAction("退出全屏" if self.isFullScreen() else "全屏")
            fullScreen.triggered.connect(self._menuToggleFullScreen)
            exit = menu.addAction("退出")
            exit.triggered.connect(self._menuExitPopWindow)

        menu.exec(self.mapToGlobal(event.pos()))

    def _menuSetQuality(self, q):
        self.changeQuality.emit([self.id, q])
        self.quality = q
        self.mediaReload()

    def _menuSetAmplify(self, amp_val):
        self.volumeAmplify = amp_val
        self._applyVolume()
        self.amplifyChanged.emit([self.id, amp_val])

    def _menuSwitchCdn(self):
        if self._stream_candidates and time.monotonic() - self._streamFetchedAt < 60:
            next_index = (self._stream_candidate_index + 1) % len(self._stream_candidates)
            self._streamHistory.prefer(self._stream_candidates[next_index])
            self._attemptedUrls.clear()
            if self._playStreamCandidate(next_index):
                return
        self._refreshStreamAddresses()

    def _menuSelectCdn(self, index):
        if not 0 <= index < len(self._stream_candidates):
            return
        self._streamHistory.prefer(self._stream_candidates[index])
        self._attemptedUrls.clear()
        if time.monotonic() - self._streamFetchedAt >= 60:
            self._refreshStreamAddresses()
            return
        if not self._playStreamCandidate(index):
            self._scheduleRecovery()

    def _refreshStreamAddresses(self):
        if self.roomID in ("", "0") or self._shuttingDown:
            return
        self._needsStream = True
        self._recoveryTimer.stop()
        self._recoveryAction = ""
        self.getMediaURL.invalidate()
        self._startStreamFetch()

    def _menuPopWindow(self):
        self.popWindow.emit([self.id, self.roomID, self.quality, False, self.startWithDanmu])
        self.mediaStop()

    def _menuSetOpacity(self, pct):
        self.setWindowOpacity(pct / 100.0)
        self.opacity = pct

    def _menuToggleFullScreen(self):
        if self.isFullScreen():
            self.showNormal()
            # 恢复阴影与原生样式（内部轮询，等待 Qt 异步状态应用完成）
            apply_fullscreen_style(self, False)
        else:
            apply_fullscreen_style(self, True)
            self.showFullScreen()

    def _menuExitPopWindow(self):
        self.closePopWindow.emit([self.id, self.roomID])
        self.hide()

    def closeEvent(self, event):
        event.ignore()
        if self.top:
            self.closePopWindow.emit([self.id, self.roomID])
            self.hide()
            self.mediaStop()
            self.hideTextBrowser()

    # ==== 音量控制 ====

    def _applyVolume(self):
        """应用音量和静音设置到 MPV"""
        if self._mpv:
            try:
                target_vol = int(self.volume * self.volumeAmplify)
                self._mpv.volume = target_vol
                self._mpv.mute = self.muted
            except Exception:
                pass

    def setVolume(self, value):
        self.volume = value
        self.slider.setValue(value)
        self._applyVolume()
        self.volumeChanged.emit([self.id, value])

    def closeDanmu(self):
        self._applyDanmuDisplayState(False, False)

    def stopDanmuMessage(self):
        self.stopDanmu()

    def showDanmu(self):
        self._applyDanmuDisplayState(True, True, restart_thread=True)

    # ==== 播放控制 ====

    def mediaPlay(self, force=0, stopDownload=False, setUserPause=False):
        if force == 0:
            paused = not (self.userPause or self._playbackSuspended)
            self.userPause = paused
            self._playbackSuspended = False
        elif setUserPause:
            self.userPause = force == 1
            paused = self.userPause or self._playbackSuspended
        else:
            self._playbackSuspended = force == 1
            paused = self.userPause or self._playbackSuspended
        if self._mpv:
            try:
                self._mpv.pause = paused
            except Exception as error:
                logging.warning("%s 暂停状态更新失败: %s", self.name_str, type(error).__name__)
        self._playbackHealth.reset(time.monotonic(), self.videoFrame.videoFrameSerial)
        self.play.setIcon(Icon(FluentIcon.PLAY if paused else FluentIcon.PAUSE))
        if paused:
            self._recoveryTimer.stop()
            self._setConnectionMessage("已暂停")
        elif self.roomID not in ("", "0"):
            self._setConnectionMessage("正在继续播放…")
            if self.quality != self._qualityPreference:
                self._qualityPreference = self._streamQuality = self.quality
                self._needsStream = True
                self._recoveryAction = ""
                self.getMediaURL.invalidate()
            if self._needsStream or not self._stream_url:
                self._needsStream = True
                if self._recoveryAction:
                    self._recoveryTimer.start(retry_delay_ms(self.retryTimes, self.id))
                else:
                    self.setTitle()
            else:
                self.checkPlaying.start(1000)
        if stopDownload:
            self.checkPlaying.stop()

    def mediaMute(self, force=0, emit=True):
        if force == 1:
            self.muted = False
            self.volumeButton.setIcon(Icon(FluentIcon.VOLUME))
        elif force == 2:
            self.muted = True
            self.volumeButton.setIcon(Icon(FluentIcon.MUTE))
        elif self.muted:
            self.muted = False
            self.volumeButton.setIcon(Icon(FluentIcon.VOLUME))
        else:
            self.muted = True
            self.volumeButton.setIcon(Icon(FluentIcon.MUTE))
        self._applyVolume()
        if emit:
            self.mutedChanged.emit([self.id, self.muted])

    def mediaReload(self):
        if self._shuttingDown:
            return
        self.checkPlaying.stop()
        self._recoveryTimer.stop()
        self._recoveryAction = ""
        self.getMediaURL.invalidate()
        self.fetchRoomInfo.invalidate()
        self._streamFetchPending = False
        self._roomInfoPending = False
        self.retryTimes = 0
        self._streamQuality = self.quality
        self._qualityPreference = self.quality
        self._needsStream = True
        current_room_id = str(self.roomID)
        if current_room_id != self._danmakuHistoryRoomId:
            self.danmakuModel.clear()
            self._danmakuHistoryRoomId = current_room_id
            self._stream_url = self.cacheName = ""
            self._stream_candidates.clear()
            self._streamHistory.clear()
            self._currentCandidate = self._currentEntryId = None
            self._acceptedQualities = ()
            self._attemptedUrls.clear()
            self._stream_candidate_index = -1
            self.userPause = False
            self._playbackSuspended = False
            self.liveStatus = 0
            self.playerRestart()
        if self.roomID != "0":
            self._roomPollTimer.start()
            self._setConnectionMessage("正在获取直播信息…")
            self.setTitle()  # 异步获取房间信息，播放在 _onRoomInfo 回调中触发
        else:
            self.mediaStop()

    def _mediaStop(self):
        self.mediaStop()

    def mediaStop(self, deleteMedia=True):
        self._recoveryTimer.stop()
        self._recoveryAction = ""
        self._roomPollTimer.stop()
        self.getMediaURL.invalidate()
        self.fetchRoomInfo.invalidate()
        self._streamFetchPending = self._roomInfoPending = self._needsStream = False
        self._stream_url = self.cacheName = ""
        self._stream_candidates.clear()
        self._streamHistory.clear()
        self._currentCandidate = self._currentEntryId = None
        self._acceptedQualities = ()
        self._attemptedUrls.clear()
        self._stream_candidate_index = -1
        self.userPause = self._playbackSuspended = False
        self.oldTitle, self.oldUname = "", ""
        self.roomID = "0"
        self._updateEmptyState()
        self.topLabel.setText(("    窗口%s  未定义的直播间" % (self.id + 1))[:20])
        self.titleLabel.setText("未定义")
        self.liveStartTime = 0
        self.timestampLabel.setText("0:00:00")
        self.playerRestart()
        self.videoFrame.setPlaybackActive(False)
        self.play.setIcon(Icon(FluentIcon.PLAY))
        # 悬浮窗(popup, id=16..31)的播放记录属于主窗口，由 closePopWindow 同步回主窗口；
        # 若在此 emit deleteMedia，主窗口 config["player"]（仅 16 项）会越界 IndexError
        # 且异常会中断本方法后续的 stopDanmu/refreshTimeStampTimer.stop/hideTextBrowser 清理
        if deleteMedia and not self.top:
            self.deleteMedia.emit(self.id)
        self.getMediaURL.recordToken = False
        self.checkPlaying.stop()
        self.stopDanmu()
        self.danmakuModel.clear()
        self._danmakuHistoryRoomId = "0"
        self.refreshTimeStampTimer.stop()
        self.hideTextBrowser()

    def _safe_disconnect_danmu(self):
        """安全断开弹幕信号，抑制未连接时的 RuntimeWarning。"""
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                self.danmu.message.disconnect(self._onDanmakuEvent)
            except (RuntimeError, TypeError):
                pass

    def stopDanmu(self):
        self._safe_disconnect_danmu()
        self._danmuPendingRestart = False
        self._activeDanmuConnectionId = 0
        self.danmu.stop()
        self.scrollingDanmaku.reset()
        # 非阻塞：不调用 wait()，线程收到 stop 信号后退出，
        # finished 信号会触发 _onDanmuFinished

    def _startDanmuConnection(self):
        if self.roomID in ("", "0"):
            return
        self._danmuConnectionSerial += 1
        self._activeDanmuConnectionId = self._danmuConnectionSerial
        self.danmu.configure(self.roomID, self.sessionData, self._activeDanmuConnectionId)
        self._safe_disconnect_danmu()
        self.danmu.message.connect(self._onDanmakuEvent)
        self.danmu.start()

    def _restartDanmu(self):
        """请求重启弹幕线程，运行中的旧连接退出后再提交新配置。"""
        if self.danmu.isRunning():
            self._danmuPendingRestart = True
            self.danmu.stop()
        else:
            self._startDanmuConnection()

    def _onDanmuStateChanged(self, state):
        if (
            state.room_id != str(self.roomID)
            or state.connection_id != self._activeDanmuConnectionId
        ):
            return
        self._danmuConnectionState = state
        if self.textBrowser is not None:
            self.textBrowser.setConnectionState(state)

    def _onDanmuHistoryLoaded(self, count):
        if count:
            logging.info("%s 合流最近 %d 条历史弹幕", self.name_str, count)

    def _onDanmuFinished(self):
        """弹幕线程结束回调 — 处理待重启请求。"""
        if self._danmuPendingRestart:
            self._danmuPendingRestart = False
            self._startDanmuConnection()

    def reloadDanmu(self):
        self._restartDanmu()

    def setMedia(self, result):
        """Accept only the current request; loading a URL is not playback success."""
        if self._shuttingDown or self.roomID == "0" or not self.getMediaURL.recordToken:
            return
        if not isinstance(result, StreamResult):
            return
        if (result.request_id != self.getMediaURL._request_id
                or result.room_id != str(self.roomID) or result.requested_quality != self._streamQuality):
            return
        self._stream_candidates = self._streamHistory.rank(result.candidates, self._streamQuality)
        self._acceptedQualities = tuple(sorted({quality for candidate in self._stream_candidates
                                               for quality in candidate.accepted_qualities}, reverse=True))
        self._attemptedUrls.clear()
        self._stream_candidate_index = -1
        self._streamFetchedAt = time.monotonic()
        if not self._stream_candidates:
            self._scheduleRecovery()
            return
        self._init_mpv()
        if not self._mpv:
            self._setConnectionMessage("播放器启动失败，请检查 libmpv 安装")
            self.checkPlaying.stop()
            return
        if not self._tryPlayNextStreamCandidate():
            self._scheduleRecovery(use_candidates=True)
            return
        if self.startWithDanmu:
            if not self.danmu.isRunning() or str(self.danmu.roomID) != str(self.roomID):
                self._restartDanmu()
            self.showTextBrowser()

    def playerRestart(self):
        """重置播放器"""
        self._currentEntryId = None
        self._ended = False
        if self._mpv:
            try:
                self._mpv.stop()
            except Exception:
                pass
        self.videoFrame.setPlaybackActive(False)

    def shutdown(self, skip_mpv=False, wait_timeout=500):
        """退出前清理。

        skip_mpv=True：跳过 MPV 的 free/terminate —— Windows 上 libmpv 的
        render context / core 销毁在播放中有已知死锁/崩溃（mpv#8509 /
        iina#5031，本机实测播放 lavfi 无限源时 free/terminate 死锁）。
        入口已在 closeEvent 后 TerminateProcess
        硬退出，由 OS 直接回收进程，无需（也不能安全地）同步销毁 MPV。
        """
        self._shuttingDown = True
        self._recoveryTimer.stop()
        self._recoveryAction = ""
        self._roomPollTimer.stop()
        self.getMediaURL.invalidate()
        self.fetchRoomInfo.invalidate()
        self._streamFetchPending = self._roomInfoPending = False
        try:
            self.checkPlaying.stop()
            self.refreshTimeStampTimer.stop()
            self._danmuDensityTimer.stop()
            self.stopDanmu()
            # 关闭前给网络线程一个有限退出窗口，避免 Qt/Python 收尾时仍有
            # 活跃线程访问已销毁的播放器对象。
            if wait_timeout:
                for worker in (self.danmu, self.fetchRoomInfo, self.getMediaURL):
                    if worker.isRunning():
                        worker.wait(wait_timeout)
            if not skip_mpv:
                self.playerFree()
            logging.info("%s 已停止%s", self.name_str, "（跳过 MPV 销毁）" if skip_mpv else "")
        except Exception:
            logging.exception("%s 关闭异常", self.name_str)

    def playerFree(self):
        """销毁 MPV 实例

        释放顺序（libmpv 要求 render context 先于 core 销毁）：
        1. 先 stop() 停止播放，让解码线程/事件线程安静，避免销毁时竞争
        2. 释放 render context（需 GL 上下文有效，setPlayer 内处理）
        3. terminate() 销毁核心并等待事件线程退出
        """
        self.scrollingDanmaku.stop()
        self.scrollingDanmaku.cleanup_file()
        self.videoFrame.setPlaybackActive(False)
        if self._mpv:
            self._currentEntryId = None
            if self._mpvCallbackRegistered:
                self._mpv.unregister_event_callback(self._onMpvEvent)
                self._mpvCallbackRegistered = False
            # 先停止播放：mpv_render_context_free / mpv_terminate_destroy
            # 在播放中销毁会与活跃的事件线程竞争，触发原生访问冲突。
            try:
                self._mpv.stop()
            except Exception:
                pass
            self.videoFrame.setPlayer(None)
            try:
                self._mpv.terminate()
            except Exception:
                pass
            self._mpv = None

    def setTitle(self):
        """异步获取房间信息（不阻塞主线程）"""
        if self._shuttingDown:
            return
        self._updateEmptyState()
        if self.title != "未定义的直播间":
            self.oldTitle = self.title
        if self.uname != "未定义":
            self.oldUname = self.uname
        if self.roomID == "0":
            self.title = "未定义的直播间"
            self.uname = "未定义"
            self._updateTitleLabels()
        else:
            if self.fetchRoomInfo.isRunning():
                # 不改写运行中请求的配置，结束后再提交最新房间。
                self._roomInfoPending = True
            else:
                self.fetchRoomInfo.setConfig(self.roomID, self.sessionData)
                self.fetchRoomInfo.start()

    def _onRoomInfoFetchFinished(self):
        """房间信息线程结束 — 若期间切换过房间，补发一次新房间的请求"""
        if self._roomInfoPending:
            self._roomInfoPending = False
            if not self._shuttingDown and self.roomID != "0":
                self.fetchRoomInfo.setConfig(self.roomID, self.sessionData)
                self.fetchRoomInfo.start()

    def _onRoomInfo(self, result):
        if (self._shuttingDown or str(result.get("roomID", "")) != str(self.roomID)
                or result.get("request_id", self.fetchRoomInfo._request_id) != self.fetchRoomInfo._request_id):
            return
        if result.get("error") or result.get("live_status") not in (0, 1, 2):
            # A metadata failure says nothing about an already-playing stream.
            if self._needsStream or not self._stream_url:
                self._scheduleRecovery()
            return
        self.title = result.get("title", self.title)
        self.uname = result.get("uname", self.uname)
        self.liveStatus = result["live_status"]
        try:
            self.liveStartTime = time.mktime(datetime.strptime(
                result.get("live_time", ""), "%Y-%m-%d %H:%M:%S").timetuple())
        except (ValueError, TypeError, OSError):
            self.liveStartTime = 0
        self._updateTitleLabels()
        if self.liveStatus == 1:
            if (self._mayRecover() and not self._recoveryTimer.isActive()
                    and (self._needsStream or not self._stream_url)):
                self._startStreamFetch()
        else:
            self._setRoomOffline()

    def _setRoomOffline(self):
        self.liveStatus = 0
        self.retryTimes = 0
        self._streamQuality = self.quality
        self.getMediaURL.invalidate()
        self._streamFetchPending = False
        self._recoveryTimer.stop()
        self._recoveryAction = ""
        self.checkPlaying.stop()
        self.refreshTimeStampTimer.stop()
        self._needsStream = True
        self._stream_url = self.cacheName = ""
        self._stream_candidates.clear()
        self._currentCandidate = self._currentEntryId = None
        self._attemptedUrls.clear()
        self._stream_candidate_index = -1
        # Stop the core as well as the picture; otherwise audio can continue.
        self.playerRestart()
        self.play.setIcon(Icon(FluentIcon.PLAY))
        self.timestampLabel.setText("0:00:00")
        self._setConnectionMessage("主播还未开播，开播后会自动连接")
        if not self._shuttingDown:
            self._roomPollTimer.start()

    def _startStreamFetch(self):
        if self._shuttingDown or self.roomID in ("", "0"):
            return
        if self.getMediaURL.isRunning():
            self._streamFetchPending = True
        else:
            self._needsStream = False
            self.getMediaURL.setConfig(self.roomID, self._streamQuality, self.sessionData, self.credential)
            self.getMediaURL.start()

    def _onStreamFetchFinished(self):
        if self._streamFetchPending:
            self._streamFetchPending = False
            if self.liveStatus == 1 and self._mayRecover():
                self._startStreamFetch()

    def _restartStreamFetch(self):
        if self.liveStatus == 1 and self._mayRecover():
            self._startStreamFetch()

    @staticmethod
    def _qualityName(quality):
        return {30000: "杜比", 20000: "4K", 10000: "原画", 400: "蓝光", 250: "超清",
                150: "高清", 80: "流畅", -1: "仅播声音", None: "未知画质"}.get(quality, str(quality))

    @staticmethod
    def _streamDescription(candidate):
        protocol = {"http_stream": "HTTP", "http_hls": "HLS"}.get(candidate.protocol, "流")
        if candidate.audio_only:
            codec = {"mp4a.40.2": "AAC", "mp4a.40.5": "AAC", "aac": "AAC"}.get(
                candidate.audio_codec, "音频")
        else:
            codec = candidate.codec.upper() or "自动编码"
        return f"{protocol}/{candidate.format.upper() or '自动封装'} · {codec}"

    def _updateTitleLabels(self):
        """更新标题和标签文字"""
        from urllib.parse import urlparse

        cdn_info = ""
        if self._stream_url:
            host = urlparse(self._stream_url).hostname or ""
            idx = getattr(self, "_stream_candidate_index", -1) + 1
            total = len(getattr(self, "_stream_candidates", []))
            cdn_info = f"  [{host.split('.')[0]}"
            if total > 1:
                cdn_info += f" {idx}/{total}"
            cdn_info += "]"
        self.topLabel.setText(("    窗口%s  %s%s" % (self.id + 1, self.title, cdn_info))[:50])
        self.titleLabel.setText(self.uname)
        if cdn_info:
            candidate = self._currentCandidate
            if candidate is not None:
                actual = ("纯音频流" if candidate.audio_only else "混合流，仅播放声音") if self.quality < 0 else self._qualityName(candidate.quality)
                quality_info = f"当前：{actual} · {self._streamDescription(candidate)}"
            else:
                quality_info = "当前：正在连接"
            quality_info += f"\n画质偏好：{self._qualityName(self.quality)}"
            self.titleLabel.setToolTip(f"CDN: {urlparse(self._stream_url).hostname}\n{quality_info}\n{self._connectionMessage}")
        else:
            self.titleLabel.setToolTip(self.uname)

    def _coerceDanmakuEvent(self, message):
        if isinstance(message, DanmakuEvent):
            return message
        if isinstance(message, dict):
            raw_kind = str(message.get("kind", "danmaku"))
            fallback_position = raw_kind if raw_kind in {"scroll", "top", "bottom"} else "scroll"
            position = str(message.get("position", message.get("dm_position", fallback_position)))
            return DanmakuEvent(
                connection_id=message.get("connection_id", self._activeDanmuConnectionId),
                room_id=message.get("room_id", self.roomID),
                kind=raw_kind,
                text=message.get("text", ""),
                uname=message.get("uname", ""),
                user_id=message.get("user_id", ""),
                user_avatar=message.get("user_avatar", ""),
                color=message.get("color", "#FFFFFF"),
                price=message.get("price", 0.0),
                quantity=message.get("quantity", 0),
                gift_name=message.get("gift_name", ""),
                medal_name=message.get("medal_name", ""),
                medal_level=message.get("medal_level", 0),
                guard_level=message.get("guard_level", 0),
                is_translation=message.get("is_translation", False),
                position=position,
                timestamp_ms=message.get("timestamp_ms", 0),
            )
        return DanmakuEvent(
            connection_id=self._activeDanmuConnectionId,
            room_id=str(self.roomID),
            kind="danmaku",
            text=str(message),
        )

    @staticmethod
    def _normalizeDanmakuPosition(position):
        normalized = str(position or "scroll").strip().lower()
        if normalized in {"top", "bottom", "scroll"}:
            return normalized
        return "scroll"

    def _isRollingPositionEnabled(self, position):
        if position == "top":
            return bool(self.rollingSetting.get("top_enabled", True))
        if position == "bottom":
            return bool(self.rollingSetting.get("bottom_enabled", True))
        return True

    def _onDanmakuEvent(self, event):
        if not isinstance(event, DanmakuEvent):
            return
        if (
            event.connection_id != self._activeDanmuConnectionId
            or event.room_id != str(self.roomID)
            or self.roomID in ("", "0")
        ):
            logging.debug(
                "%s 丢弃迟到弹幕 room=%s/%s generation=%s/%s",
                self.name_str,
                event.room_id,
                self.roomID,
                event.connection_id,
                self._activeDanmuConnectionId,
            )
            return
        if event.kind in {"danmaku", "super_chat"} and not event.is_translation:
            event = event.mark_translation(
                any(symbol and symbol in event.text for symbol in self.filters)
            )
        if not self.danmakuModel.append_event(event):
            return
        self.danmakuEvent.emit(event)
        if event.is_overlay:
            self.playDanmu(event)

    def playDanmu(self, message):
        event = self._coerceDanmakuEvent(message)
        position = self._normalizeDanmakuPosition(event.position)

        if (
            event.is_overlay
            and self.isRollingDanmuEnabled()
            and self._isRollingPositionEnabled(position)
            and hasattr(self, "scrollingDanmaku")
            and self.scrollingDanmaku
        ):
            self.scrollingDanmaku.addEvent(event)

    def keyPressEvent(self, QKeyEvent):
        if QKeyEvent.key() == Qt.Key_Escape:
            if self.top and self.isFullScreen():
                self.showNormal()
                # 恢复阴影与原生样式（内部轮询，等待 Qt 异步状态应用完成）
                apply_fullscreen_style(self, False)
            else:
                self.fullScreenKey.emit()
        elif QKeyEvent.key() == Qt.Key_H:
            self.hideBarKey.emit()
        elif QKeyEvent.key() == Qt.Key_F:
            self.fullScreenKey.emit()
        elif QKeyEvent.key() == Qt.Key_M or QKeyEvent.key() == Qt.Key_S:
            self.muteExceptKey.emit()
