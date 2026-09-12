"""Native resource ordering without requiring an OpenGL driver in pytest."""

from types import SimpleNamespace
from unittest.mock import Mock
import weakref

import pytest

from app.media import mpv_gl_widget as gl


def test_callback_trampoline_survives_replacement_until_native_free(qapp):
    widget = gl.MpvGLWidget()

    class Callback:
        pass

    class Context:
        def __init__(self):
            self._update_fn_wrapper = Callback()
            self.original = weakref.ref(self._update_fn_wrapper)

        @property
        def update_cb(self):
            return None

        @update_cb.setter
        def update_cb(self, value):
            self._update_fn_wrapper = Callback()
            assert self.original() is not None
            assert widget._render_context is None

        def free(self):
            assert self.original() is not None

    native = widget._render_context = Context()
    widget._free_render_context()
    assert native.original() is None


def test_set_player_accepts_void_make_current_and_frees_before_replacing(qapp, monkeypatch):
    widget = gl.MpvGLWidget()
    context = SimpleNamespace(isValid=lambda: True)
    widget.context = lambda: context
    widget.makeCurrent = Mock(return_value=None)
    widget.doneCurrent = Mock()
    monkeypatch.setattr(gl, "QOpenGLContext", SimpleNamespace(currentContext=lambda: context))
    old_player = object()
    widget._mpv = old_player
    freed = []
    widget._render_context = SimpleNamespace(update_cb=lambda: None, free=lambda: freed.append(widget._mpv))
    widget._ensure_render_context = Mock()
    new_player = object()

    widget.setPlayer(new_player)

    assert freed == [old_player]
    assert widget._mpv is new_player
    widget._ensure_render_context.assert_called_once()
    widget.doneCurrent.assert_called_once()


def test_set_player_does_not_discard_live_context_when_make_current_fails(qapp, monkeypatch):
    widget = gl.MpvGLWidget()
    widget.context = lambda: SimpleNamespace(isValid=lambda: True)
    widget.makeCurrent = Mock(return_value=None)
    monkeypatch.setattr(gl, "QOpenGLContext", SimpleNamespace(currentContext=lambda: None))
    old_player = widget._mpv = object()
    native = widget._render_context = SimpleNamespace(free=Mock())

    with pytest.raises(RuntimeError, match="OpenGL"):
        widget.setPlayer(None)

    assert widget._mpv is old_player
    assert widget._render_context is native
    native.free.assert_not_called()
    widget._render_context = None


def test_context_reparent_cleanup_is_once_and_allows_reinitialization(qapp, monkeypatch):
    widget = gl.MpvGLWidget()
    context = SimpleNamespace(isValid=lambda: True, aboutToBeDestroyed=SimpleNamespace(disconnect=Mock()))
    widget._gl_context = context
    widget.context = lambda: context
    widget.makeCurrent = Mock(return_value=None)
    widget.doneCurrent = Mock()
    monkeypatch.setattr(gl, "QOpenGLContext", SimpleNamespace(currentContext=lambda: context))
    native = widget._render_context = SimpleNamespace(free=Mock())
    widget._render_init_failed = True

    widget._on_context_destroyed()
    widget._on_context_destroyed()

    native.free.assert_called_once()
    assert native.update_cb is None
    assert widget._render_context is None and widget._gl_context is None
    assert not widget._render_init_failed
    context.aboutToBeDestroyed.disconnect.assert_called_once()


def test_render_context_is_not_created_in_another_widgets_context(qapp, monkeypatch):
    widget = gl.MpvGLWidget()
    widget._mpv = object()
    widget.context = lambda: object()
    monkeypatch.setattr(gl, "QOpenGLContext", SimpleNamespace(currentContext=lambda: object()))
    widget._ensure_render_context()
    assert widget._render_context is None
    assert widget._get_proc_address(None, b"glClear") == 0


@pytest.mark.parametrize(("enabled", "expected"), [(True, "auto-copy"), (False, "no")])
def test_windows_player_honors_hardware_decode_preference(monkeypatch, enabled, expected):
    from app.ui import video_widget as video

    module = SimpleNamespace(MPV=Mock(return_value=SimpleNamespace(observe_property=Mock(), register_event_callback=Mock())))
    monkeypatch.setattr(video, "load_mpv_module", lambda: module)
    monkeypatch.setattr(video.sys, "platform", "win32")
    widget = SimpleNamespace(
        _mpv=None,
        hardwareDecode=enabled,
        audioChannel=0,
        volume=30,
        name_str="test",
        videoFrame=SimpleNamespace(setPlayer=Mock()),
        applyDanmuSettings=Mock(),
        _onHardwareDecodeChanged=Mock(),
        _onMpvEvent=Mock(),
    )

    video.VideoWidget._init_mpv(widget)

    assert module.MPV.call_args.kwargs["hwdec"] == expected
    assert module.MPV.call_args.kwargs["gpu_hwdec_interop"] == "no"
    assert module.MPV.call_args.kwargs["user_agent"] == video.header["User-Agent"]
    assert "KHTML, like Gecko" in module.MPV.call_args.kwargs["user_agent"]
    assert module.MPV.call_args.kwargs["referrer"] == "https://live.bilibili.com/"
    assert "http_header_fields" not in module.MPV.call_args.kwargs
    assert module.MPV.call_args.kwargs["video_timing_offset"] == 0
    assert module.MPV.call_args.kwargs["keep_open_pause"] is False
    widget.videoFrame.setPlayer.assert_called_once_with(widget._mpv)


def test_decode_switch_updates_existing_core_without_restarting_stream():
    from app.ui.video_widget import VideoWidget

    widget = SimpleNamespace(_mpv=SimpleNamespace(hwdec="no"), hardwareDecode=False)
    VideoWidget.setHardwareDecode(widget, True)
    assert widget._mpv.hwdec == "auto-copy" and widget.hardwareDecode
    VideoWidget.setHardwareDecode(widget, False)
    assert widget._mpv.hwdec == "no" and not widget.hardwareDecode


def test_global_decode_switch_updates_embedded_and_popup_players():
    from app.ui.main_window import MainWindow

    players = [SimpleNamespace(setHardwareDecode=Mock()), SimpleNamespace(setHardwareDecode=Mock())]
    window = SimpleNamespace(_iterVideoWidgets=lambda **kwargs: iter(players), config={}, configManager=SimpleNamespace(save=Mock()))
    MainWindow.setDecode(window, True)
    for player in players:
        player.setHardwareDecode.assert_called_once_with(True)
    assert window.config["hardwareDecode"] is True
    window.configManager.save.assert_called_once()


def test_audio_channel_selection_is_applied_to_mpv():
    from app.ui.video_widget import VideoWidget

    widget = SimpleNamespace(_mpv=SimpleNamespace(audio_channels="auto-safe"), audioChannel=0)
    VideoWidget.set_audio_channel(widget, 5)
    assert widget._mpv.audio_channels == "stereo"
    VideoWidget.set_audio_channel(widget, 0)
    assert widget._mpv.audio_channels == "auto-safe"
