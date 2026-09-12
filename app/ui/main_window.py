"""DD监控室主界面 — 主窗口与全局控制逻辑。

包含对所有子页面的初始化、排版管理，卡片和播放窗口的交互通过主界面线程通信，
以及软件启动和退出后的一些操作。程序入口见项目根目录 DD监控室.py。
"""

import os
import sys
import time
import logging
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtGui import (
    QAction,
    QCursor,
    QDesktopServices,
    QGuiApplication,
    QHideEvent,
    QShowEvent,
)
from PySide6.QtCore import QByteArray, QPoint, QSize, QThread, QTimer, QUrl, Qt
from app.ui.layout_config import layoutList
from app.ui.layout_panel import LayoutSettingPanel
from app.ui.title_bar import AppTitleBar, apply_fullscreen_style
from app.ui.video_widget import VideoWidget
from app.danmaku.replay import DanmakuEventRecorder
from app.ui.liver_select import LiverPanel
from app.core.config_manager import ConfigManager, MAX_WINDOWS, DISPLAY_RATIOS
from app.core.bili_credential import normalize_credential_data

from qfluentwidgets_pro import (
    CaptionLabel,
    BodyLabel,
    FluentIcon,
    Icon,
    PushButton as FPushButton,
    RoundMenu,
    Slider as FluentSlider,
    StrongBodyLabel,
)
from qfluentwidgets_pro.qframelesswindow import FramelessMainWindow
from app.ui.uikit_bridge import confirm, info
from app.ui.settings_dialog import SettingsDialog
from app.ui.login import LoginDialog
from app.core.app_version import DISPLAY_VERSION, VERSION, parse_version
from app.core.paths import get_application_path
from app.services.account import CredentialRefreshWorker
from app.ui.workspace import ControlWidget, ScrollArea, DockWidget, StartLiveWindow

def _hard_exit():
    """退出竞态窗口防护：checkUpdate/凭据刷新/热门列表等后台线程仍在运行，
    其 bilibili_api sync() 的 futures 线程在进程收尾时可能触发 0xe24c4a02
    （LuaJIT panic）崩溃。所有业务清理已完成，直接硬终止进程，跳过
    DLL/线程收尾的竞态窗口。测试/截图脚本可 monkeypatch 本函数跳过。"""
    if sys.platform == "win32":
        import ctypes

        # 64 位 Windows 上 HANDLE 是 8 字节，ctypes 默认按 c_int 截断会导致
        # TerminateProcess 静默失败（进程继续收尾，触发 0xe24c4a02 竞态崩溃）
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        _kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        _kernel32.TerminateProcess(_kernel32.GetCurrentProcess(), 0)














class CheckDanmmuProvider(QThread):
    """检查弹幕服务器域名解析状态"""

    def __init__(self):
        super(CheckDanmmuProvider, self).__init__()

    def run(self):
        try:
            import dns.resolver

            # 限制解析超时（默认 lifetime 可达 30s+），避免退出时线程
            # 阻塞在 DNS 查询导致 join 等待与异常退出码（实测 127）
            resolver = dns.resolver.Resolver()
            resolver.timeout = 3
            resolver.lifetime = 3
            anwsers = resolver.resolve("broadcastlv.chat.bilibili.com", "A")
            danmu_ip = anwsers[0].to_text()
            logging.info("弹幕IP: %s" % danmu_ip)
        except Exception as e:
            logging.error("解析弹幕域名失败: %s", e)


