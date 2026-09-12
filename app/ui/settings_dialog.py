# -*- coding: utf-8 -*-
"""
统一设置面板 — Fluent SettingCard 格式

以 qfluentwidgets_pro 的 SettingCard / SettingCardGroup 组织所有配置项：
图标 + 标题 + 说明 + 右侧控件 的行卡片格式。
"""

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from app.ui.title_bar import FluentDialog
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QFileDialog,
)
from qfluentwidgets_pro import (
    BodyLabel,
    ComboBox,
    FluentIcon,
    HyperlinkCard,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    SettingCard,
    SettingCardGroup,
    Slider,
    SmoothScrollArea,
    SwitchButton,
)
from qfluentwidgets_pro.components.navigation import TopNavigationInterface
from qfluentwidgets_pro.components.widgets.stacked_widget import PopUpAniStackedWidget
from qfluentwidgets_pro.components.widgets.spin_box import SpinBox
from app.ui.uikit_bridge import ACCENT_NAMES, set_accent, set_menu_animation, set_theme
from app.core.config_manager import MAX_WINDOWS
from app.core.app_version import APP_NAME, DISPLAY_VERSION, RELEASE_DATE

#: 配色方案显示名（与 uikit_bridge.ACCENT_NAMES 一一对应）
_ACCENT_LABELS = {
    "blue": "默认蓝",
    "teal": "青绿",
    "purple": "紫罗兰",
    "orange": "暖橙",
    "green": "翠绿",
}

#: 滑条在设置卡片右侧的固定宽度（默认 sizeHint 过窄）
_SLIDER_W = 200
#: 输入框在设置卡片右侧的固定宽度
_EDIT_W = 220


def _setting_card(icon, title, content, widget, parent):
    """构建一行设置卡片：图标 + 标题 + 说明 + 右侧控件（留右间距）。"""
    card = SettingCard(icon, title, content, parent)
    card.hBoxLayout.addWidget(widget, 0, Qt.AlignRight)
    card.hBoxLayout.addSpacing(12)
    return card


def _slider_value_control(slider, suffix="%", width=46):
    """Wrap a Fluent slider with a live value label."""
    container = QWidget()
    layout = QHBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    layout.addWidget(slider)
    value_label = BodyLabel()
    value_label.setFixedWidth(width)
    value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

    def update_value(value):
        value_label.setText(f"{value}{suffix}")

    slider.valueChanged.connect(update_value)
    update_value(slider.value())
    layout.addWidget(value_label)
    return container


def _scrollable_page(build_fn):
    """把标签页内容包进可滚动区域（内容超高时出现 Fluent 滚动条）。"""
    scroll = SmoothScrollArea()
    scroll.setWidgetResizable(True)
    content = QWidget()
    build_fn(content)
    scroll.setWidget(content)
    return scroll


class _SettingsNavigator(QWidget):
    """紧凑的顶部导航 + 淡入页面容器，并保留 TabWidget 的索引调用契约。"""

    def __init__(self, pages, parent=None):
        super().__init__(parent)
        self._stack = PopUpAniStackedWidget(self)
        self._stack.setAnimationEnabled(True)
        self._navigation = TopNavigationInterface(self)
        self._keys = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self._navigation)
        layout.addWidget(self._stack, 1)
        for index, (key, title, icon, page) in enumerate(pages):
            self._keys.append(key)
            self._stack.addWidget(page, deltaX=0, deltaY=12)
            self._navigation.addItem(key, icon, title, onClick=lambda i=index: self.setCurrentIndex(i))
        # 设置页栏目数量固定且很少，始终显示文字；窄窗口由 fork 的横向滚动导航承载。
        self._navigation.expand(useAni=False)
        self.setCurrentIndex(0)

    def setCurrentIndex(self, index):
        if 0 <= index < self._stack.count():
            self._stack.setCurrentIndex(index, duration=160)
            self._navigation.setCurrentItem(self._keys[index])

    def setLegacyIndex(self, index):
        """兼容旧版六页索引；新代码应使用 setCurrentIndex 或 selectSection。"""
        self.setCurrentIndex({0: 0, 1: 1, 2: 0, 3: 2, 4: 2, 5: 3}.get(index, index))

    def currentIndex(self):
        return self._stack.currentIndex()

    def setAnimationEnabled(self, enabled):
        self._stack.setAnimationEnabled(bool(enabled))

    def selectSection(self, section):
        """按稳定语义名称切换页面，供主窗口入口复用。"""
        section_index = {
            "playback": 0,
            "cache": 0,
            "playback-cache": 0,
            "danmaku": 1,
            "workspace": 2,
            "layout": 2,
            "appearance": 2,
            "layout-appearance": 2,
            "about": 3,
            "general-about": 3,
        }.get(section)
        if section_index is not None:
            self.setCurrentIndex(section_index)


