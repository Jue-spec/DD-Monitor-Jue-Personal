from app.media.mpv_gl_widget import MpvGLWidget
from types import SimpleNamespace
from unittest.mock import Mock


def test_video_frame_progress_starts_unavailable_and_monotonic(qapp):
    widget = MpvGLWidget()
    assert widget.videoFrameSerial == 0
    assert widget.frameProgressAvailable is False
    widget._video_frame_serial = 3
    assert widget.videoFrameSerial == 3
    widget._mpv = object()
    widget.setPlayer(None)
    assert widget.videoFrameSerial == 0
    assert widget.frameProgressAvailable is False
    widget.close()


def test_only_presented_new_frames_count_and_binding_errors_disable_detection(qapp, monkeypatch):
    from app.media import mpv_gl_widget as gl

    widget = MpvGLWidget()
    widget._playback_active = True
    widget._ensure_render_context = lambda: None
    widget._render_context = SimpleNamespace(update=Mock(return_value=True), render=Mock())
    context = SimpleNamespace(functions=lambda: SimpleNamespace(glClearColor=Mock(), glClear=Mock()))
    monkeypatch.setattr(gl, "QOpenGLContext", SimpleNamespace(currentContext=lambda: context))
    read_flags = Mock(return_value=1)
    monkeypatch.setattr(gl, "read_video_frame_flags", read_flags)
    for flags, expected in ((1, 1), (3, 1), (5, 1), (0, 1), (1, 2)):
        read_flags.return_value = flags
        widget.paintGL()
        assert widget.videoFrameSerial == expected
    widget._render_context.render.side_effect = RuntimeError("render failed")
    widget.paintGL()
    assert widget.videoFrameSerial == 2
    widget._render_context.render.side_effect = None
    read_flags.side_effect = TypeError("binding failed")
    widget.paintGL()
    assert not widget.frameProgressAvailable and widget.videoFrameSerial == 2
    assert widget._render_context.render.call_count == 7  # Probe failure must not prevent video rendering.
    widget._render_context = None
    widget.close()


def test_frame_info_adapter_allocates_and_preserves_the_native_output(monkeypatch):
    from ctypes import Structure, c_int64
    from app.media import mpv_runtime

    class FrameInfo(Structure):
        _fields_ = [("flags", c_int64), ("target_time", c_int64)]

    class Param:
        def __init__(self, name, value):
            assert name == "next_frame_info" and value == {}
            self.value = FrameInfo(**value)

    def get_info(handle, param):
        assert handle == "native-context"
        param.value.flags = 5

    monkeypatch.setattr(mpv_runtime, "_MPV_MODULE", SimpleNamespace(
        MpvRenderParam=Param, _mpv_render_context_get_info=get_info))
    assert mpv_runtime.read_video_frame_flags(SimpleNamespace(handle="native-context")) == 5
