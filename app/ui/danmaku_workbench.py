"""Bounded live chat with cached text layout and explicit follow state."""

from collections import OrderedDict

from PySide6.QtCore import QEvent, QPointF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeySequence, QShortcut, QTextLayout, QTextOption
from PySide6.QtWidgets import QApplication, QHBoxLayout, QStackedWidget, QStyle, QVBoxLayout, QWidget
from qfluentwidgets_pro import (
    BodyLabel,
    Dialog,
    FluentIcon,
    InfoBadge,
    PrimaryPushButton,
    SearchLineEdit,
    SegmentedWidget,
    TextBrowser,
    isDarkTheme,
    themeColor,
)
from qfluentwidgets_pro.common.font import getFont
from qfluentwidgets_pro.components.widgets.list_view import RoundListItemDelegate, RoundListView

from app.danmaku.model import DanmakuEventModel, DanmakuFilterProxyModel, DanmakuRole
from app.danmaku.runtime import ConnectionPhase

_KIND_COLORS = {
    "gift": ("礼物", "#D97706"),
    "guard": ("上舰", "#C2415C"),
    "super_chat": ("醒目", "#7C3AED"),
    "enter": ("进场", "#16835A"),
    "follow": ("关注", "#16835A"),
    "share": ("分享", "#0F766E"),
    "like": ("点赞", "#0F766E"),
    "system": ("系统", "#64748B"),
}


