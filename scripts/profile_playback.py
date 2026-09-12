"""Native multi-player profiler with explicit playback/overlay/paused phases.

Uses offline H.264 and synthetic chat. --app-root can point to a source snapshot
to compare implementations under the same workload. No account or CDN is read.
"""

from __future__ import annotations

import argparse
import faulthandler
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time


def percentile(values, fraction):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int((len(ordered) - 1) * fraction))] if ordered else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--windows", type=int, choices=(1, 4, 9, 16), default=4)
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.path.insert(0, str(args.app_root.resolve()))
    os.environ["QT_OPENGL"] = "desktop"
    # Source snapshots share the current checkout's bundled native dependency.
    runtime_root = str(Path(__file__).resolve().parents[1])
    os.environ["PATH"] = runtime_root + os.pathsep + os.environ.get("PATH", "")
    faulthandler.enable()
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        parser.error("ffmpeg is required on PATH")
    args.output.mkdir(parents=True, exist_ok=True)

    from PySide6 import __version__ as qt_version
    from PySide6.QtCore import QCoreApplication, QEvent, QSize, Qt, QTimer
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtWidgets import QApplication, QGridLayout, QWidget
    from app.media.mpv_gl_widget import MpvGLWidget
    from app.media.mpv_runtime import load_mpv_module
    from app.ui.video_widget import VideoWidget
    from app.ui.uikit_bridge import init_uikit

    app = QApplication([])
    init_uikit()
    if sys.platform == "win32":
        QFontDatabase.addApplicationFont("C:/Windows/Fonts/msyh.ttc")
    module = load_mpv_module()
    if module is None:
        raise RuntimeError("libmpv unavailable")

    phase = "warmup"
    samples = {}
    errors = []
    completed = False
    phase_started = time.perf_counter()
    heartbeat_at = time.perf_counter()

    def bucket():
        return samples.setdefault(phase, {"paint_ms": [], "mpv_render_ms": [], "loop_gap_ms": [], "seconds": 0})

    original_paint = MpvGLWidget.paintGL
    original_render = module.MpvRenderContext.render

    def measured_paint(widget):
        started = time.perf_counter()
        try:
            return original_paint(widget)
        finally:
            bucket()["paint_ms"].append((time.perf_counter() - started) * 1000)

    def measured_render(context, **kwargs):
        started = time.perf_counter()
        try:
            return original_render(context, **kwargs)
        finally:
            bucket()["mpv_render_ms"].append((time.perf_counter() - started) * 1000)

    MpvGLWidget.paintGL = measured_paint
    module.MpvRenderContext.render = measured_render

    with tempfile.TemporaryDirectory(prefix="ddmonitor-profile-") as directory:
        media = Path(directory) / "sample.mp4"
        subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=640x360:rate=30", "-t", "3", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", str(media)], check=True)
        host = QWidget()
        layout = QGridLayout(host)
        columns = int(args.windows ** 0.5)
        widgets = []
        for index in range(args.windows):
            widget = VideoWidget(index, 0, directory, hardwareDecode=False,
                                 textSetting=[False, 82, 3, 6, 0, "【 [ {", 10, 0, True],
                                 danmakuBaseViewport=QSize(1920, 1080))
            layout.addWidget(widget, index // columns, index % columns)
            widgets.append(widget)
        host.resize(1280, 800)
        heartbeat = QTimer(host)
        heartbeat.setTimerType(Qt.PreciseTimer)
        heartbeat.setInterval(16)

        def tick():
            nonlocal heartbeat_at
            now = time.perf_counter()
            bucket()["loop_gap_ms"].append((now - heartbeat_at) * 1000)
            heartbeat_at = now

        heartbeat.timeout.connect(tick)

        def switch(name):
            nonlocal phase, phase_started, heartbeat_at
            now = time.perf_counter()
            bucket()["seconds"] = now - phase_started
            phase = name
            phase_started = heartbeat_at = now
            print("phase", name, flush=True)

        def start():
            try:
                for widget in widgets:
                    widget._init_mpv()
                    assert widget._mpv is not None
                    widget._mpv.loop_file = "inf"
                    widget._mpv.play(str(media))
                    widget.videoFrame.setPlaybackActive(True)
                    widget.emptyStateLabel.hide()
                    # Warm common font fallback separately from steady-state phases.
                    cache = widget.scrollingDanmaku._image_cache
                    for index in range(10):
                        cache.get_or_create(f"弹幕测试 {index} 😀", "#FFFFFF", widget.scrollingDanmaku._style)
                heartbeat.start()
                QTimer.singleShot(1000, playback)
            except Exception as exc:
                errors.append(f"start: {exc!r}")
                finish()

        def playback():
            switch("playing")
            QTimer.singleShot(2200, overlay)

        def overlay():
            switch("playing_with_danmaku")
            for widget in widgets:
                for index in range(10):
                    widget.scrollingDanmaku.addDanmaku(f"弹幕测试 {index} 😀")
            QTimer.singleShot(2200, pause)

        def pause():
            for widget in widgets:
                widget._mpv.pause = True
            switch("paused_with_danmaku")
            QTimer.singleShot(2200, hide)

        def hide():
            switch("hidden")
            host.hide()
            QTimer.singleShot(800, restore)

        def restore():
            try:
                assert all(not widget.videoFrame._danmaku_timer.isActive() for widget in widgets)
                switch("restore_and_resize")
                host.resize(960, 600)
                host.show()
                for widget in widgets:
                    widget._mpv.pause = False
                QTimer.singleShot(1000, finish)
            except Exception as exc:
                errors.append(f"restore: {exc!r}")
                finish()

        def finish():
            nonlocal completed
            if completed:
                return
            completed = True
            heartbeat.stop()
            bucket()["seconds"] = time.perf_counter() - phase_started
            windows = []
            try:
                for index, widget in enumerate(widgets):
                    player = widget._mpv
                    if player is None:
                        continue
                    frame = widget.videoFrame.grabFramebuffer()
                    saved = frame.save(str(args.output / f"frame-{index}.png"))
                    windows.append({"frame_saved": saved, "hwdec": player.hwdec_current,
                                    "render_drops": player.frame_drop_count,
                                    "decode_drops": player.decoder_frame_drop_count,
                                    "active_danmaku": widget.scrollingDanmaku.activeCount()})
                    assert saved
            except Exception as exc:
                errors.append(f"capture: {exc!r}")
            finally:
                for widget in widgets:
                    if widget._mpv:
                        widget._mpv.pause = True
                    widget.shutdown()
                host.close()
                host.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                app.quit()
            summaries = {}
            for name, values in samples.items():
                summary = {"seconds": round(values["seconds"], 3)}
                for metric in ("paint_ms", "mpv_render_ms", "loop_gap_ms"):
                    measurements = values[metric]
                    summary[metric] = {"count": len(measurements), "total": round(sum(measurements), 3),
                                       "median": round(statistics.median(measurements), 3) if measurements else 0,
                                       "p95": round(percentile(measurements, 0.95), 3),
                                       "max": round(max(measurements, default=0), 3)}
                summaries[name] = summary
            result = {"qt": qt_version, "window_count": args.windows, "phases": summaries,
                      "windows": windows, "errors": errors}
            (args.output / "profile.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(result, ensure_ascii=False), flush=True)

        host.show()
        QTimer.singleShot(0, start)
        QTimer.singleShot(30000, finish)
        app.exec()
        return int(bool(errors) or not completed)


if __name__ == "__main__":
    raise SystemExit(main())