class SettingsDialog(FluentDialog):
    """统一设置对话框（Fluent SettingCard 格式）。"""

    # 应用设置后发射：主窗口据此把新配置同步到所有播放窗口（音量/弹幕等）
    applied = Signal()

    def __init__(self, parent, config, config_manager, danmu_panel_fn, layout_panel_fn):
        super().__init__(parent=parent, title="设置")
        self.config = config
        self.configManager = config_manager
        self._danmu_panel_fn = danmu_panel_fn
        self._layout_panel_fn = layout_panel_fn
        self._original_accent = config.get("accent", "blue")
        self._settings_applied = False
        self.resize(600, 560)

        self._playback_tab = self._buildPlaybackTab()
        self._cache_tab = self._buildCacheTab()
        self._danmaku_tab = self._buildDanmakuTab()
        self._layout_tab = self._buildLayoutTab()
        self._general_tab = self._buildGeneralTab()
        self._about_tab = self._buildAboutTab()

        playback_cache = self._merge_pages(self._playback_tab, self._cache_tab)
        layout_appearance = self._merge_pages(self._layout_tab, self._general_tab)
        tabs = _SettingsNavigator([
            ("playback-cache", "播放与缓存", FluentIcon.VIDEO, playback_cache),
            ("danmaku", "弹幕", FluentIcon.CHAT, self._danmaku_tab),
            ("layout-appearance", "布局与外观", FluentIcon.BRUSH, layout_appearance),
            ("general-about", "快捷键与关于", FluentIcon.INFO, self._about_tab),
        ])
        self.tabWidget = tabs
        main_layout = QVBoxLayout(self)
        main_layout.addWidget(tabs)

        # 底部按钮
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        apply_btn = PrimaryPushButton("应用")
        apply_btn.clicked.connect(self._apply)
        btn_layout.addWidget(apply_btn)
        main_layout.addLayout(btn_layout)

    @staticmethod
    def _merge_pages(*pages):
        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.enableTransparentBackground()
        merged = QWidget()
        layout = QVBoxLayout(merged)
        layout.setContentsMargins(0, 0, 0, 0)
        for page in pages:
            layout.addWidget(page)
        layout.addStretch(1)
        scroll.setWidget(merged)
        return scroll

    def selectSection(self, section):
        """按名称打开设置分区，兼容主窗口的菜单/工具栏入口。"""
        self.tabWidget.selectSection(section)

    # ---- 播放标签页 ----

    def _buildPlaybackTab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(0, 0, 0, 0)

        group = SettingCardGroup("播放", w)

        self.qualityCombo = ComboBox()
        self.qualityCombo.addItems(["原画", "蓝光", "超清", "流畅", "仅音频"])
        quality_map = {10000: 0, 400: 1, 250: 2, 80: 3, -1: 4}
        current_q = self.config.get("quality", [80] * 16)[0]
        self.qualityCombo.setCurrentIndex(quality_map.get(current_q, 2))
        group.addSettingCard(_setting_card(FluentIcon.VIDEO, "全局画质", "所有窗口的默认画质", self.qualityCombo, w))

        self.decodeCombo = ComboBox()
        self.decodeCombo.addItems(["硬解", "软解"])
        self.decodeCombo.setCurrentIndex(0 if self.config.get("hardwareDecode", True) else 1)
        group.addSettingCard(_setting_card(FluentIcon.SETTING, "解码方案", "硬解优先使用显卡，软解兼容性更好", self.decodeCombo, w))

        self.audioCombo = ComboBox()
        self.audioCombo.addItems(["跟随系统", "立体声"])
        current_audio = self.config.get("audioChannel", [0] * 16)[0]
        self.audioCombo.setCurrentIndex(0 if current_audio == 0 else 1)
        group.addSettingCard(_setting_card(FluentIcon.HEADPHONE, "输出声道", "使用系统声道布局或混合为立体声", self.audioCombo, w))

        self.volumeSlider = Slider(Qt.Horizontal)
        self.volumeSlider.setFixedWidth(_SLIDER_W)
        self.volumeSlider.setValue(self.config.get("globalVolume", 30))
        group.addSettingCard(
            _setting_card(
                FluentIcon.VOLUME,
                "全局音量",
                "默认播放音量",
                _slider_value_control(self.volumeSlider),
                w,
            )
        )

        layout.addWidget(group)
        layout.addStretch()
        return w

    # ---- 弹幕标签页 ----

    def _buildDanmakuTab(self):
        # 弹幕页内容超高（15 项设置卡片），包进滚动区域
        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.enableTransparentBackground()  # 去掉滚动区域四周的黑边框
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)

        danmu_cfg = self.config.get("danmu", [[True, 50, 1, 7, 0, "【 [ {", 10, 0, True]] * 16)[0]

        # 弹幕窗设置
        browser_group = SettingCardGroup("弹幕窗", content)

        self.browserOpacity = Slider(Qt.Horizontal)
        self.browserOpacity.setFixedWidth(_SLIDER_W)
        self.browserOpacity.setValue(danmu_cfg[1])
        browser_group.addSettingCard(
            _setting_card(
                FluentIcon.ALBUM,
                "透明度",
                "弹幕窗整体透明度",
                _slider_value_control(self.browserOpacity),
                content,
            )
        )

        self.browserHori = ComboBox()
        self.browserHori.addItems([f"{x}%" for x in range(10, 110, 10)])
        self.browserHori.setCurrentIndex(danmu_cfg[2])
        browser_group.addSettingCard(_setting_card(FluentIcon.ALIGNMENT, "横向占比", "弹幕窗宽度占屏幕比例", self.browserHori, content))

        self.browserVert = ComboBox()
        self.browserVert.addItems([f"{x}%" for x in range(10, 110, 10)])
        self.browserVert.setCurrentIndex(danmu_cfg[3])
        browser_group.addSettingCard(_setting_card(FluentIcon.ALIGNMENT, "纵向占比", "弹幕窗高度占屏幕比例", self.browserVert, content))

        self.browserFont = ComboBox()
        self.browserFont.addItems([str(i) for i in range(5, 26)])
        self.browserFont.setCurrentIndex(danmu_cfg[6])
        browser_group.addSettingCard(_setting_card(FluentIcon.FONT, "字体大小", "弹幕字体大小", self.browserFont, content))

        self.browserType = ComboBox()
        self.browserType.addItems(["弹幕和同传", "只显示弹幕", "只显示同传"])
        self.browserType.setCurrentIndex(danmu_cfg[4])
        browser_group.addSettingCard(_setting_card(FluentIcon.CHAT, "显示类型", "弹幕与同传的显示方式", self.browserType, content))

        self.browserMsgs = ComboBox()
        self.browserMsgs.addItems(["显示礼物和进入", "只显示礼物", "只显示进入", "隐藏"])
        self.browserMsgs.setCurrentIndex(danmu_cfg[7])
        browser_group.addSettingCard(_setting_card(FluentIcon.HEART, "礼物/进入", "礼物与进入信息显示策略", self.browserMsgs, content))

        self.browserFilter = LineEdit()
        self.browserFilter.setFixedWidth(_EDIT_W)
        self.browserFilter.setText(danmu_cfg[5])
        self.browserFilter.setPlaceholderText("空格分隔关键词")
        browser_group.addSettingCard(_setting_card(FluentIcon.FILTER, "同传过滤", "命中关键词的同传将被过滤", self.browserFilter, content))

        layout.addWidget(browser_group)

        # 滚动弹幕设置
        rd = self.config.get("rollingDanmu", {})
        rolling_group = SettingCardGroup("滚动弹幕", content)

        self.rollingOpacity = Slider(Qt.Horizontal)
        self.rollingOpacity.setFixedWidth(_SLIDER_W)
        self.rollingOpacity.setValue(rd.get("opacity", 50))
        rolling_group.addSettingCard(
            _setting_card(
                FluentIcon.ALBUM,
                "透明度",
                "滚动弹幕整体透明度",
                _slider_value_control(self.rollingOpacity),
                content,
            )
        )

        self.rollingArea = ComboBox()
        self.rollingArea.addItems([f"{x}%" for x in range(10, 110, 10)])
        self.rollingArea.setCurrentIndex(rd.get("display_area", 7))
        rolling_group.addSettingCard(_setting_card(FluentIcon.ALIGNMENT, "显示区域", "滚动弹幕显示区域占比", self.rollingArea, content))

        self.rollingFont = ComboBox()
        self.rollingFont.addItems([str(i) for i in range(5, 26)])
        self.rollingFont.setCurrentIndex(rd.get("font_size", 10))
        rolling_group.addSettingCard(_setting_card(FluentIcon.FONT, "字体大小", "滚动弹幕字体大小", self.rollingFont, content))

        self.rollingSpeed = Slider(Qt.Horizontal)
        self.rollingSpeed.setFixedWidth(_SLIDER_W)
        # 速度合法范围 50-200%（config_manager 同款 clamp）；不设范围时
        # QSlider 默认 0-100，>100 的配置被 setValue 静默截断且无法调高
        self.rollingSpeed.setRange(50, 200)
        self.rollingSpeed.setValue(rd.get("speed_percent", 85))
        rolling_group.addSettingCard(
            _setting_card(
                FluentIcon.PLAY,
                "弹幕速度",
                "滚动速度（50-200%）",
                _slider_value_control(self.rollingSpeed),
                content,
            )
        )

        self.rollingStroke = Slider(Qt.Horizontal)
        self.rollingStroke.setFixedWidth(_SLIDER_W)
        self.rollingStroke.setValue(rd.get("stroke_width", 30))
        rolling_group.addSettingCard(
            _setting_card(
                FluentIcon.EDIT,
                "描边粗细",
                "文字描边宽度",
                _slider_value_control(self.rollingStroke, suffix=""),
                content,
            )
        )

        self.rollingShadow = SwitchButton()
        self.rollingShadow.setChecked(rd.get("shadow_enabled", False))
        rolling_group.addSettingCard(_setting_card(FluentIcon.COMPLETED, "阴影效果", "弹幕文字投影", self.rollingShadow, content))

        self.rollingTop = SwitchButton()
        self.rollingTop.setChecked(rd.get("top_enabled", True))
        rolling_group.addSettingCard(_setting_card(FluentIcon.UP, "顶部弹幕", "允许顶部弹幕", self.rollingTop, content))

        self.rollingBottom = SwitchButton()
        self.rollingBottom.setChecked(rd.get("bottom_enabled", True))
        rolling_group.addSettingCard(_setting_card(FluentIcon.DOWN, "底部弹幕", "允许底部弹幕", self.rollingBottom, content))

        self.rollingFps = ComboBox()
        self.rollingFps.addItems(["30", "60", "90", "120"])
        self.rollingFps.setCurrentText(str(rd.get("fps", 60)))
        rolling_group.addSettingCard(_setting_card(FluentIcon.VIDEO, "帧率上限", "渲染帧率上限", self.rollingFps, content))

        layout.addWidget(rolling_group)
        layout.addStretch()
        scroll.setWidget(content)
        return scroll

    # ---- 缓存标签页 ----

    def _buildCacheTab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(0, 0, 0, 0)

        group = SettingCardGroup("缓存", w)

        self.cacheSize = SpinBox()
        self.cacheSize.setFixedWidth(_EDIT_W)
        self.cacheSize.setRange(1, 9000)
        self.cacheSize.setSuffix(" MB")
        current_mb = max(1, self.config.get("maxCacheSize", 2048000) // 1024000)
        self.cacheSize.setValue(current_mb)
        group.addSettingCard(_setting_card(FluentIcon.DOWNLOAD, "最大缓存(MB)", "缓存文件夹大小上限", self.cacheSize, w))

        path_box = QHBoxLayout()
        path_box.setContentsMargins(0, 0, 0, 0)
        path_box.setSpacing(6)
        self.cachePath = LineEdit()
        self.cachePath.setFixedWidth(_EDIT_W - 60)
        self.cachePath.setText(self.config.get("saveCachePath", ""))
        path_box.addWidget(self.cachePath)
        browse_btn = PushButton("浏览")
        browse_btn.clicked.connect(self._browseCachePath)
        path_box.addWidget(browse_btn)
        path_widget = QWidget(w)
        path_widget.setLayout(path_box)
        group.addSettingCard(_setting_card(FluentIcon.FOLDER, "备份路径", "留空则直接删除缓存", path_widget, w))

        layout.addWidget(group)
        layout.addStretch()
        return w

    def _browseCachePath(self):
        path = QFileDialog.getExistingDirectory(self, "选择缓存备份路径")
        if path:
            self.cachePath.setText(path)

    # ---- 布局标签页 ----

    def _buildLayoutTab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(0, 0, 0, 0)

        group = SettingCardGroup("布局", w)

        open_btn = PushButton("打开布局设置")
        open_btn.clicked.connect(self._layout_panel_fn)
        group.addSettingCard(_setting_card(FluentIcon.ALBUM, "布局方式", "打开布局面板，拖拽调整窗口排列", open_btn, w))

        layout.addWidget(group)
        layout.addStretch()
        return w

    # ---- 通用标签页 ----

    def _buildGeneralTab(self):
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(0, 0, 0, 0)

        behavior_group = SettingCardGroup("启动行为", w)

        self.startDanmu = SwitchButton()
        self.startDanmu.setChecked(self.config.get("startWithDanmu", True))
        behavior_group.addSettingCard(_setting_card(FluentIcon.PLAY, "启动时自动加载弹幕", "启动后自动打开弹幕机", self.startDanmu, w))

        self.startLive = SwitchButton()
        self.startLive.setChecked(self.config.get("showStartLive", True))
        behavior_group.addSettingCard(_setting_card(FluentIcon.INFO, "开播提醒", "关注主播开播时弹出提醒", self.startLive, w))

        self.checkUpdate = SwitchButton()
        self.checkUpdate.setChecked(self.config.get("checkUpdate", True))
        behavior_group.addSettingCard(_setting_card(FluentIcon.UPDATE, "启动时检查更新", "启动后自动检查新版本", self.checkUpdate, w))

        self.menuAnimation = SwitchButton()
        self.menuAnimation.setChecked(self.config.get("menuAnimation", True))
        behavior_group.addSettingCard(_setting_card(FluentIcon.MUSIC, "界面动画", "菜单、页面和播放器控件的过渡动画", self.menuAnimation, w))

        self.recordDanmaku = SwitchButton()
        self.recordDanmaku.setChecked(self.config.get("danmakuRecordEnabled", False))
        behavior_group.addSettingCard(
            _setting_card(
                FluentIcon.SAVE,
                "记录弹幕事件",
                "以 JSONL 保存结构化事件，便于复现与调试；默认关闭",
                self.recordDanmaku,
                w,
            )
        )

        layout.addWidget(behavior_group)

        appearance_group = SettingCardGroup("外观", w)

        self.themeCombo = ComboBox()
        self.themeCombo.addItems(["深色", "浅色"])
        self.themeCombo.setCurrentIndex(0 if self.config.get("theme", "dark") == "dark" else 1)
        appearance_group.addSettingCard(_setting_card(FluentIcon.BRIGHTNESS, "主题", "界面明暗主题", self.themeCombo, w))

        self.accentCombo = ComboBox()
        self.accentCombo.addItems([_ACCENT_LABELS.get(n, n) for n in ACCENT_NAMES])
        current_accent = self.config.get("accent", "blue")
        self.accentCombo.setCurrentIndex(ACCENT_NAMES.index(current_accent) if current_accent in ACCENT_NAMES else 0)
        # 选配色即实时预览（点"应用"才写入配置）
        self.accentCombo.currentIndexChanged.connect(self._previewAccent)
        appearance_group.addSettingCard(_setting_card(FluentIcon.BRUSH, "配色", "界面主题色", self.accentCombo, w))

        layout.addWidget(appearance_group)
        layout.addStretch()
        return w

    def _syncFromConfig(self):
        """复用窗口时丢弃未应用改动，并按最新配置刷新全部控件。"""
        cfg = self.config
        self._settings_applied = False
        self._original_accent = cfg.get("accent", "blue")
        self.qualityCombo.setCurrentIndex(
            {10000: 0, 400: 1, 250: 2, 80: 3, -1: 4}.get(cfg.get("quality", [80])[0], 3)
        )
        self.decodeCombo.setCurrentIndex(0 if cfg.get("hardwareDecode", True) else 1)
        self.audioCombo.setCurrentIndex(0 if cfg.get("audioChannel", [0])[0] == 0 else 1)
        self.volumeSlider.setValue(cfg.get("globalVolume", 30))

        danmu = cfg.get("danmu", [[True, 50, 1, 7, 0, "", 10, 0, True]])[0]
        self.browserOpacity.setValue(danmu[1])
        self.browserHori.setCurrentIndex(danmu[2])
        self.browserVert.setCurrentIndex(danmu[3])
        self.browserType.setCurrentIndex(danmu[4])
        self.browserFilter.setText(danmu[5])
        self.browserFont.setCurrentIndex(danmu[6])
        self.browserMsgs.setCurrentIndex(danmu[7])

        rolling = cfg.get("rollingDanmu", {})
        self.rollingOpacity.setValue(rolling.get("opacity", 50))
        self.rollingArea.setCurrentIndex(rolling.get("display_area", 7))
        self.rollingFont.setCurrentIndex(rolling.get("font_size", 10))
        self.rollingSpeed.setValue(rolling.get("speed_percent", 85))
        self.rollingStroke.setValue(rolling.get("stroke_width", 30))
        self.rollingShadow.setChecked(rolling.get("shadow_enabled", False))
        self.rollingTop.setChecked(rolling.get("top_enabled", True))
        self.rollingBottom.setChecked(rolling.get("bottom_enabled", True))
        self.rollingFps.setCurrentText(str(rolling.get("fps", 60)))

        self.cacheSize.setValue(max(1, cfg.get("maxCacheSize", 2048000) // 1024000))
        self.cachePath.setText(cfg.get("saveCachePath", ""))
        self.startDanmu.setChecked(cfg.get("startWithDanmu", True))
        self.startLive.setChecked(cfg.get("showStartLive", True))
        self.checkUpdate.setChecked(cfg.get("checkUpdate", True))
        self.menuAnimation.setChecked(cfg.get("menuAnimation", True))
        self.recordDanmaku.setChecked(cfg.get("danmakuRecordEnabled", False))
        self.themeCombo.setCurrentIndex(0 if cfg.get("theme", "dark") == "dark" else 1)
        accent = cfg.get("accent", "blue")
        self.accentCombo.setCurrentIndex(ACCENT_NAMES.index(accent) if accent in ACCENT_NAMES else 0)

    def reloadFromConfig(self):
        """从共享配置重载控件，用于隐藏后再次打开设置窗口。"""
        controls = (
            self.qualityCombo, self.decodeCombo, self.audioCombo, self.volumeSlider,
            self.browserOpacity, self.browserHori, self.browserVert, self.browserType,
            self.browserFilter, self.browserFont, self.browserMsgs,
            self.rollingOpacity, self.rollingArea, self.rollingFont, self.rollingSpeed,
            self.rollingStroke, self.rollingShadow, self.rollingTop, self.rollingBottom,
            self.rollingFps, self.cacheSize, self.cachePath, self.startDanmu, self.startLive,
            self.checkUpdate, self.menuAnimation, self.recordDanmaku, self.themeCombo,
            self.accentCombo,
        )
        blockers = [QSignalBlocker(control) for control in controls]
        try:
            self._syncFromConfig()
        finally:
            del blockers
        self._original_accent = self.config.get("accent", "blue")
        self._settings_applied = False
        self.tabWidget.setAnimationEnabled(self.config.get("menuAnimation", True))

    def showEvent(self, event):
        self.reloadFromConfig()
        super().showEvent(event)

    def _previewAccent(self, index):
        """切换配色下拉框时立即应用配色（预览），应用按钮负责保存配置。"""
        set_accent(ACCENT_NAMES[index])

    def _restorePreview(self):
        if not self._settings_applied:
            set_accent(self._original_accent)

    def reject(self):
        """取消或关闭窗口时撤销尚未应用的配色预览。"""
        self._restorePreview()
        super().reject()

    def closeEvent(self, event):
        self._restorePreview()
        super().closeEvent(event)

    def _buildAboutTab(self):
        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.enableTransparentBackground()
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)

        shortcut_group = SettingCardGroup("快捷键", content)
        for key, description in (
            ("F", "进入或退出当前窗口全屏"),
            ("H", "隐藏或显示播放控制条"),
            ("M / S", "除鼠标悬停窗口外全部静音"),
            ("1 - 9", "聚焦对应播放器"),
            ("Ctrl + 1 - 9", "把房间加载到对应播放器"),
            ("Esc", "退出全屏"),
        ):
            shortcut_group.addSettingCard(
                SettingCard(FluentIcon.COMMAND_PROMPT, key, description, content)
            )
        layout.addWidget(shortcut_group)

        about_group = SettingCardGroup("关于", content)
        about_group.addSettingCard(
            SettingCard(
                FluentIcon.INFO,
                f"{APP_NAME} {DISPLAY_VERSION}",
                f"发布日期 {RELEASE_DATE} · BaoZi_Fly 维护版",
                content,
            )
        )
        about_group.addSettingCard(
            HyperlinkCard(
                "https://github.com/BaoZiFly-233/DD_Monitor",
                "打开仓库",
                FluentIcon.GITHUB,
                "GitHub",
                "源代码、版本说明与问题反馈",
                content,
            )
        )
        about_group.addSettingCard(
            HyperlinkCard(
                "https://github.com/BaoZiFly-233/DD_Monitor/releases",
                "查看版本",
                FluentIcon.UPDATE,
                "发布页面",
                "下载最新 Windows 构建",
                content,
            )
        )
        layout.addWidget(about_group)
        layout.addStretch(1)
        scroll.setWidget(content)
        return scroll

    # ---- 应用 ----

    def _apply(self):
        """应用所有标签页的设置到 config 并保存"""
        cfg = self.config

        # 播放
        quality_map = [10000, 400, 250, 80, -1]
        quality = quality_map[self.qualityCombo.currentIndex()]
        cfg["quality"] = [quality] * MAX_WINDOWS
        cfg["hardwareDecode"] = self.decodeCombo.currentIndex() == 0
        cfg["audioChannel"] = [0 if self.audioCombo.currentIndex() == 0 else 5] * MAX_WINDOWS
        cfg["globalVolume"] = self.volumeSlider.value()

        # 弹幕窗
        for i in range(MAX_WINDOWS):
            danmu = cfg["danmu"][i]
            danmu[1] = self.browserOpacity.value()
            danmu[2] = self.browserHori.currentIndex()
            danmu[3] = self.browserVert.currentIndex()
            danmu[4] = self.browserType.currentIndex()
            danmu[5] = self.browserFilter.text()
            danmu[6] = self.browserFont.currentIndex()
            danmu[7] = self.browserMsgs.currentIndex()

        # 滚动弹幕
        rd = cfg["rollingDanmu"]
        rd["opacity"] = self.rollingOpacity.value()
        rd["display_area"] = self.rollingArea.currentIndex()
        rd["font_size"] = self.rollingFont.currentIndex()
        rd["speed_percent"] = self.rollingSpeed.value()
        rd["stroke_width"] = self.rollingStroke.value()
        rd["shadow_enabled"] = self.rollingShadow.isChecked()
        rd["top_enabled"] = self.rollingTop.isChecked()
        rd["bottom_enabled"] = self.rollingBottom.isChecked()
        rd["fps"] = int(self.rollingFps.currentText())

        # 缓存
        mb = self.cacheSize.value()
        cfg["maxCacheSize"] = max(1024000, min(mb * 1024000, 9216000000))
        cfg["saveCachePath"] = self.cachePath.text()

        # 通用
        cfg["startWithDanmu"] = self.startDanmu.isChecked()
        cfg["showStartLive"] = self.startLive.isChecked()
        cfg["checkUpdate"] = self.checkUpdate.isChecked()
        cfg["menuAnimation"] = self.menuAnimation.isChecked()
        cfg["danmakuRecordEnabled"] = self.recordDanmaku.isChecked()
        set_menu_animation(cfg["menuAnimation"])

        # 主题 / 配色切换（全局生效，保存后立即生效）
        theme = "dark" if self.themeCombo.currentIndex() == 0 else "light"
        cfg["theme"] = theme
        cfg["accent"] = ACCENT_NAMES[self.accentCombo.currentIndex()]
        set_theme(theme == "dark")
        set_accent(cfg["accent"])

        self._settings_applied = True
        self.configManager.save()
        self.applied.emit()
        self.accept()
