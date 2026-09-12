"""Responsive Fluent layout picker with lightweight painted previews."""

from PySide6.QtCore import QEasingCurve, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QVBoxLayout, QWidget

from qfluentwidgets_pro import CaptionLabel, FlowLayout, PushButton, SmoothScrollArea
from qfluentwidgets_pro.common.font import getFont

from app.ui.layout_config import layoutList
from app.ui.motion import animations_enabled
from app.ui.title_bar import FluentWindow
from app.ui.uikit_bridge import current_color, theme_changed


class LayoutWidget(PushButton):
    """One button per layout; miniature video cells do not need child widgets."""

    def __init__(self, layout, number, parent=None):
        super().__init__(parent)
        self.number = number
        self.cells = tuple(tuple(cell) for cell in layout)
        self.setFixedSize(174, 132)
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setAccessibleName(f"{len(layout)} 画面，布局 {number + 1}")
        self.setToolTip(self.accessibleName())
        self._caption_font = getFont(12)
        self._number_font = getFont(10)
        theme_changed().connect(lambda *_: self.update())

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing)
            if self.isChecked():
                painter.setPen(QPen(QColor(current_color("primary")), 2))
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 6, 6)
            painter.setPen(QColor(current_color("text.primary")))
            painter.setFont(self._caption_font)
            painter.drawText(QRectF(12, 8, 150, 20), Qt.AlignVCenter, f"{len(self.cells)} 画面")
            preview = QRectF(12, 36, self.width() - 24, self.height() - 48)
            rows = max(y + h for y, x, h, w in self.cells)
            cols = max(x + w for y, x, h, w in self.cells)
            painter.setFont(self._number_font)
            for index, (y, x, h, w) in enumerate(self.cells):
                cell = QRectF(
                    preview.left() + preview.width() * x / cols,
                    preview.top() + preview.height() * y / rows,
                    preview.width() * w / cols,
                    preview.height() * h / rows,
                ).adjusted(1, 1, -1, -1)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(current_color("primary.subtle")))
                painter.drawRoundedRect(cell, 2, 2)
                painter.setPen(QColor(current_color("primary")))
                painter.drawText(cell, Qt.AlignCenter, str(index + 1))
        finally:
            painter.end()


class _LayoutGallery(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.flow = FlowLayout(self, needAni=True)
        self.flow.setContentsMargins(8, 8, 8, 8)
        self.flow.setHorizontalSpacing(12)
        self.flow.setVerticalSpacing(12)
        self.flow.setAnimation(180, QEasingCurve.OutCubic)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        height = self.flow.heightForWidth(max(1, event.size().width()))
        if self.minimumHeight() != height:
            self.setMinimumHeight(height)


class LayoutSettingPanel(FluentWindow):
    layoutConfig = Signal(list)

    def __init__(self):
        super().__init__(title="选择播放布局")
        self.resize(960, 660)
        self.setMinimumSize(420, 320)
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(16, 12, 16, 16)
        main_layout.addWidget(CaptionLabel("选择画面数量与排列。切换布局会保留仍在显示的直播。"))
        self.scrollArea = SmoothScrollArea(self)
        self.scrollArea.setWidgetResizable(True)
        self.scrollArea.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scrollArea.enableTransparentBackground()
        self.gallery = _LayoutGallery()
        self.scrollArea.setWidget(self.gallery)
        main_layout.addWidget(self.scrollArea)
        self.previews = []
        for index, layout in enumerate(layoutList):
            button = LayoutWidget(layout, index, self.gallery)
            button.clicked.connect(lambda checked=False, index=index: self.sendLayout(index))
            self.gallery.flow.addWidget(button)
            self.previews.append(button)

    def setCurrentLayout(self, layout):
        current = [tuple(cell) for cell in layout]
        for button in self.previews:
            button.setChecked(list(button.cells) == current)

    def showEvent(self, event):
        self.gallery.flow.needAni = animations_enabled()
        super().showEvent(event)

    def sendLayout(self, number):
        self.layoutConfig.emit(layoutList[number])
        self.hide()
