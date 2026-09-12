from PySide6.QtTest import QTest
from PySide6.QtWidgets import QGridLayout, QWidget
from PySide6.QtGui import QKeyEvent
from PySide6.QtCore import QEvent, Qt

from app.media.mpv_gl_widget import MpvGLWidget
from app.ui.layout_config import layoutList
from app.ui.layout_panel import LayoutSettingPanel
from app.ui.main_window import MainWindow
from app.ui.motion import FadeVisibility


def test_escape_only_exits_existing_fullscreen(qapp):
    host = MainWindow.__new__(MainWindow)
    states = []
    host.isFullScreen = lambda: False
    host.fullScreen = lambda: states.append("toggle")
    host.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    assert states == []
    host.isFullScreen = lambda: True
    host.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    assert states == ["toggle"]


def test_fade_reversal_finishes_after_real_animation(qapp):
    widget = QWidget()
    widget.show()
    fade = FadeVisibility(widget, duration=80)
    fade.setVisible(False)
    QTest.qWait(20)
    fade.setVisible(True)
    QTest.qWait(130)
    assert widget.isVisible() and fade.effect.opacity() == 1.0
    widget.close()


def test_repeated_hide_does_not_restart_fade_and_disabling_motion_snaps(qapp, monkeypatch):
    widget = QWidget()
    widget.show()
    fade = FadeVisibility(widget, duration=200)
    fade.setVisible(False)
    QTest.qWait(60)
    progress = fade.animation.currentTime()
    assert progress > 0
    fade.setVisible(False)
    assert fade.animation.currentTime() >= progress
    monkeypatch.setattr("app.ui.motion.animations_enabled", lambda: False)
    fade.setVisible(False)
    assert not widget.isVisible() and fade.effect.opacity() == 0
    fade.setVisible(True)
    assert widget.isVisible() and fade.effect.opacity() == 1
    widget.close()


def test_change_layout_records_retained_removed_and_restored_calls(qapp):
    host = QWidget()
    layout = QGridLayout(host)
    tiles = []
    for i in range(3):
        tile = QWidget()
        tile.calls = []
        tile.mediaPlay = lambda force=0, t=tile: t.calls.append(("pause", force))
        tile.hideTextBrowser = lambda t=tile: t.calls.append(("hideText",))
        orig_hide, orig_show = tile.hide, tile.show
        tile.hide = lambda t=tile, fn=orig_hide: (t.calls.append(("hide",)), fn())[1]
        tile.show = lambda t=tile, fn=orig_show: (t.calls.append(("show",)), fn())[1]
        tile.getMediaURL = type("T", (), {"recordToken": True})()
        tile.checkPlaying = type("T", (), {"stop": lambda s: None})()
        tile.roomID = "0"
        tile.userPause = False
        tile._mpv = None
        tile.liveStatus = 0
        tile.textSetting = [False]
        tiles.append(tile)
        layout.addWidget(tile, 0, i)
    obj = MainWindow.__new__(MainWindow)
    obj.mainLayout = layout
    obj.videoWidgetList = tiles
    obj.config = {"layout": list(layoutList[7])}
    obj.configManager = type("C", (), {"save": lambda s: None})()
    obj._applyDanmakuBaseViewport = lambda: None
    obj.setAcceptDrops = host.setAcceptDrops
    obj.installEventFilter = host.installEventFilter
    obj.changeLayout([(0, 0, 1, 1), (0, 1, 1, 1)])
    assert not any(c[0] == "pause" for c in tiles[0].calls + tiles[1].calls)
    assert any(c[0] == "pause" for c in tiles[2].calls)
    host.close()


def test_layout_gallery_narrow_scrolls_and_emits_cells(qapp):
    panel = LayoutSettingPanel()
    panel.resize(420, 320)
    panel.show()
    qapp.processEvents()
    panel.setCurrentLayout(layoutList[-1])
    assert panel.previews[-1].isChecked()
    panel.scrollArea.ensureWidgetVisible(panel.previews[-1])
    qapp.processEvents()
    received = []
    panel.layoutConfig.connect(received.append)
    panel.previews[-1].click()
    assert received and received[-1] == layoutList[-1]
    panel.close()


def test_gl_hidden_renderer_notification_does_not_start_timer(qapp):
    class Renderer:
        def hasActiveDanmaku(self):
            return True

        def cleanup_gl(self):
            pass

        def setUpdateCallback(self, callback):
            self.callback = callback

    gl = MpvGLWidget(Renderer())
    gl.hide()
    gl._on_danmaku_changed()
    assert not gl._danmaku_timer.isActive()
    gl.close()
