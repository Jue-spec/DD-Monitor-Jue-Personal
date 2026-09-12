"""Workspace containers and the live notification banner."""

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import QWidget, QDockWidget, QGridLayout
from qfluentwidgets_pro import RoundMenu, SmoothScrollArea, StrongBodyLabel
from app.core.constants import WINDOW_CARD_WIDTH
from app.ui.uikit_bridge import current_color, theme_changed


class ControlWidget(QWidget):
    heightValue = Signal(int)

    def __init__(self):
        super(ControlWidget, self).__init__()

    def resizeEvent(self, QResizeEvent):
        self.heightValue.emit(self.height())



class ScrollArea(SmoothScrollArea):
    multipleTimes = Signal(int)
    addLiver = Signal()
    clearAll = Signal()

    def __init__(self):
        super(ScrollArea, self).__init__()
        self.setObjectName("liveRoomStrip")
        self.setStyleSheet(
            "QScrollArea#liveRoomStrip { background: palette(alternate-base); "
            "border: 1px solid palette(mid); border-radius: 8px; }"
        )
        self.multiple = self.width() // WINDOW_CARD_WIDTH
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setScrollAnimation(Qt.Vertical, 180)

    def sizeHint(self):
        return QSize(100, 90)

    def mouseReleaseEvent(self, QMouseEvent):
        if QMouseEvent.button() == Qt.RightButton:
            # RoundMenu.exec 非阻塞，菜单项用 triggered 信号处理
            menu = RoundMenu()
            addLiver = menu.addAction("添加直播间")
            addLiver.triggered.connect(lambda: self.addLiver.emit())
            menu.addSeparator()  # 添加分割线，防止误操作
            clearAll = menu.addAction("清空")
            clearAll.triggered.connect(lambda: self.clearAll.emit())
            menu.exec(self.mapToGlobal(QMouseEvent.position().toPoint()))

    def resizeEvent(self, event):
        # QAbstractScrollArea 必须先更新 viewport 几何；旧实现跳过基类调用，
        # 顶部 Dock 变矮后滚动范围不会随内容更新，卡片因此被直接裁切。
        super().resizeEvent(event)
        content = self.widget()
        if content is not None and hasattr(content, "syncFlowHeight"):
            content.syncFlowHeight(self.viewport().width())
        multiple = self.width() // WINDOW_CARD_WIDTH
        if multiple and multiple != self.multiple:  # 按卡片长度的倍数调整且不为0
            self.multiple = multiple
            self.multipleTimes.emit(multiple)



class DockWidget(QDockWidget):
    """可自由停靠的工作面板，保留 Qt 原生拖动、浮动与关闭行为。"""

    def __init__(self, title, parent=None):
        super().__init__(title, parent)
        self.setObjectName(f"dock-{title}")
        self.setAllowedAreas(Qt.AllDockWidgetAreas)
        self.setFeatures(
            QDockWidget.DockWidgetClosable
            | QDockWidget.DockWidgetMovable
            | QDockWidget.DockWidgetFloatable
        )



class StartLiveWindow(QWidget):
    """开播提醒弹窗 — 无边框横幅（无标题栏，拖动移动）"""

    def __init__(self):
        super(StartLiveWindow, self).__init__()
        self.setWindowTitle("开播提醒")
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.resize(240, 70)
        self._drag_pos = None
        self.tipLabel = StrongBodyLabel()
        # 提醒横幅背景/文字取自主题令牌，随明暗主题变化
        self._applyTipTheme()
        theme_changed().connect(self._applyTipTheme)
        layout = QGridLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.addWidget(self.tipLabel)

        self.hideTimer = QTimer(self)
        self.hideTimer.setInterval(10000)
        self.hideTimer.timeout.connect(self.hide)  # 10秒倒计时结束隐藏

    def _applyTipTheme(self, *args):
        self.tipLabel.setStyleSheet(
            f"background-color:{current_color('primary.subtle')};color:{current_color('primary')}"
        )

    def mousePressEvent(self, event):  # 点击的话就停止倒计时
        self.hideTimer.stop()
        if event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_pos = None
        super().mouseReleaseEvent(event)
