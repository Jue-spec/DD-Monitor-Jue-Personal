from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QStyleOptionViewItem
from PySide6.QtTest import QTest

from app.danmaku.events import DanmakuEvent
from app.ui.danmaku_workbench import DanmakuWorkbench
from qfluentwidgets_pro import TextBrowser


def event(text, eid):
    return DanmakuEvent(event_id=str(eid), room_id="1", connection_id=1, text=text, uname="用户")


def settle(qapp):
    qapp.processEvents()
    QTimer.singleShot(0, qapp.processEvents)
    qapp.processEvents()


def test_short_and_long_body_have_dynamic_height_and_bounded_layout_cache(qapp):
    workbench = DanmakuWorkbench(max_events=600)
    delegate = workbench.itemDelegate
    assert delegate.sizeHint(QStyleOptionViewItem(), workbench.model.index(0, 0)).height() > 0
    long = delegate.bodyLayout("中文 😀 https://example.com " * 300, 180)
    assert long[2] and long[1] > 0
    short = delegate.bodyLayout("简短消息 😀", 180)
    assert not short[2] and short[1] < long[1]
    assert delegate.bodyLayout("简短消息 😀", 180) is short
    for i in range(600):
        delegate.bodyLayout(f"文本 {i}", 180)
    assert len(delegate._layouts) <= 512
    workbench.close()


def test_details_text_is_complete_and_copyable(qapp):
    workbench = DanmakuWorkbench(max_events=5)
    text = "完整正文 中文 😀 https://example.com/very/long/path" * 300
    workbench.appendEvent(event(text, 1))
    workbench.model.flush_pending()
    settle(qapp)
    index = workbench.proxyModel.index(0, 0)
    workbench.showEventDetails(index)
    settle(qapp)
    browser = next(child for child in workbench._detailDialog.findChildren(TextBrowser))
    assert browser.toPlainText() == text
    workbench._copy_full_event(index)
    assert qapp.clipboard().text() == text
    workbench._detailDialog.close()
    workbench.close()


def test_pause_counts_only_visible_insertions_and_resume_follows(qapp):
    workbench = DanmakuWorkbench(max_events=3)
    workbench.appendEvents([event(f"a{i}", i) for i in range(3)])
    workbench.model.flush_pending()
    settle(qapp)
    workbench.pauseFollowing()
    workbench.appendEvents([event(f"b{i}", i + 3) for i in range(3)])
    workbench.model.flush_pending()
    settle(qapp)
    assert workbench._unread_count == 3
    assert not workbench._auto_follow
    workbench.model.clear()  # Room changes clear the shared source directly.
    settle(qapp)
    assert workbench._unread_count == 0 and workbench._auto_follow
    workbench.scrollToLatest()
    assert workbench._auto_follow and workbench._unread_count == 0
    workbench.close()


def test_filter_miss_does_not_add_unread_and_clear_restores_empty_state(qapp):
    workbench = DanmakuWorkbench(max_events=5)
    workbench.searchEdit.setText("needle")
    QTest.qWait(160)
    workbench.pauseFollowing()
    workbench.appendEvent(event("other", 1))
    workbench.model.flush_pending()
    settle(qapp)
    assert workbench._unread_count == 0 and workbench.proxyModel.rowCount() == 0
    assert not workbench._auto_follow
    workbench.searchEdit.clear()
    QTest.qWait(160)
    workbench.clear()
    assert workbench.model.rowCount() == 0 and workbench.emptyLabel.text() == "等待直播消息"
    workbench.close()