class DanmakuItemDelegate(RoundListItemDelegate):
    """Draw three preview lines at most; details alone create an extra widget."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._layouts = OrderedDict()
        self._font_size = 0
        self.setFontSize(13)

    def setFontSize(self, size):
        size = max(10, min(int(size), 24))
        if size == self._font_size:
            return
        self._font_size = size
        self._body_font = getFont(size)
        self._user_font = getFont(max(11, size - 1), QFont.Weight.DemiBold)
        self._meta_font = getFont(max(10, size - 2))
        self._user_metrics = QFontMetrics(self._user_font)
        self._meta_metrics = QFontMetrics(self._meta_font)
        self._layouts.clear()

    def bodyLayout(self, text, width):
        width = max(30, int(width))
        # Bound shaping cost; the detail view and clipboard retain the full text.
        preview = text[:4000]
        key = (preview, width, len(text) > len(preview))
        if key in self._layouts:
            self._layouts.move_to_end(key)
            return self._layouts[key]
        layout = QTextLayout(preview, self._body_font)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.setCacheEnabled(True)
        height, consumed = 0.0, 0
        layout.beginLayout()
        for _ in range(3):
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            line.setPosition(QPointF(0, height))
            height += line.height() + 2
            consumed = line.textStart() + line.textLength()
        layout.endLayout()
        truncated = len(text) > len(preview) or consumed < len(preview.encode("utf-16-le")) // 2
        result = (layout, max(18, int(height)), truncated)
        self._layouts[key] = result
        while len(self._layouts) > 512:
            self._layouts.popitem(last=False)
        return result

    def sizeHint(self, option, index):
        event = index.data(DanmakuRole.EVENT)
        width = self.parent().viewport().width() if self.parent() else option.rect.width()
        _, height, truncated = self.bodyLayout(event.display_text if event else "", width - 34)
        return QSize(max(100, width), height + 39 + (20 if truncated else 0))

    def paint(self, painter, option, index):
        event = index.data(DanmakuRole.EVENT)
        if event is None:
            return
        painter.save()
        try:
            rect = option.rect.adjusted(7, 3, -7, -3)
            dark = isDarkTheme()
            primary = QColor("#F5F7FA" if dark else "#20232A")
            secondary = QColor("#AEB5C1" if dark else "#636974")
            if option.state & QStyle.StateFlag.State_Selected:
                background = QColor(themeColor())
                background.setAlpha(42 if dark else 28)
            else:
                hovered = index.row() == self.hoverRow
                background = QColor(255, 255, 255, 18 if hovered else 7) if dark else QColor(0, 0, 0, 10 if hovered else 3)
            painter.setPen(Qt.NoPen)
            painter.setBrush(background)
            painter.drawRoundedRect(rect, 7, 7)
            painter.setClipRect(rect)
            left, right = rect.left() + 10, rect.right() - 10
            painter.setFont(self._meta_font)
            time_width = self._meta_metrics.horizontalAdvance(event.time_label)
            painter.setPen(secondary)
            painter.drawText(right - time_width, rect.top() + 6, time_width, 20, Qt.AlignVCenter, event.time_label)
            label, color = ("同传", "#0F766E") if event.is_translation else _KIND_COLORS.get(event.kind, ("", "#64748B"))
            if label:
                badge_width = self._meta_metrics.horizontalAdvance(label) + 10
                badge = QColor(color)
                painter.setPen(badge.lighter(135) if dark else badge.darker(110))
                painter.drawText(left, rect.top() + 6, badge_width, 20, Qt.AlignVCenter, label)
                left += badge_width + 4
            user = event.uname or "直播间"
            if event.medal_name:
                user += f" · {event.medal_name} {event.medal_level}"
            if event.price > 0:
                user += f" · ¥{event.price:g}"
            available = max(0, right - time_width - left - 8)
            painter.setFont(self._user_font)
            painter.setPen(secondary)
            painter.drawText(left, rect.top() + 6, available, 20, Qt.AlignVCenter, self._user_metrics.elidedText(user, Qt.ElideRight, available))
            layout, height, truncated = self.bodyLayout(event.display_text, option.rect.width() - 34)
            body_color = QColor(event.color) if event.kind == "danmaku" else primary
            lightness = body_color.lightness() if body_color.isValid() else -1
            if not body_color.isValid() or (dark and lightness < 90) or (not dark and (lightness < 55 or lightness > 205)):
                body_color = primary
            painter.setPen(body_color)
            layout.draw(painter, QPointF(rect.left() + 10, rect.top() + 29))
            if truncated:
                painter.setFont(self._meta_font)
                painter.setPen(QColor(themeColor()))
                painter.drawText(rect.left() + 10, rect.top() + 29 + height, rect.width() - 20, 20, Qt.AlignVCenter, "双击查看全文")
        finally:
            painter.restore()


class DanmakuWorkbench(QWidget):
    def __init__(self, parent=None, max_events=500, event_model=None):
        super().__init__(parent)
        self._auto_follow = True
        self._display_policy = None
        self._translation_rules = ()
        self._unread_count = 0
        self._source_inserting = False
        self._changing_view = False
        self._layout_dirty = False
        self._detailDialog = None
        self.model = event_model if event_model is not None else DanmakuEventModel(max_events=max_events, parent=self)
        # This connection must precede the proxy's: new live rows, rather than
        # history exposed by a search, are the only rows counted as unread.
        self.model.rowsAboutToBeInserted.connect(self._begin_insert)
        self.proxyModel = DanmakuFilterProxyModel(self)
        self.proxyModel.setSourceModel(self.model)
        self.model.rowsInserted.connect(self._end_insert)
        self.segmented = SegmentedWidget(self)
        for route, text in (("all", "全部"), ("chat", "弹幕"), ("translation", "同传"), ("interaction", "互动")):
            self.segmented.addItem(route, text, lambda checked=False, key=route: self.setMode(key))
        self.segmented.setCurrentItem("all")
        self.searchEdit = SearchLineEdit(self)
        self.searchEdit.setPlaceholderText("搜索用户或内容")
        self.searchEdit.setClearButtonEnabled(True)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._apply_search)
        self.searchEdit.textChanged.connect(lambda: self._search_timer.start())
        self.connectionBadge = InfoBadge.info("未连接", self)
        self.countBadge = InfoBadge.info("0 条", self)
        self.listView = RoundListView(self)
        self.listView.setModel(self.proxyModel)
        self.itemDelegate = DanmakuItemDelegate(self.listView)
        self.listView.setItemDelegate(self.itemDelegate)
        self.listView.setUniformItemSizes(False)
        self.listView.setResizeMode(RoundListView.Adjust)
        self.listView.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.listView.setSelectionMode(RoundListView.SingleSelection)
        self.listView.setVerticalScrollMode(RoundListView.ScrollPerPixel)
        # activated covers both double click and Enter without opening twice.
        self.listView.activated.connect(self.showEventDetails)
        self.listView.viewport().installEventFilter(self)
        self.listView.installEventFilter(self)
        self.listView.setToolTip("双击或按 Enter 查看全文；Ctrl+C 复制正文")
        self._copyShortcut = QShortcut(QKeySequence.StandardKey.Copy, self.listView)
        self._copyShortcut.activated.connect(lambda: self._copy_full_event(self.listView.currentIndex()))
        self.emptyPage = QWidget(self)
        empty_layout = QVBoxLayout(self.emptyPage)
        empty_layout.addStretch()
        self.emptyLabel = BodyLabel("等待直播消息", self.emptyPage)
        self.emptyLabel.setAlignment(Qt.AlignCenter)
        empty_layout.addWidget(self.emptyLabel)
        empty_layout.addStretch()
        self.stack = QStackedWidget(self)
        self.stack.addWidget(self.emptyPage)
        self.stack.addWidget(self.listView)
        self.latestButton = PrimaryPushButton(FluentIcon.DOWN, "回到最新", self)
        self.latestButton.hide()
        self.latestButton.clicked.connect(self.scrollToLatest)
        status = QHBoxLayout()
        status.addWidget(self.connectionBadge)
        status.addStretch()
        status.addWidget(self.countBadge)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        layout.addLayout(status)
        layout.addWidget(self.segmented)
        layout.addWidget(self.searchEdit)
        layout.addWidget(self.stack, 1)
        layout.addWidget(self.latestButton, 0, Qt.AlignRight)
        self._update_timer = QTimer(self)
        self._update_timer.setSingleShot(True)
        self._update_timer.timeout.connect(self._flush_view)
        bar = self.listView.verticalScrollBar()
        bar.sliderPressed.connect(self.pauseFollowing)
        bar.sliderMoved.connect(self._on_user_scroll)
        bar.valueChanged.connect(self._on_scroll_value_changed)
        fluent_bar = self.listView.scrollDelegate.vScrollBar
        fluent_bar.sliderPressed.connect(self.pauseFollowing)
        fluent_bar.sliderMoved.connect(self._check_user_bottom)
        for signal in (self.proxyModel.rowsAboutToBeInserted, self.proxyModel.rowsAboutToBeRemoved, self.proxyModel.modelAboutToBeReset):
            signal.connect(self._begin_view_change)
        self.proxyModel.rowsInserted.connect(self._on_rows_inserted)
        for signal in (self.proxyModel.rowsRemoved, self.proxyModel.modelReset, self.proxyModel.dataChanged):
            signal.connect(self._queue_update)
        self.model.droppedChanged.connect(self._queue_update)
        self.model.modelReset.connect(self._on_model_reset)
        self._update_state()

    def eventFilter(self, watched, event):
        if watched is self.listView and event.type() == QEvent.KeyPress:
            if event.key() in (Qt.Key_Up, Qt.Key_PageUp, Qt.Key_Home):
                self.pauseFollowing()
            elif event.key() == Qt.Key_End:
                QTimer.singleShot(0, self.scrollToLatest)
        if watched is self.listView.viewport():
            if event.type() == QEvent.Wheel:
                if event.angleDelta().y() > 0:
                    self.pauseFollowing()
                elif event.angleDelta().y() < 0:
                    QTimer.singleShot(0, self._check_user_bottom)
            elif event.type() == QEvent.Resize:
                self._layout_dirty = True
                self._changing_view = True
                self._queue_update()
        return super().eventFilter(watched, event)

    def _check_user_bottom(self):
        self._on_user_scroll(self.listView.verticalScrollBar().value())

    def _on_user_scroll(self, value):
        if value >= self.listView.verticalScrollBar().maximum() - 4:
            self.scrollToLatest()
        else:
            self.pauseFollowing()

    def _on_scroll_value_changed(self, value):
        if not self._changing_view:
            self._on_user_scroll(value)

    def _begin_view_change(self, *args):
        self._changing_view = True

    def pauseFollowing(self):
        self._auto_follow = False
        self._update_state()

    def _begin_insert(self, *args):
        self._source_inserting = True

    def _on_model_reset(self):
        if self.model.rowCount() == 0:
            self._auto_follow = True
            self._unread_count = 0
        self._queue_update()

    def _end_insert(self, *args):
        self._source_inserting = False
        self._queue_update()

    def _on_rows_inserted(self, parent, first, last):
        if self._source_inserting and not self._auto_follow:
            self._unread_count += last - first + 1
        self._queue_update()

    def _queue_update(self, *args):
        self._update_timer.start(0)

    def _flush_view(self):
        self._changing_view = True
        self._update_state()
        if self._layout_dirty:
            self._layout_dirty = False
            self.listView.doItemsLayout()
        if self._auto_follow:
            self.listView.scrollToBottom()
        self._changing_view = False

    def appendEvent(self, event):
        return self.model.append_event(event)

    def appendEvents(self, events):
        return self.model.append_events(events)

    def clear(self):
        self.model.clear()
        self.scrollToLatest()
        self._update_state()

    def setMode(self, mode):
        self.proxyModel.set_mode(mode)
        if self.segmented.currentRouteKey() != mode:
            self.segmented.setCurrentItem(mode)
        self.scrollToLatest()
        self._update_state()

    def _apply_search(self):
        self.proxyModel.set_search_text(self.searchEdit.text())
        self.scrollToLatest()
        self._update_state()

    def setDisplayFilters(self, translation_mode=0, interaction_mode=0):
        policy = (int(translation_mode), int(interaction_mode))
        if policy != self._display_policy:
            self._display_policy = policy
            self.proxyModel.set_display_policy(*policy)
            self.setMode({0: "all", 1: "chat", 2: "translation"}.get(policy[0], "all"))

    def setTranslationRules(self, words):
        rules = tuple(str(word).strip() for word in words if str(word).strip())
        if rules != self._translation_rules:
            self._translation_rules = rules
            self.model.reclassify_translations(rules)
            self._queue_update()

    def setFontSize(self, size):
        self.itemDelegate.setFontSize(size)
        self.listView.doItemsLayout()

    def setConnectionState(self, state):
        self.connectionBadge.setText(state.label)
        detail = state.detail
        if state.phase is ConnectionPhase.RECONNECTING and state.retry_in > 0:
            detail = f"{detail}，约 {state.retry_in:.1f} 秒后重试".strip("，")
        self.connectionBadge.setToolTip(detail)

    def setRuntimeMetrics(self, metrics):
        self.countBadge.setToolTip(
            f"历史队列已淘汰 {self.model.dropped_count} 条；缓存 {metrics.cache_size} 项，"
            f"等待 {metrics.pending_sprites} 项；已渲染 {metrics.rendered_events} 条，"
            f"过滤 {metrics.filtered_events} 条，丢弃缓存请求 {metrics.cache_dropped} 条"
        )

    def scrollToLatest(self):
        self._auto_follow = True
        self._unread_count = 0
        self.latestButton.hide()
        self._changing_view = True
        self.listView.scrollToBottom()
        self._queue_update()

    def _copy_full_event(self, index):
        event = index.data(DanmakuRole.EVENT)
        if event is not None:
            QApplication.clipboard().setText(event.display_text)

    def showEventDetails(self, index):
        event = index.data(DanmakuRole.EVENT)
        if event is None:
            return
        if self._detailDialog is not None:
            self._detailDialog.close()
        dialog = Dialog(event.uname or "直播间消息", "", self.window())
        browser = TextBrowser(dialog)
        browser.setPlainText(event.display_text)
        dialog.contentLabel.hide()
        dialog.textLayout.addWidget(browser, 1)
        dialog.yesButton.setText("复制正文")
        dialog.yesButton.clicked.disconnect()
        dialog.yesButton.clicked.connect(lambda: QApplication.clipboard().setText(event.display_text))
        dialog.cancelButton.setText("关闭")
        dialog.setFixedSize(560, 440)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.finished.connect(lambda: setattr(self, "_detailDialog", None))
        self._detailDialog = dialog
        dialog.show()

    def _update_state(self, *args):
        count = self.proxyModel.rowCount()
        self.countBadge.setText(f"{count} 条")
        self.emptyLabel.setText("没有匹配的消息" if self.model.rowCount() else "等待直播消息")
        self.stack.setCurrentWidget(self.listView if count else self.emptyPage)
        self.latestButton.setText(f"回到最新 · {self._unread_count} 条新消息" if self._unread_count else "回到最新")
        self.latestButton.setVisible(not self._auto_follow and count > 0)
