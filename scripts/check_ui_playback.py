"""Exercise native VideoWidget overlays and resizing over offline H.264 playback."""

from __future__ import annotations

import argparse
import faulthandler
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hwdec", choices=("no", "auto-copy"), default="auto-copy")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    faulthandler.enable()
    os.environ["QT_OPENGL"] = "desktop"
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    args.output.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        parser.error("ffmpeg is required on PATH")

    from PySide6.QtCore import QCoreApplication, QEvent, QSize, QTimer
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtWidgets import QApplication, QGridLayout, QWidget
    from app.ui.video_widget import VideoWidget
    from app.ui.uikit_bridge import init_uikit

    with tempfile.TemporaryDirectory(prefix="ddmonitor-ui-playback-") as directory:
        media = Path(directory) / "bars.mp4"
        subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                        "smptebars=size=640x360:rate=30", "-f", "lavfi", "-i",
                        "sine=frequency=440:sample_rate=48000", "-t", "12", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", str(media)], check=True)
        app = QApplication([])
        init_uikit()
        if sys.platform == "win32":
            QFontDatabase.addApplicationFont("C:/Windows/Fonts/msyh.ttc")
        host = QWidget()
        grid = QGridLayout(host)
        widgets = []
        swaps = [0] * 4
        result = {"requested_hwdec": args.hwdec, "checks": [], "windows": [], "errors": []}
        started_at = time.monotonic()
        finished = False
        sync_samples = [[] for _ in range(4)]
        sync_timer = QTimer(host)
        sync_timer.setInterval(200)

        def sample_sync():
            for index, widget in enumerate(widgets):
                core = widget._mpv
                if core and core.time_pos is not None and core.time_pos > 4:
                    value = core.avsync
                    if isinstance(value, (int, float)):
                        sync_samples[index].append(abs(value))

        sync_timer.timeout.connect(sample_sync)

        def count_swap(index):
            swaps[index] += 1

        for index in range(4):
            widget = VideoWidget(index, 0, directory, hardwareDecode=args.hwdec != "no",
                                 textSetting=[False, 82, 3, 6, 0, "【 [ {", 10, 0, True],
                                 danmakuBaseViewport=QSize(1920, 1080))
            grid.addWidget(widget, index // 2, index % 2)
            widget.videoFrame.frameSwapped.connect(lambda index=index: count_swap(index))
            widgets.append(widget)

        def checked(action):
            def run():
                try:
                    print(f"stage {action.__name__} {time.monotonic() - started_at:.2f}s", flush=True)
                    action()
                except Exception as exc:
                    result["errors"].append(f"{action.__name__}: {exc!r}")
            return run

        def start():
            for widget in widgets:
                widget._init_mpv()
                assert widget._mpv is not None
                widget._mpv.loop_file = "inf"
                widget._mpv.play(str(media))
                widget.videoFrame.setPlaybackActive(True)
                widget.emptyStateLabel.hide()
                widget.scrollingDanmaku.setEnabled(True)
                widget.scrollingDanmaku.setDisplayArea(0.75)
            QTimer.singleShot(1200, checked(show_controls))
            QTimer.singleShot(1240, checked(reverse_controls))
            QTimer.singleShot(1650, checked(verify_controls))
            QTimer.singleShot(2100, checked(verify_resize))
            sync_timer.start()
            # The first CJK/emoji shaping request may initialize Windows font
            # fallback. Allow that cold start before checking active sprites.
            QTimer.singleShot(6500, finish)

        def show_controls():
            for widget in widgets:
                widget._showControls()

        def reverse_controls():
            for widget in widgets:
                widget._title_transition.setVisible(False)
                widget._controls_transition.setVisible(False)
                widget._showControls()

        def verify_controls():
            for widget in widgets:
                assert widget.frame.isVisible()
                assert widget._controls_transition.effect.opacity() == 1.0
                assert widget.frame.width() <= widget.width()
            result["checks"].append("overlay reversal completed")
            host.resize(800, 520)

        def verify_resize():
            assert host.width() == 800
            for widget in widgets:
                assert widget.videoFrame.width() > 0
                assert widget.width() < 410
                widget.scrollingDanmaku.addDanmaku("这一波配合很精彩！ 😀")
                widget.scrollingDanmaku.addDanmaku("【同传】感谢大家的陪伴", color="#66CCFF", kind="top")
                print("submitted", widget.id, widget.scrollingDanmaku._render_generation,
                      asdict(widget.scrollingDanmaku.metrics()), flush=True)
            result["checks"].append("four tiles resized without recreating players")

        def finish():
            nonlocal finished
            if finished:
                return
            finished = True
            sync_timer.stop()
            try:
                for index, widget in enumerate(widgets):
                    player = widget._mpv
                    assert player is not None
                    entry = {"frame_swaps": swaps[index], "hwdec_current": player.hwdec_current,
                             "time_pos": player.time_pos, "active_danmaku": widget.scrollingDanmaku.activeCount(),
                             "frame_drop_count": player.frame_drop_count,
                             "decoder_frame_drop_count": player.decoder_frame_drop_count,
                             "audio_params": player.audio_params,
                             "avsync_samples": len(sync_samples[index]),
                             "avsync_max_seconds": max(sync_samples[index], default=None)}
                    entry["metrics"] = asdict(widget.scrollingDanmaku.metrics())
                    entry["generation"] = widget.scrollingDanmaku._render_generation
                    entry["enabled"] = widget.scrollingDanmaku._enabled
                    frame = widget.videoFrame.grabFramebuffer()
                    entry["frame_saved"] = frame.save(str(args.output / f"frame-{index}.png"))
                    result["windows"].append(entry)
                host.grab().save(str(args.output / "controls.png"))
                assert all(row["frame_saved"] and row["frame_swaps"] > 2 and row["time_pos"] is not None
                           and row["active_danmaku"] > 0 for row in result["windows"])
                assert all(row["audio_params"] and row["avsync_samples"] > 0
                           and row["avsync_max_seconds"] < 0.15 for row in result["windows"])
            except Exception as exc:
                result["errors"].append(f"finish: {exc!r}")
            finally:
                for widget in widgets:
                    if widget._mpv:
                        widget._mpv.pause = True
                    widget.shutdown()
                host.close()
                host.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                (args.output / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                print(json.dumps(result, ensure_ascii=False), flush=True)
                app.quit()

        host.resize(1100, 720)
        host.show()
        QTimer.singleShot(0, checked(start))
        # Also terminate if initialization itself fails before scheduling stages.
        QTimer.singleShot(20000, finish)
        app.exec()
        return int(bool(result["errors"]) or len(result["windows"]) != 4 or len(result["checks"]) != 2)


if __name__ == "__main__":
    raise SystemExit(main())