class MainWindow(FramelessMainWindow):
    """主窗口（无边框 + Fluent 自绘标题栏）"""

    def __init__(self, cacheFolder, progressBar, progressText):
        super(MainWindow, self).__init__()
        self.versionNumber = parse_version(VERSION)  # tuple 比较，兼容 x.y.z
        self.versionDisplay = DISPLAY_VERSION
        # 统一 Fluent 标题栏（经典 一/口/X 按钮，主题色自适应），
        # qframelesswindow 提供边缘缩放与拖动；先装标题栏再设标题/图标
        self.setTitleBar(AppTitleBar(self))
        self.setWindowTitle(f"DD监控室{self.versionDisplay}")
        self.setWindowIcon(Icon(FluentIcon.ROBOT))
        # 标题栏占据最上层；QMainWindow 的 menuWidget、Dock 和中央播放台
        # 统一从其下方开始布局。
        self.setContentsMargins(0, self.titleBar.height(), 0, 0)
        self.resize(1600, 900)
        # 最小尺寸：防止无边框窗口被拖到极小导致布局错乱/控件不可见
        self.setMinimumSize(640, 480)
        self.maximumToken = True
        self.soloToken = False  # 记录静音除鼠标悬停窗口以外的其他所有窗口的标志位 True就是恢复所有房间声音
        self.cacheFolder = cacheFolder

        # ---- json 配置文件加载 ----
        self.configManager = ConfigManager(get_application_path(), parent=self)
        self.config = self.configManager.load()
        # 应用配置的主题（明/暗）与配色，主界面全局 QSS 由 UIKit 主题驱动
        from app.ui.uikit_bridge import set_theme, set_accent, set_menu_animation, ACCENT_NAMES

        set_theme(self.config.get("theme", "dark") == "dark")
        accent = self.config.get("accent", "blue")
        if accent not in ACCENT_NAMES:
            # config.json 被手改/损坏/旧版本遗留非法配色时回退 blue，
            # 否则 set_accent 抛 ValueError 导致启动崩溃
            logging.warning("config 中的配色非法: %r，回退 blue", accent)
            accent = "blue"
            self.config["accent"] = accent
        set_accent(accent)
        set_menu_animation(self.config.get("menuAnimation", True))
        self.credential = normalize_credential_data(
            self.config.get("credential", {}), sessdata=self.config["sessionData"]
        )
        self.sessionData = self.credential.get("sessdata", "")
        self.config["credential"] = self.credential
        self.config["sessionData"] = self.sessionData
        self.danmuSettingPanel = None
        self.danmakuRecorder = DanmakuEventRecorder(
            os.path.join(get_application_path(), "logs", "danmaku-events.jsonl"),
            enabled=True,
        )

        # ---- 主工作区：播放台为中央区域，控制台/卡片槽使用可停靠面板 ----
        mainWidget = QWidget()
        mainWidget.setObjectName("monitorWorkspace")
        mainWidget.setStyleSheet(
            "QWidget#monitorWorkspace { background-color: palette(base); }"
        )
        self.monitorPage = mainWidget  # 兼容外部脚本对监控区域的引用
        self.mainLayout = QGridLayout(mainWidget)
        self.mainLayout.setSpacing(6)
        self.mainLayout.setContentsMargins(6, 6, 6, 6)
        self.setDockNestingEnabled(True)

        from qfluentwidgets_pro.components.navigation import (
            TopNavigationInterface,
            TopNavigationItemPosition,
        )

        self.navigationInterface = TopNavigationInterface(self)
        self.navigationInterface.setObjectName("mainNavigation")
        # menuWidget 始终位于所有 Dock 之上；若把导航放进 centralWidget，
        # 顶部停靠的面板会被 Qt 排到导航上方，割裂主窗口层级。
        self.setMenuWidget(self.navigationInterface)
        self.setCentralWidget(mainWidget)

        # 按任务组织入口；低频设置不与实时播放命令重复铺满顶栏。
        self.navigationInterface.addItem(
            routeKey="monitor",
            icon=FluentIcon.VIDEO,
            text="播放台",
            onClick=lambda: None,
        )
        self.navigationInterface.addItem(
            routeKey="rooms",
            icon=FluentIcon.ADD,
            text="直播间",
            onClick=lambda: self.liverPanel.openLiverRoomPanel(),
            selectable=False,
        )
        self.navigationInterface.addItem(
            routeKey="workspace",
            icon=FluentIcon.LAYOUT,
            text="布局与面板",
            onClick=lambda: self._showNavigationMenu("workspace", self.optionMenu),
            selectable=False,
        )
        self.navigationInterface.addItem(
            routeKey="settings",
            icon=FluentIcon.SETTING,
            text="设置",
            onClick=self.openSettingsDialog,
            selectable=False,
        )
        self.navigationInterface.addItem(
            routeKey="account", icon=FluentIcon.PEOPLE, text="账号",
            onClick=lambda: self._showNavigationMenu("account", self.loginMenu),
            selectable=False, position=TopNavigationItemPosition.RIGHT,
        )
        self.navigationInterface.addItem(
            routeKey="help", icon=FluentIcon.HELP, text="帮助",
            onClick=lambda: self._showNavigationMenu("help", self.versionMenu),
            selectable=False, position=TopNavigationItemPosition.RIGHT,
        )
        self.navigationInterface.expand(useAni=False)
        self.navigationInterface.setCurrentItem("monitor")
        self.layoutSettingPanel = None
        self._pay = None  # 延迟创建
        self.startLiveWindow = None
        self.loginDialog = LoginDialog(self)
        # 先连接信号，再触发验证（确保回调到达时信号已就绪）
        self.loginDialog.sessionData.connect(self.updateSessionData)
        self.loginDialog.credentialReady.connect(self.updateCredential)
        self.loginDialog.login.connect(self.updateLogin)
        self.loginDialog.userInfoReady.connect(self.onUserInfoReady)
        # 启动时如果有已保存的 sessionData，静默验证登录状态（不弹窗）
        if any(self.credential.values()):
            self.loginDialog.setSessionData(self.credential.get("sessdata", ""))
        elif self.config["sessionData"]:
            self.loginDialog.setSessionData(self.config["sessionData"])
        self.credentialRefreshTimer = QTimer(self)
        self.credentialRefreshTimer.timeout.connect(self.refreshCredentialIfNeeded)
        self.credentialRefreshTimer.setInterval(6 * 60 * 60 * 1000)
        self.credentialRefreshWorker = None
        if any(self.credential.values()):
            QTimer.singleShot(0, self.refreshCredentialIfNeeded)
            self.credentialRefreshTimer.start()

        # ---- 内嵌/弹出播放器初始化 ----
        self.videoWidgetList = []
        self.popVideoWidgetList = [None] * MAX_WINDOWS
        progressCounter = 1
        for i in range(16):
            volume = self.config["volume"][i]
            progressText.setText("设置第%s个主层播放器..." % str(i + 1))
            self.videoWidgetList.append(
                VideoWidget(
                    i,
                    volume,
                    cacheFolder,
                    textSetting=self.config["danmu"][i],
                    rollingSetting=self.config["rollingDanmu"],
                    maxCacheSize=self.config["maxCacheSize"],
                    saveCachePath=self.config["saveCachePath"],
                    startWithDanmu=self.config["startWithDanmu"],
                    hardwareDecode=self.config["hardwareDecode"],
                    sessionData=self.config["sessionData"],
                    credential=self.config["credential"],
                )
            )
            progressCounter += 1
            progressBar.setValue(progressCounter)
            self._connectVideoWidget(self.videoWidgetList[i])
            self.videoWidgetList[i].volumeAmplify = float(self.config["volumeAmplify"][i] or 1.0)
            # 不在循环内调 processEvents — 见 login.py thread.wait 注释
            logging.info(f"播放器设置完毕 {i + 1} / 16")
        QApplication.instance().processEvents()  # 刷新启动画面进度（勿用模块级 app 变量）
        # 延迟创建 OpenGL 上下文，避免 16 个同时初始化导致栈溢出
        QTimer.singleShot(0, self.setPlayer)

        # 默认工作区：控制台与卡片面板并排停靠在上方，播放台位于下方。
        # 两个 Dock 仍可自由拖动、浮动、关闭并保存布局。
        self.controlDock = DockWidget("控制台", self)
        self.controlDock.setMinimumWidth(260)
        self.addDockWidget(Qt.TopDockWidgetArea, self.controlDock)
        self.controlWidget = ControlWidget()
        self.controlWidget.heightValue.connect(self.showAddButton)
        self.controlDock.setWidget(self.controlWidget)
        self.controlBarLayout = QVBoxLayout(self.controlWidget)
        self.controlBarLayout.setContentsMargins(12, 14, 12, 12)
        self.controlBarLayout.setSpacing(10)
        self.controlBarLayout.addWidget(StrongBodyLabel("全局控制"))

        # CommandBar：播放/刷新/停止/弹幕设置/静音（Fluent 命令栏）
        from qfluentwidgets_pro.components.widgets.command_bar import CommandBar

        self.commandBar = CommandBar(self.controlWidget)
        self.commandBar.setIconSize(QSize(18, 18))
        self.commandBar.setButtonTight(True)
        self.globalPlayToken = True
        self.play = QAction(Icon(FluentIcon.PAUSE), "播放/暂停", self)
        self.play.setToolTip("全局暂停/播放")
        self.play.triggered.connect(self.globalMediaPlay)
        self.commandBar.addAction(self.play)
        self.reload = QAction(Icon(FluentIcon.SYNC), "刷新", self)
        self.reload.setToolTip("全局刷新")
        self.reload.triggered.connect(self.globalMediaReload)
        self.commandBar.addAction(self.reload)
        self.stop = QAction(Icon(FluentIcon.CANCEL), "停止", self)
        self.stop.setToolTip("全局停止")
        self.stop.triggered.connect(self.globalMediaStop)
        self.commandBar.addAction(self.stop)
        # 全局弹幕设置（Fluent 齿轮图标）
        self.danmuAction = QAction(Icon(FluentIcon.SETTING), "弹幕设置", self)
        self.danmuAction.setToolTip("全局弹幕设置")
        self.danmuAction.triggered.connect(self.openGlobalDanmuSetting)
        self.commandBar.addAction(self.danmuAction)
        # 全局静音
        self.globalMuteToken = False
        self.volumeButton = QAction(Icon(FluentIcon.VOLUME), "静音", self)
        self.volumeButton.setToolTip("全局静音")
        self.volumeButton.triggered.connect(self.globalMediaMute)
        self.commandBar.addAction(self.volumeButton)
        self.controlBarLayout.addWidget(self.commandBar)

        # 全局音量滑条
        volumeHeader = QHBoxLayout()
        volumeHeader.setContentsMargins(0, 0, 0, 0)
        volumeHeader.addWidget(CaptionLabel("音量"))
        volumeHeader.addStretch()
        self.volumeValueLabel = CaptionLabel(f'{self.config["globalVolume"]}%')
        volumeHeader.addWidget(self.volumeValueLabel)
        self.controlBarLayout.addLayout(volumeHeader)
        self.slider = FluentSlider(Qt.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setValue(self.config["globalVolume"])
        self.slider.valueChanged.connect(self.globalSetVolume)
        self.slider.valueChanged.connect(lambda value: self.volumeValueLabel.setText(f"{value}%"))
        self.controlBarLayout.addWidget(self.slider)
        progressText.setText("设置播放器控制...")

        self.addButton = FPushButton(FluentIcon.ADD, "添加直播间")
        self.addButton.setFixedSize(172, 40)
        progressText.setText("设置添加控制...")
        self.controlBarLayout.addWidget(self.addButton)
        self.controlBarLayout.addStretch()
        progressText.setText("设置全局控制...")

        # 可停靠卡片槽：默认与控制台并排位于上方。
        self.scrollArea = ScrollArea()
        self.scrollArea.setStyleSheet("border-width:0px")
        self.scrollArea.setWidgetResizable(True)
        self.cardDock = DockWidget("卡片面板", self)
        self.cardDock.setMinimumWidth(420)
        self.cardDock.setWidget(self.scrollArea)
        self.addDockWidget(Qt.TopDockWidgetArea, self.cardDock)
        self.splitDockWidget(self.controlDock, self.cardDock, Qt.Horizontal)
        self.resizeDocks([self.controlDock, self.cardDock], [320, 900], Qt.Horizontal)
        self.resizeDocks([self.controlDock, self.cardDock], [238, 238], Qt.Vertical)

        # 主播添加窗口
        self.liverPanel = LiverPanel(self.config["roomid"], get_application_path())
        self.liverPanel.setSessionData(self.sessionData)
        if any(self.credential.values()):
            self.liverPanel.setCredential(self.credential)
        # self.liverPanel.addLiverRoomWidget.getHotLiver.start()
        self.liverPanel.addToWindow.connect(self.addCoverToPlayer)
        self.liverPanel.dumpConfig.connect(self._onDumpRoomConfig)  # 保存房间配置
        self.liverPanel.refreshIDList.connect(self.refreshPlayerStatus)  # 刷新播放器
        self.liverPanel.startLiveList.connect(self.startLiveTip)  # 开播提醒
        self.scrollArea.setWidget(self.liverPanel)
        self.scrollArea.multipleTimes.connect(self.changeLiverPanelLayout)
        self.scrollArea.addLiver.connect(self.liverPanel.openLiverRoomPanel)
        self.scrollArea.clearAll.connect(self.clearLiverPanel)
        self.addButton.clicked.connect(self.liverPanel.openLiverRoomPanel)
        self.liverPanel.updatePlayingStatus(self.config["player"])
        progressText.setText("设置主播选择控制...")

        # ---- 菜单设置 ----
        self.optionMenu = RoundMenu("布局与面板", self)
        self.controlBarLayoutToken = self.config["control"]
        layoutConfigAction = QAction("布局方式", self, triggered=self.openLayoutSetting)
        self.optionMenu.addAction(layoutConfigAction)
        self.optionMenu.addAction(self.controlDock.toggleViewAction())
        self.optionMenu.addAction(self.cardDock.toggleViewAction())
        resetWorkspaceAction = QAction(
            "恢复默认面板布局", self, triggered=self.resetDockLayout
        )
        self.optionMenu.addAction(resetWorkspaceAction)
        self.optionMenu.addSeparator()
        controlPanelAction = QAction("显示 / 隐藏工作面板(H)", self, triggered=self.openControlPanel)
        self.optionMenu.addAction(controlPanelAction)
        self.fullScreenAction = QAction("全屏(F) / 退出(Esc)", self, triggered=self.fullScreen)
        self.optionMenu.addAction(self.fullScreenAction)
        exportConfig = QAction("导出预设", self, triggered=self.exportConfig)
        self.optionMenu.addAction(exportConfig)
        importConfig = QAction("导入预设", self, triggered=self.importConfig)
        self.optionMenu.addAction(importConfig)
        progressText.setText("设置选项菜单...")

        self.versionMenu = RoundMenu("帮助", self)
        bilibiliAction = QAction("B站视频", self, triggered=self.openBilibili)
        self.versionMenu.addAction(bilibiliAction)
        aboutAction = QAction("快捷键与关于", self, triggered=self.openVersion)
        self.versionMenu.addAction(aboutAction)
        otherDDMenu = self.versionMenu.addMenu("其他DD系列工具 ►")
        DDSubtitleAction = QAction("DD烤肉机", self, triggered=self.openDDSubtitle)
        otherDDMenu.addAction(DDSubtitleAction)
        DDThanksAction = QAction("DD答谢机", self, triggered=self.openDDThanks)
        otherDDMenu.addAction(DDThanksAction)
        progressText.setText("设置帮助菜单...")

        self.versionMenu.addSeparator()
        githubAction = QAction("GitHub", self, triggered=self.openGithub)
        self.versionMenu.addAction(githubAction)
        feedAction = QAction("投喂作者", self, triggered=self.openFeed)
        self.versionMenu.addAction(feedAction)
        progressText.setText("设置关于菜单...")

        self.loginMenu = RoundMenu("B站账号", self)
        self._rebuildLoginMenu()

        # 鼠标和计时器
        self.oldMousePos = QPoint(0, 0)  # 初始化鼠标坐标
        self.hideMouseCnt = 90
        self.mouseTrackTimer = QTimer(self)
        self.mouseTrackTimer.timeout.connect(self.checkMousePos)
        self.mouseTrackTimer.start(200)  # 0.2s检测一次（降低开销）
        # moveEvent 防抖：停止移动后 200ms 再更新弹幕基准视口
        self._viewport_debounce = QTimer(self)
        self._viewport_debounce.setSingleShot(True)
        self._viewport_debounce.setInterval(200)
        self._viewport_debounce.timeout.connect(self._onViewportDebounced)
        progressText.setText("设置UI...")
        self.checkDanmmuProvider = CheckDanmmuProvider()
        self.checkDanmmuProvider.start()
        self.loadDockLayout()
        logging.info("UI构造完毕")

        if self.config["checkUpdate"]:
            self.updateChecker()


    def setPlayer(self):
        for index, layoutConfig in enumerate(self.config["layout"]):
            roomID = self.config["player"][index]
            videoWidget = self.videoWidgetList[index]
            videoWidget.roomID = str(roomID)  # 转一下防止格式出错
            y, x, h, w = layoutConfig
            self.mainLayout.addWidget(videoWidget, y, x, h, w)
            self.videoWidgetList[index].show()
        self.videoIndex = 0
        # 并行启动所有已配置房间的信息获取，替代串行 100ms timer
        for vw in self.videoWidgetList:
            if vw.roomID != "0":
                vw.mediaReload()
            else:
                vw.playerRestart()

    def _connectVideoWidget(self, videoWidget):
        videoWidget.mutedChanged.connect(self.mutedChanged)
        videoWidget.volumeChanged.connect(self.volumeChanged)
        videoWidget.amplifyChanged.connect(self.amplifyChanged)
        videoWidget.addMedia.connect(self.addMedia)
        videoWidget.deleteMedia.connect(self.deleteMedia)
        videoWidget.exchangeMedia.connect(self.exchangeMedia)
        videoWidget.changeQuality.connect(self.setQuality)
        videoWidget.setDanmu.connect(self.setDanmu)
        videoWidget.popWindow.connect(self.popWindow)
        videoWidget.hideBarKey.connect(self.openControlPanel)
        videoWidget.fullScreenKey.connect(self.fullScreen)
        videoWidget.muteExceptKey.connect(self.muteExcept)
        videoWidget.mediaMute(self.config["muted"][videoWidget.id % 16], emit=False)
        videoWidget.slider.setValue(self.config["volume"][videoWidget.id % 16])
        videoWidget.quality = self.config["quality"][videoWidget.id % 16]
        videoWidget.audioChannel = self.config["audioChannel"][videoWidget.id % 16]
        videoWidget.setDanmakuBaseViewport(self._resolveDanmakuBaseViewport())
        videoWidget.danmakuEvent.connect(self._recordDanmakuEvent)
        if videoWidget.top:
            videoWidget.closePopWindow.connect(self.closePopWindow)

    def _recordDanmakuEvent(self, event):
        if self.config.get("danmakuRecordEnabled", False):
            try:
                accepted = self.danmakuRecorder.append(event)
                if not accepted and self.danmakuRecorder.dropped_count:
                    count = self.danmakuRecorder.dropped_count
                    if count == 1 or count % 100 == 0:
                        logging.warning("弹幕记录队列已满，已丢弃 %d 条", count)
                if self.danmakuRecorder.error is not None:
                    self.config["danmakuRecordEnabled"] = False
                    logging.error("弹幕记录已禁用：%s", self.danmakuRecorder.error)
                    if not getattr(self, "_danmakuRecordErrorShown", False):
                        self._danmakuRecordErrorShown = True
                        info(self, "弹幕记录", "弹幕记录写入失败，已自动停用")
            except Exception:
                logging.exception("弹幕记录接收失败")

    def _iterVideoWidgets(self, include_popups=False):
        for videoWidget in self.videoWidgetList:
            yield videoWidget
        if include_popups:
            for videoWidget in self.popVideoWidgetList:
                if videoWidget is not None:
                    yield videoWidget

    def _getOrCreatePopVideoWidget(self, index):
        videoWidget = self.popVideoWidgetList[index]
        if videoWidget is not None:
            return videoWidget

        volume = self.config["volume"][index]
        videoWidget = VideoWidget(
            index + 16,
            volume,
            self.cacheFolder,
            True,
            "悬浮窗",
            [1280, 720],
            textSetting=self.config["danmu"][index],
            rollingSetting=self.config["rollingDanmu"],
            maxCacheSize=self.config["maxCacheSize"],
            saveCachePath=self.config["saveCachePath"],
            startWithDanmu=self.config["startWithDanmu"],
            hardwareDecode=self.config["hardwareDecode"],
            sessionData=self.config["sessionData"],
            credential=self.config["credential"],
        )
        self._connectVideoWidget(videoWidget)
        self.popVideoWidgetList[index] = videoWidget
        return videoWidget

    def _getStartLiveWindow(self):
        if self.startLiveWindow is None:
            self.startLiveWindow = StartLiveWindow()
        return self.startLiveWindow

    def addMedia(self, info):  # 窗口 房号
        id, roomID = info
        if not (0 <= id < MAX_WINDOWS):  # 防御：悬浮窗(id=16..31)的播放记录不写入主窗口 config
            return
        self.config["player"][id] = roomID
        self.liverPanel.updatePlayingStatus(self.config["player"])
        self.configManager.save()

    def deleteMedia(self, id):
        if not (0 <= id < MAX_WINDOWS):  # 防御：悬浮窗 id 越界时直接忽略
            return
        self.config["player"][id] = 0
        self.liverPanel.updatePlayingStatus(self.config["player"])
        self.configManager.save()

    def exchangeMedia(self, info):  # 交换播放窗口的函数
        fromID, fromRoomID, toID, toRoomID = info  # 交换数据
        # 防御：悬浮窗(id=16..31)的拖放交换不涉及主窗口列表，直接忽略
        if not (0 <= fromID < MAX_WINDOWS) or not (0 <= toID < MAX_WINDOWS):
            logging.warning("exchangeMedia 忽略越界 id: from=%s to=%s", fromID, toID)
            return
        # 配置与窗口一起迁移，保证重启后各槽位仍对应原来的可见状态。
        for key in ("quality", "audioChannel", "volume", "volumeAmplify", "muted", "translator", "danmu"):
            values = self.config.get(key)
            if isinstance(values, list) and fromID < len(values) and toID < len(values):
                values[fromID], values[toID] = values[toID], values[fromID]
        # 待交换的两个控件
        fromVideo, toVideo = self.videoWidgetList[fromID], self.videoWidgetList[toID]
        fromVideo.id, toVideo.id = toID, fromID  # 交换id
        fromVideo.topLabel.setText(fromVideo.topLabel.text().replace("窗口%s" % (fromID + 1), "窗口%s" % (toID + 1)))
        toVideo.topLabel.setText(toVideo.topLabel.text().replace("窗口%s" % (toID + 1), "窗口%s" % (fromID + 1)))

        # The room and all its runtime settings travel with the widget. Applying
        # a second swap only for differently sized cells desynchronizes config.
        for videoWidget in (fromVideo, toVideo):
            videoWidget.horiPercent = DISPLAY_RATIOS[videoWidget.textSetting.horizontal_index]
            videoWidget.vertPercent = DISPLAY_RATIOS[videoWidget.textSetting.vertical_index]
            videoWidget.filters = videoWidget.textSetting.translate_filters.split(" ")
            videoWidget.applyDanmuSettings()

        # 交换控件列表
        self.videoWidgetList[fromID], self.videoWidgetList[toID] = toVideo, fromVideo
        self.config["player"][toID] = fromRoomID  # 记录config
        self.config["player"][fromID] = toRoomID
        self.configManager.save()
        # self.changeLayout(self.config['layout'])  # 刷新layout
        # 交换前保存弹幕机归一化坐标（基于旧窗口尺寸；addWidget 触发的 resizeEvent 会用旧绝对偏移重算比例，故必须提前捕获）
        danmuRatios = {}
        for videoWidget in (fromVideo, toVideo):
            if videoWidget.textBrowser is not None:
                danmuRatios[id(videoWidget)] = (videoWidget.deltaX, videoWidget.deltaY)

        # 用新的方法直接交换两个窗口
        fromLayout, toLayout = self.config["layout"][fromID], self.config["layout"][toID]
        y, x, h, w = fromLayout
        self.mainLayout.addWidget(toVideo, y, x, h, w)
        y, x, h, w = toLayout
        self.mainLayout.addWidget(fromVideo, y, x, h, w)

        # 强制同步重新布局，确保下面按比例重算时读到交换后的新窗口尺寸
        self.mainLayout.activate()

        # 弹幕机坐标按比例重算：窗口交换后尺寸可能不同，保持弹幕机相对视频区域的位置不变
        for videoWidget in (fromVideo, toVideo):
            savedRatio = danmuRatios.get(id(videoWidget))
            if savedRatio is None:
                continue
            videoPos = videoWidget.mapToGlobal(videoWidget.videoFrame.pos())
            target = QPoint(
                videoPos.x() + round(savedRatio[0] * videoWidget.width()),
                videoPos.y() + round(savedRatio[1] * videoWidget.height()),
            )
            videoWidget.moveTextBrowser(target)  # 重定位 + 边界钳制 + 刷新 textPosDelta/deltaX/deltaY

    def clearLiverPanel(self):  # 清空卡片槽
        confirm(
            self, "清空卡片槽", "注意：是否要清空卡片槽？",
            on_result=lambda ok: self.liverPanel.deleteAll() if ok else None,
            ok_text="是", cancel_text="否",
        )

    def setDanmu(self):
        # 只写入发出信号的播放器；遍历全部悬浮窗会让隐藏旧副本覆盖主层最新设置。
        sender = self.sender()
        if sender is None:
            widgets = self.videoWidgetList
        else:
            widgets = [sender]
        for videoWidget in widgets:
            index = getattr(videoWidget, "id", -1) % MAX_WINDOWS
            if 0 <= index < MAX_WINDOWS:
                self.config["danmu"][index] = videoWidget.textSetting.to_config_list()
        self.configManager.save()

    def _resolveDanmakuBaseViewport(self):
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return QSize(1920, 1080)
        geometry = screen.geometry()
        return QSize(max(geometry.width(), 1), max(geometry.height(), 1))

    def _applyDanmakuBaseViewport(self):
        viewport = self._resolveDanmakuBaseViewport()
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setDanmakuBaseViewport(viewport)

    def openGlobalDanmuSetting(self):
        """All global danmaku controls share the same settings page and draft."""
        self.openSettingsDialog(section="danmaku")

    def _applyDanmuIconTheme(self, dark=None):
        """"弹幕设置" 按钮图标用 Fluent 设置图标，随全局明暗主题自动适配。"""
        self.danmuAction.setIcon(Icon(FluentIcon.SETTING))

    def _openAllDanmakuMachines(self):
        """弹幕机控制台：打开所有窗口的弹幕机"""
        for video_widget in self.videoWidgetList:
            video_widget.showTextBrowser()
        info(self, "弹幕机", "已打开全部弹幕机（可在各窗口右键/H 键控制）")

    def showAddButton(self, height):
        if height < 150:
            self.addButton.hide()
        else:
            self.addButton.show()

    def setTranslator(self, info):
        id, token = info  # 窗口 同传显示布尔值
        if not (0 <= id < MAX_WINDOWS):  # 防御：悬浮窗(id=16..31)设置不写入主窗口 config
            return
        self.config["translator"][id] = token
        self.configManager.save()

    def setQuality(self, info):
        id, quality = info  # 窗口 画质
        if not (0 <= id < MAX_WINDOWS):
            return
        self.config["quality"][id] = quality
        self.configManager.save()

    def setAudioChannel(self, info):
        id, audioChannel = info  # 窗口 音效
        if not (0 <= id < MAX_WINDOWS):
            return
        self.config["audioChannel"][id] = audioChannel
        self.configManager.save()

    def popWindow(self, info):  # 悬浮窗播放
        id, roomID, quality, showMax, startWithDanmu = info
        if not (0 <= id < len(self.videoWidgetList)) or str(roomID) in ("", "0"):
            return
        logging.info("%s 进入悬浮窗模式, 弹幕?: %s" % (roomID, startWithDanmu))
        pop_video_widget = self._getOrCreatePopVideoWidget(id)
        pop_video_widget.roomID = roomID
        source = self.videoWidgetList[id]
        pop_video_widget.copyPlaybackSettingsFrom(source)
        # 恢复上次的悬浮窗位置（分辨率变化时 clamp 到可见区域），
        # 否则每次都在默认位置弹出，用户拖到别处后下次又回默认
        try:
            from PySide6.QtCore import QByteArray

            geom = QByteArray().fromBase64(self.config.get("popupGeometry", "").encode("ASCII"))
            restored = pop_video_widget.restoreGeometry(geom)
            if not restored:
                pop_video_widget.resize(1280, 720)
            # 确保窗口主体落在可见屏幕内（上次所在屏幕已断开/分辨率变化）
            screen = QApplication.screenAt(pop_video_widget.frameGeometry().center())
            if screen is None:
                pop_video_widget.resize(1280, 720)
                pop_video_widget.move(100, 100)
        except Exception:
            pop_video_widget.resize(1280, 720)
        pop_video_widget.show()
        pop_video_widget.setDanmakuBaseViewport(self._resolveDanmakuBaseViewport())
        if startWithDanmu:
            pop_video_widget.showDanmu()
        if showMax:
            pop_video_widget.showMaximized()
        pop_video_widget.mediaReload()

    def amplifyChanged(self, info):
        id, amp = info
        if not (0 <= id < MAX_WINDOWS):
            return
        self.config["volumeAmplify"][id] = amp
        self.configManager.save()

    def mutedChanged(self, mutedInfo):
        id, muted = mutedInfo
        if not (0 <= id < MAX_WINDOWS):  # 防御：悬浮窗音量操作不写入主窗口 config
            return
        token = 2 if muted else 1
        self.config["muted"][id] = token

    def volumeChanged(self, volumeInfo):
        id, value = volumeInfo
        if not (0 <= id < MAX_WINDOWS):
            return
        self.config["volume"][id] = value

    def globalMediaPlay(self):
        if self.globalPlayToken:
            force = 1
            self.play.setIcon(Icon(FluentIcon.PLAY))
        else:
            force = 2
            self.play.setIcon(Icon(FluentIcon.PAUSE))
        self.globalPlayToken = not self.globalPlayToken
        for videoWidget in self.videoWidgetList:
            videoWidget.mediaPlay(force, setUserPause=True)

    def globalMediaReload(self):
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            if not videoWidget.isHidden():
                videoWidget.mediaReload()

    def globalMediaMute(self, force=None):
        if self.globalMuteToken:
            force = 1
            self.volumeButton.setIcon(Icon(FluentIcon.VOLUME))
        else:
            force = 2
            self.volumeButton.setIcon(Icon(FluentIcon.MUTE))
        self.globalMuteToken = not self.globalMuteToken
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.mediaMute(force)
        self.config["muted"] = [force] * MAX_WINDOWS

    def globalSetVolume(self, value):
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setVolume(value)
        self.config["volume"] = [value] * MAX_WINDOWS
        self.config["globalVolume"] = value

    def globalMediaStop(self):
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.mediaStop()

    def setGlobalDanmuOpacity(self, value):
        if value < 7:
            value = 7  # 最小透明度
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setDanmuOpacity(value)
        self.configManager.save()

    def setGlobalHorizontalPercent(self, index):  # 设置弹幕框水平宽度
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setHorizontalPercent(index)
        self.configManager.save()

    def setGlobalVerticalPercent(self, index):  # 设置弹幕框垂直高度
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setVerticalPercent(index)
        self.configManager.save()

    def setGlobalTranslateBrowser(self, index):
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setTranslateBrowser(index)
        self.configManager.save()

    def setGlobalShowEnterRoom(self, index):
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setMsgsBrowser(index)
        self.configManager.save()

    def setGlobalTranslateFilter(self, filterWords):
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setTranslateFilter(filterWords)
        self.configManager.save()

    def setGlobalFontSize(self, index):
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setFontSize(index)
        self.configManager.save()

    def setGlobalRollingDanmuOpacity(self, value):
        self.config["rollingDanmu"]["opacity"] = max(7, int(value))
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setRollingDanmuOpacity(value, emit_signal=False)
        self.configManager.save()

    def setGlobalRollingDanmuDisplayArea(self, index):
        self.config["rollingDanmu"]["display_area"] = max(0, min(int(index), 9))
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setRollingDanmuDisplayArea(index, emit_signal=False)
        self.configManager.save()

    def setGlobalRollingDanmuFontSize(self, index):
        self.config["rollingDanmu"]["font_size"] = max(0, min(int(index), 20))
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setRollingDanmuFontSize(index, emit_signal=False)
        self.configManager.save()

    def setGlobalRollingDanmuFontFamily(self, family):
        family = str(family).strip() or "Microsoft YaHei"
        self.config["rollingDanmu"]["font_family"] = family
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setRollingDanmuFontFamily(family, emit_signal=False)
        self.configManager.save()

    def setGlobalRollingDanmuSpeed(self, value):
        self.config["rollingDanmu"]["speed_percent"] = max(50, min(int(value), 200))
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setRollingDanmuSpeed(value, emit_signal=False)
        self.configManager.save()

    def setGlobalRollingDanmuStrokeWidth(self, value):
        self.config["rollingDanmu"]["stroke_width"] = max(0, min(int(value), 60))
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setRollingDanmuStrokeWidth(value, emit_signal=False)
        self.configManager.save()

    def setGlobalRollingDanmuShadowEnabled(self, enabled):
        self.config["rollingDanmu"]["shadow_enabled"] = bool(enabled)
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setRollingDanmuShadowEnabled(enabled, emit_signal=False)
        self.configManager.save()

    def setGlobalRollingDanmuShadowStrength(self, value):
        self.config["rollingDanmu"]["shadow_strength"] = max(0, min(int(value), 100))
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setRollingDanmuShadowStrength(value, emit_signal=False)
        self.configManager.save()

    def setGlobalRollingDanmuTopEnabled(self, enabled):
        self.config["rollingDanmu"]["top_enabled"] = bool(enabled)
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setRollingDanmuTopEnabled(enabled, emit_signal=False)
        self.configManager.save()

    def setGlobalRollingDanmuBottomEnabled(self, enabled):
        self.config["rollingDanmu"]["bottom_enabled"] = bool(enabled)
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setRollingDanmuBottomEnabled(enabled, emit_signal=False)
        self.configManager.save()

    def globalQuality(self, quality):
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.quality = quality
            if not videoWidget.isHidden():  # 窗口没有被隐藏
                videoWidget.mediaReload()
        self.config["quality"] = [quality] * MAX_WINDOWS
        self.configManager.save()

    def globalAudioChannel(self, audioChannel):
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.set_audio_channel(audioChannel)
        self.config["audioChannel"] = [audioChannel] * MAX_WINDOWS
        self.configManager.save()

    def setDecode(self, hardwareDecodeToken):
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.setHardwareDecode(hardwareDecodeToken)
        self.config["hardwareDecode"] = hardwareDecodeToken
        self.configManager.save()

    def setStartLive(self, token):
        self.config["showStartLive"] = token
        self.configManager.save()

    @staticmethod
    def _toggleDock(dock):
        if dock.isVisible():
            dock.hide()
        else:
            dock.show()
            dock.raise_()

    def _showNavigationMenu(self, route, menu):
        button = self.navigationInterface.widget(route)
        menu.popup(button.mapToGlobal(QPoint(0, button.height())))

    def openControlPanel(self):
        """H 键同时显示或隐藏控制台与卡片面板。"""
        should_show = not (self.controlDock.isVisible() and self.cardDock.isVisible())
        self.controlDock.setVisible(should_show)
        self.cardDock.setVisible(should_show)
        if should_show:
            self.controlDock.raise_()
            self.cardDock.raise_()
        self.controlBarLayoutToken = should_show

    def openVersion(self):
        self.openSettingsDialog(section="about")

    def openSettingsDialog(self, tab_index=None, *, section=None):
        """打开统一设置面板（非模态，缓存复用）。"""
        if not hasattr(self, "_settingsDialog") or self._settingsDialog is None:
            self._settingsDialog = SettingsDialog(
                self,
                self.config,
                self.configManager,
                danmu_panel_fn=self.openGlobalDanmuSetting,
                layout_panel_fn=self.openLayoutSetting,
            )
            self._settingsDialog.applied.connect(self._applySettingsToWindows)
        if section is None and isinstance(tab_index, int) and not isinstance(tab_index, bool):
            section = {0: "playback", 1: "danmaku", 2: "cache", 3: "workspace", 4: "appearance", 5: "about"}.get(tab_index)
        if section is not None:
            self._settingsDialog.selectSection(section)
        self._settingsDialog.show()
        self._settingsDialog.raise_()
        self._settingsDialog.activateWindow()

    def _applySettingsToWindows(self):
        """设置应用后：把新配置同步到所有播放窗口（音量/弹幕/滚动弹幕）

        配置加载与播放器运行时对象是独立副本，因此这里显式同步。"""
        try:
            volume = self.config.get("globalVolume", 30)
            for video_widget in self._iterVideoWidgets(include_popups=True):
                video_widget.setVolume(volume)
                video_widget.setHardwareDecode(self.config.get("hardwareDecode", True))
                index = video_widget.id % MAX_WINDOWS
                video_widget.set_audio_channel(self.config["audioChannel"][index])
                quality = self.config["quality"][index]
                quality_changed = video_widget.quality != quality
                video_widget.quality = quality
                from app.danmaku.settings import DanmakuSettings
                video_widget.textSetting = DanmakuSettings.from_config_list(self.config["danmu"][index])
                video_widget.rollingSetting = dict(self.config.get("rollingDanmu", video_widget.rollingSetting))
                video_widget.applyDanmuSettings()
                if quality_changed and str(video_widget.roomID) not in ("", "0") and not video_widget.isHidden():
                    video_widget.mediaReload()
        except Exception:
            logging.exception("应用设置到播放窗口失败")

    def openGithub(self):
        QDesktopServices.openUrl(QUrl(r"https://github.com/BaoZiFly-233/DD_Monitor"))

    def openBilibili(self):
        QDesktopServices.openUrl(QUrl(r"https://www.bilibili.com/video/BV14v411s7WE"))

    def openDDSubtitle(self):
        QDesktopServices.openUrl(QUrl(r"https://www.bilibili.com/video/BV1p5411b7o7"))

    def openDDThanks(self):
        QDesktopServices.openUrl(QUrl(r"https://www.bilibili.com/video/BV1Di4y1L7T2"))

    def openCacheSetting(self):
        """缓存配置统一收敛到设置窗口，避免维护重复表单。"""
        self.openSettingsDialog(section="playback")

    def openLoginPage(self):
        self.loginDialog.show()

    def updateSessionData(self, sessionData):
        logging.info(f"[LOGIN] updateSessionData: len={len(sessionData)}")
        if not sessionData:
            import traceback

            logging.warning("[LOGIN] *** sessionData 被清空！调用栈: ***\n" + "".join(traceback.format_stack()))
        self.sessionData = sessionData
        self.config["sessionData"] = sessionData
        self.credential = normalize_credential_data(self.config.get("credential", {}), sessdata=sessionData)
        self.config["credential"] = self.credential
        if not sessionData:
            self.config["loginUserInfo"] = {}
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            if hasattr(videoWidget, "applyCredentialContext"):
                videoWidget.applyCredentialContext(sessionData=sessionData)
            else:
                videoWidget.sessionData = sessionData
        self.liverPanel.setSessionData(sessionData)
        self.configManager.save()
        if sessionData:
            self.globalMediaReload()

    def updateCredential(self, credential):
        self.credential = normalize_credential_data(credential)
        self.config["credential"] = self.credential
        # 防御：传入的 credential 若未携带 sessdata（如扫码 URL 无 SESSDATA 参数），
        # 保留现有 sessionData，避免覆盖清空导致菜单退回"扫码登录"、播放失效
        sessdata = self.credential.get("sessdata", "") or self.sessionData or self.config.get("sessionData", "")
        self.sessionData = sessdata
        self.config["sessionData"] = sessdata
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            if hasattr(videoWidget, "applyCredentialContext"):
                videoWidget.applyCredentialContext(
                    sessionData=self.sessionData,
                    credential=self.credential,
                )
            else:
                if hasattr(videoWidget, "credential"):
                    videoWidget.credential = self.credential
                videoWidget.sessionData = self.sessionData
        if hasattr(self.liverPanel, "setCredential"):
            self.liverPanel.setCredential(self.credential)
        if any(self.credential.values()):
            self.credentialRefreshTimer.start()
        else:
            self.credentialRefreshTimer.stop()
        self.configManager.save()

    def refreshCredentialIfNeeded(self):
        if self.credentialRefreshWorker is not None and self.credentialRefreshWorker.isRunning():
            logging.info("[LOGIN] 凭据刷新任务已在运行，跳过")
            return
        self.credentialRefreshWorker = CredentialRefreshWorker(self.credential, self.sessionData)
        self.credentialRefreshWorker.refreshed.connect(self._onCredentialRefreshed)
        self.credentialRefreshWorker.failed.connect(self._onCredentialRefreshFailed)
        self.credentialRefreshWorker.skipped.connect(self._onCredentialRefreshSkipped)
        self.credentialRefreshWorker.finished.connect(self._onCredentialRefreshFinished)
        self.credentialRefreshWorker.start()

    def _onCredentialRefreshed(self, refreshed):
        logging.info("[LOGIN] 凭据刷新成功")
        self.updateCredential(refreshed)
        self.loginDialog.setSessionData(refreshed.get("sessdata", ""))

    def _onCredentialRefreshFailed(self, error):
        logging.warning(f"[LOGIN] 凭据刷新失败: {error}")

    def _onCredentialRefreshSkipped(self, reason):
        # 仅缺 bili_jct 时跳过续期，属正常情况而非错误：读操作不受影响
        logging.info("[LOGIN] 凭据续期跳过（非错误）: %s", reason)

    def _onCredentialRefreshFinished(self):
        if self.credentialRefreshWorker is not None:
            self.credentialRefreshWorker.deleteLater()
            self.credentialRefreshWorker = None

    def updateLogin(self, login):
        if not login:
            self.setWindowTitle(f"DD监控室{self.versionDisplay} - 未登录")
            # 登出：清除 sessionData 与缓存的用户信息
            self.config["sessionData"] = ""
            self.config["credential"] = {}
            self.config["loginUserInfo"] = {}
            for videoWidget in self._iterVideoWidgets(include_popups=True):
                if hasattr(videoWidget, "applyCredentialContext"):
                    videoWidget.applyCredentialContext(sessionData="", credential={})
                else:
                    videoWidget.sessionData = ""
                    if hasattr(videoWidget, "credential"):
                        videoWidget.credential = {}
            self.configManager.save()
            self._rebuildLoginMenu()
        else:
            self.setWindowTitle(f"DD监控室{self.versionDisplay} - 已登录")
            self._rebuildLoginMenu()

    # ================================================================
    # 「B站账号」菜单 — 登录入口完全收敛到菜单栏
    # ================================================================

    def _addLoginInfoAction(self, text):
        """以不可交互的菜单项展示登录信息（UID/账号名）

        RoundMenu 是自绘菜单（QListWidget），QWidgetAction 不会渲染；
        用 addWidget(selectable=False)：不可点击、颜色保持正常
        （disabled 的 QAction 会呈灰色，用户误以为登录异常）。
        """
        label = BodyLabel(text)
        label.setContentsMargins(8, 2, 8, 2)
        label.setFixedHeight(24)  # 紧凑行高，避免信息项撑高整个菜单
        # 信息项撑满标准菜单宽度（登录信息是整行展示，文字宽会让菜单
        # 显得窄、右侧大片空白）
        label.setMinimumWidth(160)
        label.setStyleSheet("background: transparent;")
        self.loginMenu.addWidget(label, selectable=False)

    def _rebuildLoginMenu(self):
        """根据登录状态重建「B站账号」菜单

        未登录：扫码登录…
        已登录（验证中）：占位提示 + 退出登录
        已登录：账号名 / UID / 打开个人空间 / 切换账号 / 退出登录
        """
        self.loginMenu.clear()
        info = self.config.get("loginUserInfo", {})
        uname = info.get("uname", "")
        uid = info.get("uid", "")
        if uname and self.config.get("sessionData"):
            self._addLoginInfoAction(f"{uname}")
            self._addLoginInfoAction(f"UID: {uid}")
            self.loginMenu.addSeparator()
            self.loginMenu.addAction(QAction("打开个人空间", self, triggered=self.openUserSpace))
            self.loginMenu.addAction(QAction("切换账号", self, triggered=self.switchAccount))
            self.loginMenu.addAction(QAction("退出登录", self, triggered=self.logoutAccount))
        elif self.config.get("sessionData"):
            # 已登录但用户信息未就绪（网络验证中或失败）— 保留退出入口
            pending = QAction("已登录（验证中…）", self)
            pending.setEnabled(False)
            self.loginMenu.addAction(pending)
            self.loginMenu.addSeparator()
            self.loginMenu.addAction(QAction("退出登录", self, triggered=self.logoutAccount))
        else:
            self.loginMenu.addAction(QAction("扫码登录…", self, triggered=self.openLoginPage))

    def openUserSpace(self):
        """打开当前账号的 B站个人空间"""
        uid = self.config.get("loginUserInfo", {}).get("uid", "")
        if not uid:
            logging.warning("[LOGIN] 当前没有可打开的用户 UID")
            return
        QDesktopServices.openUrl(QUrl(f"https://space.bilibili.com/{uid}"))

    def switchAccount(self):
        """切换账号：退出当前登录并弹出扫码窗"""
        confirm(
            self, "切换账号", "切换账号需要先退出当前登录，是否继续？",
            on_result=lambda ok: self._doSwitchAccount() if ok else None,
            ok_text="是", cancel_text="否",
        )

    def _doSwitchAccount(self):
        self.updateLogin(False)
        self.openLoginPage()

    def logoutAccount(self):
        """退出登录"""
        confirm(
            self, "退出登录", "确定要退出当前 B站账号吗？",
            on_result=lambda ok: self.updateLogin(False) if ok else None,
            ok_text="是", cancel_text="否",
        )

    def _onDumpRoomConfig(self):
        """回写房间列表到 config 并保存 — 否则 roomid 永不持久化"""
        self.config["roomid"] = dict(self.liverPanel.roomIDDict)
        self.configManager.save()

    def onUserInfoReady(self, info):
        """登录成功后收到用户信息，更新标题并自动获取关注列表"""
        uname = info.get("uname", "")
        uid = info.get("uid", 0)
        self.config["loginUserInfo"] = {
            "uid": uid,
            "uname": uname,
            "face": info.get("face", ""),
            "level": info.get("level", 0),
        }
        self.configManager.save()
        self.setWindowTitle(f"DD监控室{self.versionDisplay} - {uname}")
        self._rebuildLoginMenu()
        # 确保 liverPanel 已持有 sessionData（启动恢复 session 时不会触发 updateSessionData）
        sessdata = getattr(self, "sessionData", "") or self.config.get("sessionData", "")
        if sessdata:
            self.liverPanel.setSessionData(sessdata)
        if self.credential and hasattr(self.liverPanel, "setCredential"):
            self.liverPanel.setCredential(self.credential)
        # 自动填入 UID 并获取关注列表
        if uid:
            self.liverPanel.autoFetchFollows(str(uid))

    def openFeed(self):
        if self._pay is None:
            from app.ui.pay import pay

            self._pay = pay()
        self._pay.hide()
        self._pay.show()
        # 线程未运行才启动，避免重复 start 警告
        if not self._pay.thankToBoss.isRunning():
            self._pay.thankToBoss.start()

    def checkMousePos(self):
        newMousePos = QCursor.pos()
        if newMousePos != self.oldMousePos:
            # 仅在光标形状不同时才设置，避免鼠标持续移动时每 200ms 重复
            # setCursor 造成光标抖动/子控件光标被反复覆盖
            if self.cursor().shape() != Qt.ArrowCursor:
                self.setCursor(Qt.ArrowCursor)  # 鼠标动起来就显示
            self.oldMousePos = newMousePos
            self.hideMouseCnt = 10  # 刷新隐藏鼠标的间隔（200ms * 10 = 2s）
        if self.hideMouseCnt > 0:
            self.hideMouseCnt -= 1
        elif self.hideMouseCnt == 0:
            self.hideMouseCnt = -1  # 标记已隐藏，避免重复操作
            self.setCursor(Qt.BlankCursor)  # 计数归零隐藏鼠标
            # 一次性遍历（含悬浮窗），隐藏所有控制条
            for videoWidget in self._iterVideoWidgets(include_popups=True):
                videoWidget.topLabel.hide()  # 隐藏播放窗口的控制条
                videoWidget.frame.hide()

    def moveEvent(self, event):  # 捕获主窗口moveEvent来实时同步弹幕机位置
        # 无边框窗口初始化（super().__init__）期间 moveEvent 会提前触发，
        # 此时 _viewport_debounce 尚未创建，直接跳过
        if not hasattr(self, "_viewport_debounce"):
            return
        # 防抖：moveEvent 高频触发，_applyDanmakuBaseViewport 会遍历所有窗口并
        # 触发 applyDanmuSettings（重操作），合并为停止移动后 200ms 执行一次
        if not self._viewport_debounce.isActive():
            self._viewport_debounce.start()
        for videoWidget in self.videoWidgetList:
            if videoWidget.textBrowser is None:
                continue
            videoPos = videoWidget.mapToGlobal(videoWidget.videoFrame.pos())  # videoFrame的坐标要转成globalPos
            videoWidget.textBrowser.move(videoPos + videoWidget.textPosDelta)
            videoWidget.textPosDelta = videoWidget.textBrowser.pos() - videoPos

    def _onViewportDebounced(self):
        self._applyDanmakuBaseViewport()

    def hideEvent(self, e: QHideEvent) -> None:
        """主窗口隐藏：关闭、最小化
        隐藏所有弹幕机
        """
        logging.debug("主窗口已隐藏")
        if not hasattr(self, "videoWidgetList"):  # 无边框初始化期间可能提前触发
            return
        for videoWidget in self.videoWidgetList:
            videoWidget.hideTextBrowser()

    def showEvent(self, e: QShowEvent) -> None:
        """主窗口显示：打开、最大化

        仅首次显示时弹开设了弹幕的弹幕机；后续每次 show（最小化恢复、
        任务栏点击等）不再重复弹出 — 否则所有弹幕姬会突然蹦出来置顶。
        """
        logging.debug("主窗口已显示")
        if not hasattr(self, "videoWidgetList"):  # 无边框初始化期间可能提前触发
            return
        if not getattr(self, "_danmaku_initial_shown", False):
            self._danmaku_initial_shown = True
            self._applyDanmakuBaseViewport()
            for index, videoWidget in enumerate(self.videoWidgetList):
                if self.config["danmu"][index][0] and not videoWidget.isHidden():
                    videoWidget.showTextBrowser()

    def closeEvent(self, event):
        self.hide()
        if self.layoutSettingPanel is not None:
            self.layoutSettingPanel.close()
        self.liverPanel.closeAddLiverRoomWidget()
        # 等待轮询线程退出后再继续 — 否则进程退出时线程阻塞在 HTTP 请求中
        # 会被强杀，触发原生 access violation 崩溃（FlClash 代理下尤为常见）
        self.liverPanel.collectLiverInfo.stop()
        self.liverPanel.collectLiverInfo.wait(5000)
        # DNS 解析线程：解释器退出时若仍在运行（dnspython 阻塞中）会导致
        # 非零退出码（实测 127）；等待其退出，超时由末尾硬退出兜底
        if self.checkDanmmuProvider.isRunning():
            self.checkDanmmuProvider.wait(3000)
        self.loginDialog.close()
        # 先停止所有窗口的取流线程（发停止信号），再并行等待退出，
        # 避免串行 wait(3000) × N 窗口导致最长 48s 的退出延迟
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.getMediaURL.recordToken = False
            videoWidget.checkPlaying.stop()
            videoWidget.mediaStop(deleteMedia=False)  # 不要清除播放窗记录
        _wait_threads = [vw.getMediaURL for vw in self._iterVideoWidgets(include_popups=True) if vw.getMediaURL.isRunning()]
        if _wait_threads:
            # QThread.wait 的单位是毫秒；逐个等待会放大退出延迟，且旧实现
            # 把 join(4000) 当作 4 秒总预算却让线程内部最多等待数十秒。
            deadline = time.monotonic() + 4.0
            for thread in _wait_threads:
                remaining = max(0, int((deadline - time.monotonic()) * 1000))
                if remaining <= 0:
                    break
                thread.wait(remaining)
        # 停止所有窗口的播放与周边线程（跳过 MPV free/terminate：
        # libmpv 销毁在播放中有已知死锁/崩溃，入口 TerminateProcess 硬退出保底）
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.shutdown(skip_mpv=True, wait_timeout=0)
        for videoWidget in self._iterVideoWidgets(include_popups=True):
            videoWidget.close()
        self.saveDockLayout()
        try:
            self.danmakuRecorder.close()
        except (OSError, TimeoutError) as exc:
            logging.error("关闭弹幕记录失败：%s", exc, exc_info=True)
            self.config["danmakuRecordEnabled"] = False
        finally:
            self.configManager.save_now()
            event.accept()
        _hard_exit()

    def openLayoutSetting(self):
        if self.layoutSettingPanel is None:
            self.layoutSettingPanel = LayoutSettingPanel()
            self.layoutSettingPanel.layoutConfig.connect(self.changeLayout)
        self.layoutSettingPanel.setCurrentLayout(self.config["layout"])
        self.layoutSettingPanel.show()
        self.layoutSettingPanel.raise_()
        self.layoutSettingPanel.activateWindow()

    @staticmethod
    def _normaliseLayoutConfig(layoutConfig):
        """严格验证布局；任一项损坏时由调用方回退到四宫格。"""
        try:
            raw_items = list(layoutConfig or [])
        except TypeError:
            return []
        if not raw_items or len(raw_items) > MAX_WINDOWS:
            return []

        normalised = []
        occupied_cells = set()
        for raw in raw_items:
            if not isinstance(raw, (list, tuple)) or len(raw) != 4:
                return []
            try:
                y, x, h, w = (int(value) for value in raw)
            except (TypeError, ValueError):
                return []
            if y < 0 or x < 0 or h < 1 or w < 1:
                return []
            if y + h > MAX_WINDOWS or x + w > MAX_WINDOWS:
                return []

            cells = {
                (row, column)
                for row in range(y, y + h)
                for column in range(x, x + w)
            }
            if occupied_cells.intersection(cells):
                return []
            occupied_cells.update(cells)
            normalised.append((y, x, h, w))
        return normalised

    def changeLayout(self, layoutConfig):
        layoutConfig = self._normaliseLayoutConfig(layoutConfig)
        if not layoutConfig:
            layoutConfig = list(layoutList[7])  # 损坏/空布局回退到标准四宫格

        # Commit the grid in one paint cycle. Retained tiles keep their native
        # surfaces and playback state; only tiles leaving the grid are paused.
        container = self.mainLayout.parentWidget()
        updates_enabled = container.updatesEnabled()
        container.setUpdatesEnabled(False)
        newly_visible = []
        try:
            for index, videoWidget in enumerate(self.videoWidgetList):
                self.mainLayout.removeWidget(videoWidget)
                if index < len(layoutConfig):
                    if videoWidget.isHidden():
                        newly_visible.append(videoWidget)
                    continue
                try:
                    videoWidget.mediaPlay(1)
                    videoWidget.hideTextBrowser()
                except Exception:
                    logging.exception("暂停播放器 %s 时发生异常", videoWidget.id + 1)
                videoWidget.hide()
                videoWidget.getMediaURL.recordToken = False
                videoWidget.checkPlaying.stop()

            for row in range(self.mainLayout.rowCount()):
                self.mainLayout.setRowStretch(row, 0)
                self.mainLayout.setRowMinimumHeight(row, 0)
            for column in range(self.mainLayout.columnCount()):
                self.mainLayout.setColumnStretch(column, 0)
                self.mainLayout.setColumnMinimumWidth(column, 0)
            for index, (y, x, h, w) in enumerate(layoutConfig):
                videoWidget = self.videoWidgetList[index]
                self.mainLayout.addWidget(videoWidget, y, x, h, w)
                videoWidget.show()
                for row in range(y, y + h):
                    self.mainLayout.setRowStretch(row, 1)
                for column in range(x, x + w):
                    self.mainLayout.setColumnStretch(column, 1)
            self.mainLayout.activate()
        finally:
            container.setUpdatesEnabled(updates_enabled)

        self.config["layout"] = [tuple(item) for item in layoutConfig]
        self._applyDanmakuBaseViewport()

        for videoWidget in newly_visible:
            if videoWidget.roomID == "0":
                continue
            try:
                # Leaving the layout adds an internal pause independently of
                # the user's pause; always clear that suspension on return.
                videoWidget.mediaPlay(2)
                if not videoWidget.userPause:
                    if videoWidget._mpv is not None and videoWidget.liveStatus == 1:
                        videoWidget.checkPlaying.start(3000)
                if videoWidget.textSetting[0]:
                    videoWidget.showTextBrowser()
            except Exception:
                logging.exception("恢复播放器 %s 时发生异常", videoWidget.id + 1)

        self.configManager.save()

    def changeLiverPanelLayout(self, multiple):
        # FlowLayout 卡片随容器宽度自动流式换行，无需按宽度手动重排
        pass

    def fullScreen(self):
        if self.isFullScreen():
            if self.maximumToken:
                self.showMaximized()
            else:
                self.showNormal()
            apply_fullscreen_style(self, False)
            self.navigationInterface.show()
            self.titleBar.show()
            self.setContentsMargins(0, self.titleBar.height(), 0, 0)
            control_visible, cards_visible = getattr(self, "_dockVisibilityBeforeFullscreen", (True, True))
            self.controlDock.setVisible(control_visible)
            self.cardDock.setVisible(cards_visible)
            for videoWidget in self.videoWidgetList:
                videoWidget.fullScreen = False
        else:
            self._dockVisibilityBeforeFullscreen = (
                self.controlDock.isVisible(),
                self.cardDock.isVisible(),
            )
            self.controlDock.hide()
            self.cardDock.hide()
            apply_fullscreen_style(self, True)
            self.maximumToken = self.isMaximized()
            self.navigationInterface.hide()
            self.titleBar.hide()
            self.setContentsMargins(0, 0, 0, 0)
            for videoWidget in self.videoWidgetList:
                videoWidget.fullScreen = True
            self.showFullScreen()

    def saveDockLayout(self):
        self.config["geometry"] = str(self.saveGeometry().toBase64(), "ASCII")
        self.config["windowState"] = str(self.saveState().toBase64(), "ASCII")
        logging.info("save Window layout.")

    def resetDockLayout(self):
        """恢复默认工作区：上方左控制台、上方右卡片、下方播放台。"""
        if self.isFullScreen():
            self.fullScreen()
        for dock in (self.controlDock, self.cardDock):
            dock.setFloating(False)
            dock.show()
        self.addDockWidget(Qt.TopDockWidgetArea, self.controlDock)
        self.addDockWidget(Qt.TopDockWidgetArea, self.cardDock)
        self.splitDockWidget(self.controlDock, self.cardDock, Qt.Horizontal)
        self.resizeDocks([self.controlDock, self.cardDock], [320, 900], Qt.Horizontal)
        self.resizeDocks([self.controlDock, self.cardDock], [238, 238], Qt.Vertical)
        self.controlBarLayoutToken = True
        self.config["dockLayoutVersion"] = 2
        self.saveDockLayout()
        self.configManager.save()
        logging.info("restore default Dock layout.")

    def loadDockLayout(self):
        if not self.config.get("windowState") or int(self.config.get("dockLayoutVersion", 0)) < 2:
            self.resetDockLayout()
            return
        if "geometry" in self.config:
            geometry = QByteArray().fromBase64(self.config["geometry"].encode("ASCII"))
            self.restoreGeometry(geometry)
        if "windowState" in self.config:
            windowState = QByteArray().fromBase64(self.config["windowState"].encode("ASCII"))
            restored = self.restoreState(windowState)
            if not restored:
                logging.warning("旧窗口布局不兼容，使用默认停靠位置")
        self.controlBarLayoutToken = self.controlDock.isVisible() or self.cardDock.isVisible()
        logging.info("restore Window layout.")

    def exportConfig(self):
        savePath = QFileDialog.getSaveFileName(self, "选择保存路径", "DD监控室预设", "*.json")[0]
        if savePath:
            try:
                self.configManager.export_to(savePath)
                info(self, "导出预设", "导出完成", level="success")
            except Exception:
                logging.exception("json 配置导出失败")

    def importConfig(self):
        jsonPath = QFileDialog.getOpenFileName(self, "选择预设", None, "*.json")[0]
        if jsonPath:
            if self.configManager.import_from(jsonPath, self.config["layout"]):
                self.config = self.configManager.config
                self.liverPanel.addLiverRoomList(self.config["roomid"])
                info(self, "导入预设", "导入完成", level="success")

    def muteExcept(self):
        if not self.soloToken:
            for videoWidget in self.videoWidgetList:
                if not videoWidget.isHidden() and videoWidget.hoverToken:
                    videoWidget.mediaMute(1)  # 取消静音
                else:
                    videoWidget.mediaMute(2)  # 静音
        else:  # 恢复所有直播间声音
            for videoWidget in self.videoWidgetList:
                if not videoWidget.isHidden():
                    videoWidget.mediaMute(1)  # 取消静音
        self.soloToken = not self.soloToken

    def closePopWindow(self, info):
        id, roomID = info
        if not (MAX_WINDOWS <= id < MAX_WINDOWS * 2):
            logging.warning("closePopWindow 忽略越界 id=%s", id)
            return
        slot = id - MAX_WINDOWS
        # 保存悬浮窗位置（关闭时），下次弹出恢复到同一位置
        try:
            pop = self.popVideoWidgetList[slot] if slot < len(self.popVideoWidgetList) else None
            if pop is not None and pop.isVisible():
                self.config["popupGeometry"] = str(pop.saveGeometry().toBase64(), "ASCII")
        except Exception:
            pass
        # 房间号有效
        if not self.videoWidgetList[slot].isHidden() and roomID != "0" and roomID:
            popup = self.popVideoWidgetList[slot] if slot < len(self.popVideoWidgetList) else None
            if popup is not None:
                target = self.videoWidgetList[slot]
                target.copyPlaybackSettingsFrom(popup)
                self.config["volume"][slot] = target.volume
                self.config["volumeAmplify"][slot] = target.volumeAmplify
                self.config["audioChannel"][slot] = target.audioChannel
                self.config["quality"][slot] = target.quality
                self.config["muted"][slot] = 2 if target.muted else 1
                self.config["danmu"][slot] = target.textSetting.to_config_list()
            self.videoWidgetList[slot].roomID = roomID
            self.videoWidgetList[slot].mediaReload()
            self.config["player"][slot] = roomID
            self.liverPanel.updatePlayingStatus(self.config["player"])
            self.configManager.save()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self.isFullScreen():
            self.fullScreen()
        elif event.key() == Qt.Key_F:
            self.fullScreen()
        elif event.key() == Qt.Key_H:
            self.openControlPanel()
        elif event.key() == Qt.Key_M or event.key() == Qt.Key_S:
            self.muteExcept()
        elif Qt.Key_1 <= event.key() <= Qt.Key_9:
            idx = event.key() - Qt.Key_1
            if idx < len(self.videoWidgetList):
                if event.modifiers() & Qt.ControlModifier:
                    # Ctrl+数字: 加载卡片面板第一个房间到该窗口
                    first_room = self.liverPanel.getFirstRoomID()
                    if first_room:
                        self.videoWidgetList[idx].roomID = first_room
                        self.videoWidgetList[idx].mediaReload()
                        self.config["player"][idx] = first_room
                        self.liverPanel.updatePlayingStatus(self.config["player"])
                        self.configManager.save()
                else:
                    # 数字键: 聚焦对应窗口
                    self.videoWidgetList[idx].setFocus()
                    self.videoWidgetList[idx].raise_()

    def addCoverToPlayer(self, info):  # 窗口 房号
        self.addMedia(info)
        self.videoWidgetList[info[0]].roomID = info[1]  # 修改房号
        self.videoWidgetList[info[0]].mediaReload()  # 重载视频

    def refreshPlayerStatus(self, refreshIDList):  # 刷新直播状态发生变化的播放器
        for videoWidget in self.videoWidgetList:
            for roomID in refreshIDList:
                if roomID == videoWidget.roomID:
                    videoWidget.mediaReload()
                    break

    def startLiveTip(self, startLiveList):  # 开播提醒
        if self.config["showStartLive"]:
            start_live_window = self._getStartLiveWindow()
            start_live_window.resize(240, 70)
            start_live_window.move(self.pos() + QPoint(50, 50))
            startLivers = ""
            for liver in startLiveList:
                startLivers += "  %s 开播啦!~  \n" % liver
            start_live_window.tipLabel.setText(startLivers)
            start_live_window.show()
            start_live_window.hideTimer.start()

    def setNoMore(self):
        self.config["checkUpdate"] = False
        self.configManager.save()  # 持久化"不再提示"，否则重启后失效

    def updateChecker(self):
        from app.ui.check_update import updateReminder, checkUpdate

        self.updateReminder = updateReminder()
        self.updateReminder.noMoreSignal.connect(self.setNoMore)
        # 属性名避开类名 checkUpdate，防止遮蔽模块符号
        self._updateCheckerThread = checkUpdate(self.versionNumber)
        self._updateCheckerThread.update.connect(self.updateReminder._show)
        self._updateCheckerThread.start()


# 程序入口点
